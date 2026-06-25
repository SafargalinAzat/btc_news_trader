"""AI Trader — makes trading decisions using DeepSeek with full news context."""

import json
import time
import re
from datetime import datetime, timezone
from openai import OpenAI
from config import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL, AI_TRADER_PROMPT
from config import DEFAULT_TRADE_AMOUNT, TRADE_FEE_RATE, MAKER_FEE_RATE, STOP_LOSS_PCT, TAKE_PROFIT_PCT

_client = None


def _get_client():
    """Get or create the DeepSeek client."""
    global _client
    if _client is None:
        _client = OpenAI(
            api_key=DEEPSEEK_API_KEY,
            base_url=DEEPSEEK_BASE_URL,
        )
    return _client


# ── Context gathering ──────────────────────────────────────────────

def get_recent_news(hours=12, limit=50):
    """Get news from the last N hours from the database."""
    from database import get_connection
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT source, title, summary, category, fetched_at
            FROM news
            WHERE fetched_at >= datetime('now', ?)
            ORDER BY fetched_at DESC
            LIMIT ?
        """, (f'-{hours} hours', limit))
        return [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()


def _format_news(news_items):
    """Format news items as a compact block for the prompt."""
    if not news_items:
        return "  No recent news."
    lines = []
    for n in news_items:
        summary = (n['summary'] or '')[:200].replace('\n', ' ')
        title = (n['title'] or '')[:150].replace('\n', ' ')
        lines.append(f"  - [{n['source']}] {title}")
        if summary:
            lines.append(f"    {summary}")
    return '\n'.join(lines)


def get_ai_context(trader):
    """Gather full context for the AI decision."""
    # BTC price
    try:
        btc_price = trader.client.get_mark_price()
    except Exception:
        btc_price = 0

    # Balance
    try:
        balance = trader.get_balance()
    except Exception:
        balance = 0

    # Position from exchange
    position = None
    try:
        pos_info = trader.client.get_position()
        if pos_info and float(pos_info.get("positionAmt", 0)) != 0:
            pos_amt = float(pos_info["positionAmt"])
            position = {
                "direction": "long" if pos_amt > 0 else "short",
                "size_btc": abs(pos_amt),
                "entry_price": float(pos_info.get("entryPrice", 0)),
                "mark_price": float(pos_info.get("markPrice", btc_price)),
                "unrealized_pnl": float(pos_info.get("unrealizedProfit", 0)),
            }
    except Exception:
        pass

    # Recent closed trades (performance context)
    from database import get_connection
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT direction, pnl, pnl_percent, exit_reason, exit_time
            FROM trades
            WHERE status = 'closed' AND exit_time IS NOT NULL
            ORDER BY exit_time DESC
            LIMIT 10
        """)
        recent_trades = [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()

    # News
    news = get_recent_news(hours=12)

    return {
        "btc_price": btc_price,
        "balance": balance,
        "position": position,
        "recent_trades": recent_trades,
        "news": news,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def build_trader_prompt(ctx):
    """Build the DeepSeek prompt from context."""
    news_text = _format_news(ctx["news"])

    if ctx["position"]:
        p = ctx["position"]
        pos_text = (
            f"  Direction: {p['direction'].upper()}\n"
            f"  Size: {p['size_btc']:.6f} BTC\n"
            f"  Entry: ${p['entry_price']:.2f}\n"
            f"  Current: ${p['mark_price']:.2f}\n"
            f"  Unrealized PnL: ${p['unrealized_pnl']:.2f}"
        )
    else:
        pos_text = "  No open position (FLAT)"

    if ctx["recent_trades"]:
        rows = []
        for t in ctx["recent_trades"]:
            ts = (t.get('exit_time') or '')[:19] if t.get('exit_time') else ''
            rows.append(
                f"  {t['direction'].upper()} | "
                f"PnL: ${t['pnl']:.2f} ({t['pnl_percent']:.2f}%) | "
                f"{t['exit_reason']} | {ts}"
            )
        trades_text = '\n'.join(rows)
    else:
        trades_text = "  No closed trades yet."

    return AI_TRADER_PROMPT.format(
        timestamp=ctx["timestamp"],
        btc_price=ctx["btc_price"],
        balance=ctx["balance"],
        position_text=pos_text,
        recent_trades_text=trades_text,
        news_text=news_text,
    )


def get_ai_decision(ctx):
    """Send the context prompt to DeepSeek and return parsed decision dict."""
    prompt = build_trader_prompt(ctx)
    client = _get_client()

    try:
        resp = client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "You are an aggressive BTCUSDC futures trader. "
                               "Always respond with valid JSON only, no markdown formatting.",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            max_tokens=600,
            timeout=30,
        )

        content = resp.choices[0].message.content.strip()
        # Strip possible markdown code fences
        content = re.sub(r"^```(?:json)?\s*", "", content, flags=re.IGNORECASE)
        content = re.sub(r"\s*```$", "", content)
        content = content.strip()

        decision = json.loads(content)

        # Validate required fields
        required = ["action", "direction"]
        for field in required:
            if field not in decision:
                print(f"  [AI] Missing field '{field}' in response: {content[:200]}")
                return None

        action = decision.get("action", "hold")
        if action not in ("hold", "close", "open_long", "open_short"):
            print(f"  [AI] Invalid action '{action}', using hold")
            decision["action"] = "hold"

        # Normalise numeric fields
        decision["position_size_pct"] = max(1, min(80, float(decision.get("position_size_pct", 10))))
        decision["leverage"] = max(2, min(100, int(decision.get("leverage", 2))))
        decision["sl_pct"] = abs(float(decision.get("sl_pct", STOP_LOSS_PCT)))
        decision["tp_pct"] = abs(float(decision.get("tp_pct", TAKE_PROFIT_PCT)))

        if decision["sl_pct"] < 0.1:
            decision["sl_pct"] = 0.1
        if decision["tp_pct"] < 0.2:
            decision["tp_pct"] = 0.2

        return decision

    except json.JSONDecodeError as e:
        print(f"  [AI] Failed to parse JSON response: {e}")
        if "content" in locals():
            print(f"  Raw: {content[:300]}")
        return None
    except Exception as e:
        print(f"  [AI] API call failed: {e}")
        return None


# ── Execution ──────────────────────────────────────────────────────

def _calc_qty(trader, btc_price, balance, position_size_pct, leverage):
    """Calculate properly rounded BTC quantity from balance percentage + leverage."""
    max_position_usdt = min(balance * position_size_pct / 100, DEFAULT_TRADE_AMOUNT)
    raw_qty = (max_position_usdt / btc_price) * max(leverage, 1)
    # Round to LOT_SIZE step
    try:
        info = trader.client.get_lot_size()
        step = info["stepSize"]
    except Exception:
        step = 0.001
    if step >= 1:
        qty = int(raw_qty)
    else:
        prec = len(str(step).split(".")[1]) if "." in str(step) else 8
        qty = int(raw_qty / step) * step
        qty = round(qty, prec)
    return qty


def _place_taker_sl_tp(trader, direction, entry_price, qty, sl_pct, tp_pct):
    """Place STOP_MARKET / TAKE_PROFIT_MARKET for a taker-mode trade."""
    close_side = "SELL" if direction == "long" else "BUY"
    algo_sl_id = algo_tp_id = None

    if sl_pct:
        sl_price = entry_price * (1 - sl_pct / 100) if direction == "long" \
                   else entry_price * (1 + sl_pct / 100)
        try:
            resp = trader.client.place_stop_loss(close_side, round(sl_price, 1))
            algo_sl_id = resp.get("algoId")
            print(f"    SL (taker) placed at ${sl_price:.2f} ({sl_pct:.1f}%)")
        except Exception as e:
            print(f"    [WARN] SL placement failed: {e}")

    if tp_pct and qty > 0:
        tp_price = entry_price * (1 + tp_pct / 100) if direction == "long" \
                   else entry_price * (1 - tp_pct / 100)
        try:
            resp = trader.client.place_take_profit(close_side, round(tp_price, 1),
                                                   quantity=trader._round_qty(qty))
            algo_tp_id = resp.get("algoId")
            print(f"    TP (taker) placed at ${tp_price:.2f} ({tp_pct:.1f}%)")
        except Exception as e:
            print(f"    [WARN] TP placement failed: {e}")

    return algo_sl_id, algo_tp_id


def execute_ai_decision(decision, trader, maker=False):
    """Execute the AI decision on Binance.

    Returns dict with keys: action, trade_id, entry_price, filled_qty, msg
    """
    from database import save_trade

    action = decision["action"]
    btc_price = trader.client.get_mark_price()
    balance = trader.get_balance()

    # Get current position
    try:
        pos_info = trader.client.get_position()
        pos_amt = float(pos_info.get("positionAmt", 0)) if pos_info else 0
    except Exception:
        pos_amt = 0

    current_dir = "long" if pos_amt > 0 else "short" if pos_amt < 0 else None

    print(f"  AI decision: {action.upper()} "
          f"(size: {decision['position_size_pct']}%, lev: {decision['leverage']}x, "
          f"SL: {decision['sl_pct']}%, TP: {decision['tp_pct']}%)")
    print(f"  Reasoning: {decision.get('reasoning', '')[:200]}")
    print(f"  Current position: {'FLAT' if current_dir is None else current_dir.upper() + f' ({abs(pos_amt):.6f} BTC)'}")

    # ── Hold ─────────────────────────────────────────────────────
    if action == "hold":
        return {"action": "hold", "msg": "AI decided to hold"}

    # ── Close ────────────────────────────────────────────────────
    if action == "close":
        if current_dir is None:
            return {"action": "hold", "msg": "Already flat, nothing to close"}
        close_side = "SELL" if current_dir == "long" else "BUY"
        if maker:
            # GTX close with reduce_only
            book = trader.client.get_order_book(5)
            best_bid = float(book["bids"][0][0]) if book.get("bids") else 0
            best_ask = float(book["asks"][0][0]) if book.get("asks") else 0
            tick_size = trader._get_tick_size()
            if close_side == "SELL":
                maker_price = min(best_bid + tick_size, best_ask - tick_size)
            else:
                maker_price = max(best_ask - tick_size, best_bid + tick_size)
            maker_price = trader._round_price(maker_price)
            trader.client.open_position_maker(
                close_side, trader._round_qty(abs(pos_amt)), maker_price, reduce_only=True
            )
            print(f"  GTX close {close_side} {abs(pos_amt):.6f} BTC @ ${maker_price:.2f}")
        else:
            trader.client.close_position_by_market(close_side)
            print(f"  Market close {close_side} {abs(pos_amt):.6f} BTC")
        return {"action": "close", "msg": f"Closed {current_dir} position"}

    # ── Open ─────────────────────────────────────────────────────
    # Determine target direction from action
    target_dir = "long" if action == "open_long" else "short"

    # Already in the right direction — hold
    if current_dir == target_dir:
        return {"action": "hold", "msg": f"Already {target_dir.upper()}, no change needed"}

    # Need to close opposite direction first
    if current_dir is not None and current_dir != target_dir:
        close_side = "SELL" if current_dir == "long" else "BUY"
        if maker:
            # GTX close — next cycle will detect flat and open new
            book = trader.client.get_order_book(5)
            best_bid = float(book["bids"][0][0]) if book.get("bids") else 0
            best_ask = float(book["asks"][0][0]) if book.get("asks") else 0
            tick_size = trader._get_tick_size()
            if close_side == "SELL":
                maker_price = min(best_bid + tick_size, best_ask - tick_size)
            else:
                maker_price = max(best_ask - tick_size, best_bid + tick_size)
            maker_price = trader._round_price(maker_price)
            trader.client.open_position_maker(
                close_side, trader._round_qty(abs(pos_amt)), maker_price, reduce_only=True
            )
            print(f"  Need to flip: GTX close {close_side} first, "
                  f"next cycle will open {target_dir.upper()}")
            return {"action": "close_first",
                    "msg": f"Placed GTX close for {current_dir}, will open {target_dir} next cycle"}
        else:
            # Taker — close and re-open in one cycle
            trader.client.close_position_by_market(close_side)
            print(f"  Flipped: closed {current_dir.upper()} by market")
            # Position is now flat, continue to open below
            current_dir = None
            time.sleep(1)  # brief pause for order book to settle

    # ── Open new position (flat or just closed taker flip) ───────
    if current_dir is None:
        qty = _calc_qty(trader, btc_price, balance,
                        decision["position_size_pct"], decision["leverage"])
        if qty <= 0:
            return {"action": "error", "msg": f"Calculated qty <= 0 ({qty})"}

        side = "BUY" if target_dir == "long" else "SELL"
        notional = qty * btc_price
        amount_for_db = notional / max(decision["leverage"], 1)

        if maker:
            # Use RealTrader.open_trade for the GTX retry loop
            try:
                result = trader.open_trade(
                    prediction_id=None,
                    direction=target_dir,
                    quantity=qty,
                    sl_pct=decision["sl_pct"],
                    tp_pct=decision["tp_pct"],
                    leverage=decision["leverage"],
                )
                # Hard SL is handled inside open_trade when sl_hard_pct > 0
                return {
                    "action": "open",
                    "trade_id": result["trade_id"],
                    "entry_price": result["entry_price"],
                    "filled_qty": result["filled_qty"],
                    "msg": f"Opened {target_dir.upper()} {result['filled_qty']:.6f} BTC @ ${result['entry_price']:.0f}",
                }
            except Exception as e:
                print(f"  [ERROR] Maker open failed: {e}")
                return {"action": "error", "msg": f"Maker open failed: {e}"}
        else:
            # Taker open
            from binance_api import BinanceFuturesError
            try:
                trader.client.set_leverage(int(decision["leverage"]))
            except Exception:
                pass
            try:
                trader.client.set_margin_type("ISOLATED")
            except Exception:
                pass
            try:
                resp = trader.client.open_position(side, qty, int(decision["leverage"]))
                entry_price = float(resp.get("avgPrice", 0))
                filled_qty = float(resp.get("executedQty", 0))
            except Exception as e:
                print(f"  [ERROR] Taker open failed: {e}")
                return {"action": "error", "msg": f"Taker open failed: {e}"}

            if entry_price == 0 or filled_qty <= 0:
                return {"action": "error", "msg": "Trade opened but got 0 fill"}

            # Place SL/TP
            algo_sl_id, algo_tp_id = _place_taker_sl_tp(
                trader, target_dir, entry_price, filled_qty,
                decision["sl_pct"], decision["tp_pct"],
            )

            # Save to DB
            trade_id = save_trade(
                prediction_id=None,
                direction=target_dir,
                entry_price=entry_price,
                amount=amount_for_db,
                leverage=decision["leverage"],
                fee_rate=TRADE_FEE_RATE,
                stop_loss_pct=decision["sl_pct"],
                take_profit_pct=decision["tp_pct"],
                algo_sl_id=algo_sl_id,
                algo_tp_id=algo_tp_id,
            )
            print(f"  Trade #{trade_id} opened: {target_dir.upper()} {filled_qty:.6f} BTC @ ${entry_price:.0f}")
            return {
                "action": "open",
                "trade_id": trade_id,
                "entry_price": entry_price,
                "filled_qty": filled_qty,
                "msg": f"Opened {target_dir.upper()} {filled_qty:.6f} BTC @ ${entry_price:.0f}",
            }

    return {"action": "hold", "msg": "No action taken (unhandled case)"}


# ── Main cycle ────────────────────────────────────────────────────

def ai_trading_cycle(maker=False, testnet=False, sl_hard_pct=0, min_balance=10):
    """Run a single AI trading cycle.

    1. Create RealTrader
    2. Sync any positions closed on exchange (cleanup thread may have closed them)
    3. Flush hanging triggered limit orders (maker only)
    4. Gather context (balance, position, news, price)
    5. Ask DeepSeek for decision
    6. Execute decision
    7. Return result dict
    """
    from trading_simulator import RealTrader
    from config import DEFAULT_LEVERAGE, STOP_LOSS_PCT, TAKE_PROFIT_PCT

    network = "TESTNET" if testnet else "MAINNET"
    fee_label = f"maker ({MAKER_FEE_RATE*100:.2f}%)" if maker else f"taker ({TRADE_FEE_RATE*100:.2f}%)"
    print(f"  {network} | Fee mode: {fee_label}")

    trader = RealTrader(
        leverage=DEFAULT_LEVERAGE,
        stop_loss_pct=STOP_LOSS_PCT,
        take_profit_pct=TAKE_PROFIT_PCT,
        maker=maker,
        testnet=testnet,
        sl_hard_pct=sl_hard_pct,
    )

    # 1. Sync positions closed on exchange (SL/TP triggered between cycles)
    sync_closed = trader.sync_sl_tp_closed()
    if sync_closed:
        print(f"  Synced {sync_closed} trade(s) closed on exchange")

    # 2. Flush hanging triggered limit orders (maker mode)
    if maker:
        trader.flush_triggered_orders()

    # 3. Check balance
    try:
        balance = trader.get_balance()
    except Exception as e:
        print(f"  [ERROR] Balance check failed: {e}")
        balance = 0
    print(f"  Balance: ${balance:.2f}")

    if balance < min_balance:
        print(f"  [SKIP] Balance too low (< ${min_balance})")
        return {"action": "skip", "reason": f"balance < ${min_balance}"}

    # 4. Recent-close guard: if a trade was closed in the last 15 s,
    #    skip this cycle to let the new state settle.
    from database import get_connection
    conn = get_connection()
    try:
        recent = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE status = 'closed' "
            "AND exit_time > datetime('now', '-15 seconds')"
        ).fetchone()[0]
    finally:
        conn.close()
    if recent > 0:
        print(f"  [SKIP] {recent} trade(s) closed <15s ago, waiting for state to settle")
        return {"action": "skip", "reason": f"{recent} trade(s) closed <15s ago"}

    # 5. Gather context and ask AI
    print("  Gathering context for AI...")
    ctx = get_ai_context(trader)
    pos_str = 'FLAT'
    if ctx['position']:
        d = ctx['position']['direction'].upper()
        s = ctx['position']['size_btc']
        pos_str = f'{d} ({s:.6f} BTC)'
    print(f"  BTC: ${ctx['btc_price']:.2f} | Position: {pos_str} | News: {len(ctx['news'])} articles")

    print("  Asking DeepSeek for decision...")
    decision = get_ai_decision(ctx)
    if decision is None:
        print("  [ERROR] No valid decision from AI")
        return {"action": "error", "reason": "AI returned no valid decision"}

    # 6. Execute
    result = execute_ai_decision(decision, trader, maker=maker)
    print(f"  Result: {result.get('msg', 'OK')}")
    return result
