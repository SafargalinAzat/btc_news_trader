#!/usr/bin/env python3
"""
BTC News AI Trader
~~~~~~~~~~~~~~~~~~
An AI-powered BTCUSDC futures trader that uses news context (last 12h) to
decide whether to hold, close, or open positions. Each cycle asks DeepSeek
for a decision based on current position, balance, recent PnL, and news.
"""

import argparse
import time
import sys
from datetime import datetime, timezone

from config import DEFAULT_LOOP_INTERVAL_MINUTES
from database import init_db


def cmd_init():
    """Initialize the database."""
    init_db()
    print("[OK] Database initialized.")


def cmd_fetch_news(max_per_source=10):
    """Fetch latest news from all sources."""
    from news_fetcher import fetch_and_store_news
    print(f"[*] Fetching news (max {max_per_source} per source)...")
    new_ids = fetch_and_store_news(max_per_source=max_per_source)
    print(f"[OK] Stored {len(new_ids)} new articles.")


def cmd_balance():
    """Show current balance, position, and BTC price."""
    from trading_simulator import RealTrader
    from config import DEFAULT_LEVERAGE, STOP_LOSS_PCT, TAKE_PROFIT_PCT, BINANCE_API_KEY, BINANCE_API_SECRET

    if not BINANCE_API_KEY or not BINANCE_API_SECRET:
        print("  Binance API keys not configured.")
        return

    trader = RealTrader(
        leverage=DEFAULT_LEVERAGE,
        stop_loss_pct=STOP_LOSS_PCT,
        take_profit_pct=TAKE_PROFIT_PCT,
        maker=False, testnet=False,
    )

    try:
        price = trader.client.get_mark_price()
        print(f"  BTC: ${price:,.2f}")
    except Exception as e:
        print(f"  Price error: {e}")

    try:
        balance = trader.get_balance()
        print(f"  Balance: ${balance:.2f}")
    except Exception as e:
        print(f"  Balance error: {e}")

    try:
        pos = trader.client.get_position()
        if pos and float(pos.get("positionAmt", 0)) != 0:
            amt = float(pos["positionAmt"])
            direction = "LONG" if amt > 0 else "SHORT"
            entry = float(pos.get("entryPrice", 0))
            mark = float(pos.get("markPrice", 0))
            upnl = float(pos.get("unrealizedProfit", 0))
            print(f"  Position: {direction} {abs(amt):.6f} BTC")
            print(f"  Entry: ${entry:.2f} | Mark: ${mark:.2f} | uPnL: ${upnl:.2f}")
        else:
            print(f"  Position: FLAT")
    except Exception as e:
        print(f"  Position error: {e}")


def cmd_ai_trade(real=False, maker=False, testnet=False, sl_hard_pct=0, min_balance=10):
    """Run a single AI trading cycle."""
    from ai_trader import ai_trading_cycle

    result = ai_trading_cycle(
        maker=maker,
        testnet=testnet,
        sl_hard_pct=sl_hard_pct,
        min_balance=min_balance,
    )
    return result


def cmd_inject_news(title: str, summary: str, source: str = "Test", category: str = "test"):
    """Inject a synthetic news article for testing."""
    from database import save_news
    from datetime import datetime, timezone

    url = f"injected://{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}"
    published = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    news_id, is_new = save_news(
        source=source,
        title=title,
        summary=summary,
        url=url,
        category=category,
        published_at=published,
    )
    if news_id and is_new:
        print(f"[OK] Injected news #{news_id}: \"{title}\"")
        print(f"       It will be picked up by the next AI trading cycle.")
    else:
        print("[!] Duplicate or failed to inject (already exists).")


def cmd_ai_loop(interval_minutes=None, real=False, maker=False, testnet=False,
                sl_hard_pct=0, min_balance=10):
    """Continuous AI trading loop.

    Every `interval_minutes` minutes:
    1. Fetch news from RSS
    2. Run AI trading cycle (context → decision → execute)
    """
    if interval_minutes is None:
        interval_minutes = DEFAULT_LOOP_INTERVAL_MINUTES

    mode = "REAL" if real else "PAPER"
    network = " TESTNET" if testnet else ""
    maker_label = "MAKER " if maker else ""
    hard_label = f" SL_HARD:{sl_hard_pct}%" if sl_hard_pct else ""
    print(f"[*] Starting AI {mode}{network} loop (interval: {interval_minutes}min, "
          f"{maker_label}{hard_label}, min-balance: ${min_balance})")
    print("  Press Ctrl+C to stop.\n")

    # Start cleanup thread (1s interval for real mode)
    if real and maker:
        from trading_simulator import run_cleanup_loop
        import threading
        cleanup_thread = threading.Thread(
            target=run_cleanup_loop,
            args=(1, maker, testnet, sl_hard_pct),
            daemon=True,
        )
        cleanup_thread.start()
        print("  [CLEANUP] Thread started\n")

    cycle = 0
    while True:
        cycle += 1
        print(f"\n{'='*55}")
        print(f"  CYCLE #{cycle} — {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC")
        print(f"{'='*55}")

        # Step 1: Fetch news
        print("[1/2] Fetching news...")
        from news_fetcher import fetch_and_store_news
        new_ids = fetch_and_store_news(max_per_source=5)
        print(f"  New articles: {len(new_ids)}")

        # Step 2: Run AI trading cycle
        print("[2/2] AI trading decision...")
        from ai_trader import ai_trading_cycle
        result = ai_trading_cycle(
            maker=maker,
            testnet=testnet,
            sl_hard_pct=sl_hard_pct,
            min_balance=min_balance,
        )
        action = result.get("action", "?")
        msg = result.get("msg", result.get("reason", ""))
        print(f"  AI: {action.upper()} — {msg[:100]}")

        # Balance summary
        from analyzer import print_balance_summary
        print_balance_summary()

        print(f"\n[*] Sleeping {interval_minutes} minutes...")
        try:
            time.sleep(interval_minutes * 60)
        except KeyboardInterrupt:
            print("\n[*] Loop stopped by user.")
            break


def main():
    parser = argparse.ArgumentParser(
        description="BTC News AI Trader — trade BTCUSDC futures with news-aware AI decisions",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py init                    # Initialize database
  python main.py fetch-news              # Fetch latest news
  python main.py inject-news --title "BTC rally"  # Inject test news
  python main.py ai-trade --testnet      # Single AI trading cycle on testnet
  python main.py ai-loop --testnet --interval 1   # Continuous AI loop every 1 min
  python main.py ai-loop --real --maker --sl-hard 0.4  # Live maker mode
  python main.py balance                 # Show balance and position
        """,
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # init
    subparsers.add_parser("init", help="Initialize the database")

    # fetch-news
    parser_news = subparsers.add_parser("fetch-news", help="Fetch latest news from RSS sources")
    parser_news.add_argument("--max", type=int, default=10, help="Max articles per source")

    # balance
    subparsers.add_parser("balance", help="Show current balance, position and BTC price")

    # ai-trade
    parser_trade = subparsers.add_parser("ai-trade", help="Run a single AI trading cycle")
    parser_trade.add_argument("--real", action="store_true", help="Execute on Binance Futures (real trading)")
    parser_trade.add_argument("--maker", action="store_true", help="Use post-only limit orders for maker fee")
    parser_trade.add_argument("--testnet", action="store_true", help="Use Binance Futures testnet")
    parser_trade.add_argument("--sl-hard", type=float, default=0, help="Hard STOP_MARKET safety net %% (maker mode, default: 0 disabled)")
    parser_trade.add_argument("--min-balance", type=float, default=10, help="Min USDC balance to allow trading (default: 10)")

    # ai-loop
    parser_loop = subparsers.add_parser("ai-loop", help="Continuous AI trading loop")
    parser_loop.add_argument("--interval", type=int, default=DEFAULT_LOOP_INTERVAL_MINUTES,
                             help=f"Loop interval in minutes (default: {DEFAULT_LOOP_INTERVAL_MINUTES})")
    parser_loop.add_argument("--real", action="store_true", help="Execute on Binance Futures (real trading)")
    parser_loop.add_argument("--maker", action="store_true", help="Use post-only limit orders for maker fee")
    parser_loop.add_argument("--testnet", action="store_true", help="Use Binance Futures testnet")
    parser_loop.add_argument("--sl-hard", type=float, default=0, help="Hard STOP_MARKET safety net %% (maker mode, default: 0 disabled)")
    parser_loop.add_argument("--min-balance", type=float, default=10, help="Min USDC balance to allow trading (default: 10)")

    # inject-news
    parser_inject = subparsers.add_parser("inject-news", help="Inject a synthetic news article for testing")
    parser_inject.add_argument("--title", type=str, required=True, help="News title")
    parser_inject.add_argument("--summary", type=str, default="", help="News summary/body")
    parser_inject.add_argument("--source", type=str, default="Test", help="Source name (default: Test)")
    parser_inject.add_argument("--category", type=str, default="test", help="Category (default: test)")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return

    # Initialize DB for all commands except init
    if args.command != "init":
        init_db()

    try:
        if args.command == "init":
            cmd_init()
        elif args.command == "fetch-news":
            cmd_fetch_news(max_per_source=args.max)
        elif args.command == "balance":
            cmd_balance()
        elif args.command == "ai-trade":
            cmd_ai_trade(
                real=args.real,
                maker=args.maker,
                testnet=args.testnet,
                sl_hard_pct=args.sl_hard,
                min_balance=args.min_balance,
            )
        elif args.command == "ai-loop":
            cmd_ai_loop(
                interval_minutes=args.interval,
                real=args.real,
                maker=args.maker,
                testnet=args.testnet,
                sl_hard_pct=args.sl_hard,
                min_balance=args.min_balance,
            )
        elif args.command == "inject-news":
            cmd_inject_news(
                title=args.title,
                summary=args.summary,
                source=args.source,
                category=args.category,
            )
        else:
            print(f"[ERROR] Unknown command: {args.command}")
    except KeyboardInterrupt:
        print("\n[!] Interrupted by user.")
    except Exception as e:
        print(f"\n[ERROR] {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
