"""Configuration for BTC News Impact Analyzer.

Sensitive values are loaded from environment variables.
Copy .env.example → .env and fill in your keys, or export them in your shell.
"""

import os

# Load .env file if python-dotenv is installed (optional)
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# DeepSeek API
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")

# Database
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "btc_news.db")

# BTC Price settings
BTC_SYMBOL = "BTCUSDC"
BINANCE_BASE_URL = "https://api.binance.com"
PRICE_INTERVALS = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "1h": "1h",
}

# News sources (RSS feeds from major publications)
NEWS_SOURCES = [
    {
        "name": "BBC News",
        "rss": "http://feeds.bbci.co.uk/news/rss.xml",
        "category": "general",
    },
    {
        "name": "BBC World",
        "rss": "http://feeds.bbci.co.uk/news/world/rss.xml",
        "category": "world",
    },
    {
        "name": "BBC Business",
        "rss": "http://feeds.bbci.co.uk/news/business/rss.xml",
        "category": "business",
    },
    {
        "name": "BBC Technology",
        "rss": "http://feeds.bbci.co.uk/news/technology/rss.xml",
        "category": "tech",
    },
    {
        "name": "CNBC Top News",
        "rss": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        "category": "business",
    },
    {
        "name": "CNBC Economy",
        "rss": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362",
        "category": "economy",
    },
    {
        "name": "CNBC Finance",
        "rss": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
        "category": "finance",
    },
    {
        "name": "CNBC Tech",
        "rss": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910",
        "category": "tech",
    },
    {
        "name": "The Guardian World",
        "rss": "https://www.theguardian.com/world/rss",
        "category": "world",
    },
    {
        "name": "The Guardian Business",
        "rss": "https://www.theguardian.com/business/rss",
        "category": "business",
    },
    {
        "name": "NYT Home Page",
        "rss": "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
        "category": "general",
    },
    {
        "name": "NYT World",
        "rss": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
        "category": "world",
    },
    {
        "name": "NYT Business",
        "rss": "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",
        "category": "business",
    },
    {
        "name": "NPR News",
        "rss": "https://feeds.npr.org/1001/rss.xml",
        "category": "general",
    },
    {
        "name": "NPR World",
        "rss": "https://feeds.npr.org/1004/rss.xml",
        "category": "world",
    },
    {
        "name": "CBS News",
        "rss": "https://www.cbsnews.com/latest/rss/main",
        "category": "general",
    },
    {
        "name": "ABC News",
        "rss": "https://abcnews.go.com/abcnews/topstories",
        "category": "general",
    },
    {
        "name": "Crypto News",
        "rss": "https://cointelegraph.com/rss",
        "category": "crypto",
    },
    {
        "name": "Test News",
        "rss": "file:///test_news.xml",
        "category": "test",
    },
]

# AI Trader settings — the AI receives full context (news, position, balance)
# every cycle and decides whether to hold, close, or open/modify a position.
AI_TRADER_PROMPT = """You are an aggressive BTCUSDC futures trader on Binance.
Your goal: DOUBLE the account balance in 30 days.

=== CURRENT STATE ===
Time (UTC): {timestamp}
BTC Price: ${btc_price:.2f}
Account Balance: ${balance:.2f}

Open Position:
{position_text}

Recent Closed Trades (last 10):
{recent_trades_text}

=== RECENT NEWS (last 12 hours) ===
{news_text}

### CRITICAL GUIDELINES ###
- Bullish news → LONG (or stay LONG)
- Bearish / recession news → SHORT (or stay SHORT) or FLAT
- Mixed / unclear news → FLAT or hold current position
- No strong signal → hold (do nothing is a valid decision)
- Protect capital first — a 50% loss needs 100% gain to recover
- You can use 2-100x leverage (higher leverage = higher risk and reward)

=== RESPONSE FORMAT ===
Respond with ONLY valid JSON, no markdown, no code fences:
{{
    "action": "hold" | "close" | "open_long" | "open_short",
    "direction": "long" | "short" | "flat",
    "reasoning": "concise reasoning considering news and position",
    "position_size_pct": <5-60 percent of balance to use>,
    "leverage": <2-100>,
    "sl_pct": <0.3-5.0 stop loss percent from entry>,
    "tp_pct": <0.5-10.0 take profit percent from entry>
}}"""

# Binance Futures — set via environment variables (see .env.example)
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY")
BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET")

BINANCE_SYMBOL = "BTCUSDC"
REAL_TRADING_ENABLED = os.getenv("REAL_TRADING_ENABLED", "false").lower() == "true"

# Trading simulation
DEFAULT_LEVERAGE = 1.0
DEFAULT_TRADE_AMOUNT = 10  # USDC
MAX_LEVERAGE = 100
TRADE_FEE_RATE = 0.0004  # 0.04% taker fee (Binance Futures)
MAKER_FEE_RATE = 0.0000  # 0% maker fee for BTCUSDC on Binance Futures
STOP_LOSS_PCT = 0.5  # Stop-loss at 0.5% from entry (before leverage)
TAKE_PROFIT_PCT = 2.0  # Take-profit at 2% from entry (before leverage)

# Safety hard stop: when maker mode is on, a STOP_MARKET order is placed at this
# wider level as a safety net in case the maker SL (placed by cleanup thread as
# GTX limit) doesn't fill in fast market moves. 0 = disabled.
SL_HARD_PCT = 0

# Trade hold settings
TRADE_HOLD_MINUTES = 60

# Loop settings
DEFAULT_LOOP_INTERVAL_MINUTES = 1
