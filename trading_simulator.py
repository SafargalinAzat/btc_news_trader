"""Trading simulator for backtesting news-based BTC trading strategies."""

import threading
import time
from datetime import datetime, timezone
from config import DEFAULT_TRADE_AMOUNT, DEFAULT_LEVERAGE, TRADE_FEE_RATE, MAKER_FEE_RATE, MAX_LEVERAGE
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from config import BINANCE_API_KEY, BINANCE_API_SECRET

# Lock for cross-thread order placement coordination
# Prevents duplicate close orders when cleanup thread and main cycle race
_place_order_lock = threading.Lock()


class RealTrader:
    """Real trading via Binance Futures API.

    In maker mode: entry via GTX limit orders (retry until filled),
    SL/TP via STOP_LIMIT/TAKE_PROFIT_LIMIT (maker when triggered).
    In taker mode: entry by market, SL/TP via STOP_MARKET/TAKE_PROFIT_MARKET.
    Tracks everything in local DB for reporting.
    """

    def __init__(self, leverage=1.0, stop_loss_pct=None, take_profit_pct=None,
                 maker=False, testnet=False, sl_hard_pct=0):
        from binance_api import BinanceFuturesClient

        if not BINANCE_API_KEY or not BINANCE_API_SECRET:
            raise RuntimeError(
                "BINANCE_API_KEY and BINANCE_API_SECRET must be set in config.py"
            )

        self.client = BinanceFuturesClient(BINANCE_API_KEY, BINANCE_API_SECRET, testnet)

        if stop_loss_pct is None:
            stop_loss_pct = STOP_LOSS_PCT
        if take_profit_pct is None:
            take_profit_pct = TAKE_PROFIT_PCT

        self.leverage = max(1.0, min(leverage, MAX_LEVERAGE))
        self.sl_pct = stop_loss_pct
        self.tp_pct = take_profit_pct
        self.sl_hard_pct = abs(sl_hard_pct) if sl_hard_pct else 0
        self.maker = maker
        self.fee_rate = MAKER_FEE_RATE if maker else TRADE_FEE_RATE

        # Cache LOT_SIZE for quantity rounding
        self._lot_size = None

    def _get_lot_step(self) -> float:
        """Get LOT_SIZE stepSize for BTCUSDC."""
        if self._lot_size is None:
            raw = self.client.get_lot_size()
            raw["tickSize"] = 0.1  # default, overwritten below if found
            try:
                info = self.client.get_exchange_info()
                for sym in info.get("symbols", []):
                    if sym.get("symbol") == "BTCUSDC":
                        for f in sym.get("filters", []):
                            if f.get("filterType") == "PRICE_FILTER":
                                raw["tickSize"] = float(f["tickSize"])
            except Exception:
                pass
            self._lot_size = raw
        return self._lot_size["stepSize"]

    def _round_qty(self, qty: float) -> float:
        """Round quantity to LOT_SIZE stepSize precision."""
        step = self._get_lot_step()
        prec = 0
        if step < 1:
            prec = len(str(step).split(".")[1]) if "." in str(step) else 8
        return round(qty, prec)

    def _round_price(self, price: float) -> float:
        """Round price to tickSize precision (PRICE_FILTER)."""
        step = self._lot_size.get("tickSize", 0.1) if self._lot_size else 0.1
        prec = 0
        if step < 1:
            prec = len(str(step).split(".")[1]) if "." in str(step) else 1
        return round(price, prec)

    def _get_tick_size(self) -> float:
        """Get PRICE_FILTER tickSize for BTCUSDC."""
        if self._lot_size is None:
            self._get_lot_step()  # ensures _lot_size is populated
        return self._lot_size.get("tickSize", 0.1) if self._lot_size else 0.1

    def get_balance(self) -> float:
        """Get available USDC balance on Binance futures."""
        return self.client.get_balance()

    def _side_for_direction(self, direction: str) -> str:
        """Map 'long'/'short' to Binance order side."""
        return "BUY" if direction == "long" else "SELL"

    def _close_side_for_direction(self, direction: str) -> str:
        """Map position direction to closing side."""
        return "SELL" if direction == "long" else "BUY"

    def open_trade(self, prediction_id: int, direction: str, quantity: float,
                    sl_pct: float | None = None, tp_pct: float | None = None,
                    leverage: int | None = None) -> dict:
        """Open a position on Binance and save to local DB.

        Args:
            prediction_id: DB prediction ID
            direction: "long" or "short"
            quantity: amount in BTC (e.g. 0.001)
            sl_pct: stop-loss % override (fallback to self.sl_pct)
            tp_pct: take-profit % override (fallback to self.tp_pct)
            leverage: leverage override (fallback to self.leverage)

        Returns:
            dict with trade info or raises on error
        """
        from database import save_trade
        from binance_api import BinanceFuturesError

        # Resolve SL/TP and leverage — AI values take precedence
        use_sl_pct = sl_pct if sl_pct is not None else self.sl_pct
        use_tp_pct = tp_pct if tp_pct is not None else self.tp_pct
        use_leverage = leverage if leverage is not None else int(self.leverage)

        side = self._side_for_direction(direction)
        qty = self._round_qty(quantity)

        # Set leverage and margin type before opening
        try:
            self.client.set_leverage(use_leverage)
        except Exception as e:
            raise BinanceFuturesError(f"Failed to set leverage: {e}")
        try:
            self.client.set_margin_type("ISOLATED")
        except Exception as e:
            print(f"  [WARN] Failed to set margin type: {e}")

        entry_price = 0
        filled_qty = 0

        if self.maker:
            # Retry GTX limit orders until filled — never fallback to market
            tick_size = self._get_tick_size()
            max_attempts = 30  # ~2 minutes at ~4s per attempt
            for attempt in range(max_attempts):
                try:
                    book = self.client.get_order_book(5)
                    best_bid = float(book["bids"][0][0]) if book.get("bids") else 0
                    best_ask = float(book["asks"][0][0]) if book.get("asks") else 0
                    if best_bid <= 0 or best_ask <= 0 or best_bid >= best_ask:
                        time.sleep(1)
                        continue

                    if side == "BUY":
                        # Start at best_bid, move toward best_ask
                        maker_price = min(best_bid + attempt * tick_size, best_ask - tick_size)
                    else:
                        # Start at best_ask, move toward best_bid
                        maker_price = max(best_ask - attempt * tick_size, best_bid + tick_size)

                    maker_price = self._round_price(maker_price)
                    maker_resp = self.client.open_position_maker(side, qty, maker_price)
                    order_id = maker_resp.get("orderId", 0)

                    time.sleep(3)

                    status_resp = self.client.get_order_status(order_id)
                    exec_qty = float(status_resp.get("executedQty", 0))
                    if exec_qty > 0:
                        entry_price = float(status_resp.get("avgPrice", 0))
                        filled_qty = exec_qty
                        print(f"    Maker entry filled at ${entry_price:.2f} (attempt {attempt + 1})")
                        break
                    else:
                        # Cancel and retry more aggressively
                        try:
                            self.client.cancel_order(order_id)
                        except Exception:
                            # Cancel failed — order likely filled just after the
                            # status check above. Re-check to detect late fill.
                            # Otherwise the retry loop could place additional
                            # GTX orders that also fill — causing a double/triple
                            # position (each missed fill leaves a filled entry).
                            try:
                                late = self.client.get_order_status(order_id)
                                if float(late.get("executedQty", 0)) > 0:
                                    entry_price = float(late.get("avgPrice", 0))
                                    filled_qty = float(late.get("executedQty", 0))
                                    print(f"    Maker entry filled (late)"
                                          f" at ${entry_price:.2f} (attempt {attempt + 1})")
                                    break
                            except Exception:
                                pass
                            # Still not filled — cancel failed for another
                            # reason (e.g. network blip). Wait before retry.
                            time.sleep(1)
                except Exception as e:
                    print(f"    Maker attempt {attempt + 1} failed: {e}")
                    time.sleep(1)

            if entry_price == 0:
                raise BinanceFuturesError(
                    f"Could not fill maker order after {max_attempts} attempts"
                )
        else:
            # Market order (taker)
            resp = self.client.open_position(side, qty, use_leverage)
            entry_price = float(resp.get("avgPrice", 0))
            filled_qty = float(resp.get("executedQty", 0))

        # Set SL/TP — in maker mode, monitor_sl_tp in cleanup thread handles this.
        # In taker mode, use Binance algo orders (STOP_MARKET/TAKE_PROFIT_MARKET).
        close_side = self._close_side_for_direction(direction)
        algo_sl_id = None
        algo_tp_id = None

        if not self.maker:
            if use_sl_pct:
                sl_price = entry_price * (1 - abs(use_sl_pct) / 100) if direction == "long" \
                    else entry_price * (1 + abs(use_sl_pct) / 100)
                try:
                    resp = self.client.place_stop_loss(close_side, round(sl_price, 1))
                    algo_sl_id = resp.get("algoId")
                except Exception as e:
                    print(f"  [WARN] SL placement failed: {e}")

            if use_tp_pct and filled_qty > 0:
                tp_price = entry_price * (1 + abs(use_tp_pct) / 100) if direction == "long" \
                    else entry_price * (1 - abs(use_tp_pct) / 100)
                try:
                    resp = self.client.place_take_profit(close_side, round(tp_price, 1),
                                                         quantity=self._round_qty(filled_qty))
                    algo_tp_id = resp.get("algoId")
                except Exception as e:
                    print(f"  [WARN] TP placement failed: {e}")

        # In maker mode: optionally place a hard STOP_MARKET at a wider level as
        # a safety net. The maker GTX close order (placed by cleanupt thread when
        # price hits sl_pct) may not fill in fast moves, so this catches it.
        algo_sl_hard_id = None
        if self.maker and self.sl_hard_pct > 0:
            sl_hard_price = entry_price * (1 - self.sl_hard_pct / 100) if direction == "long" \
                else entry_price * (1 + self.sl_hard_pct / 100)
            try:
                resp = self.client.place_stop_loss(close_side, round(sl_hard_price, 1))
                algo_sl_hard_id = resp.get("algoId")
                print(f"    Hard SL placed at ${sl_hard_price:.2f} ({self.sl_hard_pct}%) "
                      f"algo #{algo_sl_hard_id}")
            except Exception as e:
                print(f"  [WARN] Hard SL placement failed: {e}")

        # Save to local DB
        trade_id = save_trade(
            prediction_id=prediction_id,
            direction=direction,
            entry_price=entry_price,
            amount=DEFAULT_TRADE_AMOUNT,
            leverage=use_leverage,
            fee_rate=self.fee_rate,
            stop_loss_pct=use_sl_pct,
            take_profit_pct=use_tp_pct,
            algo_sl_id=algo_sl_id,
            algo_tp_id=algo_tp_id,
            algo_sl_hard_id=algo_sl_hard_id,
        )

        return {
            "trade_id": trade_id,
            "direction": direction,
            "entry_price": entry_price,
            "filled_qty": filled_qty,
            "order_id": resp.get("orderId", ""),
        }

    def close_timed_trades(self, max_hold_minutes: int = 60) -> int:
        """Close timed-out trades on Binance and update local DB.

        Args:
            max_hold_minutes: close trades older than this

        Returns:
            number of trades closed
        """
        from database import get_open_trades, close_trade

        open_trades = get_open_trades()
        if not open_trades:
            return 0

        now = datetime.now(timezone.utc)
        closed = 0

        for trade in open_trades:
            entry_time = trade["entry_time"]
            if isinstance(entry_time, str):
                entry_dt = datetime.fromisoformat(entry_time) if "T" in entry_time \
                    else datetime.strptime(entry_time, "%Y-%m-%d %H:%M:%S")
            else:
                entry_dt = entry_time

            if entry_dt.tzinfo is None:
                entry_dt = entry_dt.replace(tzinfo=timezone.utc)

            elapsed = (now - entry_dt).total_seconds() / 60
            if elapsed < max_hold_minutes:
                continue

            direction = trade["direction"]

            # Check actual position on Binance
            try:
                pos = self.client.get_position()
                pos_amt = float(pos.get("positionAmt", 0)) if pos else 0
            except Exception as e:
                print(f"  [WARN] Binance position check failed: {e}")
                pos_amt = 0

            if pos_amt == 0:
                # Already closed on exchange (SL/TP triggered between cycles)
                try:
                    mark_price = self.client.get_mark_price()
                except Exception:
                    mark_price = 0
                exit_price = mark_price if mark_price > 0 else trade["entry_price"]
                result = close_trade(trade["id"], exit_price, exit_reason="sl_tp_exchange")

                # Cancel any remaining open LIMIT orders (e.g. GTX from monitor_sl_tp that never filled).
                # With position 0, they would OPEN an opposite position if they fill.
                try:
                    remaining = self.client.get_open_orders()
                    for o in remaining:
                        self.client.cancel_order(o["orderId"])
                except Exception:
                    pass
            elif self.maker:
                # Maker close — check under lock, then place GTX
                close_side = self._close_side_for_direction(direction)
                with _place_order_lock:
                    try:
                        existing = self.client.get_open_orders()
                        if existing:
                            print(f"  Trade #{trade['id']} timed out — close order already pending")
                            continue
                    except Exception:
                        pass
                    try:
                        pos_info = self.client.get_position()
                        qty = abs(float(pos_info.get("positionAmt", 0))) if pos_info else 0
                        if qty > 0:
                            tick_size = self._get_tick_size()
                            book = self.client.get_order_book(5)
                            best_bid = float(book["bids"][0][0]) if book.get("bids") else 0
                            best_ask = float(book["asks"][0][0]) if book.get("asks") else 0
                            if close_side == "SELL":
                                maker_price = min(best_bid + tick_size, best_ask - tick_size)
                            else:
                                maker_price = max(best_ask - tick_size, best_bid + tick_size)
                            maker_price = self._round_price(max(maker_price, 1.0))
                            self.client.open_position_maker(close_side, self._round_qty(qty), maker_price, reduce_only=True)
                            print(f"  Trade #{trade['id']} timed out — maker close at ${maker_price:.2f}")
                    except Exception as e:
                        print(f"  [ERROR] Maker close failed for trade #{trade['id']}: {e}")
                continue
            else:
                # Close by market on Binance (taker mode)
                close_side = self._close_side_for_direction(direction)
                try:
                    resp = self.client.close_position_by_market(close_side)
                    exit_price = float(resp.get("avgPrice", 0))
                    if exit_price == 0:
                        exit_price = self.client.get_mark_price()
                except Exception as e:
                    print(f"  [ERROR] Binance close failed for trade #{trade['id']}: {e}")
                    continue

                result = close_trade(trade["id"], exit_price, exit_reason="time_limit")

            if result:
                closed += 1
                print(f"  Trade #{trade['id']} closed (real): "
                      f"{direction.upper()} PnL: ${result['pnl']:.2f} ({result['pnl_percent']:.2f}%)")

            # Cancel the hard SL if it exists (no longer needed)
            hard_id = trade.get("algo_sl_hard_id")
            if hard_id:
                try:
                    self.client.cancel_algo_order(hard_id)
                except Exception:
                    pass

            # Cancel remaining algo orders (if any)
            for aid in (trade.get("algo_sl_id"), trade.get("algo_tp_id")):
                if aid:
                    try:
                        self.client.cancel_algo_order(aid)
                    except Exception:
                        pass

        return closed

    def sync_sl_tp_closed(self) -> int:
        """Sync trades closed on Binance by SL/TP that are still open in local DB.

        If position check fails (testnet flakiness, network error), still close
        local trades using mark price to avoid stale open trades.

        Returns:
            number of trades synced
        """
        from database import get_open_trades, close_trade

        try:
            pos = self.client.get_position()
            pos_amt = float(pos.get("positionAmt", 0)) if pos else 0
        except Exception as e:
            print(f"  [WARN] Position check failed ({e}), skipping sync")
            return 0  # Don't assume closed on network error

        open_trades = get_open_trades()
        if not open_trades:
            return 0

        if pos_amt != 0:
            # Position still open on exchange — no sync needed
            return 0

        # No position on exchange — close all open trades locally
        try:
            mark_price = self.client.get_mark_price()
        except Exception:
            mark_price = 0

        # Cancel any remaining regular LIMIT orders (e.g. GTX close placed by
        # monitor_sl_tp that never filled). With position now 0, they would OPEN
        # a position in the opposite direction if they fill — which is the exact
        # bug that keeps reappearing.
        try:
            remaining = self.client.get_open_orders()
            for o in remaining:
                self.client.cancel_order(o["orderId"])
        except Exception:
            pass

        synced = 0
        for trade in open_trades:
            direction = trade["direction"]
            entry = trade["entry_price"]

            # Try to get actual PnL from exchange
            exchange_pnl = None
            exchange_fees = None
            try:
                # Convert entry_time to milliseconds timestamp
                et = trade["entry_time"]
                if isinstance(et, str):
                    if "T" in et:
                        entry_dt = datetime.fromisoformat(et)
                    else:
                        entry_dt = datetime.strptime(et, "%Y-%m-%d %H:%M:%S")
                else:
                    entry_dt = et
                if entry_dt.tzinfo is None:
                    entry_dt = entry_dt.replace(tzinfo=timezone.utc)
                start_ms = int(entry_dt.timestamp() * 1000) - 5000  # 5s buffer for DB vs exchange clock skew

                trades_data = self.client.get_user_trades("BTCUSDC", start_time=start_ms)
                realized = 0.0
                total_commission = 0.0
                for t in trades_data:
                    total_commission += float(t["commission"])
                    rp = float(t.get("realizedPnl", 0))
                    if rp != 0:
                        realized += rp
                if realized != 0:
                    exchange_pnl = realized - total_commission
                    exchange_fees = total_commission
            except Exception:
                pass

            if exchange_pnl is not None:
                exit_price = mark_price if mark_price > 0 else entry
                result = close_trade(trade["id"], exit_price, exit_reason="sl_tp_exchange",
                                     exchange_pnl=exchange_pnl, exchange_fees=exchange_fees)
            else:
                # Fallback: local calculation via trigger price
                sl_pct = trade.get("stop_loss_pct")
                tp_pct = trade.get("take_profit_pct")
                if mark_price > 0:
                    if direction == "long":
                        if sl_pct and mark_price < entry:
                            exit_price = entry * (1 - abs(sl_pct) / 100)
                        elif tp_pct and mark_price > entry:
                            exit_price = entry * (1 + abs(tp_pct) / 100)
                        else:
                            exit_price = mark_price
                    else:
                        if sl_pct and mark_price > entry:
                            exit_price = entry * (1 + abs(sl_pct) / 100)
                        elif tp_pct and mark_price < entry:
                            exit_price = entry * (1 - abs(tp_pct) / 100)
                        else:
                            exit_price = mark_price
                else:
                    exit_price = entry
                result = close_trade(trade["id"], exit_price, exit_reason="sl_tp_exchange")

            if result:
                synced += 1
                print(f"  Trade #{trade['id']} synced (SL/TP on exchange): "
                      f"{direction.upper()} PnL: ${result['pnl']:.2f} ({result['pnl_percent']:.2f}%)")

            # Cancel remaining algo orders (the one that didn't trigger, and the hard SL)
            for aid in (trade.get("algo_sl_id"), trade.get("algo_tp_id"),
                        trade.get("algo_sl_hard_id")):
                if aid:
                    try:
                        self.client.cancel_algo_order(aid)
                    except Exception:
                        pass

        return synced

    def flush_triggered_orders(self) -> int:
        """Re-place triggered but unfilled STOP_LIMIT/TAKE_PROFIT_LIMIT orders.

        Checks existing limit orders from triggered SL/TP. If the order price
        is still competitive (within 2 ticks of best bid/ask), leaves it alone
        to fill naturally. Only cancels and re-places if the market moved away.

        Never closes by market — always maker.
        """
        try:
            open_orders = self.client.get_open_orders()
        except Exception as e:
            print(f"  [WARN] Failed to check open orders: {e}")
            return 0

        if not open_orders:
            return 0

        try:
            pos = self.client.get_position()
            if not pos or float(pos.get("positionAmt", 0)) == 0:
                return 0
            dir_str = "long" if float(pos["positionAmt"]) > 0 else "short"
        except Exception as e:
            print(f"  [WARN] Failed to get position: {e}")
            return 0

        tick_size = self._get_tick_size()

        try:
            book = self.client.get_order_book(5)
            best_bid = float(book["bids"][0][0]) if book.get("bids") else 0
            best_ask = float(book["asks"][0][0]) if book.get("asks") else 0
            if best_bid <= 0 or best_ask <= 0:
                return 0
        except Exception as e:
            print(f"  [WARN] Failed to get order book: {e}")
            return 0

        handled = 0
        for order in open_orders:
            order_price = float(order.get("price", 0))

            # Determine target price for this direction
            if dir_str == "long":
                # Closing SELL should be at or above best_bid
                target = self._round_price(best_bid + tick_size)
                is_stale = abs(order_price - target) > tick_size * 2
            else:
                # Closing BUY should be at or below best_ask
                target = self._round_price(best_ask - tick_size)
                is_stale = abs(order_price - target) > tick_size * 2

            if not is_stale:
                continue  # Order is competitive, leave it to fill

            # Cancel old FIRST, then place new — inside lock to prevent
            # two simultaneous close orders (which would cause an
            # opposite-direction position if one fills while the other sits).
            with _place_order_lock:
                # Cancel stale old order
                try:
                    self.client.cancel_order(order["orderId"])
                except Exception:
                    pass

                # Re-check position after cancel (position may have been
                # closed by the old order filling between our function-top
                # check and now)
                try:
                    cur_pos = self.client.get_position()
                    if not cur_pos or float(cur_pos.get("positionAmt", 0)) == 0:
                        continue
                    cur_qty = abs(float(cur_pos["positionAmt"]))
                except Exception:
                    continue

                # Place fresh close order with current position size
                try:
                    qty = self._round_qty(cur_qty)
                    if dir_str == "long":
                        self.client.open_position_maker("SELL", qty, target, reduce_only=True)
                    else:
                        self.client.open_position_maker("BUY", qty, target, reduce_only=True)
                    print(f"  Re-placed #{order['orderId']} (${order_price:.1f} → ${target:.1f})")
                except Exception as e:
                    print(f"  Re-place failed (${order_price:.1f} → ${target:.1f}): {e}")
                    continue
            handled += 1

        return handled

    def monitor_sl_tp(self) -> int:
        """Monitor open trades and place GTX close when SL/TP price hit.

        Runs every 1 second in cleanup thread. Replaces Binance algo orders
        (STOP_LIMIT/TAKE_PROFIT_LIMIT) for maker mode — guarantees maker
        execution via GTX post-only.

        Returns:
            number of GTX close orders placed
        """
        from database import get_open_trades

        # Only act if there's an actual position on Binance
        try:
            pos_info = self.client.get_position()
            if not pos_info or float(pos_info.get("positionAmt", 0)) == 0:
                return 0
        except Exception:
            return 0

        open_trades = get_open_trades()
        if not open_trades:
            return 0

        try:
            mark_price = self.client.get_mark_price()
        except Exception:
            return 0

        tick_size = self._get_tick_size()

        for trade in open_trades:
            direction = trade["direction"]
            entry = trade["entry_price"]
            sl_pct = trade.get("stop_loss_pct")
            tp_pct = trade.get("take_profit_pct")

            # Calculate SL/TP trigger prices
            sl_price = tp_price = None
            if sl_pct:
                sl_price = entry * (1 - abs(sl_pct) / 100) if direction == "long" \
                           else entry * (1 + abs(sl_pct) / 100)
            if tp_pct:
                tp_price = entry * (1 + abs(tp_pct) / 100) if direction == "long" \
                           else entry * (1 - abs(tp_pct) / 100)

            # Check if mark price hit SL or TP threshold
            triggered = None
            if direction == "long":
                if sl_price and mark_price <= sl_price:
                    triggered = "stop_loss"
                elif tp_price and mark_price >= tp_price:
                    triggered = "take_profit"
            else:
                if sl_price and mark_price >= sl_price:
                    triggered = "stop_loss"
                elif tp_price and mark_price <= tp_price:
                    triggered = "take_profit"

            if not triggered:
                continue

            close_side = self._close_side_for_direction(direction)

            # Place GTX close under lock (prevents race with main thread)
            with _place_order_lock:
                try:
                    existing = self.client.get_open_orders()
                    if existing:
                        continue
                except Exception:
                    pass

                # RE-CHECK position: it may have been closed since function-top check
                # If we place a close order with no position, it would OPEN a new one
                try:
                    cur_pos = self.client.get_position()
                    if not cur_pos or float(cur_pos.get("positionAmt", 0)) == 0:
                        continue
                    cur_qty = abs(float(cur_pos["positionAmt"]))
                except Exception:
                    continue

                try:
                    book = self.client.get_order_book(5)
                    best_bid = float(book["bids"][0][0]) if book.get("bids") else 0
                    best_ask = float(book["asks"][0][0]) if book.get("asks") else 0
                    if best_bid <= 0 or best_ask <= 0:
                        continue

                    if close_side == "SELL":
                        maker_price = min(best_bid + tick_size, best_ask - tick_size)
                    else:
                        maker_price = max(best_ask - tick_size, best_bid + tick_size)
                    maker_price = self._round_price(maker_price)

                    qty = self._round_qty(cur_qty)

                    self.client.open_position_maker(close_side, qty, maker_price, reduce_only=True)
                    print(f"  [{triggered.upper()}] GTX {close_side} ${maker_price:.2f} "
                          f"for trade #{trade['id']}")
                    return 1
                except Exception as e:
                    print(f"  [{triggered.upper()}] GTX failed for trade #{trade['id']}: {e}")

        return 0


def run_cleanup_loop(interval_seconds: int = 1, maker: bool = False,
                     testnet: bool = False, sl_hard_pct: float = 0):
    """Run cleanup cycle in a background thread (1s interval for real mode).

    Every `interval_seconds` seconds:
    1. Monitor SL/TP levels and place GTX close orders as needed
    2. Re-place hanging triggered limit orders at aggressive maker price
    3. Sync trades closed on exchange to local DB

    Runs as a daemon thread alongside the main trading loop.
    Never uses market orders — always maker via GTX.
    """
    from config import DEFAULT_LEVERAGE, STOP_LOSS_PCT, TAKE_PROFIT_PCT, SL_HARD_PCT

    trader = RealTrader(
        leverage=DEFAULT_LEVERAGE,
        stop_loss_pct=STOP_LOSS_PCT,
        take_profit_pct=TAKE_PROFIT_PCT,
        maker=maker,
        testnet=testnet,
        sl_hard_pct=sl_hard_pct or SL_HARD_PCT,
    )

    # Cancel any remaining algo orders from previous versions (safe to run always)
    if maker:
        try:
            algo_orders = trader.client.get_open_algo_orders()
            for ao in algo_orders:
                trader.client.cancel_algo_order(ao["algoId"])
                print(f"  [CLEANUP] Cancelled stale algo #{ao['algoId']}")
        except Exception:
            pass

    print(f"  [CLEANUP] Thread started (every {interval_seconds}s)")
    while True:
        try:
            if maker:
                trader.monitor_sl_tp()
                trader.flush_triggered_orders()
            trader.sync_sl_tp_closed()
        except Exception as e:
            print(f"  [CLEANUP] Error: {e}")

        time.sleep(interval_seconds)


def simulate_all_predictions(leverage=None, stop_loss_pct=None, take_profit_pct=None, invert=False):
    """Simulate trades for ALL predictions that haven't been traded yet.

    This batch-processes all historical predictions to evaluate
    how the strategy would have performed.

    Args:
        leverage: leverage multiplier
        stop_loss_pct: stop-loss percentage trigger
        take_profit_pct: take-profit percentage trigger
        invert: if True, open trades opposite to AI prediction

    Returns:
        dict with simulation results
    """
    from database import get_connection, close_trade, save_trade

    if leverage is None:
        leverage = DEFAULT_LEVERAGE

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT p.id, p.btc_direction_prediction, p.confidence,
                   p.predicted_impact_pct, p.btc_price_before
            FROM ai_predictions p
            WHERE p.id NOT IN (
                SELECT prediction_id FROM trades WHERE prediction_id IS NOT NULL
            )
            AND p.btc_direction_prediction IN ('up', 'down')
            AND p.confidence >= 0.5
            AND p.btc_price_before > 0
            AND (p.processed IS NULL OR p.processed = 0)
            ORDER BY p.predicted_at DESC
        """)
        predictions = [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()

    if not predictions:
        print("  No untraded predictions found.")
        return {"total": 0}

    results = []
    for pred in predictions:
        raw_direction = "long" if pred["btc_direction_prediction"] == "up" else "short"
        direction = "short" if invert and raw_direction == "long" else "long" if invert and raw_direction == "short" else raw_direction
        trade_id = save_trade(
            prediction_id=pred["id"],
            direction=direction,
            entry_price=pred["btc_price_before"],
            amount=DEFAULT_TRADE_AMOUNT,
            leverage=leverage,
            stop_loss_pct=stop_loss_pct,
            take_profit_pct=take_profit_pct,
        )

        # Close with price after if available
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT btc_price_after FROM ai_predictions WHERE id = ?",
                (pred["id"],),
            )
            row = cursor.fetchone()
            price_after = row["btc_price_after"] if row and row["btc_price_after"] else None
        finally:
            conn.close()

        if price_after and price_after > 0:
            result = close_trade(trade_id, price_after, exit_reason="simulation")
            if result:
                results.append(result)

    total_pnl = sum(r["pnl"] for r in results)
    total_pnl_pct = sum(r["pnl_percent"] for r in results)
    winning = sum(1 for r in results if r["pnl"] > 0)
    losing = sum(1 for r in results if r["pnl"] <= 0)

    print(f"\n{'='*55}")
    print(f"  BATCH SIMULATION RESULTS")
    print(f"{'='*55}")
    print(f"  Total Trades:     {len(results)}")
    print(f"  Winning:          {winning}")
    print(f"  Losing:           {losing}")
    if results:
        print(f"  Win Rate:         {winning/len(results)*100:.1f}%")
    else:
        print(f"  Win Rate:         N/A")
    print(f"  Total PnL:        ${total_pnl:.2f}")
    if results:
        print(f"  Avg Return/Trade: {total_pnl_pct/len(results):.4f}%")
    else:
        print(f"  Avg Return/Trade: N/A")
    print(f"  Leverage Used:    {leverage}x")
    print(f"{'='*55}\n")

    return {
        "total": len(results),
        "winning": winning,
        "losing": losing,
        "total_pnl": total_pnl,
        "win_rate": round(winning / len(results) * 100, 1) if results else 0,
    }
