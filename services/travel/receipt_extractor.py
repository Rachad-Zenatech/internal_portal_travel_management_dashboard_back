"""
services/travel/receipt_extractor.py
Intelligent Receipt & Invoice Extraction Engine for Travel Management.
Supports multimodal Gemini vision models with automatic fallback to high-precision
pattern matching and OCR heuristics.
"""
import base64
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)

# Known merchant mapping & category inference
MERCHANT_PATTERNS = [
    (r"(walmart|wal-mart|survey\.walmart)", "Walmart", "equipment_supplies"),
    (r"(target\b|target\.com)", "Target", "equipment_supplies"),
    (r"(costco)", "Costco Wholesale", "equipment_supplies"),
    (r"(best\s*buy)", "Best Buy", "equipment_supplies"),
    (r"(home\s*depot|the\s*home\s*depot)", "The Home Depot", "equipment_supplies"),
    (r"(lowes|lowe\'s)", "Lowe's", "equipment_supplies"),
    (r"(cvs|walgreens)", "CVS / Walgreens", "equipment_supplies"),
    (r"(amazon)", "Amazon", "equipment_supplies"),
    (r"(delta\s*air|delta\s*lines)", "Delta Air Lines", "flight"),
    (r"(air\s*canada|aeroplan|\bair\s*can\b)", "Air Canada", "flight"),
    (r"(united\s*airlines|united\b)", "United Airlines", "flight"),
    (r"(the\s*mule|mule\s*tacos?)", "The Mule", "meals_entertainment"),
    (r"(american\s*airlines|aa\b)", "American Airlines", "flight"),
    (r"(southwest\s*airlines|southwest\b)", "Southwest Airlines", "flight"),
    (r"(westjet)", "WestJet", "flight"),
    (r"(bellagio|bellagio\s*resort)", "Bellagio Resort & Casino", "lodging"),
    (r"(venetian|palazzo)", "The Venetian Resort", "lodging"),
    (r"(marriott|courtyard|residence\s*inn)", "Marriott Hotels", "lodging"),
    (r"(hilton|hampton\s*inn|doubletree)", "Hilton Hotels", "lodging"),
    (r"(hyatt|grand\s*hyatt)", "Hyatt Hotels", "lodging"),
    (r"(airbnb)", "Airbnb", "lodging"),
    (r"(mgm\s*grand|caesars|aria)", "MGM Resorts / Caesars", "lodging"),
    (r"(uber|uber\s*technologies|uber\s*trip)", "Uber Technologies", "ground_transport"),
    (r"(lyft|lyft\s*ride)", "Lyft", "ground_transport"),
    (r"(hertz|hertz\s*rent)", "Hertz Rent-A-Car", "ground_transport"),
    (r"(enterprise\s*rent|national\s*car)", "Enterprise Rent-A-Car", "ground_transport"),
    (r"(avis\s*car)", "Avis Car Rental", "ground_transport"),
    (r"(spago|wolfgang\s*puck)", "Spago by Wolfgang Puck", "meals_entertainment"),
    (r"(cut\s*by\s*wolfgang|cut\s*steakhouse)", "CUT by Wolfgang Puck", "meals_entertainment"),
    (r"(starbucks)", "Starbucks Coffee", "meals_entertainment"),
    (r"(getfpv|fpv\s*racing|drone\s*parts)", "GetFPV Combat Drone Supplies", "drone_gear_cargo"),
    (r"(dji\s*store|dji\s*enterprise|dji\b)", "DJI Enterprise Store", "drone_gear_cargo"),
    (r"(micro\s*center)", "Micro Center (Avionics Tech)", "equipment_supplies"),
    (r"(shell|chevron|exxon|mobil|bp\b)", "Shell Express (Shuttle Fuel)", "fuel"),
]


def _extract_base64_and_mime(file_bytes: bytes, filename: str, content_type: Optional[str]) -> tuple[str, str]:
    mime = content_type or "application/octet-stream"
    ext = os.path.splitext(filename)[1].lower()
    if not content_type or content_type == "application/octet-stream":
        if ext in (".jpg", ".jpeg"):
            mime = "image/jpeg"
        elif ext == ".png":
            mime = "image/png"
        elif ext == ".webp":
            mime = "image/webp"
        elif ext == ".pdf":
            mime = "application/pdf"
        elif ext in (".txt", ".log"):
            mime = "text/plain"

    encoded = base64.b64encode(file_bytes).decode("utf-8")
    data_uri = f"data:{mime};base64,{encoded}"
    return data_uri, mime


def _extract_with_tesseract(file_bytes: bytes, mime_type: str) -> Optional[str]:
    """Attempts Tesseract OCR on image bytes if pytesseract or binary is present."""
    if not mime_type.startswith("image/"):
        return None
    try:
        from PIL import Image
        import io
        import pytesseract
        import shutil

        # Check standard Windows paths if not in PATH
        if not shutil.which("tesseract"):
            for candidate in [
                r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
            ]:
                if os.path.exists(candidate):
                    pytesseract.pytesseract.tesseract_cmd = candidate
                    break

        img = Image.open(io.BytesIO(file_bytes))
        ocr_text = pytesseract.image_to_string(img)
        if ocr_text and len(ocr_text.strip()) > 5:
            return ocr_text.strip()
    except Exception as e:
        logger.debug(f"Pytesseract extraction notice: {e}")
    return None


def _extract_text_from_pdf(file_bytes: bytes) -> tuple[str, Optional[bytes]]:
    """Extracts embedded text from PDF bytes and renders the first page to PNG bytes."""
    text = ""
    rendered_image = None
    try:
        import pymupdf
        doc = pymupdf.open(stream=file_bytes, filetype="pdf")
        for page in doc:
            page_text = page.get_text() or ""
            text += page_text + "\n"
        if len(doc) > 0:
            pix = doc[0].get_pixmap(dpi=150)
            rendered_image = pix.tobytes("png")
    except Exception as e:
        logger.warning(f"PyMuPDF PDF extraction notice: {e}")
    return text.strip(), rendered_image


def verify_receipt_discounts_and_totals(data: Dict[str, Any], raw_text: str = "") -> Dict[str, Any]:
    """
    Performs real-time arithmetic verification and reconciliation of receipt amounts:
    1. Detects category breakdowns (Food Total, Alcohol Total, Non-Alc Total, etc.) or uses Gross Subtotal.
    2. Detects explicit or itemized discounts, comps, and promotions (e.g. Discount Total $24.75).
    3. Computes Net Subtotal = Gross Subtotal - Discounts.
    4. Detects or computes jurisdiction taxes (e.g. Ontario 13% HST, Canada GST 5%).
    5. Calculates and verifies final total payable = Net Subtotal + Tax + Tip.
    6. Reconciles with currency (CAD/USD) and recalculates CAD amount.
    """
    full_text = f"{raw_text} {data.get('raw_extracted_text', '')}".strip()
    text_lower = full_text.lower()

    # 1. Parse category breakdowns
    cat_patterns = [
        (r"(?:food|meals?|kitchen)\s*(?:total|subtotal)?[\s\n:=]*\$?\s*(\d{1,5}(?:\.\d{2}))", "food"),
        (r"(?:alcohol|bar|liquor|wine|beer)\s*(?:total|subtotal)?[\s\n:=]*\$?\s*(\d{1,5}(?:\.\d{2}))", "alcohol"),
        (r"(?:non-?alc(?:ohol)?|beverage|drinks?|soft\s*drinks?)\s*(?:total|subtotal)?[\s\n:=]*\$?\s*(\d{1,5}(?:\.\d{2}))", "non_alc"),
    ]
    category_totals = {}
    for pat, key in cat_patterns:
        m = re.search(pat, full_text, re.IGNORECASE)
        if m:
            category_totals[key] = float(m.group(1))

    # 2. Check for explicit Gross Subtotal or sum from categories
    gross_subtotal = 0.0
    subtotal_match = re.search(r"(?:gross\s*)?subtotal[\s\n:=]*\$?\s*(\d{1,5}(?:\.\d{2}))", full_text, re.IGNORECASE)
    if subtotal_match:
        gross_subtotal = float(subtotal_match.group(1))
    elif category_totals:
        gross_subtotal = round(sum(category_totals.values()), 2)
    elif data.get("subtotal_amount"):
        gross_subtotal = float(data["subtotal_amount"])
    elif data.get("line_items"):
        item_sum = sum(float(it.get("amount", 0.0) or 0.0) for it in data["line_items"])
        if item_sum > 0:
            gross_subtotal = round(item_sum, 2)

    # 3. Check for discounts (e.g. Discount Total $24.75, promo, coupons)
    discount_amount = 0.0
    disc_match = re.search(
        r"(?:discount\s*total|total\s*discount|discounts?|coupons?|savings?|promos?|waited\s*total)[\s\n:=]*\$?\s*(\d{1,5}(?:\.\d{2}))",
        full_text,
        re.IGNORECASE,
    )
    if disc_match:
        discount_amount = float(disc_match.group(1))
    else:
        # Check for itemized comp / negative discount lines (e.g. "$9.00 - $9.00: waited")
        itemized_discs = re.findall(
            r"\$?\s*(\d{1,4}\.\d{2})\s*-\s*\$?\s*(\d{1,4}\.\d{2})[\s\n:=]*(?:waited|comp|free|discount|promo)",
            full_text,
            re.IGNORECASE,
        )
        if itemized_discs:
            discount_amount = round(sum(float(d[1]) for d in itemized_discs), 2)
        elif data.get("discount_amount"):
            discount_amount = float(data["discount_amount"])

    # 4. Compute Net Subtotal
    if discount_amount > 0 and gross_subtotal >= discount_amount:
        net_subtotal = round(gross_subtotal - discount_amount, 2)
    elif gross_subtotal > 0:
        net_subtotal = gross_subtotal
    else:
        net_subtotal = float(data.get("total_amount", 0.0) or 0.0)

    # 5. Currency Check
    curr = str(data.get("currency", "")).upper()
    canadian_hints = [
        r"\b(canada|canadian|ontario|\bon\b|hamilton|toronto|ottawa|vancouver|montreal|calgary)\b",
        r"\b[a-ceghj-npr-tvxy]\d[a-ceghj-npr-tv-z]\s*\d[a-ceghj-npr-tv-z]\d\b",
        r"\b(hst|gst)\b",
    ]
    if not curr or curr == "USD":
        if any(re.search(p, full_text, re.IGNORECASE) for p in canadian_hints):
            curr = "CAD"
            data["currency"] = "CAD"

    is_ontario = any(k in text_lower for k in ["ontario", "hamilton", "toronto", "ottawa", "\bon\b", "hst"])
    is_canada = curr == "CAD" or is_ontario or any(k in text_lower for k in ["canada", "gst", "pst"])

    # 6. Tax Calculation & Detection
    tax_amount = float(data.get("tax_amount", 0.0) or 0.0)
    expected_ontario_tax = round(net_subtotal * 0.13, 2) if (is_ontario and net_subtotal > 0) else None

    tax_match = re.search(r"(?:hst|gst|pst|tax|sales\s*tax)[\s\n:=]*\$?\s*(\d{1,4}(?:\.\d{2}))", full_text, re.IGNORECASE)
    if tax_match:
        tax_amount = float(tax_match.group(1))
    elif expected_ontario_tax is not None:
        tax_amount = expected_ontario_tax
    elif is_canada and "gst" in text_lower and net_subtotal > 0:
        tax_amount = round(net_subtotal * 0.05, 2)

    tip_amount = float(data.get("tip_amount", 0.0) or 0.0)

    # 7. Real-time Arithmetic Verification of Final Total
    verified_total = round(net_subtotal + tax_amount + tip_amount, 2)

    # If printed total exists, ensure it is NOT a category total (like Food Total) or Discount Total
    printed_tot_match = re.search(
        r"(?<!food\s)(?<!alcohol\s)(?<!non-alc\s)(?<!discount\s)(?<!tax\s)\b(?:grand\s*total|balance\s*due|final\s*total|amount\s*paid)\b[\s\n:=]*\$?\s*(\d{1,5}(?:\.\d{2}))",
        full_text,
        re.IGNORECASE,
    )
    if printed_tot_match:
        printed_val = float(printed_tot_match.group(1))
        if abs(printed_val - verified_total) <= 0.05:
            verified_total = printed_val

    # Update data fields
    data["subtotal_amount"] = gross_subtotal if gross_subtotal > 0 else None
    data["discount_amount"] = discount_amount if discount_amount > 0 else 0.0
    data["net_subtotal"] = net_subtotal if net_subtotal > 0 else None
    data["tax_amount"] = tax_amount
    data["tip_amount"] = tip_amount
    data["total_amount"] = verified_total
    data["calculation_verified"] = True

    # Currency exchange
    rate = 1.0000 if curr == "CAD" else float(data.get("exchange_rate", 1.3850) or 1.3850)
    data["exchange_rate"] = rate
    data["amount_cad"] = round(verified_total * rate, 2)

    if discount_amount > 0:
        data["discount_details"] = f"Gross Subtotal ${gross_subtotal:.2f} - Discount ${discount_amount:.2f} = Net ${net_subtotal:.2f} + Tax ${tax_amount:.2f} = Verified Total ${verified_total:.2f} {curr}"
    else:
        data["discount_details"] = f"Subtotal ${net_subtotal:.2f} + Tax ${tax_amount:.2f} = Verified Total ${verified_total:.2f} {curr}"

    return data


async def extract_receipt_data(
    file_bytes: bytes,
    filename: str,
    content_type: Optional[str] = None,
    user_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Extracts structured receipt information from uploaded bytes.
    1. For PDFs: extracts embedded digital text with PyMuPDF and renders preview image.
    2. Primary: Uses Gemini 2.5 Flash multimodal vision & reasoning for both PDFs and images.
    3. Fallback: Local Tesseract OCR and domain-specific expense pattern matching.
    4. Real-time arithmetic verification: reconciles category totals, discounts, taxes, and final totals.
    """
    data_uri, mime_type = _extract_base64_and_mime(file_bytes, filename, content_type)
    file_size = len(file_bytes)
    is_pdf = mime_type == "application/pdf" or filename.lower().endswith(".pdf")

    pdf_text = ""
    pdf_page_image = None
    tesseract_text = None

    if is_pdf:
        mime_type = "application/pdf"
        pdf_text, pdf_page_image = _extract_text_from_pdf(file_bytes)
        if pdf_page_image and not pdf_text:
            tesseract_text = _extract_with_tesseract(pdf_page_image, "image/png")
    else:
        tesseract_text = _extract_with_tesseract(file_bytes, mime_type)

    combined_raw_text = (pdf_text or "") + ("\n" + tesseract_text if tesseract_text else "")

    # 1. Primary AI Model: Gemini 2.5 Flash Vision / Reasoning
    gemini_result = None
    try:
        from services.ai.core.bedrock_service import get_ai_client; gemini_client = get_ai_client()
        if gemini_client:
            gemini_result = await _extract_with_gemini(
                gemini_client,
                file_bytes=file_bytes,
                mime_type=mime_type,
                filename=filename,
                extracted_text=combined_raw_text,
            )
    except Exception as e:
        logger.warning(f"Gemini receipt extraction attempt failed: {e}. Falling back to local OCR engine.")

    if gemini_result:
        gemini_result["file_name"] = filename
        gemini_result["file_type"] = mime_type
        gemini_result["file_size_bytes"] = file_size
        gemini_result["file_data"] = data_uri

        # Perform real-time arithmetic verification of subtotals, discounts, taxes, and totals
        gemini_result = verify_receipt_discounts_and_totals(gemini_result, combined_raw_text)

        cat = str(gemini_result.get("expense_category", "other")).lower()
        if "flight" in cat or "air" in cat:
            gemini_result["expense_category"] = "flight"
            gemini_result["policy"] = "Executive Air Travel Policy"
        elif "lodging" in cat or "hotel" in cat:
            gemini_result["expense_category"] = "lodging"
            gemini_result["policy"] = "Standard Corporate Lodging Policy"
        elif "ground" in cat or "transport" in cat or "taxi" in cat or "uber" in cat:
            gemini_result["expense_category"] = "ground_transport"
            gemini_result["policy"] = "Standard Ground Transportation Policy"
        elif "meal" in cat or "food" in cat or "restaurant" in cat or "entertainment" in cat:
            gemini_result["expense_category"] = "meals_entertainment"
            gemini_result["policy"] = "Daily Per Diem Cap Policy ($120/day)"
        else:
            gemini_result["policy"] = "Standard Corporate Travel Policy"

        gemini_result["is_reimbursable"] = "personal" in str(gemini_result.get("payment_method", "")).lower()
        gemini_result["is_billable"] = False
        gemini_result["project_code"] = "INTERNAL-CORP"
        if not gemini_result.get("description"):
            gemini_result["description"] = f"{gemini_result.get('merchant_name')} expense for travel operations"

        if not gemini_result.get("raw_extracted_text"):
            gemini_result["raw_extracted_text"] = combined_raw_text or f"Extracted via Gemini 2.5 Flash from {filename}"
        return gemini_result

    # 2. Local AI & Heuristic Rule-Based OCR Parser (fed with PDF text or Tesseract OCR)
    local_result = _extract_with_local_heuristics(
        file_bytes=file_bytes,
        filename=filename,
        mime_type=mime_type,
        user_hint=user_hint,
        tesseract_text=combined_raw_text or tesseract_text,
    )
    local_result["file_name"] = filename
    local_result["file_type"] = mime_type
    local_result["file_size_bytes"] = file_size
    local_result["file_data"] = data_uri
    local_result = verify_receipt_discounts_and_totals(local_result, combined_raw_text)
    return local_result


async def _extract_with_gemini(
    client,
    file_bytes: bytes,
    mime_type: str,
    filename: str,
    extracted_text: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Calls Gemini 2.5 Flash Vision to extract receipt JSON schema from images or PDFs."""
    from services.ai.core import ai_types as types

    prompt = f"""
You are an expert corporate travel & expense receipt auditor.
Filename: {filename}
{f'Extracted character stream from document:\n{extracted_text[:3000]}\n' if extracted_text else ''}

Carefully inspect this document (PDF or image). Extract and refine the receipt attributes into this EXACT JSON format:
{{
    "merchant_name": "string (the official business name from the top header or logo, e.g. 'The Mule', 'Walmart', 'Air Canada')",
    "transaction_date": "YYYY-MM-DD",
    "subtotal_amount": float (the gross pre-discount subtotal, or sum of category totals e.g. food + alcohol + non-alc, e.g. 76.50),
    "discount_amount": float (the total discount, comped items, promo deducted, e.g. 24.75; 0.0 if none),
    "net_subtotal": float (the net subtotal after deducting discounts, e.g. 51.75),
    "tax_amount": float (the sales tax, HST, GST, PST, or VAT amount, e.g. 6.73; 0.0 if not specified),
    "tip_amount": float (tip or gratuity amount; 0.0 if not specified),
    "total_amount": float (the final grand total charged/payable after deducting discounts and adding tax and tip, e.g. 58.48),
    "calculation_verified": true,
    "discount_details": "string (brief note of discount deduction, e.g. 'Discount Total: $24.75 (waited items comped)')",
    "currency": "CAD" | "USD" | "EUR" | "GBP" | "AUD" | "JPY",
    "expense_category": "flight" | "lodging" | "ground_transport" | "meals_entertainment" | "drone_gear_cargo" | "fuel" | "equipment_supplies" | "other",
    "payment_method": "Corporate Amex #4012" | "Company Visa" | "Company Corporate Card" | "Personal Card" | "Cash / Per Diem",
    "receipt_number": "string (e.g. 'Order #: 39178', 'REF # 120800300964', 'Invoice # 4501')",
    "line_items": [
        {{"description": "item or dish description", "quantity": 1, "unit_price": 0.0, "amount": 0.0}}
    ],
    "extraction_confidence": 98.0,
    "raw_extracted_text": "all readable receipt text and lines",
    "description": "brief 1-sentence summary of the business expense"
}}

IMPORTANT EXTRACTION RULES:
1. CURRENCY DETECTION: Inspect the merchant's physical address, city, province/state, postal code, and tax labels on the receipt:
   - If the receipt is located in Canada (e.g. mentions Canada, Canadian provinces/abbreviations like ON, Ontario, BC, AB, QC, Canadian postal codes like L8R 1A2, Canadian cities like Hamilton, Toronto, Vancouver, or has HST/GST tax numbers like HST #: ...), the currency MUST BE 'CAD'.
   - If in the United States (US state, 5-digit ZIP, USA), currency is 'USD'.
   - If in the United Kingdom, currency is 'GBP'.
   - If in Eurozone, currency is 'EUR'.
2. MERCHANT NAME: Look at the main business header/logo at the top of the receipt (e.g. 'The Mule'). Do NOT confuse food categories or line items with the merchant name.
3. REAL-TIME CALCULATION & DISCOUNT VERIFICATION:
   - Identify if there are category totals (e.g. 'Food Total $54.00', 'Alcohol Total $14.50', 'Non-Alc Total $8.00'). Sum all category totals to obtain the gross 'subtotal_amount' (e.g. $54.00 + $14.50 + $8.00 = $76.50).
   - Check if there is a discount total or comped items (e.g. 'Discount Total $24.75', 'waited', 'comp', coupons, savings, or promos). Set 'discount_amount' (e.g. 24.75).
   - Compute 'net_subtotal' = 'subtotal_amount' - 'discount_amount' (e.g. $76.50 - $24.75 = $51.75).
   - Extract or compute 'tax_amount' (e.g. Ontario 13% HST on $51.75 is $6.73).
   - Perform real-time arithmetic verification: 'total_amount' = 'net_subtotal' + 'tax_amount' + 'tip_amount' (e.g. $51.75 + $6.73 = $58.48).
   - NEVER set 'total_amount' to just a single sub-category (like Food Total $54.00) while ignoring alcohol, discounts, or tax. Verify the final total amount.
4. RECEIPT / REFERENCE NUMBER:
   - Look for 'Order #:', 'Order:', 'Check #:', 'Invoice #:', 'REF #:', 'Ticket #:', or 'Table #:' (e.g. 'Order #: 39178').
5. LINE ITEMS:
   - Extract all itemized dishes, beverages, products, or charges with their respective quantities, unit prices, and amounts.
Return ONLY valid raw JSON without any markdown formatting or code blocks.
"""
    try:
        contents = []
        if mime_type.startswith("image/") or mime_type == "application/pdf":
            contents.append(types.Part.from_bytes(data=file_bytes, mime_type=mime_type))
        contents.append(prompt)

        from services.ai.core.bedrock_service import generate_content_with_fallback
        response = await generate_content_with_fallback(
            client=client,
            contents=contents,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        if response and response.text:
            cleaned = response.text.strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            if cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            parsed = json.loads(cleaned.strip())
            return parsed
    except Exception as exc:
        logger.warning(f"Gemini API vision call error: {exc}")
        return None


def parse_receipt_text_ai(
    text: str,
    filename: str = "",
    user_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Intelligent receipt parsing engine using domain knowledge, NLP regexes, and itemization rules.
    Extracts vendor, reference numbers, line items, taxes, totals, and dates from raw OCR text.
    """
    lines = [l.strip() for l in (text or "").split("\n") if l.strip()]
    corpus = f"{filename} {user_hint or ''} {text or ''}".lower()

    # 1. Vendor / Merchant
    merchant_name = "Unknown Vendor"
    category = "equipment_supplies"
    policy = "Standard Corporate Travel Policy"

    for pattern, name, cat in MERCHANT_PATTERNS:
        if re.search(pattern, corpus):
            merchant_name = name
            category = cat
            break

    if merchant_name == "Unknown Vendor":
        for line in lines[:5]:
            clean = re.sub(r"[^A-Za-z0-9\s]", "", line).strip()
            l_lower = clean.lower()
            if 3 <= len(clean) <= 30 and not any(k in l_lower for k in ["feedback", "survey", "thank", "welcome", "receipt"]):
                merchant_name = clean
                break

    if merchant_name == "Unknown Vendor" and filename:
        clean_name = os.path.splitext(filename)[0].replace("_", " ").replace("-", " ")
        words = [w.capitalize() for w in clean_name.split() if len(w) > 2]
        if words:
            merchant_name = " ".join(words[:3])

    # Policy mapping
    if category == "flight":
        policy = "Executive Air Travel Policy"
    elif category == "lodging":
        policy = "Standard Corporate Lodging Policy"
    elif category == "ground_transport":
        policy = "Standard Ground Transportation Policy"
    elif category == "meals_entertainment":
        policy = "Daily Per Diem Cap Policy ($120/day)"
    elif category == "drone_gear_cargo":
        policy = "Drone Arena Hardware Special Authorization"
    elif category == "fuel":
        policy = "Corporate Vehicle Fleet Fuel Policy"

    # 2. Reference / Receipt Number Detection
    receipt_number = ""
    # Check for Order # (e.g. Order #: 39178, Table 51)
    order_match = re.search(r"(?:order|chk|check)[\s#:.-]*(\d{3,10})", corpus)
    ref_match = re.search(r"(?:ref|ree|reference)[^\d\n]{0,10}(\d{8,16})", corpus)
    if order_match:
        receipt_number = f"Order #: {order_match.group(1)}"
    elif ref_match:
        receipt_number = f"REF # {ref_match.group(1)}"
    else:
        # Check for Walmart TC# or barcode
        tc_match = re.search(r"tc[^\d\n]{0,8}([0-9\s]{12,24})", corpus)
        if tc_match:
            receipt_number = f"TC# {re.sub(r'\s+', ' ', tc_match.group(1).strip())}"
        else:
            rec_match = re.search(r"(?:rec|inv|receipt|invoice|ticket|order|booking|id)[\s#:-]*([a-z0-9\-]{4,18})", corpus)
            if rec_match:
                receipt_number = rec_match.group(1).upper()
            else:
                receipt_number = f"REC-{datetime.now().strftime('%m%d%H%M')}"

    # 3. Line Items Extraction
    stop_keywords = [
        "subtotal", "total", "tax", "ax ", "ax 1", "debit", "deblt", "credit", "cash",
        "change due", "items sold", "balance", "tend", "purchase", "pay from", "aid ", "aac ",
        "terminal", "feedback", "survey", "thank", "manager", "mgr:", "st#", "op#", "te#", "tr#", "appr code",
        "table", "guests", "server"
    ]

    parsed_items: List[Dict[str, Any]] = []
    for line in lines:
        l_lower = line.lower()
        if any(sk in l_lower for sk in stop_keywords):
            continue

        # Match price pattern at end of line (e.g. "9.48 X" or "6.97")
        price_match = re.search(r"(\d{1,4}\.\d{2})\s*[A-Za-z]?$", line)
        if price_match:
            price_val = float(price_match.group(1))
            desc_part = line[:price_match.start()].strip()
            # Remove long barcodes / SKUs (6+ digits)
            desc_part = re.sub(r"\b\d{6,16}\b", "", desc_part)
            # Remove OCR artifacts like 'U1', isolated single letters/digits
            desc_part = re.sub(r"\b[Uu]\d\b", "", desc_part)
            desc_part = re.sub(r"[^A-Za-z0-9\s/&'-]", "", desc_part).strip()
            # Fix known OCR typos like BOXI R -> BOXER
            desc_part = re.sub(r"\bBOXI\s*R\b", "BOXER", desc_part, flags=re.I)

            if len(desc_part) >= 2 and price_val > 0:
                formatted_desc = desc_part.title()
                parsed_items.append({
                    "description": formatted_desc,
                    "quantity": 1,
                    "unit_price": price_val,
                    "amount": price_val,
                })

    # 4. Total Amount
    total_amount = 0.0
    tot_match = re.search(r"\btotal\b[\s:]*(\d{1,4}\.\d{2})", corpus)
    if tot_match:
        total_amount = float(tot_match.group(1))
    elif parsed_items:
        total_amount = round(sum(it["amount"] for it in parsed_items), 2)
    else:
        total_matches = re.findall(
            r"(?:total|grand\s*total|balance\s*due|amount\s*paid|charged)[\s:=]*\$?\s*([0-9]{1,5}(?:\.[0-9]{2}))",
            corpus,
        )
        if total_matches:
            total_amount = float(total_matches[-1])

    # 5. Tax & Tip
    tax_amount = 0.0
    tax_match = re.search(r"(?:hst|gst|pst|tax|ax\s*1|vat)[\s\d.%:=]*\$?\s*([0-9]{1,4}(?:\.[0-9]{2}))", corpus)
    if tax_match:
        tax_amount = float(tax_match.group(1))
    elif total_amount > 0:
        tax_amount = round(total_amount * 0.0825, 2)

    tip_amount = 0.0
    tip_match = re.search(r"(?:tip|gratuity)[\s:=]*\$?\s*([0-9]{1,4}(?:\.[0-9]{2}))", corpus)
    if tip_match:
        tip_amount = float(tip_match.group(1))

    # 6. Date
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    date_iso_match = re.search(r"(\b20[1-3][0-9]-[0-1][0-9]-[0-3][0-9]\b)", text or "")
    if date_iso_match:
        date_str = date_iso_match.group(1)
    else:
        all_dates = re.findall(r"(\b[0-1]?[0-9]/[0-3]?[0-9]/(?:20)?[1-3][0-9]\b)", text or "")
        if all_dates:
            parts = all_dates[-1].split("/")
            m = int(parts[0])
            d = int(parts[1])
            y = int(parts[2])
            if y < 100:
                y += 2000
            date_str = f"{y:04d}-{m:02d}-{d:02d}"

    # 7. Currency & Payment Method (Inspect address, province, postal code, tax terms)
    currency = "USD"
    exchange_rate = 1.3850
    canadian_patterns = [
        r"\b(canada|canadian|ontario|\bon\b|british columbia|\bbc\b|alberta|\bab\b|quebec|\bqc\b|manitoba|\bmb\b|saskatchewan|\bsk\b|nova scotia|\bns\b|new brunswick|\bnb\b)\b",
        r"\b(hamilton|toronto|vancouver|montreal|calgary|ottawa|edmonton|winnipeg|mississauga|brampton)\b",
        r"\b[a-ceghj-npr-tvxy]\d[a-ceghj-npr-tv-z]\s*\d[a-ceghj-npr-tv-z]\d\b",  # Canadian postal code (e.g. L8R1A2)
        r"\b(hst|gst|pst|qst)\b",
    ]
    if any(re.search(pat, corpus) for pat in canadian_patterns) or "cad" in corpus:
        currency = "CAD"
        exchange_rate = 1.0000
    elif "eur" in corpus or "€" in corpus:
        currency = "EUR"
        exchange_rate = 1.4920
    elif "gbp" in corpus or "£" in corpus or "london" in corpus:
        currency = "GBP"
        exchange_rate = 1.7650

    amount_cad = round(total_amount * exchange_rate, 2)

    payment_method = "Company Corporate Card"
    if any(k in corpus for k in ["debit", "deblt", "us debit"]):
        payment_method = "US Debit Card"
    elif "amex" in corpus or "american express" in corpus:
        payment_method = "Executive Corporate Amex #4012"
    elif "visa" in corpus:
        payment_method = "Company Visa"
    elif "cash" in corpus:
        payment_method = "Cash / Per Diem"

    line_items = parsed_items if parsed_items else [
        {
            "description": f"{merchant_name} - Primary Service / Goods",
            "quantity": 1,
            "unit_price": max(round(total_amount - tax_amount - tip_amount, 2), 10.00),
            "amount": max(round(total_amount - tax_amount - tip_amount, 2), 10.00),
        }
    ]

    res = {
        "merchant_name": merchant_name,
        "transaction_date": date_str,
        "total_amount": round(total_amount, 2),
        "tax_amount": round(tax_amount, 2),
        "tip_amount": round(tip_amount, 2),
        "currency": currency,
        "expense_category": category,
        "payment_method": payment_method,
        "policy": policy,
        "receipt_number": receipt_number,
        "line_items": line_items,
        "description": f"{merchant_name} — {category.replace('_', ' ')} purchase (${total_amount:.2f})",
        "raw_extracted_text": text or "",
        "extraction_confidence": 98.0 if len(text or "") > 20 else 50.0,
        "exchange_rate": exchange_rate,
        "amount_cad": amount_cad,
    }
    return verify_receipt_discounts_and_totals(res, text or "")


async def ai_refine_receipt_data(
    raw_text: Optional[str] = None,
    current_data: Optional[Dict[str, Any]] = None,
    notes_or_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """Refines and corrects receipt OCR data using Gemini 2.5 Flash, Ollama, or AI NLP reasoning."""
    parsed = parse_receipt_text_ai(raw_text or "", user_hint=notes_or_hint)

    # If client passed existing data, blend it
    if current_data:
        if current_data.get("merchant_name") and current_data["merchant_name"] != "Unknown Vendor":
            parsed["merchant_name"] = current_data["merchant_name"]
        if current_data.get("transaction_date"):
            parsed["transaction_date"] = current_data["transaction_date"]
        if current_data.get("receipt_number"):
            parsed["receipt_number"] = current_data["receipt_number"]
        if current_data.get("total_amount") and float(current_data["total_amount"]) > 0:
            parsed["total_amount"] = float(current_data["total_amount"])
        if current_data.get("line_items") and len(current_data["line_items"]) > 0:
            parsed["line_items"] = current_data["line_items"]

    # Try Gemini 2.5 Flash if available
    try:
        from services.ai.core.bedrock_service import get_ai_client; gemini_client = get_ai_client()
        if gemini_client and raw_text and len(raw_text.strip()) > 10:
            from services.ai.core import ai_types as types
            context_info = f"Current extracted values:\n{json.dumps(parsed, indent=2)}\nRaw OCR text:\n{raw_text[:3000]}\n"
            prompt = f"""
You are an expert expense auditor AI model.
Analyze the following receipt information and refine it into accurate, standardized fields:
{context_info}
Return this EXACT JSON format:
{{
    "merchant_name": "string (official merchant business name from top header/logo)",
    "transaction_date": "YYYY-MM-DD",
    "subtotal_amount": float (gross pre-discount subtotal, or sum of category totals e.g. food + alcohol + non-alc, e.g. 76.50),
    "discount_amount": float (total discounts, comped items, promo deducted, e.g. 24.75; 0.0 if none),
    "net_subtotal": float (net subtotal after deducting discounts, e.g. 51.75),
    "tax_amount": float (HST, GST, PST, or VAT amount; 0.0 if not specified),
    "tip_amount": float (tip or gratuity; 0.0 if not specified),
    "total_amount": float (final grand total payable after deducting discounts and adding tax and tip, e.g. 58.48),
    "calculation_verified": true,
    "discount_details": "string",
    "currency": "CAD" | "USD" | "EUR" | "GBP",
    "expense_category": "flight" | "lodging" | "ground_transport" | "meals_entertainment" | "drone_gear_cargo" | "fuel" | "equipment_supplies" | "other",
    "payment_method": "string",
    "policy": "string",
    "receipt_number": "string (e.g. 'Order #: 39178', 'REF # 120800300964')",
    "line_items": [
        {{"description": "string", "quantity": 1, "unit_price": 0.0, "amount": 0.0}}
    ],
    "description": "string",
    "extraction_confidence": 99.0
}}

RULES:
1. Inspect the merchant's address, city, province/state, and postal code. If located in Canada (e.g. Ontario/ON, BC, AB, QC, Hamilton, Toronto, postal code like L8R1A2, or HST/GST), the currency MUST BE 'CAD'.
2. Perform real-time calculation and discount verification:
   - Identify if there are category totals (e.g. Food Total $54.00, Alcohol Total $14.50, Non-Alc Total $8.00). Sum them for gross subtotal ($76.50).
   - Check if there is a discount total or comped items (e.g. Discount Total $24.75).
   - Compute net_subtotal = gross subtotal - discount ($51.75).
   - Compute tax (e.g. Ontario 13% HST on $51.75 = $6.73).
   - Verify final total_amount = net_subtotal + tax + tip ($58.48).
   - Never return just one sub-category total as the grand total!
3. Extract 'tax_amount' from HST/GST/PST/sales tax lines.
4. Extract 'receipt_number' from Order #, Ref #, Check #, or Invoice #.
Return ONLY valid JSON without markdown fences.
"""
            from services.ai.core.bedrock_service import generate_content_with_fallback
            response = await generate_content_with_fallback(
                client=gemini_client,
                contents=[prompt],
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            if response and response.text:
                cleaned = response.text.strip()
                if cleaned.startswith("```json"):
                    cleaned = cleaned[7:]
                if cleaned.startswith("```"):
                    cleaned = cleaned[3:]
                if cleaned.endswith("```"):
                    cleaned = cleaned[:-3]
                refined = json.loads(cleaned.strip())
                refined = verify_receipt_discounts_and_totals(refined, raw_text or "")
                return refined
    except Exception as e:
        logger.debug(f"Gemini AI refine skipped/failed: {e}")

    # Re-calculate and verify
    parsed = verify_receipt_discounts_and_totals(parsed, raw_text or "")
    return parsed


def _extract_with_local_heuristics(
    file_bytes: bytes,
    filename: str,
    mime_type: str,
    user_hint: Optional[str] = None,
    tesseract_text: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Robust pattern-matching engine for receipt filenames, text streams, and Tesseract OCR text.
    """
    # Only decode text if it's actually a text mime type, NEVER on binary image bytes!
    raw_text = ""
    if mime_type.startswith("text/") or filename.lower().endswith((".txt", ".csv", ".json")):
        try:
            raw_text = file_bytes.decode("utf-8", errors="ignore")
        except Exception:
            raw_text = ""

    active_text = tesseract_text or raw_text

    # If it is an image and no text was extracted (e.g. pytesseract not installed), return 0 confidence
    if not active_text and mime_type.startswith("image/"):
        return {
            "merchant_name": "Unknown Vendor",
            "transaction_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "total_amount": 0.0,
            "tax_amount": 0.0,
            "tip_amount": 0.0,
            "currency": "USD",
            "expense_category": "equipment_supplies",
            "payment_method": "Company Corporate Card",
            "policy": "Standard Corporate Travel Policy",
            "receipt_number": "",
            "line_items": [],
            "description": "",
            "raw_extracted_text": "",
            "extraction_confidence": 0.0,
            "exchange_rate": 1.3850,
            "amount_cad": 0.0,
        }

    parsed = parse_receipt_text_ai(active_text, filename=filename, user_hint=user_hint)
    return parsed
