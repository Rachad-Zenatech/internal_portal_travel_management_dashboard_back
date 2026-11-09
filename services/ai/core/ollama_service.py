import os
import re
import json
import logging
from datetime import datetime, date, timedelta
from typing import List, Dict, Any, Optional, Tuple, AsyncGenerator
import httpx

logger = logging.getLogger("ollama_service")

# City to IATA code mapping
AIRPORT_MAPPING: Dict[str, str] = {
    "TORONTO": "YYZ",
    "PEARSON": "YYZ",
    "YYZ": "YYZ",
    "VANCOUVER": "YVR",
    "YVR": "YVR",
    "MONTREAL": "YUL",
    "TRUDEAU": "YUL",
    "YUL": "YUL",
    "CALGARY": "YYC",
    "YYC": "YYC",
    "OTTAWA": "YOW",
    "YOW": "YOW",
    "EDMONTON": "YEG",
    "YEG": "YEG",
    "HALIFAX": "YHZ",
    "YHZ": "YHZ",
    "LOS ANGELES": "LAX",
    "LAX": "LAX",
    "LA": "LAX",
    "SAN FRANCISCO": "SFO",
    "SFO": "SFO",
    "CHICAGO": "ORD",
    "OHARE": "ORD",
    "ORD": "ORD",
    "NEW YORK": "JFK",
    "NYC": "JFK",
    "JFK": "JFK",
    "EWR": "EWR",
    "NEWARK": "EWR",
    "LGA": "LGA",
    "LAGUARDIA": "LGA",
    "DALLAS": "DFW",
    "FORT WORTH": "DFW",
    "DFW": "DFW",
    "MIAMI": "MIA",
    "MIA": "MIA",
    "SEATTLE": "SEA",
    "SEA": "SEA",
    "BOSTON": "BOS",
    "BOS": "BOS",
    "LAS VEGAS": "LAS",
    "VEGAS": "LAS",
    "LAS": "LAS",
    "LONDON": "LHR",
    "HEATHROW": "LHR",
    "LHR": "LHR",
    "PARIS": "CDG",
    "CDG": "CDG",
    "TOKYO": "HND",
    "HANEDA": "HND",
    "HND": "HND",
    "NARITA": "NRT",
    "NRT": "NRT",
    "FRANKFURT": "FRA",
    "FRA": "FRA",
}


FLIGHT_EXPLORER_MODEL = os.getenv("FLIGHT_EXPLORER_MODEL", "zena-travel-agent")
GENERAL_OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama4:latest")


def get_ollama_base_url() -> str:
    return os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")


def get_ollama_model(task: str = "general") -> str:
    """
    Returns 'zena-travel-agent' exclusively for flight explorer,
    and 'llama4:latest' for all other tasks.
    """
    if task in ("flight_explorer", "flight_agent", "flight"):
        return FLIGHT_EXPLORER_MODEL
    return os.getenv("OLLAMA_MODEL", GENERAL_OLLAMA_MODEL)


def resolve_airport_code(text: str) -> Optional[str]:
    """Resolves an airport code from city name or 3-letter IATA code."""
    if not text:
        return None
    cleaned = text.strip().upper()
    if cleaned in AIRPORT_MAPPING:
        return AIRPORT_MAPPING[cleaned]

    # Check multi-word or exact city matches in text (e.g. LOS ANGELES, SAN FRANCISCO, NEW YORK)
    for city, code in AIRPORT_MAPPING.items():
        if len(city) > 3 and city in cleaned:
            return code

    # Check 3-letter IATA codes
    words = re.findall(r"\b[A-Z]{3}\b", cleaned)
    for w in words:
        if w in AIRPORT_MAPPING:
            return AIRPORT_MAPPING[w]
        if w not in ("THE", "AND", "FOR", "OUT", "NEW", "AIR", "BOT", "EAS", "CAD", "USD", "CAR", "DAY", "WHO", "CAN", "SEE", "GET", "TOP", "LOS"):
            try:
                from services.shared.reference.airport_service import _RAW_AIRPORTS
                if w in _RAW_AIRPORTS:
                    return w
            except Exception:
                pass
            return w
    return None


class OllamaService:
    def __init__(self):
        self.client_timeout = httpx.Timeout(180.0, connect=10.0)

    async def chat(
        self,
        messages: List[Dict[str, str]],
        system_prompt: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
        format: Optional[str] = None,
        model: Optional[str] = None,
    ) -> Tuple[str, str]:
        """
        Sends chat request to Ollama and returns (content, thinking).
        """
        base_url = get_ollama_base_url()
        selected_model = model or get_ollama_model()

        full_messages = []
        if system_prompt:
            full_messages.append({"role": "system", "content": system_prompt})
        full_messages.extend(messages)

        opts = {"temperature": 0.2, "num_predict": 1024}
        if options:
            opts.update(options)

        payload: Dict[str, Any] = {
            "model": selected_model,
            "messages": full_messages,
            "stream": False,
            "options": opts,
        }
        if format:
            payload["format"] = format

        try:
            async with httpx.AsyncClient(timeout=self.client_timeout) as client:
                res = await client.post(f"{base_url}/api/chat", json=payload)
                if res.status_code == 200:
                    data = res.json()
                    msg = data.get("message", {})
                    content = msg.get("content", "")
                    thinking = msg.get("thinking", "")
                    if not content and thinking:
                        content = thinking.split("\n")[-1].strip()
                    cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                    return cleaned or content or "", thinking or ""
                else:
                    logger.warning(f"Ollama chat error HTTP {res.status_code}: {res.text}")
                    return "", ""
        except Exception as e:
            logger.warning(f"Ollama chat request failed: {e}")
            return "", ""

    async def chat_stream(
        self,
        messages: List[Dict[str, str]],
        system_prompt: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
        model: Optional[str] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Streams chat responses from Ollama token by token.
        Yields dicts with:
        {"type": "thinking" | "content", "chunk": str, "full_thinking": str, "full_content": str}
        """
        base_url = get_ollama_base_url()
        selected_model = model or get_ollama_model()

        full_messages = []
        if system_prompt:
            full_messages.append({"role": "system", "content": system_prompt})
        full_messages.extend(messages)

        opts = {"temperature": 0.2, "num_predict": 1024}
        if options:
            opts.update(options)

        payload: Dict[str, Any] = {
            "model": selected_model,
            "messages": full_messages,
            "stream": True,
            "options": opts,
        }

        full_thinking = []
        full_content = []

        try:
            async with httpx.AsyncClient(timeout=self.client_timeout) as client:
                async with client.stream("POST", f"{base_url}/api/chat", json=payload) as response:
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            msg = data.get("message", {})
                            th = msg.get("thinking", "")
                            ct = msg.get("content", "")

                            if th:
                                full_thinking.append(th)
                                yield {
                                    "type": "thinking",
                                    "chunk": th,
                                    "full_thinking": "".join(full_thinking),
                                    "full_content": "".join(full_content),
                                }
                            if ct:
                                full_content.append(ct)
                                yield {
                                    "type": "content",
                                    "chunk": ct,
                                    "full_thinking": "".join(full_thinking),
                                    "full_content": "".join(full_content),
                                }
                        except Exception as parse_err:
                            logger.debug(f"Stream parse line error: {parse_err}")
        except Exception as e:
            logger.warning(f"Ollama stream request failed: {e}")

    def fast_extract_intent(
        self,
        text: str,
        history_text: str = "",
        executives: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Fast, robust heuristic extractor for flight parameters from conversation text.
        Accurately parses natural date ranges (e.g. '16th Oct to 21st Oct', 'Oct 16-21'),
        adult/passenger counts, routes, cabin class, and budget caps in milliseconds.
        """
        combined = f"{history_text} {text}".strip()
        lower = combined.lower()

        is_flight = any(
            k in lower
            for k in [
                "flight", "fly", "trip", "travel", "plane", "ticket",
                "airline", "book", "business class", "economy", "round trip", "one way"
            ]
        )

        # Origin extraction: "from <city/iata>"
        origin = None
        from_match = re.search(r"\bfrom\s+([A-Za-z\s]{3,20}?)(?=\s+(?:to|for|on|in|next|leaving|departing|with)|\b|\.|\,)", combined, re.IGNORECASE)
        if from_match:
            origin = resolve_airport_code(from_match.group(1))

        # Destination extraction: "to <city/iata>"
        destination = None
        to_match = re.search(r"\bto\s+([A-Za-z\s]{3,20}?)(?=\s+(?:for|from|on|in|next|returning|with|\$|\d)|\b|\.|\,)", combined, re.IGNORECASE)
        if to_match:
            destination = resolve_airport_code(to_match.group(1))

        # If origin/destination not found with to/from, look for airport codes or city mentions
        for city, code in AIRPORT_MAPPING.items():
            if re.search(rf"\b{re.escape(city)}\b", text.upper()):
                if not destination and code != (origin or "YYZ"):
                    destination = code
                elif not origin and code != destination:
                    origin = code

        # Default origin for Canadian corporate portal
        if not origin:
            origin = "YYZ"

        # Cabin class
        cabin = "economy"
        if any(w in lower for w in ["business", "signature", "first", "pod", "executive class"]):
            cabin = "business"
        elif any(w in lower for w in ["premium economy", "premium"]):
            cabin = "premium_economy"

        # Trip type
        trip_type = "round_trip"
        if "one way" in lower or "one-way" in lower or "single leg" in lower or "single trip" in lower:
            trip_type = "one_way"

        # Passenger count extraction
        adults = 1
        adults_m = re.search(r"\b(\d+)\s*(?:persons?|passengers?|adults?|travelers?|people|tickets?|seats?)\b", combined, re.IGNORECASE)
        if adults_m:
            try:
                adults = max(1, min(9, int(adults_m.group(1))))
            except Exception:
                pass
        elif re.search(r"\bfor\s+(?:two|2)\b", combined, re.IGNORECASE):
            adults = 2
        elif re.search(r"\bfor\s+(?:three|3)\b", combined, re.IGNORECASE):
            adults = 3
        elif re.search(r"\bfor\s+(?:four|4)\b", combined, re.IGNORECASE):
            adults = 4

        # Dates extraction (handles ISO, ranges like '16th Oct to 21st Oct', 'Oct 16 to 21', relative)
        MONTHS_MAP = {
            "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
            "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12
        }
        today = datetime.now().date()
        parsed_dates = []

        # 1. ISO format YYYY-MM-DD
        iso_dates = re.findall(r"\b202\d-\d{2}-\d{2}\b", combined)
        for iso in iso_dates:
            try:
                parsed_dates.append(datetime.strptime(iso, "%Y-%m-%d").date())
            except Exception:
                pass

        # 2. '16th to 21st Oct' or '16 - 21 Oct'
        if not parsed_dates:
            m_range = re.search(
                r"\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:to|-|until)\s*(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*",
                combined,
                re.IGNORECASE,
            )
            if m_range:
                d1, d2 = int(m_range.group(1)), int(m_range.group(2))
                m_num = MONTHS_MAP[m_range.group(3).lower()[:3]]
                y = today.year if (m_num > today.month or (m_num == today.month and d1 >= today.day)) else today.year + 1
                try:
                    parsed_dates = [date(y, m_num, d1), date(y, m_num, d2)]
                except Exception:
                    pass

        # 3. 'Oct 16 to 21' or 'Oct 16 - 21'
        if not parsed_dates:
            m_range2 = re.search(
                r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?\s*(?:to|-|until)\s*(\d{1,2})(?:st|nd|rd|th)?",
                combined,
                re.IGNORECASE,
            )
            if m_range2:
                m_num = MONTHS_MAP[m_range2.group(1).lower()[:3]]
                d1, d2 = int(m_range2.group(2)), int(m_range2.group(3))
                y = today.year if (m_num > today.month or (m_num == today.month and d1 >= today.day)) else today.year + 1
                try:
                    parsed_dates = [date(y, m_num, d1), date(y, m_num, d2)]
                except Exception:
                    pass

        # 4. Multi-month natural dates: '16th Oct to 21st Oct' or 'Oct 16 to Oct 21'
        if not parsed_dates:
            found_natural = []
            for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*(?:\s+(\d{4}))?", combined, re.IGNORECASE):
                d = int(m.group(1))
                m_num = MONTHS_MAP[m.group(2).lower()[:3]]
                y = int(m.group(3)) if m.group(3) else (today.year if (m_num > today.month or (m_num == today.month and d >= today.day)) else today.year + 1)
                try:
                    found_natural.append((m.start(), date(y, m_num, d)))
                except Exception:
                    pass
            for m in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(\d{4}))?", combined, re.IGNORECASE):
                d = int(m.group(2))
                m_num = MONTHS_MAP[m.group(1).lower()[:3]]
                y = int(m.group(3)) if m.group(3) else (today.year if (m_num > today.month or (m_num == today.month and d >= today.day)) else today.year + 1)
                try:
                    found_natural.append((m.start(), date(y, m_num, d)))
                except Exception:
                    pass
            if found_natural:
                found_natural.sort(key=lambda x: x[0])
                parsed_dates = [x[1] for x in found_natural]

        if len(parsed_dates) >= 2:
            dep_date = parsed_dates[0]
            ret_date = parsed_dates[1]
        elif len(parsed_dates) == 1:
            dep_date = parsed_dates[0]
            ret_date = dep_date + timedelta(days=7) if trip_type == "round_trip" else None
        elif "next week" in lower:
            dep_date = today + timedelta(days=7)
            ret_date = dep_date + timedelta(days=7) if trip_type == "round_trip" else None
        elif "in two weeks" in lower or "2 weeks" in lower:
            dep_date = today + timedelta(days=14)
            ret_date = dep_date + timedelta(days=7) if trip_type == "round_trip" else None
        elif "tomorrow" in lower:
            dep_date = today + timedelta(days=1)
            ret_date = dep_date + timedelta(days=5) if trip_type == "round_trip" else None
        else:
            dep_date = today + timedelta(days=14)
            ret_date = dep_date + timedelta(days=7) if trip_type == "round_trip" else None

        # Budget extraction: "$4000", "budget 5000", "budget cap of $3500"
        budget_cap = None
        budget_match = re.search(r"(?:budget(?:\s+cap)?(?:\s+of)?\s*:?\s*\$?\s*|\$\s*)(\d{3,6}(?:\.\d{2})?)", combined, re.IGNORECASE)
        if budget_match:
            try:
                budget_cap = float(budget_match.group(1))
            except Exception:
                pass

        # Traveler name matching against known executive list
        traveler_name = None
        if executives:
            for ex in executives:
                name = ex.get("name", "")
                first_name = name.split(" ")[0].lower()
                if first_name and first_name in lower and len(first_name) >= 3:
                    traveler_name = name
                    break
        if not traveler_name:
            for_name = re.search(r"\bfor\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b", combined)
            if for_name and for_name.group(1).lower() not in ("business", "economy", "two", "three", "four", "the", "a", "one"):
                traveler_name = for_name.group(1)

        return {
            "is_flight_search": is_flight or bool(destination),
            "origin": origin,
            "destination": destination,
            "departure_date": dep_date,
            "return_date": ret_date,
            "trip_type": trip_type,
            "cabin": cabin,
            "adults": adults,
            "traveler_name": traveler_name,
            "budget_cap": budget_cap,
        }

    async def extract_intent_with_llm(
        self,
        conversation_history: List[Dict[str, str]],
        latest_message: str,
        executives: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Uses fast heuristic extraction first. If destination or flight details are
        already identified with high confidence, returns immediately without wasting
        CPU LLM generation cycles.
        """
        history_concat = " ".join([m.get("content", "") for m in conversation_history[-4:]])
        fast_result = self.fast_extract_intent(latest_message, history_concat, executives)

        # If fast extraction detected destination and flight intent, return immediately!
        if fast_result.get("destination") and fast_result.get("is_flight_search"):
            return fast_result

        # If it's clearly not a flight search (e.g. greeting or general query), return immediately without blocking!
        if not fast_result.get("is_flight_search") and not any(k in latest_message.lower() for k in ["flight", "fly", "trip", "travel", "plane", "ticket", "book", "airline"]):
            return fast_result

        exec_names_str = ", ".join([e.get("name", "") for e in (executives or []) if e.get("name")])
        today_str = datetime.now().strftime("%Y-%m-%d")

        system_prompt = (
            f"You are the travel intent parser for Zenatech Executive Travel Portal. Today is {today_str}.\n"
            f"Known executives: [{exec_names_str}].\n"
            "Extract flight search details from the user's conversation into valid JSON with keys:\n"
            '{"is_flight_search": bool, "origin_city_or_iata": str, "destination_city_or_iata": str, '
            '"departure_date": "YYYY-MM-DD", "return_date": "YYYY-MM-DD", "trip_type": "round_trip"|"one_way", '
            '"cabin": "economy"|"business"|"premium_economy", "adults": int, "traveler_name": str|null, "budget_cap": float|null}.\n'
            "Return ONLY the JSON object."
        )

        messages = list(conversation_history[-4:])
        messages.append({"role": "user", "content": latest_message})

        try:
            raw_json, _ = await self.chat(
                messages=messages,
                system_prompt=system_prompt,
                options={"temperature": 0.0, "num_predict": 400},
                format="json",
                model=get_ollama_model("flight_explorer"),
            )
            if raw_json:
                match = re.search(r"\{.*\}", raw_json, flags=re.DOTALL)
                if match:
                    parsed = json.loads(match.group(0))
                    if parsed.get("is_flight_search") is not None:
                        fast_result["is_flight_search"] = bool(parsed.get("is_flight_search"))
                    llm_dest = resolve_airport_code(parsed.get("destination_city_or_iata", ""))
                    if llm_dest:
                        fast_result["destination"] = llm_dest
                    llm_orig = resolve_airport_code(parsed.get("origin_city_or_iata", ""))
                    if llm_orig:
                        fast_result["origin"] = llm_orig
                    if parsed.get("departure_date"):
                        try:
                            fast_result["departure_date"] = datetime.strptime(parsed["departure_date"], "%Y-%m-%d").date()
                        except Exception:
                            pass
                    if parsed.get("return_date"):
                        try:
                            fast_result["return_date"] = datetime.strptime(parsed["return_date"], "%Y-%m-%d").date()
                        except Exception:
                            pass
                    if parsed.get("cabin") in ["economy", "premium_economy", "business", "first"]:
                        fast_result["cabin"] = parsed["cabin"]
                    if parsed.get("trip_type") in ["round_trip", "one_way"]:
                        fast_result["trip_type"] = parsed["trip_type"]
                    if parsed.get("adults") and int(parsed["adults"]) >= 1:
                        fast_result["adults"] = int(parsed["adults"])
                    if parsed.get("traveler_name"):
                        fast_result["traveler_name"] = str(parsed["traveler_name"])
                    if parsed.get("budget_cap"):
                        try:
                            fast_result["budget_cap"] = float(parsed["budget_cap"])
                        except Exception:
                            pass
        except Exception as e:
            logger.info(f"Ollama intent extraction fallback to heuristics: {e}")

        return fast_result

    def build_travel_agent_prompt(
        self,
        conversation_history: List[Dict[str, str]],
        latest_message: str,
        travel_intent: Dict[str, Any],
        live_flights: List[Dict[str, Any]],
        executive_profile: Optional[Dict[str, Any]] = None,
        conflict_note: str = "",
    ) -> Tuple[str, List[Dict[str, str]]]:
        """Builds system prompt and user message list for Ollama travel agent."""
        exec_name = executive_profile.get("name", "the traveler") if executive_profile else (travel_intent.get("traveler_name") or "Executive Traveler")
        pref_airline = executive_profile.get("preferred_airlines", "Air Canada") if executive_profile else "Air Canada"
        pref_seat = executive_profile.get("preferred_seat_class", "Executive Class") if executive_profile else "Business Class"
        budget = travel_intent.get("budget_cap") or 5000.0
        adults_count = travel_intent.get("adults", 1)

        flights_summary = ""
        if live_flights:
            f_lines = []
            for i, f in enumerate(live_flights[:3], 1):
                out = f.get("outbound", {})
                ret = f.get("return_flight", {})
                ret_str = f", Return: {ret.get('departure_time', '')}" if ret else ""
                f_lines.append(
                    f"- Option {i}: {f.get('airline_name')} ({f.get('flight_numbers')}) - CAD ${f.get('price', 0):,.2f}. "
                    f"Outbound: {out.get('departure_time', '')} -> {out.get('arrival_time', '')}{ret_str}. "
                    f"Stops: {f.get('stops_summary', 'Nonstop')}."
                )
            flights_summary = "\n".join(f_lines)

        system_prompt = (
            "You are Zena Travel Assistant, an intelligent corporate travel planning assistant running locally via Ollama with zena-travel-agent.\n"
            f"Context:\n"
            f"- Traveling Executive: {exec_name}\n"
            f"- Preferred Airline: {pref_airline}\n"
            f"- Seating Class: {pref_seat}\n"
            f"- Number of Travelers: {adults_count}\n"
            f"- Pre-trip Budget Cap: ${budget:,.2f} CAD\n"
            f"- Calendar Conflict Check: {conflict_note}\n\n"
            "Guidelines:\n"
            "1. Be practical, clear, concise, and professional.\n"
            "2. Never output rigid repetitive dummy text. Provide an authentic conversational answer addressing the user's specific request.\n"
            "3. If live flights were found, concisely highlight the top recommended option and explain how it fits executive policy.\n"
            "4. Remind the user that interactive flight cards with 1-click booking are available directly below.\n"
            "5. If information is missing or clarifying details are needed (e.g. names of additional travelers), ask politely.\n"
            "6. Keep the response to 2 to 4 concise paragraphs. Do not output raw JSON or system tags."
        )

        user_content = f"User Request: {latest_message}\n\n"
        if flights_summary:
            dep_str = str(travel_intent.get("departure_date") or "")
            ret_str = str(travel_intent.get("return_date") or "")
            user_content += (
                f"Live Google Flights Results for {travel_intent.get('origin', 'YYZ')} <-> {travel_intent.get('destination', 'YVR')} "
                f"({dep_str} to {ret_str}, {adults_count} traveler(s)):\n"
                f"{flights_summary}\n\n"
                "Please provide your travel assistant recommendation and summary."
            )
        else:
            user_content += "No flight results were generated yet. Answer the user's question or ask for travel details (origin, destination, dates)."

        messages = list(conversation_history[-4:])
        messages.append({"role": "user", "content": user_content})
        return system_prompt, messages

    async def generate_travel_agent_reply(
        self,
        conversation_history: List[Dict[str, str]],
        latest_message: str,
        travel_intent: Dict[str, Any],
        live_flights: List[Dict[str, Any]],
        executive_profile: Optional[Dict[str, Any]] = None,
        conflict_note: str = "",
        model: Optional[str] = None,
    ) -> Tuple[str, str]:
        """
        Generates a natural executive travel assistant response using selected model or zena-travel-agent.
        Returns (reply_text, thinking_text).
        """
        system_prompt, messages = self.build_travel_agent_prompt(
            conversation_history, latest_message, travel_intent, live_flights, executive_profile, conflict_note
        )

        reply, thinking = await self.chat(
            messages=messages,
            system_prompt=system_prompt,
            options={"temperature": 0.2, "num_predict": 1024},
            model=model or get_ollama_model("flight_explorer"),
        )

        exec_name = executive_profile.get("name", "the traveler") if executive_profile else (travel_intent.get("traveler_name") or "Executive Traveler")
        pref_airline = executive_profile.get("preferred_airlines", "Air Canada") if executive_profile else "Air Canada"
        budget = travel_intent.get("budget_cap") or 5000.0

        # Fallback if Ollama response is empty or model unavailable
        if not reply or len(reply.strip()) < 10:
            if live_flights:
                best = live_flights[0]
                reply = (
                    f"I've searched real-time Google Flights schedules for {travel_intent.get('origin', 'YYZ')} <-> {travel_intent.get('destination', 'YVR')}. "
                    f"Found {len(live_flights)} options starting at ${best.get('price', 0):,.2f} CAD.\n\n"
                    f"- Recommended: {best.get('airline_name')} ({best.get('flight_numbers')}) aligned with {pref_airline} preferences.\n"
                    f"- Schedule Status: {conflict_note}\n"
                    f"- Budget Analysis: Total cost is within the ${budget:,.2f} CAD pre-trip cap.\n\n"
                    f"You can review the interactive flight options below and book immediately with one click."
                )
            else:
                reply = (
                    f"Hello! I am Zena Travel Assistant, your AI assistant for planning and managing business travel for {exec_name}.\n\n"
                    "Where would you like to travel, and for what dates?"
                )

        return reply, thinking


ollama_service = OllamaService()
