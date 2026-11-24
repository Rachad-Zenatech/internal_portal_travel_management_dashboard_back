import os
import json
import asyncio
import logging
from typing import Any, Optional, List, Dict, AsyncGenerator
from dotenv import load_dotenv

# Ensure environment variables are loaded immediately from .env
_env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
load_dotenv(_env_path)
load_dotenv()

import httpx
from google import genai
from google.genai import errors, types

logger = logging.getLogger(__name__)

DEPRECATED_OR_NON_TEXT_MODELS = {
    "gemini-2.0-flash",
    "gemini-2.0-pro",
    "gemini-2.0-flash-lite",
    "gemini-2-flash",
    "gemini-2-flash-lite",
    "gemini-2",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
    "gemini-1.0-pro",
    "gemini-2.5-pro",
    # Google answers these with 404 ("no longer available to new users"); trying them only wastes a call and a wait.
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-embedding-1",
    "gemini-embedding-2",
    "imagen-4-generate",
    "imagen-4-fast-generate",
    "imagen-4-ultra-generate",
    "lyria-3-clip",
    "lyria-3-pro",
    "veo-3-generate",
    "veo-3-fast-generate",
    "veo-3-lite-generate",
    "gemini-2.5-flash-tts",
    "gemini-2.5-pro-tts",
    "gemini-3.1-flash-tts",
    "nano-banana",
    "nano-banana-pro",
    "nano-banana-2",
    "nano-banana-2-lite",
}

DEPRECATED_MODELS = DEPRECATED_OR_NON_TEXT_MODELS

_ROTATABLE_MESSAGES = (
    "404", "not found", "no longer available", "not available",
    "429", "503", "504", "resource_exhausted", "quota exceeded",
    "too many requests", "unavailable", "high demand", "deadline_exceeded",
    "deadline expired", "timed out", "is not supported", "invalid model", "deprecated",
)


def without_retired(models):
    """Return models that are not retired, preserving order (or original list if all are retired)."""
    kept = [m for m in models if m.strip().lower() not in DEPRECATED_MODELS]
    return kept or list(models)


def _normalize_ai_model_name(name: str) -> str:
    """
    Normalizes a model name from the environment variable list
    into the format expected by the Google GenAI SDK.
    E.g. "Gemini 2.5 Flash" -> "gemini-2.5-flash"
    """
    clean = name.strip()
    if "(" in clean:
        clean = clean.split("(")[0].strip()
    return clean.lower().replace(" ", "-")


def get_gemini_fallback_models() -> List[str]:
    """
    Retrieves and normalizes the list of available Gemini models
    from GEMINI_AVAILABLE_MODELS, prioritizing active text & multimodal models.
    """
    models_str = os.getenv(
        "GEMINI_AVAILABLE_MODELS",
        "gemini-3-flash-preview,gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.1-pro-preview",
    )
    raw_models = [_normalize_ai_model_name(m) for m in models_str.split(",") if m.strip()]

    valid_candidates = []
    for m in raw_models:
        if m in DEPRECATED_OR_NON_TEXT_MODELS:
            continue
        if any(bad in m for bad in ("imagen", "veo", "lyria", "tts", "embedding", "audio", "banana")):
            continue
        if m not in valid_candidates:
            valid_candidates.append(m)

    priority_order = [
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3-flash",
        "gemini-3.1-pro-preview",
        "gemini-3.1-pro",
    ]
    ordered = [m for m in priority_order if m in valid_candidates]
    for m in valid_candidates:
        if m not in ordered:
            ordered.append(m)

    return ordered or ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]


def is_rotatable_model_error(e: Exception) -> bool:
    """
    Determines if a given exception represents a rate limit, quota exhaustion,
    temporary service spike, timeout, or deprecated/unavailable model (404 / 503 / 504 / 429).
    """
    try:
        from botocore.exceptions import ClientError
        if isinstance(e, ClientError):
            code = e.response.get("Error", {}).get("Code", "")
            if code in (
                "ThrottlingException",
                "ModelNotReadyException",
                "TooManyRequestsException",
                "ServiceUnavailableException",
                "AccessDeniedException",
                "ValidationException",
                "ResourceNotFoundException",
            ):
                return True
    except ImportError:
        pass
    if isinstance(e, errors.APIError):
        code = getattr(e, "code", getattr(e, "status", None))
        if code in (400, 404, 429, 503, 504):
            return True

    if isinstance(e, TimeoutError) or "Timeout" in type(e).__name__:
        return True

    msg = str(e).lower()
    return any(k in msg for k in _ROTATABLE_MESSAGES)


import time

_model_cooldowns: dict[str, float] = {}


def _model_failure_cooldown_seconds(error: Exception) -> int:
    """Avoid retrying a model known to be unavailable while a request burst is in progress."""
    status_code = str(getattr(error, "code", "") or getattr(error, "status_code", ""))
    message = f"{status_code} {error}".lower()
    if any(part in message for part in ("404", "not found", "not available", "resourcenotfound", "accessdenied")):
        return 300
    if any(part in message for part in (
        "429", "500", "503", "504", "resource_exhausted", "quota", "high demand", "deadline",
        "throttl", "too many requests", "toomanyrequests", "serviceunavailable", "modelnotready",
    )):
        return 60
    if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower() or "timed out" in message:
        return 30
    if is_rotatable_model_error(error):
        return 60
    return 0


def model_is_available(model_name: str) -> bool:
    """Return false while a short provider-failure cooldown for this model is active."""
    until = _model_cooldowns.get(model_name)
    if until is None:
        return True
    if until > time.monotonic():
        return False
    _model_cooldowns.pop(model_name, None)
    return True


def record_model_failure(model_name: str, error: Exception) -> None:
    cooldown = _model_failure_cooldown_seconds(error)
    if cooldown:
        _model_cooldowns[model_name] = time.monotonic() + cooldown


class OllamaGenerationResponse:
    """Shim matching Gemini's response object structure for callers expecting .text."""
    def __init__(self, text: str):
        self.text = text

    def __str__(self) -> str:
        return self.text


def _extract_prompt_text(contents: Any) -> str:
    """Extracts raw text representation from diverse Gemini SDK contents shapes."""
    if isinstance(contents, str):
        return contents
    if isinstance(contents, list):
        parts = []
        for c in contents:
            if isinstance(c, str):
                parts.append(c)
            elif hasattr(c, "text") and c.text:
                parts.append(c.text)
            elif hasattr(c, "parts"):
                for p in getattr(c, "parts", []):
                    if hasattr(p, "text") and p.text:
                        parts.append(p.text)
            elif hasattr(c, "data") and getattr(c, "mime_type", "").startswith("text/"):
                try:
                    parts.append(c.data.decode("utf-8", errors="ignore"))
                except Exception:
                    pass
        return "\n".join(parts)
    if hasattr(contents, "text") and contents.text:
        return contents.text
    return str(contents)


async def generate_with_llama4(
    contents: Any,
    system_instruction: Optional[str] = None,
    response_mime_type: Optional[str] = None,
) -> OllamaGenerationResponse:
    """
    Fallback generation using Ollama with 'llama4:latest' when Gemini models have no quota.
    """
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    url = f"{base_url}/api/chat"

    text_content = _extract_prompt_text(contents)
    messages = []
    if system_instruction:
        messages.append({"role": "system", "content": str(system_instruction)})
    messages.append({"role": "user", "content": text_content})

    payload: Dict[str, Any] = {
        "model": "llama4:latest",
        "messages": messages,
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 2048},
    }
    if response_mime_type == "application/json":
        payload["format"] = "json"

    logger.info("Generating with Ollama fallback model: llama4:latest")
    async with httpx.AsyncClient(timeout=180.0) as http_client:
        res = await http_client.post(url, json=payload)
        res.raise_for_status()
        data = res.json()
        reply_content = data.get("message", {}).get("content", "")
        return OllamaGenerationResponse(text=reply_content)


async def stream_with_llama4(
    contents: Any,
    system_instruction: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    """
    Fallback streaming using Ollama with 'llama4:latest' when Gemini models have no quota.
    """
    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    url = f"{base_url}/api/chat"

    text_content = _extract_prompt_text(contents)
    messages = []
    if system_instruction:
        messages.append({"role": "system", "content": str(system_instruction)})
    messages.append({"role": "user", "content": text_content})

    payload = {
        "model": "llama4:latest",
        "messages": messages,
        "stream": True,
        "options": {"temperature": 0.2, "num_predict": 1024, "num_ctx": 1024},
    }

    logger.info("Streaming with Ollama fallback model: llama4:latest")
    got_any = False
    try:
        async with httpx.AsyncClient(timeout=30.0) as http_client:
            async with http_client.stream("POST", url, json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk_json = json.loads(line)
                        delta = chunk_json.get("message", {}).get("content", "")
                        if delta:
                            got_any = True
                            yield delta
                    except Exception:
                        continue
    except Exception as e:
        logger.warning(f"Ollama llama4:latest stream failed or timed out: {e}. Falling back to zena-travel-agent.")

    if not got_any:
        # Fallback to local zena-travel-agent
        try:
            payload_fallback = {
                "model": "zena-travel-agent",
                "messages": messages,
                "stream": True,
                "options": {"temperature": 0.2, "num_predict": 1024, "num_ctx": 4096},
            }
            async with httpx.AsyncClient(timeout=60.0) as http_client:
                async with http_client.stream("POST", url, json=payload_fallback) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        try:
                            chunk_json = json.loads(line)
                            delta = chunk_json.get("message", {}).get("content", "")
                            if delta:
                                yield delta
                        except Exception:
                            continue
        except Exception as e2:
            logger.error(f"Secondary fallback to zena-travel-agent also failed: {e2}")


async def generate_content_with_fallback(
    client: Optional[genai.Client],
    contents: Any,
    config: Optional[Any] = None,
) -> Any:
    """
    Attempts to generate content using GEMINI_AVAILABLE_MODELS first.
    If no quota or models fail, automatically switches to 'llama4:latest'.
    """
    models = get_gemini_fallback_models()
    last_exception = None

    if client:
        active_models = [m for m in models if model_is_available(m)] or models
        for i, model_name in enumerate(active_models):
            logger.info(f"Attempting Gemini model: {model_name}")
            try:
                if hasattr(client, "aio") and hasattr(client.aio, "models"):
                    response = await client.aio.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=config,
                    )
                else:
                    response = await asyncio.to_thread(
                        client.models.generate_content,
                        model=model_name,
                        contents=contents,
                        config=config,
                    )

                if i > 0:
                    logger.info(f"Gemini fallback succeeded with model: {model_name}")
                return response
            except Exception as e:
                last_exception = e
                if is_rotatable_model_error(e):
                    record_model_failure(model_name, e)
                    logger.warning(f"Gemini model {model_name} unavailable or quota exceeded ({e}). Moving to next model.")
                    continue
                else:
                    logger.warning(f"Gemini model {model_name} encountered error: {e}. Checking next model or llama4 fallback.")
                    continue

    logger.warning("All Gemini models exhausted or no quota. Switching to Ollama 'llama4:latest'.")
    sys_inst = None
    resp_mime = None
    if config:
        if hasattr(config, "system_instruction"):
            sys_inst = getattr(config, "system_instruction", None)
        elif isinstance(config, dict) and "system_instruction" in config:
            sys_inst = config.get("system_instruction")
        if hasattr(config, "response_mime_type"):
            resp_mime = getattr(config, "response_mime_type", None)
        elif isinstance(config, dict) and "response_mime_type" in config:
            resp_mime = config.get("response_mime_type")

    try:
        return await generate_with_llama4(
            contents=contents,
            system_instruction=sys_inst,
            response_mime_type=resp_mime,
        )
    except Exception as ollama_err:
        logger.error(f"Fallback to llama4:latest also encountered error: {ollama_err}")
        if last_exception:
            raise last_exception
        raise ollama_err


def get_gemini_client() -> Optional[genai.Client]:
    """Returns an authenticated Gemini Client instance if GEMINI_API_KEY is configured."""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None
    try:
        return genai.Client(api_key=api_key)
    except Exception as e:
        logger.warning(f"Failed to initialize Google GenAI Client: {e}")
        return None


async def stream_chat_with_gemini_fallback(
    client: Optional[genai.Client],
    contents: Any,
    system_instruction: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    """
    Streams chat response with Google Gemini models.
    Attempts models in priority order from GEMINI_AVAILABLE_MODELS.
    If quota is exhausted or an error occurs, falls back smoothly to Ollama 'llama4:latest'.
    """
    models = get_gemini_fallback_models()
    active_client = client or get_gemini_client()

    gemini_succeeded = False
    if active_client:
        for model_name in models:
            logger.info(f"Attempting Gemini streaming with model: {model_name}")
            try:
                config = types.GenerateContentConfig(
                    system_instruction=system_instruction
                ) if system_instruction else None

                if hasattr(active_client, "aio") and hasattr(active_client.aio, "models"):
                    response_stream = await active_client.aio.models.generate_content_stream(
                        model=model_name,
                        contents=contents,
                        config=config,
                    )
                    any_chunk = False
                    async for chunk in response_stream:
                        txt = getattr(chunk, "text", "") or ""
                        if txt:
                            any_chunk = True
                            gemini_succeeded = True
                            yield txt
                    if any_chunk:
                        return
                else:
                    response = await asyncio.to_thread(
                        active_client.models.generate_content,
                        model=model_name,
                        contents=contents,
                        config=config,
                    )
                    if response and response.text:
                        gemini_succeeded = True
                        yield response.text
                        return
            except Exception as e:
                logger.warning(f"Gemini streaming model {model_name} failed: {e}. Trying next model or fallback.")
                continue

    if not gemini_succeeded:
        logger.warning("All Gemini streaming models exhausted or unavailable. Falling back to Ollama 'llama4:latest'.")
        async for chunk in stream_with_llama4(contents=contents, system_instruction=system_instruction):
            yield chunk
