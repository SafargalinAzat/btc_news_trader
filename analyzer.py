"""Analysis module — simplified balance summary for the AI trader."""

from datetime import datetime, timezone


def print_balance_summary():
    """Compact balance + open position output for the loop."""
    from database import get_trade_stats
    from btc_price import fetch_current_price

    price = fetch_current_price()
    if price:
        print(f"\n  BTC: ${price:,.2f}")

    stats = get_trade_stats()
    if not stats or not stats["total_trades"]:
        print("  No trades yet.")
        return

    total = stats["total_trades"]
    opened = stats["open_trades"]
    closed = stats["closed_trades"]

    avg_lev = stats.get("avg_leverage") or 0

    print(f"  Balance: ${stats['total_pnl']:.2f} | "
          f"Win: {stats['win_rate']}% ({stats['winning_trades']}W/{stats['losing_trades']}L) | "
          f"Open: {opened} | Closed: {closed} | "
          f"Avg leverage: {avg_lev:.2f}x")
