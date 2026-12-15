"""Optional Dukascopy helper stub — this live project uses MT5 only."""


def available(symbol: str = "") -> bool:
    return False


def dukascopy_available(symbol: str = "") -> bool:
    return False


def is_gold(symbol: str = "") -> bool:
    s = (symbol or "").upper()
    return "XAU" in s or s.startswith("GOLD")


def ohlc(timeframe: str, symbol: str = "XAUUSD"):
    return None
