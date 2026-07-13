"""
market_data.py -- keyless comps price + multiple pull via yfinance.

Copied in shape from tools/autonomous-trader/backtest.py (yf.download block).
No API key. Network-dependent, so callers treat failures as skippable.

Money-bearing outputs use Decimal (architecture-review 2026-07-12, FIX-FIRST #2);
display-only multiples may stay float.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass
class Multiple:
    ticker: str
    metric: str          # e.g. "trailing_pe", "price_to_sales"
    value: float | None  # display-only estimate; float is acceptable here
    source: str = "yfinance"


def fetch_prices(tickers: list[str], period: str = "1y"):
    """Return a dict ticker -> daily OHLCV DataFrame (auto-adjusted).

    Mirrors the trader backtest fetch. Raises if yfinance/network is absent;
    the caller decides whether to skip.
    """
    import yfinance as yf  # imported lazily so offline paths don't need it

    out = {}
    for sym in tickers:
        df = yf.download(sym, period=period, interval="1d",
                         auto_adjust=True, progress=False)
        if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
            df.columns = df.columns.get_level_values(0)
        out[sym] = df[["Open", "High", "Low", "Close", "Volume"]] if len(df) else df
    return out


def fetch_multiples(tickers: list[str]) -> list[Multiple]:
    """Pull trailing valuation multiples for a peer set (display-only)."""
    import yfinance as yf

    rows: list[Multiple] = []
    for sym in tickers:
        info = {}
        try:
            info = yf.Ticker(sym).info or {}
        except Exception:
            info = {}
        rows.append(Multiple(sym, "trailing_pe", info.get("trailingPE")))
        rows.append(Multiple(sym, "price_to_sales", info.get("priceToSalesTrailing12Months")))
    return rows


def median_multiple(multiples: list[Multiple], metric: str) -> Decimal | None:
    """Median of a given metric across peers, as Decimal. None if no data."""
    vals = sorted(m.value for m in multiples if m.metric == metric and m.value)
    if not vals:
        return None
    mid = len(vals) // 2
    med = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
    return Decimal(str(round(med, 4)))
