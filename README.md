# Kalshi BTC 15-Minute MVP

Paper-only BTC 15-minute Kalshi market data collector and backtester. This project does not place real orders.

## Safety

- `SAFETY_MODE=true` and `PAPER_TRADING_ONLY=true` are required.
- If either is set to `false`, the app exits with an error.
- The Kalshi client only implements market-data `GET` calls.
- There are no real order placement, cancellation, portfolio, or account trading methods.

## Project Structure

- `kalshi_btc15/config.py`: loads `.env`, safety flags, API settings, database path, logging level, and paper trading assumptions.
- `kalshi_btc15/kalshi_client.py`: read-only Kalshi REST client for markets and orderbooks.
- `kalshi_btc15/websocket_client.py`: authenticated market-data WebSocket helper with reconnect handling.
- `kalshi_btc15/sample_data.py`: fake BTC 15-minute market and orderbook used only when `USE_SAMPLE_DATA=true` or `--sample-data` is passed.
- `kalshi_btc15/time_features.py`: UTC/NY timestamp, hour, weekday/weekend, and NY time-bucket helpers.
- `kalshi_btc15/database.py`: SQLite schema, migrations, snapshot inserts, and completed paper trade log inserts.
- `kalshi_btc15/collector.py`: finds BTC 15-minute markets, logs market details, and saves snapshots.
- `kalshi_btc15/model.py`: simple fair-value model using distance, volatility, and momentum when available.
- `kalshi_btc15/paper_trader.py`: paper-only YES/NO execution simulator using ask for buys and bid for sells.
- `kalshi_btc15/backtest.py`: runs the paper trader over saved snapshots and prints performance reports.
- `kalshi_btc15/cli.py`: command-line entry point.
- `.env.example`: complete environment variable template.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
Copy-Item .env.example .env
```

If `python` is not on PATH, install Python 3.10+ and enable "Add python.exe to PATH".

If you see `ZoneInfoNotFoundError: No time zone found with key America/New_York`, reinstall the project dependencies inside the active virtual environment:

```powershell
python -m pip install -e .
```

## Environment

Copy `.env.example` to `.env`. The defaults are safe:

```dotenv
SAFETY_MODE=true
PAPER_TRADING_ONLY=true
USE_SAMPLE_DATA=false
LOG_LEVEL=INFO
KALSHI_ENV=prod
KALSHI_API_KEY_ID=
KALSHI_PRIVATE_KEY_PATH=
KALSHI_SERIES_TICKER=KXBTC15M
KALSHI_CF_INDEX_ID=BRTI
DATABASE_PATH=data/kalshi_btc15.sqlite3
SNAPSHOT_INTERVAL_SECONDS=1.0
ORDERBOOK_DEPTH_LEVELS=10
PAPER_STARTING_CASH=1000
PAPER_TRADE_QUANTITY=1
PAPER_ENTRY_EDGE=0.03
PAPER_EXIT_EDGE=0.005
PAPER_MAX_POSITION_PER_MARKET=5
PAPER_MAX_SPREAD=0.08
PAPER_TAKER_FEE_RATE=0.07
BACKTEST_MIN_SNAPSHOTS_PER_MARKET=2
BACKTEST_COOLDOWN_SECONDS=30
BACKTEST_MAX_TRADES_PER_MARKET=2
MIN_GROSS_EDGE=0.03
MIN_NET_EDGE_AFTER_FEES=0.02
MIN_EXPECTED_PROFIT_AFTER_FEES=0.01
MIN_HOLD_SECONDS=10
MIN_EXIT_GROSS_PROFIT=0.03
EXIT_ONLY_IF_NET_PROFITABLE=true
MAX_HOLD_SECONDS=180
STOP_LOSS_NET=-0.05
FEE_SENSITIVITY_FEE_PER_CONTRACT=0.01
```

## Run Commands

Initialize or migrate the database:

```powershell
python -m kalshi_btc15.cli init-db
```

Run the collector once with fake sample data:

```powershell
python -m kalshi_btc15.cli collect --sample-data --once
```

Run the collector once against Kalshi public REST market data:

```powershell
python -m kalshi_btc15.cli collect --once
```

Run the collector for 10 minutes:

```powershell
python -m kalshi_btc15.cli collect --duration 600
```

Run the collector for 60 minutes:

```powershell
python -m kalshi_btc15.cli collect --duration-minutes 60
```

Reset the SQLite database:

```powershell
python -m kalshi_btc15.cli reset-db
```

Run the paper trader/backtester:

```powershell
python -m kalshi_btc15.cli backtest
```

Example with stricter entry timing filters:

```powershell
python -m kalshi_btc15.cli backtest --max-seconds-to-expiration 600 --exclude-first-seconds-of-market 120
```

Useful backtest overrides:

```powershell
python -m kalshi_btc15.cli backtest --fee-per-contract 0.01 --min-gross-edge 0.07 --min-net-edge-after-fees 0.04 --min-expected-profit-after-fees 0.02 --min-hold-seconds 30 --max-hold-seconds 120 --stop-loss-net -0.08 --max-trades-per-market 1 --cooldown-seconds 60 --min-seconds-to-expiration 60 --max-seconds-to-expiration 600 --exclude-first-seconds-of-market 180
```

Print JSON backtest output:

```powershell
python -m kalshi_btc15.cli backtest --json
```

Run the parameter sweep:

```powershell
python -m kalshi_btc15.cli sweep
```

The default sweep is quick mode and writes all tested rows to `data/sweep_results.csv`.

Run quick mode explicitly:

```powershell
python -m kalshi_btc15.cli sweep --quick
```

Print the top 10 sweep results:

```powershell
python -m kalshi_btc15.cli sweep --top 10
```

Cap the number of combinations:

```powershell
python -m kalshi_btc15.cli sweep --max-combos 500
```

Run the large full grid:

```powershell
python -m kalshi_btc15.cli sweep --full
```

Run the data quality audit:

```powershell
python -m kalshi_btc15.cli data-quality
```

You can also run the module directly:

```powershell
python -m kalshi_btc15.data_quality_report
```

Or run the root script:

```powershell
python data_quality_report.py
```

## Collector Logs

At `LOG_LEVEL=INFO`, the collector logs:

- markets found
- skipped market ticker and reason
- snapshots saved
- BTC price, when available
- YES bid/ask
- NO bid/ask
- target price
- seconds to expiration
- API errors or disconnects

Real snapshots must include BTC price. If the BTC price feed is unavailable, the collector still stores the snapshot but marks it invalid so the backtester skips it.

The current real BTC price source is Coinbase `BTC-USD` spot via `kalshi_btc15/btc_price.py`. It is saved and logged as `external_btc_price:coinbase_spot_btc_usd`. Kalshi crypto markets settle using CF Benchmarks / CFB Real-Time Indexes, so this external spot price is not treated as the official settlement price.

## Test Mode

Use either:

```powershell
python -m kalshi_btc15.cli collect --sample-data --once
```

or set:

```dotenv
USE_SAMPLE_DATA=true
```

When `USE_SAMPLE_DATA=false`, the collector never creates or inserts sample markets.

## Backtest Output

The backtester reports:

- closed completed-market trade count, gross/net win rate, average profit, total P/L, max drawdown, losing streak
- fee sensitivity for current fees, 50% fees, 25% fees, zero fees, and `FEE_SENSITIVITY_FEE_PER_CONTRACT`
- unfinished-market trades in a separate `OPEN / MARK-TO-MARKET` section
- best and worst entry reasons
- average edge vs actual profit
- profit before and after estimated fees, break-even fee per trade, average gross move captured, and fee drag
- entry fee, exit fee, total fees, gross P/L, and net P/L for each trade
- trades skipped due to wide spread
- trades skipped due to missing bid/ask data
- trades skipped because a position is already open, cooldown is active, max trades per market was reached, market is unfinished, or settlement is unavailable
- trades rejected because expected net edge was too small or estimated fees killed the edge
- trades exited net profitable, by stop-loss, or by max hold
- performance by NY hour, UTC hour, time bucket, weekday/weekend, day of week, and seconds-to-expiration bucket
- entry-time diagnostics for seconds after market open and seconds-to-expiration buckets
- hold comparison for current exit logic, 30s, 60s, 120s, and settlement when a market is completed
- stop-loss diagnostics including average time to stop, bucketed stop-loss trades, and stop-loss P/L

Completed round trips are saved in `paper_trade_logs`. Buys use ask prices, sells use bid prices, and no mid-price fills are assumed. End-of-backtest exits are not counted as final realized P/L.

## Parameter Sweep

`python -m kalshi_btc15.cli sweep` defaults to a 288-combination quick grid for gross edge, net edge after fees, minimum exit profit, stop loss, max hold, excluded market-open seconds, and max seconds to expiration. It prints progress every 25 combinations and saves all tested rows to `data/sweep_results.csv`. Use `--full` only when you want the large 38,400-combination grid. Text output shows ranked results and the best zero-fee result; `--json` includes every tested parameter set. Rows that only win with zero fees but lose with current fees are labeled `fee-sensitive/unusable`.

## Data Quality Gaps

The data-quality report calculates average snapshot spacing within collection sessions, so a stopped collector followed by a later restart does not distort the average. Long gaps are still listed separately by market and session.

## Quote Normalization

Kalshi binary markets can expose one side more completely than the other. The collector normalizes quotes before saving:

- If YES bid/ask exist and NO is missing, it derives `no_bid = 1 - yes_ask` and `no_ask = 1 - yes_bid`.
- If NO bid/ask exist and YES is missing, it derives `yes_bid = 1 - no_ask` and `yes_ask = 1 - no_bid`.
- Each quote field has a source column: `yes_bid_source`, `yes_ask_source`, `no_bid_source`, `no_ask_source`.
- Source values are `observed` or `derived`.
- Derived quotes are logged and reported as warnings, but they do not make a snapshot invalid when the normalized bid/ask set is complete.

The backtester uses normalized bid/ask prices and the detailed trade table shows whether entry and exit prices were observed or derived.
