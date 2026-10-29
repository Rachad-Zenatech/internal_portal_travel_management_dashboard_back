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

try:
    from babel.numbers import get_currency_name, get_currency_symbol
    _HAS_BABEL = True
except ImportError:
    get_currency_name = None
    get_currency_symbol = None
    _HAS_BABEL = False

try:
    from currency_converter import CurrencyConverter
    _currency_converter = CurrencyConverter()
except Exception:
    _currency_converter = None


def get_currency_metadata(code: str) -> Dict[str, Any]:
    """
    Dynamically resolves currency name, symbol, and CAD conversion rate using Babel and CurrencyConverter.
    """
    code_upper = code.upper()

    # 1. Official currency name via Babel
    name = f"{code_upper} Currency"
    if _HAS_BABEL and get_currency_name is not None:
        try:
            name = get_currency_name(code_upper, locale="en") or name
        except Exception:
            pass

    # 2. Localized currency symbol via Babel
    symbol = code_upper
    if _HAS_BABEL and get_currency_symbol is not None:
        try:
            symbol = get_currency_symbol(code_upper, locale="en") or symbol
        except Exception:
            pass

    # 3. Reference exchange rate to CAD via CurrencyConverter (European Central Bank data)
    rate = 1.0
    if code_upper == "CAD":
        rate = 1.0
    elif _currency_converter is not None:
        try:
            if code_upper in _currency_converter.currencies:
                rate = round(float(_currency_converter.convert(1, code_upper, "CAD")), 4)
        except Exception:
            pass

    return {
        "name": name,
        "symbol": symbol,
        "rate": rate,
    }


_DEFAULT_CURRENCIES = (
    "CAD", "USD", "EUR", "GBP", "JPY", "AUD", "CHF", "SGD", 
    "HKD", "CNY", "INR", "AED", "SAR", "MXN", "BRL", "KRW"
)


class _DynamicCurrencyMetadata(dict):
    """
    Dynamic dictionary proxy that resolves metadata on demand via Babel & CurrencyConverter,
    preserving full dictionary interface compatibility.
    """
    def __getitem__(self, key: str) -> Dict[str, Any]:
        return get_currency_metadata(str(key))

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return get_currency_metadata(str(key))
        except Exception:
            return default if default is not None else {}

    def __contains__(self, key: object) -> bool:
        return True

    def keys(self):
        return _DEFAULT_CURRENCIES

    def __iter__(self):
        return iter(_DEFAULT_CURRENCIES)


CURRENCY_METADATA = _DynamicCurrencyMetadata()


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
