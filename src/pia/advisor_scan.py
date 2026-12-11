"""Indicator scans (RSI / MACD / EMA spread) across the watchlist or a reference universe.

Backs the Advisor's scan_indicators tool."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from pia.config import PROJECT_ROOT, WatchlistEntry, settings
from pia.tools.indicators import compute_indicators
from pia.tools.yfinance_tool import fetch_ohlcv

logger = logging.getLogger(__name__)


# metric key (tool argument) -> (frame column / derived metric, label)
METRICS: dict[str, tuple[str, str]] = {
    "rsi": ("rsi_14", "RSI (14)"),
    "macd": ("macd_hist", "MACD histogram"),
    "ema_spread": ("ema_spread_pct", "EMA 20/50 spread %"),
}
SCOPES = ("watchlist", "sector", "broad")


@dataclass(frozen=True)
class IndicatorLeader:
    ticker: str
    value: float


@dataclass(frozen=True)
class IndicatorScanResult:
    metric: str
    metric_label: str
    direction: str
    leader: IndicatorLeader
    trailing: IndicatorLeader | None
    ranking: tuple[IndicatorLeader, ...]
    universe_label: str
    universe_size: int
    scanned: int
    errors: tuple[str, ...]

    def to_prompt_dict(self) -> dict:
        return {
            "metric": self.metric,
            "metric_label": self.metric_label,
            "direction": self.direction,
            "exact_leader": {
                "ticker": self.leader.ticker,
                "value": round(self.leader.value, 2),
            },
            "exact_trailing": (
                {
                    "ticker": self.trailing.ticker,
                    "value": round(self.trailing.value, 2),
                }
                if self.trailing
                else None
            ),
            "ranking": [{"ticker": row.ticker, "value": round(row.value, 2)} for row in self.ranking],
            "universe_label": self.universe_label,
            "universe_size": self.universe_size,
            "scanned": self.scanned,
            "errors": list(self.errors),
            "note": (
                "Values are computed in Python from live yfinance daily OHLCV — "
                "use exact_leader as the definitive answer."
            ),
        }


@lru_cache
def _load_universe_document() -> dict:
    path = Path(settings.ADVISOR_SCAN_UNIVERSE_PATH)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.exists():
        logger.warning("Scan universe file missing: %s", path)
        return {"tickers": [], "sectors": {}}
    with path.open(encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    if not isinstance(document, dict):
        return {"tickers": [], "sectors": {}}
    return document


def resolve_scan_universe(
    watchlist: list[WatchlistEntry],
    *,
    scope: str = "broad",
    sector: str | None = None,
) -> tuple[list[str], str]:
    """Tickers to scan and a label: the watchlist, one sector subset, or the broad universe."""
    document = _load_universe_document()
    if scope == "watchlist":
        return _cap_tickers([entry.ticker.upper() for entry in watchlist]), "watchlist"

    sectors = document.get("sectors", {}) if isinstance(document.get("sectors"), dict) else {}
    key = (sector or "").strip().lower()
    if scope == "sector" and key in sectors:
        tickers = {str(t).strip().upper() for t in sectors[key] if str(t).strip()}
        tickers.update(entry.ticker.upper() for entry in watchlist)
        return _cap_tickers(sorted(tickers)), f"{key} sector subset"

    tickers = {str(t).strip().upper() for t in document.get("tickers", []) if str(t).strip()}
    tickers.update(entry.ticker.upper() for entry in watchlist)
    return _cap_tickers(sorted(tickers)), "reference universe (broad)"


def available_sectors() -> list[str]:
    sectors = _load_universe_document().get("sectors", {})
    return sorted(sectors) if isinstance(sectors, dict) else []


def _cap_tickers(tickers: list[str]) -> list[str]:
    unique = list(dict.fromkeys(tickers))
    return unique[: settings.ADVISOR_SCAN_MAX_TICKERS]


def _metric_value(metric: str, frame) -> float | None:
    latest = frame.iloc[-1]
    if metric == "rsi_14":
        value = latest.get("rsi_14")
        return float(value) if value == value else None  # NaN check

    if metric == "macd_hist":
        for column in frame.columns:
            if column.startswith("MACDh_"):
                value = latest.get(column)
                return float(value) if value == value else None
        return None

    if metric == "ema_spread_pct":
        ema20 = latest.get("ema_20")
        ema50 = latest.get("ema_50")
        if ema20 != ema20 or ema50 != ema50 or ema50 == 0:
            return None
        return ((float(ema20) - float(ema50)) / float(ema50)) * 100.0

    return None


async def _scan_one_ticker(
    ticker: str,
    metric: str,
    semaphore: asyncio.Semaphore,
) -> tuple[str, float | None, str | None]:
    async with semaphore:
        try:
            frame = await fetch_ohlcv(ticker)
            if frame is None:
                return ticker, None, f"{ticker}: insufficient OHLCV"
            enriched = compute_indicators(frame)
            value = _metric_value(metric, enriched)
            if value is None:
                return ticker, None, f"{ticker}: {metric} unavailable"
            return ticker, value, None
        except Exception as exc:
            return ticker, None, f"{ticker}: scan failed ({exc})"


async def run_indicator_scan(
    watchlist: list[WatchlistEntry],
    *,
    metric: str = "rsi",
    direction: str = "highest",
    scope: str = "broad",
    sector: str | None = None,
) -> IndicatorScanResult | None:
    """Compute ``metric`` for every ticker in scope and rank them (None when nothing scanned)."""
    metric, metric_label = METRICS.get(metric, METRICS["rsi"])
    direction = "lowest" if direction == "lowest" else "highest"
    tickers, universe_label = resolve_scan_universe(watchlist, scope=scope, sector=sector)
    if not tickers:
        return None

    logger.info(
        "Advisor indicator scan metric=%s direction=%s universe=%s tickers=%d",
        metric,
        direction,
        universe_label,
        len(tickers),
    )

    semaphore = asyncio.Semaphore(settings.ADVISOR_SCAN_CONCURRENCY)
    results = await asyncio.gather(*[_scan_one_ticker(ticker, metric, semaphore) for ticker in tickers])

    rows: list[IndicatorLeader] = []
    errors: list[str] = []
    for ticker, value, error in results:
        if error:
            errors.append(error)
        if value is not None:
            rows.append(IndicatorLeader(ticker=ticker, value=value))

    if not rows:
        return None

    rows.sort(key=lambda row: row.value, reverse=(direction == "highest"))
    leader = rows[0]
    trailing = rows[-1] if len(rows) > 1 else None
    ranking = tuple(rows[:10])

    return IndicatorScanResult(
        metric=metric,
        metric_label=metric_label,
        direction=direction,
        leader=leader,
        trailing=trailing,
        ranking=ranking,
        universe_label=universe_label,
        universe_size=len(tickers),
        scanned=len(rows),
        errors=tuple(errors),
    )
