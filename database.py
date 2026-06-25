"""SQLite database layer for storing news, prices, predictions, and trades."""

import sqlite3
import json
from datetime import datetime
from typing import Optional
from config import DB_PATH


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """Initialize the database schema."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.executescript("""
        CREATE TABLE IF NOT EXISTS news (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            url TEXT NOT NULL UNIQUE,
            category TEXT,
            topic TEXT,
            sentiment TEXT,
            published_at TIMESTAMP,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS btc_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TIMESTAMP NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            interval TEXT NOT NULL DEFAULT '1m',
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(timestamp, interval)
        );

        CREATE TABLE IF NOT EXISTS ai_predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            news_id INTEGER NOT NULL,
            topic TEXT,
            sentiment TEXT,
            btc_direction_prediction TEXT NOT NULL,
            predicted_impact_pct REAL,
            affected_horizon_minutes INTEGER,
            confidence REAL,
            reasoning TEXT,
            btc_price_before REAL,
            btc_price_after REAL,
            actual_change_pct REAL,
            actual_direction TEXT,
            was_correct INTEGER,
            predicted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            evaluated_at TIMESTAMP,
            FOREIGN KEY (news_id) REFERENCES news(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prediction_id INTEGER,
            direction TEXT NOT NULL,
            entry_price REAL NOT NULL,
            exit_price REAL,
            amount REAL NOT NULL,
            leverage REAL NOT NULL DEFAULT 1.0,
            fee_rate REAL NOT NULL DEFAULT 0.0001,
            stop_loss_pct REAL,
            take_profit_pct REAL,
            pnl REAL,
            pnl_percent REAL,
            entry_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            exit_time TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'open',
            exit_reason TEXT,
            FOREIGN KEY (prediction_id) REFERENCES ai_predictions(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_news_fetched ON news(fetched_at);
        CREATE INDEX IF NOT EXISTS idx_news_topic ON news(topic);
        CREATE INDEX IF NOT EXISTS idx_prices_timestamp ON btc_prices(timestamp);
        CREATE INDEX IF NOT EXISTS idx_prices_interval ON btc_prices(interval);
        CREATE INDEX IF NOT EXISTS idx_predictions_correct ON ai_predictions(was_correct);
        CREATE INDEX IF NOT EXISTS idx_predictions_topic ON ai_predictions(topic);
        CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
    """)

    conn.commit()
    conn.close()

    # Migrate existing DB — add columns if missing (safe to run multiple times)
    _migrate_db()


def _migrate_db():
    """Add columns that might be missing in existing databases."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(trades)")
        existing_trades = {row[1] for row in cursor.fetchall()}
        for col, col_type in [("stop_loss_pct", "REAL"), ("take_profit_pct", "REAL"),
                               ("algo_sl_id", "INTEGER"), ("algo_tp_id", "INTEGER"),
                               ("algo_sl_hard_id", "INTEGER")]:
            if col not in existing_trades:
                print(f"  [DB] Adding column '{col}' to trades table")
                conn.execute(f"ALTER TABLE trades ADD COLUMN {col} {col_type}")

        cursor.execute("PRAGMA table_info(ai_predictions)")
        existing_preds = {row[1] for row in cursor.fetchall()}
        if "processed" not in existing_preds:
            print("  [DB] Adding column 'processed' to ai_predictions table")
            conn.execute("ALTER TABLE ai_predictions ADD COLUMN processed INTEGER DEFAULT 0")
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()


def save_news(source, title, summary, url, category, published_at):
    """Save a news article, returns (id, is_new) tuple or (None, False) if duplicate."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT OR IGNORE INTO news (source, title, summary, url, category, published_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (source, title, summary, url, category, published_at),
        )
        conn.commit()
        if cursor.rowcount > 0:
            return cursor.lastrowid, True
        # Return existing id
        cursor.execute("SELECT id FROM news WHERE url = ?", (url,))
        row = cursor.fetchone()
        return (row["id"], False) if row else (None, False)
    finally:
        conn.close()


def update_news_analysis(news_id, topic, sentiment):
    """Update news record with AI analysis results."""
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE news SET topic = ?, sentiment = ? WHERE id = ?",
            (topic, sentiment, news_id),
        )
        conn.commit()
    finally:
        conn.close()


def save_btc_price(timestamp, open_p, high, low, close, volume, interval):
    """Save BTC price data point."""
    conn = get_connection()
    try:
        conn.execute(
            """INSERT OR IGNORE INTO btc_prices
               (timestamp, open, high, low, close, volume, interval)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (timestamp, open_p, high, low, close, volume, interval),
        )
        conn.commit()
    finally:
        conn.close()


def save_prediction(news_id, topic, sentiment, direction, impact_pct, horizon,
                    confidence, reasoning, btc_price_before):
    """Save AI prediction, returns the id."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO ai_predictions
               (news_id, topic, sentiment, btc_direction_prediction,
                predicted_impact_pct, affected_horizon_minutes, confidence,
                reasoning, btc_price_before)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (news_id, topic, sentiment, direction, impact_pct, horizon,
             confidence, reasoning, btc_price_before),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def evaluate_prediction(prediction_id, btc_price_after, actual_change_pct):
    """Evaluate whether a prediction was correct."""
    actual_direction = "up" if actual_change_pct > 0 else "down" if actual_change_pct < 0 else "no_effect"
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT btc_direction_prediction FROM ai_predictions WHERE id = ?",
                       (prediction_id,))
        pred = cursor.fetchone()
        if not pred:
            return
        predicted = pred["btc_direction_prediction"]
        if predicted == "no_effect":
            was_correct = 1 if abs(actual_change_pct) < 0.1 else 0
        else:
            was_correct = 1 if predicted == actual_direction else 0
        conn.execute(
            """UPDATE ai_predictions
               SET btc_price_after = ?, actual_change_pct = ?,
                   actual_direction = ?, was_correct = ?, evaluated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (btc_price_after, actual_change_pct, actual_direction, was_correct, prediction_id),
        )
        conn.commit()
        return was_correct
    finally:
        conn.close()


def save_trade(prediction_id, direction, entry_price, amount, leverage,
               stop_loss_pct=None, take_profit_pct=None, fee_rate=None,
               algo_sl_id=None, algo_tp_id=None, algo_sl_hard_id=None):
    """Open a new trade, returns trade id."""
    from config import TRADE_FEE_RATE
    if fee_rate is None:
        fee_rate = TRADE_FEE_RATE

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO trades
               (prediction_id, direction, entry_price, amount, leverage,
                stop_loss_pct, take_profit_pct, fee_rate,
                algo_sl_id, algo_tp_id, algo_sl_hard_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (prediction_id, direction, entry_price, amount, leverage,
             stop_loss_pct, take_profit_pct, fee_rate,
             algo_sl_id, algo_tp_id, algo_sl_hard_id),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def close_trade(trade_id, exit_price, exit_reason="auto",
                exchange_pnl: Optional[float] = None,
                exchange_fees: Optional[float] = None):
    """Close a trade and calculate PnL.

    Args:
        trade_id: trade to close
        exit_price: exit price (for history, PnL may come from exchange)
        exit_reason: why the trade closed
        exchange_pnl: actual net PnL from Binance (realizedPnl - commission),
                      if provided overrides local calculation
        exchange_fees: actual fees from Binance, if provided overrides local fee calc

    Returns:
        dict with pnl, pnl_percent or None
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT entry_price, amount, leverage, direction, fee_rate FROM trades WHERE id = ? AND status = 'open'",
            (trade_id,),
        )
        trade = cursor.fetchone()
        if not trade:
            return None

        entry = trade["entry_price"]
        amount = trade["amount"]
        leverage = trade["leverage"]
        direction = trade["direction"]
        fee_rate = trade["fee_rate"]

        if exchange_pnl is not None:
            pnl = exchange_pnl
            pnl_percent = pnl / amount
            fee_cost = exchange_fees if exchange_fees is not None else amount * leverage * fee_rate * 2
        else:
            if direction == "long":
                raw_pnl_pct = ((exit_price - entry) / entry) * leverage
            else:
                raw_pnl_pct = ((entry - exit_price) / entry) * leverage
            fee_cost = amount * leverage * fee_rate * 2
            pnl = (amount * raw_pnl_pct) - fee_cost
            pnl_percent = raw_pnl_pct - (fee_rate * 2)

        conn.execute(
            """UPDATE trades
               SET exit_price = ?, pnl = ?, pnl_percent = ?,
                   exit_time = CURRENT_TIMESTAMP, status = 'closed', exit_reason = ?
               WHERE id = ?""",
            (exit_price, pnl, pnl_percent, exit_reason, trade_id),
        )
        conn.commit()
        return {"pnl": pnl, "pnl_percent": pnl_percent}
    finally:
        conn.close()


def mark_prediction_processed(prediction_id: int):
    """Mark a prediction as consumed (traded or skipped)."""
    conn = get_connection()
    try:
        conn.execute("UPDATE ai_predictions SET processed = 1 WHERE id = ?", (prediction_id,))
        conn.commit()
    finally:
        conn.close()


def get_recent_news(limit=50):
    """Get most recent news articles."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM news ORDER BY fetched_at DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_unanalyzed_news(limit=20, max_age_minutes=None):
    """Get news that haven't been analyzed by AI yet.

    Args:
        limit: max number of items
        max_age_minutes: if set, only return news fetched within this many minutes
                         (used to avoid analyzing old news on first run)
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if max_age_minutes:
            cursor.execute(
                """SELECT n.* FROM news n
                   LEFT JOIN ai_predictions p ON n.id = p.news_id
                   WHERE p.id IS NULL
                   AND n.fetched_at >= datetime('now', ? || ' minutes')
                   ORDER BY n.fetched_at DESC
                   LIMIT ?""",
                (f"-{max_age_minutes}", limit),
            )
        else:
            cursor.execute(
                """SELECT n.* FROM news n
                   LEFT JOIN ai_predictions p ON n.id = p.news_id
                   WHERE p.id IS NULL
                   ORDER BY n.fetched_at DESC
                   LIMIT ?""",
                (limit,),
            )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_predictions(limit=100, evaluated_only=False):
    """Get AI predictions."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if evaluated_only:
            cursor.execute(
                """SELECT p.*, n.title as news_title, n.source as news_source,
                          n.category as news_category, n.url as news_url
                   FROM ai_predictions p
                   JOIN news n ON p.news_id = n.id
                   WHERE p.was_correct IS NOT NULL
                   ORDER BY p.predicted_at DESC
                   LIMIT ?""",
                (limit,),
            )
        else:
            cursor.execute(
                """SELECT p.*, n.title as news_title, n.source as news_source,
                          n.category as news_category, n.url as news_url
                   FROM ai_predictions p
                   JOIN news n ON p.news_id = n.id
                   ORDER BY p.predicted_at DESC
                   LIMIT ?""",
                (limit,),
            )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_trades(limit=50):
    """Get trade history."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT t.*, n.title as news_title
               FROM trades t
               LEFT JOIN ai_predictions p ON t.prediction_id = p.id
               LEFT JOIN news n ON p.news_id = n.id
               ORDER BY t.entry_time DESC
               LIMIT ?""",
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_open_trades():
    """Get all open trades."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM trades WHERE status = 'open'"
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_prediction_stats():
    """Get trade profitability statistics grouped by topic.

    Accuracy = percentage of predictions that resulted in PROFITABLE trades.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                p.topic,
                COUNT(*) as total,
                SUM(CASE WHEN t.pnl > 0 THEN 1 ELSE 0 END) as correct,
                ROUND(AVG(p.confidence), 3) as avg_confidence,
                ROUND(AVG(ABS(p.actual_change_pct)), 4) as avg_abs_change,
                ROUND(AVG(p.predicted_impact_pct), 4) as avg_predicted_impact
            FROM ai_predictions p
            JOIN trades t ON t.prediction_id = p.id
            WHERE t.status = 'closed'
            AND p.btc_direction_prediction IN ('up', 'down')
            GROUP BY p.topic
            ORDER BY total DESC
        """)
        rows = [dict(row) for row in cursor.fetchall()]
        for r in rows:
            r["accuracy"] = round(r["correct"] / r["total"] * 100, 1) if r["total"] > 0 else 0
        return rows
    finally:
        conn.close()


def get_recent_btc_prices(interval="1m", limit=100):
    """Get recent BTC prices."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """SELECT * FROM btc_prices
               WHERE interval = ?
               ORDER BY timestamp DESC
               LIMIT ?""",
            (interval, limit),
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_unpredicted_prices(minutes=10, limit=50):
    """Get BTC prices at intervals that haven't been checked against predictions."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT bp.*, p.id as pred_id
            FROM btc_prices bp
            JOIN ai_predictions p ON
                p.predicted_at <= bp.timestamp
                AND datetime(p.predicted_at, '+' || p.affected_horizon_minutes || ' minutes') >= bp.timestamp
                AND p.btc_price_after IS NULL
            WHERE bp.interval = '1m'
            ORDER BY bp.timestamp DESC
            LIMIT ?
        """, (limit,))
        rows = [dict(row) for row in cursor.fetchall()]
        return rows
    finally:
        conn.close()


def get_trade_stats():
    """Get trading statistics including open positions."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                COUNT(*) as total_trades,
                SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) as open_trades,
                SUM(CASE WHEN status = 'closed' THEN 1 ELSE 0 END) as closed_trades,
                SUM(CASE WHEN status = 'closed' AND pnl > 0 THEN 1 ELSE 0 END) as winning_trades,
                SUM(CASE WHEN status = 'closed' AND pnl <= 0 THEN 1 ELSE 0 END) as losing_trades,
                ROUND(AVG(CASE WHEN status = 'closed' THEN pnl_percent ELSE NULL END), 4) as avg_return_pct,
                ROUND(AVG(CASE WHEN status = 'closed' THEN pnl ELSE NULL END), 2) as avg_pnl,
                ROUND(SUM(CASE WHEN status = 'closed' THEN pnl ELSE 0 END), 2) as total_pnl,
                ROUND(AVG(CASE WHEN status = 'closed' THEN leverage ELSE NULL END), 2) as avg_leverage
            FROM trades
        """)
        row = dict(cursor.fetchone())
        if row["closed_trades"] and row["closed_trades"] > 0:
            row["win_rate"] = round(row["winning_trades"] / row["closed_trades"] * 100, 1)
        else:
            row["win_rate"] = 0
        return row
    finally:
        conn.close()


def close_db():
    """Clean up — no-op for SQLite but kept for API consistency."""
    pass
