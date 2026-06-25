# BTC News Impact Analyzer

Собирает мировые новости из RSS, анализирует через DeepSeek AI и торгует BTC фьючерсы на Binance Futures — **только maker, только пост-о-нли**.

## Как работает

### Архитектура

```
RSS новости → AI (DeepSeek) → предсказание (up/down) → открытие сделки на Binance
```

Два параллельных цикла:

| Цикл | Интервал | Что делает |
|------|----------|------------|
| **Full cycle** | 1 мин | Новости → AI → торговля |
| **Cleanup thread** | 3 сек | Проверка позиции, синхронизация PnL, отмена зависших ордеров |

### Full cycle (каждую минуту)

1. Fetch BTC price
2. Fetch news (только новые)
3. AI анализ свежих новостей
4. Trading:
   - Sync — проверить, не закрылась ли позиция на бирже по SL/TP
   - Close timed out — maker GTX если сделка висит больше N минут
   - Balance check — если < $10, пропуск
   - Open new — maker GTX с retry до заполнения

### Cleanup thread (каждые 3 секунды)

- `sync_sl_tp_closed` — позиции нет на бирже → закрыть в БД с реальным PnL с биржи + отменить второй условный ордер
- `flush_triggered_orders` — висит лимитник от сработавшего SL/TP → переставить на лучшую maker цену

### Maker entry

Вход — лимитный ордер с `timeInForce=GTX` (post-only). Binance отклоняет ордер, если он будет тейкером.

```
          bid         ask
         76640       76641

BUY  →  76640 — стоит в стакане (maker)
BUY  →  76641 — отклонён (был бы taker)
```

Retry-цикл: начинаем с безопасной цены, каждый шаг на 1 tick (0.1 USDT) ближе к спреду. До 30 попыток (~2 мин), **никогда не падаем на MARKET**.

### Maker SL/TP

- SL: `STOP_LIMIT` — при срабатывании триггера ставит лимитный ордер (maker)
- TP: `TAKE_PROFIT_LIMIT` — при срабатывании триггера ставит лимитный ордер (maker)

Если лимитный ордер от SL/TP не заполнился — cleanup thread раз в 3 сек переставляет его на лучшую maker цену (best_bid+tick для SELL, best_ask-tick для BUY).

Никогда не закрываем по MARKET — ни SL, ни TP, ни таймаут, ни флип.

### Закрытие по таймауту

Если сделка висит дольше `--hold` минут и позиция ещё есть на бирже:
- Ставим GTX на best_bid+tick или best_ask-tick
- Не закрываем в БД — cleanup thread подхватит и синхронизирует реальный PnL

### Что происходит после закрытия позиции (cleanup thread, ~3 сек):

1. `get_position()` → null (позиции нет)
2. `get_user_trades()` → реальный PnL с биржи
3. `close_trade()` в БД с actual PnL
4. `cancel_algo_order()` второго условного ордера

Второй условный ордер живёт максимум 3 секунды после закрытия позиции.

## Установка

```bash
pip install -r requirements.txt
```

## Конфигурация (API ключи)

**Перед запуском** скопируйте `.env.example` в `.env` и вставьте свои ключи:

```bash
cp .env.example .env
```

Затем откройте `.env` и заполните:

```ini
# Получить ключ: https://platform.deepseek.com/api_keys
DEEPSEEK_API_KEY=sk-your-deepseek-api-key

# Создать: https://www.binance.com/en/support/faq/how-to-create-api-keys-on-binance-360002502072
BINANCE_API_KEY=your-binance-api-key
BINANCE_API_SECRET=your-binance-api-secret

# REAL_TRADING_ENABLED=true  — раскомментировать для реальной торговли
```

> ⚠️ **Никогда не коммитьте `.env` в git!** Он добавлен в `.gitignore`.
> Файл `.env.example` содержит только заглушки — в него можно вписать свои ключи, только если вы **не будете** публиковать репо.

Остальные параметры (SL, TP, плечо, таймауты) задаются через флаги командной строки:

| Параметр | Флаг | По умолчанию |
|---|---|---|
| Stop-loss | `--stop-loss N` | `0.5` % |
| Take-profit | `--take-profit N` | `2.0` % |
| Leverage | `--leverage N` | `1.0` |
| Hold timeout | `--hold N` | `60` мин |

## Запуск

```bash
# Инициализация БД
python main.py init

# Полный цикл maker-торговли (mainnet)
python main.py loop --leverage 1 --stop-loss 0.15 --take-profit 0.3 --real --maker

# С тестнетом сначала
python main.py loop --leverage 1 --real --maker --testnet

# Инъекция тестовой новости
python main.py inject-news --title "Fed keeps rates unchanged" --summary "The Federal Reserve..."

# Отчёт
python main.py report
```

### Ключевые флаги

| Флаг | Описание |
|---|---|
| `--real` | Реальная торговля на Binance Futures |
| `--maker` | Maker mode: только post-only GTX, никогда MARKET |
| `--testnet` | demo-fapi.binance.com |
| `--leverage N` | Плечо (по умолч. 1.0) |
| `--stop-loss N` | SL в % от входа (по умолч. 0.5) |
| `--take-profit N` | TP в % от входа (по умолч. 2.0) |
| `--hold N` | Таймаут сделки в минутах (по умолч. 60) |

## PnL

В maker mode PnL синхронизируется с биржи через `get_user_trades()` — реальный `realizedPnl` и `commission`. Не локальная калькуляция.

## Файлы

```
main.py              # CLI, циклы
config.py            # API ключи, параметры
database.py          # SQLite (news, btc_prices, ai_predictions, trades)
binance_api.py       # Binance Futures API
trading_simulator.py # Maker entry, SL/TP, cleanup thread
news_fetcher.py      # RSS парсер
btc_price.py         # Цены с Binance
ai_analyzer.py       # DeepSeek AI
analyzer.py          # Отчёты
check_trades.py      # История сделок с биржи
```

## Безопасность

- Проверка баланса перед сделкой (< $10 → пропуск)
- Проверка существующей позиции перед открытием (одинарная позиция, One-way mode)
- Если позиция занята — пропуск+забывание (processed), никогда не флипаем
- Если предсказание не смогло открыть сделку — processed, никогда не всплывёт снова
- Только maker, никаких MARKET ордеров
- cleanup thread отменяет второй условный ордер через 3 сек после закрытия позиции
