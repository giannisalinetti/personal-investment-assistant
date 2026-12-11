"""Analyst consensus, price targets and recent rating changes (Yahoo Finance)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import yfinance as yf

from pia.config import PROJECT_ROOT, AssetClass
from pia.models import AnalystView
from pia.tools.yfinance_tool import resolve_yahoo_ticker

logger = logging.getLogger(__name__)

CACHE_DIR = PROJECT_ROOT / ".cache" / "analysts"
MIN_ANALYSTS = 3
REVISION_WINDOW_DAYS = 30


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def parse_analyst_view(
    recommendations: pd.DataFrame | None,
    targets: dict | None,
    upgrades_downgrades: pd.DataFrame | None,
    *,
    today: date | None = None,
) -> AnalystView | None:
    """Build an AnalystView from raw yfinance outputs; None without real coverage."""
    view = AnalystView()
    if recommendations is not None and not recommendations.empty:
        rows = recommendations
        if "period" in rows.columns:
            current = rows[rows["period"] == "0m"]
            rows = current if not current.empty else rows.iloc[[0]]
        row = rows.iloc[0]
        for field, column in (
            ("strong_buy", "strongBuy"),
            ("buy", "buy"),
            ("hold", "hold"),
            ("sell", "sell"),
            ("strong_sell", "strongSell"),
        ):
            value = row.get(column, 0)
            setattr(view, field, int(value) if pd.notna(value) else 0)

    targets = targets or {}
    view.target_mean = _num(targets.get("mean"))
    view.target_low = _num(targets.get("low"))
    view.target_high = _num(targets.get("high"))

    if upgrades_downgrades is not None and not upgrades_downgrades.empty and "Action" in upgrades_downgrades:
        cutoff = pd.Timestamp((today or datetime.now(UTC).date()) - timedelta(days=REVISION_WINDOW_DAYS))
        index = pd.to_datetime(upgrades_downgrades.index)
        if index.tz is not None:
            index = index.tz_localize(None)
        recent = upgrades_downgrades[index >= cutoff]
        actions = recent["Action"].astype(str).str.lower()
        view.upgrades_30d = int((actions == "up").sum())
        view.downgrades_30d = int((actions == "down").sum())

    if view.total < MIN_ANALYSTS and view.target_mean is None:
        return None
    return view


def _cache_path(ticker: str, day: date):
    safe = "".join(c if c.isalnum() or c in ".-=" else "_" for c in ticker.upper())
    return CACHE_DIR / f"{safe}-{day.isoformat()}.json"


def _fetch_sync(ticker: str) -> AnalystView | None:
    day = datetime.now(UTC).date()
    path = _cache_path(ticker, day)
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        return AnalystView.model_validate(raw) if raw else None

    handle = yf.Ticker(resolve_yahoo_ticker(ticker))

    def safe(getter: Any) -> Any:
        try:
            return getter()
        except Exception as exc:  # yfinance raises on missing modules
            logger.debug("Analyst data unavailable for %s: %s", ticker, exc)
            return None

    view = parse_analyst_view(
        safe(lambda: handle.recommendations),
        safe(lambda: handle.analyst_price_targets),
        safe(lambda: handle.upgrades_downgrades),
        today=day,
    )
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(view.model_dump() if view else None), encoding="utf-8")
    return view


async def fetch_analyst_view(ticker: str, asset_class: AssetClass = "stock") -> AnalystView | None:
    """Analyst view for stocks; ETFs/ETCs have no sell-side coverage and return None."""
    if asset_class != "stock":
        return None
    try:
        return await asyncio.to_thread(_fetch_sync, ticker)
    except Exception as exc:
        logger.warning("Analyst fetch failed for %s: %s", ticker, exc)
        return None
