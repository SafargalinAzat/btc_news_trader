"""BTC price fetcher using Binance public API."""

import time
import requests
from datetime import datetime, timezone
from typing import Optional
from config import BINANCE_BASE_URL, BTC_SYMBOL


def fetch_klines(interval="1m", limit=500, start_time: Optional[int] = None):
    """Fetch candlestick data from Binance.

    Args:
        interval: 1m, 5m, 15m, 1h, etc.
        limit: max 1000
        start_time: milliseconds timestamp

    Returns:
        list of klines or None on error
    """
    params = {"symbol": BTC_SYMBOL, "interval": interval, "limit": min(limit, 1000)}
    if start_time:
        params["startTime"] = start_time

    try:
        resp = requests.get(
            f"{BINANCE_BASE_URL}/api/v3/klines",
            params=params,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        return data
    except requests.exceptions.RequestException as e:
        print(f"[ERROR] Binance API: {e}")
        return None


def fetch_current_price():
    """Fetch current BTC price from Binance.

    Returns:
        float price or None
    """
    try:
        resp = requests.get(
            f"{BINANCE_BASE_URL}/api/v3/ticker/price",
            params={"symbol": BTC_SYMBOL},
            timeout=10,
        )
        resp.raise_for_status()
        return float(resp.json()["price"])
    except requests.exceptions.RequestException as e:
        print(f"[ERROR] Binance price ticker: {e}")
        return None


def store_recent_prices(interval="1m", limit=100):
    """Fetch and store recent BTC prices.

    Returns:
        number of new records stored
    """
    from database import save_btc_price

    klines = fetch_klines(interval=interval, limit=limit)
    if not klines:
        return 0

    count = 0
    for k in klines:
        # Binance kline format:
        # [openTime, open, high, low, close, volume, closeTime, ...]
        ts = datetime.fromtimestamp(k[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        save_btc_price(
            timestamp=ts,
            open_p=float(k[1]),
            high=float(k[2]),
            low=float(k[3]),
            close=float(k[4]),
            volume=float(k[5]),
            interval=interval,
        )
        count += 1

    return count


def get_price_change_since(timestamp_str: str, interval="1m"):
    """Calculate BTC price change percentage since a given timestamp.

    Returns:
        dict with price_before, price_after, change_pct or None
    """
    from database import get_connection

    conn = get_connection()
    try:
        cursor = conn.cursor()
        # Get price just after the timestamp
        cursor.execute(
            """SELECT close FROM btc_prices
               WHERE interval = ? AND timestamp >= ?
               ORDER BY timestamp ASC
               LIMIT 1""",
            (interval, timestamp_str),
        )
        row_after = cursor.fetchone()

        # Get price just before the timestamp
        cursor.execute(
            """SELECT close FROM btc_prices
               WHERE interval = ? AND timestamp <= ?
               ORDER BY timestamp DESC
               LIMIT 1""",
            (interval, timestamp_str),
        )
        row_before = cursor.fetchone()

        if not row_before or not row_after:
            return None

        price_before = row_before["close"]
        price_after = row_after["close"]
        change_pct = (price_after - price_before) / price_before * 100

        return {
            "price_before": price_before,
            "price_after": price_after,
            "change_pct": change_pct,
        }
    finally:
        conn.close()


