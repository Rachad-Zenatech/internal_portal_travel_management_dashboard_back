"""
Currency reference service powered by the country-currencies python library.
Maps ISO country codes to currencies, providing currency metadata and CAD conversion defaults.
"""
try:
    import country_currencies
    _HAS_COUNTRY_CURRENCIES = True
except ImportError:
    country_currencies = None
    _HAS_COUNTRY_CURRENCIES = False
from typing import List, Dict, Any

# Common currency names, symbols, and approximate CAD exchange rates
CURRENCY_METADATA: Dict[str, Dict[str, Any]] = {
    "CAD": {"name": "Canadian Dollar", "symbol": "$", "rate": 1.0000},
    "USD": {"name": "US Dollar", "symbol": "$", "rate": 1.3850},
    "EUR": {"name": "Euro", "symbol": "€", "rate": 1.4920},
    "GBP": {"name": "British Pound", "symbol": "£", "rate": 1.7650},
    "JPY": {"name": "Japanese Yen", "symbol": "¥", "rate": 0.0092},
    "CHF": {"name": "Swiss Franc", "symbol": "CHF", "rate": 1.5600},
    "AUD": {"name": "Australian Dollar", "symbol": "A$", "rate": 0.8950},
    "SGD": {"name": "Singapore Dollar", "symbol": "S$", "rate": 1.0350},
    "HKD": {"name": "Hong Kong Dollar", "symbol": "HK$", "rate": 0.1780},
    "CNY": {"name": "Chinese Yuan", "symbol": "¥", "rate": 0.1910},
    "INR": {"name": "Indian Rupee", "symbol": "₹", "rate": 0.0163},
    "AED": {"name": "UAE Dirham", "symbol": "AED", "rate": 0.3770},
    "SAR": {"name": "Saudi Riyal", "symbol": "SAR", "rate": 0.3690},
    "QAR": {"name": "Qatari Riyal", "symbol": "QR", "rate": 0.3800},
    "KWD": {"name": "Kuwaiti Dinar", "symbol": "KD", "rate": 4.5100},
    "BHD": {"name": "Bahraini Dinar", "symbol": "BD", "rate": 3.6700},
    "OMR": {"name": "Omani Rial", "symbol": "OMR", "rate": 3.6000},
    "MXN": {"name": "Mexican Peso", "symbol": "Mex$", "rate": 0.0710},
    "BRL": {"name": "Brazilian Real", "symbol": "R$", "rate": 0.2450},
    "KRW": {"name": "South Korean Won", "symbol": "₩", "rate": 0.00099},
    "NZD": {"name": "New Zealand Dollar", "symbol": "NZ$", "rate": 0.8250},
    "SEK": {"name": "Swedish Krona", "symbol": "kr", "rate": 0.1310},
    "NOK": {"name": "Norwegian Krone", "symbol": "kr", "rate": 0.1280},
    "DKK": {"name": "Danish Krone", "symbol": "kr", "rate": 0.2000},
    "ZAR": {"name": "South African Rand", "symbol": "R", "rate": 0.0790},
    "TRY": {"name": "Turkish Lira", "symbol": "₺", "rate": 0.0400},
    "THB": {"name": "Thai Baht", "symbol": "฿", "rate": 0.0380},
    "IDR": {"name": "Indonesian Rupiah", "symbol": "Rp", "rate": 0.000087},
    "MYR": {"name": "Malaysian Ringgit", "symbol": "RM", "rate": 0.3120},
    "PHP": {"name": "Philippine Peso", "symbol": "₱", "rate": 0.0240},
    "PLN": {"name": "Polish Zloty", "symbol": "zł", "rate": 0.3470},
    "CZK": {"name": "Czech Koruna", "symbol": "Kč", "rate": 0.0590},
    "HUF": {"name": "Hungarian Forint", "symbol": "Ft", "rate": 0.0037},
    "ILS": {"name": "Israeli Shekel", "symbol": "₪", "rate": 0.3690},
    "CLP": {"name": "Chilean Peso", "symbol": "CLP$", "rate": 0.0014},
    "COP": {"name": "Colombian Peso", "symbol": "COL$", "rate": 0.00032},
    "PEN": {"name": "Peruvian Sol", "symbol": "S/.", "rate": 0.3700},
    "EGP": {"name": "Egyptian Pound", "symbol": "E£", "rate": 0.0280},
    "VND": {"name": "Vietnamese Dong", "symbol": "₫", "rate": 0.000054},
    "TWD": {"name": "New Taiwan Dollar", "symbol": "NT$", "rate": 0.0430},
    "ARS": {"name": "Argentine Peso", "symbol": "$", "rate": 0.0014},
    "ISK": {"name": "Icelandic Króna", "symbol": "kr", "rate": 0.0100},
    "RON": {"name": "Romanian Leu", "symbol": "lei", "rate": 0.3000},
    "BGN": {"name": "Bulgarian Lev", "symbol": "лв", "rate": 0.7600},
    "HRK": {"name": "Croatian Kuna", "symbol": "kn", "rate": 0.2000},
    "RSD": {"name": "Serbian Dinar", "symbol": "din", "rate": 0.0130},
    "UAH": {"name": "Ukrainian Hryvnia", "symbol": "₴", "rate": 0.0330},
    "KZT": {"name": "Kazakhstani Tenge", "symbol": "₸", "rate": 0.0028},
    "MAD": {"name": "Moroccan Dirham", "symbol": "DH", "rate": 0.1400},
    "JOD": {"name": "Jordanian Dinar", "symbol": "JD", "rate": 1.9500},
    "BND": {"name": "Brunei Dollar", "symbol": "B$", "rate": 1.0350},
    "CRC": {"name": "Costa Rican Colón", "symbol": "₡", "rate": 0.0027},
    "DOP": {"name": "Dominican Peso", "symbol": "RD$", "rate": 0.0230},
    "GTQ": {"name": "Guatemalan Quetzal", "symbol": "Q", "rate": 0.1800},
    "JMD": {"name": "Jamaican Dollar", "symbol": "J$", "rate": 0.0088},
    "NGN": {"name": "Nigerian Naira", "symbol": "₦", "rate": 0.00084},
    "KES": {"name": "Kenyan Shilling", "symbol": "KSh", "rate": 0.0110},
    "GHS": {"name": "Ghanaian Cedi", "symbol": "GH₵", "rate": 0.0880},
    "PKR": {"name": "Pakistani Rupee", "symbol": "Rs", "rate": 0.0050},
    "BDT": {"name": "Bangladeshi Taka", "symbol": "৳", "rate": 0.0115},
    "LKR": {"name": "Sri Lankan Rupee", "symbol": "Rs", "rate": 0.0047},
}

_cached_currency_list = None

def get_country_currencies_catalog() -> List[Dict[str, Any]]:
    """
    Builds and caches the full list of currencies powered by country-currencies.
    Prioritizes primary commercial currencies (CAD, USD, EUR, GBP, JPY) at the top.
    """
    global _cached_currency_list
    if _cached_currency_list is not None:
        return _cached_currency_list

    # Invert mapping from country-currencies if available
    curr_to_countries: Dict[str, List[str]] = {}
    if _HAS_COUNTRY_CURRENCIES and country_currencies is not None:
        for country_code, currencies in country_currencies.CURRENCIES_BY_COUNTRY_CODE.items():
            for curr in currencies:
                curr_to_countries.setdefault(curr, []).append(country_code)
    else:
        # Fallback to known currencies
        for curr in CURRENCY_METADATA.keys():
            curr_to_countries[curr] = [curr[:2]]

    primary_priority = ["CAD", "USD", "EUR", "GBP", "JPY", "AUD", "CHF", "SGD", "HKD", "CNY", "INR", "AED", "SAR", "MXN", "BRL", "KRW"]

    catalog = []
    # First add priority currencies in order
    for code in primary_priority:
        if code in curr_to_countries:
            meta = CURRENCY_METADATA.get(code, {})
            catalog.append({
                "code": code,
                "name": meta.get("name", f"{code} Currency"),
                "symbol": meta.get("symbol", code),
                "countries": sorted(curr_to_countries[code]),
                "default_exchange_rate": meta.get("rate", 1.0),
                "is_popular": True,
            })

    # Then add the remaining alphabetical currencies
    for code in sorted(curr_to_countries.keys()):
        if code in primary_priority:
            continue
        meta = CURRENCY_METADATA.get(code, {})
        catalog.append({
            "code": code,
            "name": meta.get("name", f"{code} ({', '.join(sorted(curr_to_countries[code])[:3])})"),
            "symbol": meta.get("symbol", code),
            "countries": sorted(curr_to_countries[code]),
            "default_exchange_rate": meta.get("rate", 1.0),
            "is_popular": False,
        })

    _cached_currency_list = catalog
    return catalog
