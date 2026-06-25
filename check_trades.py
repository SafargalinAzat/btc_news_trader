#!/usr/bin/env python3
"""Fetch and analyze trade history from Binance Futures for a given date."""
import sys
from datetime import datetime, timezone

from config import BINANCE_API_KEY, BINANCE_API_SECRET
from binance_api import BinanceFuturesClient, BinanceFuturesError


def ms(dt_str: str) -> int:
    """Convert '2026-05-22' to milliseconds timestamp."""
    dt = datetime.strptime(dt_str, "%Y-%m-%d")
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def main():
    date_str = sys.argv[1] if len(sys.argv) > 1 else "2026-05-22"
    start_ms = ms(date_str)
    end_ms = start_ms + 86400000  + 60000  # +1 min buffer

    client = BinanceFuturesClient(BINANCE_API_KEY, BINANCE_API_SECRET, testnet=False)

    trades = client.get_user_trades("BTCUSDC", start_time=start_ms, limit=1000)

    print(f"=== USER TRADES from Binance Futures ({date_str}) ===")
    print(f"  Total fills: {len(trades)}")

    # Each trade fill has: price, qty, realizedPnl, commission, commissionAsset, side, time
    total_realized = 0.0
    total_commission = 0.0
    entry_fills = []   # trades with realizedPnl == 0 (opening)
    exit_fills = []    # trades with realizedPnl != 0 (closing)
    closing_groups = {}  # group closing fills by position cycle

    for t in trades:
        t_price = float(t["price"])
        t_qty = float(t["qty"])
        t_realized = float(t.get("realizedPnl", 0))
        t_commission = float(t["commission"])
        t_side = t["side"]
        t_time = datetime.fromtimestamp(t["time"] / 1000, tz=timezone.utc)

        total_realized += t_realized
        total_commission += t_commission

        if t_realized != 0:
            exit_fills.append(t)
        else:
            entry_fills.append(t)

    print(f"\n  Opening fills (BUY/SELL to enter): {len(entry_fills)}")
    print(f"  Closing fills (BUY/SELL with realized PnL): {len(exit_fills)}")
    print(f"\n  Total realized PnL: ${total_realized:.2f}")
    print(f"  Total commission: ${total_commission:.4f}")
    print(f"  Net PnL: ${total_realized - total_commission:.2f}")

    if exit_fills:
        print(f"\n--- CLOSING FILLS ---")
        for t in exit_fills:
            t_time = datetime.fromtimestamp(t["time"] / 1000, tz=timezone.utc)
            t_price = float(t["price"])
            t_qty = float(t["qty"])
            t_realized = float(t["realizedPnl"])
            t_commission = float(t["commission"])
            t_side = t["side"]
            print(f"  [{t_time.strftime('%H:%M:%S')}] {t_side:4} {t_qty:.6f} BTC @ ${t_price:.2f} "
                  f"realized=${t_realized:+.2f} comm=${t_commission:.4f}")

        # Group closing fills into position cycles
        print(f"\n--- POSITION CYCLES ---")
        cycle_entry = None
        cycle_exits = []
        for t in trades:
            if float(t.get("realizedPnl", 0)) == 0:
                if cycle_entry and cycle_exits:
                    # Calculate cycle PnL
                    exit_rp = sum(float(x["realizedPnl"]) for x in cycle_exits)
                    exit_comm = sum(float(x["commission"]) for x in cycle_exits)
                    entry_comm = float(cycle_entry["commission"])
                    total_cycle_pnl = exit_rp - exit_comm - entry_comm
                    net = exit_rp - exit_comm - entry_comm
                    entry_time = datetime.fromtimestamp(cycle_entry["time"] / 1000, tz=timezone.utc)
                    exit_time = datetime.fromtimestamp(cycle_exits[-1]["time"] / 1000, tz=timezone.utc)
                    duration = (exit_time - entry_time).total_seconds() / 60
                    avg_exit_price = sum(float(x["price"]) * abs(float(x["qty"])) for x in cycle_exits) / sum(abs(float(x["qty"])) for x in cycle_exits) if cycle_exits else 0
                    direction = "LONG" if cycle_entry["side"] == "BUY" else "SHORT"
                    price_change_pct = ((avg_exit_price - float(cycle_entry["price"])) / float(cycle_entry["price"])) * 100
                    if direction == "SHORT":
                        price_change_pct = -price_change_pct
                    print(f"  #{cycle_entry.get('orderId','?')}: {direction} "
                          f"entry=${float(cycle_entry['price']):.2f} "
                          f"exit_avg=${avg_exit_price:.2f} "
                          f"Δ={price_change_pct:+.4f}% "
                          f"net=${net:+.2f} "
                          f"({duration:.0f} min)")
                    cycle_exits = []
                cycle_entry = t
            else:
                cycle_exits.append(t)

        # Last cycle
        if cycle_entry and cycle_exits:
            exit_rp = sum(float(x["realizedPnl"]) for x in cycle_exits)
            exit_comm = sum(float(x["commission"]) for x in cycle_exits)
            entry_comm = float(cycle_entry["commission"])
            net = exit_rp - exit_comm - entry_comm
            entry_time = datetime.fromtimestamp(cycle_entry["time"] / 1000, tz=timezone.utc)
            exit_time = datetime.fromtimestamp(cycle_exits[-1]["time"] / 1000, tz=timezone.utc)
            duration = (exit_time - entry_time).total_seconds() / 60
            avg_exit_price = sum(float(x["price"]) * abs(float(x["qty"])) for x in cycle_exits) / sum(abs(float(x["qty"])) for x in cycle_exits) if cycle_exits else 0
            direction = "LONG" if cycle_entry["side"] == "BUY" else "SHORT"
            price_change_pct = ((avg_exit_price - float(cycle_entry["price"])) / float(cycle_entry["price"])) * 100
            if direction == "SHORT":
                price_change_pct = -price_change_pct
            print(f"  #{cycle_entry.get('orderId','?')}: {direction} "
                  f"entry=${float(cycle_entry['price']):.2f} "
                  f"exit_avg=${avg_exit_price:.2f} "
                  f"Δ={price_change_pct:+.4f}% "
                  f"net=${net:+.2f} "
                  f"({duration:.0f} min)")


if __name__ == "__main__":
    main()
