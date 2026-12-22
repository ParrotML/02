# Parrot · BTC perpetual research console

A single-process FastAPI application for the **Hyperliquid BTC perpetual with USDC collateral**. The browser shows 15-minute candles, six explainable assessments, venue diagnostics, and a virtual isolated-lot wallet. It uses only public market information. There is no exchange login, signer, order API, wallet library, or connection to funds.

**Paper automation starts off.** Scores are experimental rules. A score of 70 has no probability interpretation. Costs, depth and liquidation are models. Actual simulated losses can exceed both the plan and the configured cap. Same-direction virtual lots are independent here. Hyperliquid normally nets BTC exposure.

## Run locally

Use Python 3.12 on Linux or macOS. Run from this directory.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
APP_ENV=development DATA_DIR=./data uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Open [localhost:8000](http://127.0.0.1:8000). Development mode bypasses login. Keep it on loopback. For local Docker Compose, copy `.env.example` to `.env`, set `APP_ENV=development`, leave `DATA_DIR=/app/data`, and run `docker compose up --build -d`. Use `docker compose down` to stop without deleting the named volume. Compose and Uvicorn are alternatives.

For production use the [Coolify guide](COOLIFY.md). The default is production. It requires a random `DASHBOARD_PASSWORD` of at least 16 characters, HTTPS, and a writable persistent `DATA_DIR`. The password stays in the runtime environment. Sessions expire after 12 hours or a restart. Sign out revokes the browser session. Only the login screen, login handler and simple liveness check are public. Use one replica and one worker. A nonblocking file lock rejects concurrent instances sharing the data path.

## Check the system

```sh
python -m pip install pytest==9.0.2 ruff==0.15.4
pytest -q
ruff check app tests
python -m compileall -q app tests
python -m app.smoke 90
```

For the optional offline browser check, install Playwright with `python -m pip install playwright` and run `CHROMIUM_PATH=/usr/bin/chromium PYTHONPATH=. python tests/browser_check.py`. Adjust the Chromium path for your system. The test starts its own loopback server with a temporary wallet.

The first three checks after installation are offline. The last command opens a temporary set of public feeds with no database or paper trader. It prints channel age, errors, target metadata, FX, candle count and sample coverage. Exit status 1 indicates a missing target prerequisite or trade stream. Allow more time for quiet markets. Avoid repeatedly running the probe alongside the service because it shares exchange IP quotas.

**Verification boundary.** This build environment returned proxy denials for the exchange documentation and all five public-feed probes. Fixture and replay tests exercise protocol assumptions. Live subscriptions, current fee schedules, available symbols, regional hosts and exchange metadata still need confirmation on a permitted network. Check Data feeds, then inspect the diagnostic output before enabling paper entries. A healthy process can have zero healthy markets.

## How the system works

- `app/collectors` owns public WebSocket subscriptions and bounded HTTP polling. Reconnects use jittered backoff. Hyperliquid information requests share a paced limiter. The browser never starts collectors. HL, BN, BY, OK and CB mean Hyperliquid, Binance, Bybit, OKX and Coinbase. S and P denote spot and perpetual. A pulse records transport activity. Each price, trade and context field has a separate expiry.
- `app/state` holds deduplicated trades and bounded minute and quarter-hour aggregates. Trade time determines the open minute. Once sealed, late trades cannot rewrite a bucket. No raw tick archive is kept. Native signed and absolute notionals, BTC volume, and signed and absolute converted notionals are stored separately. Hyperliquid execution uses its native book. For q USDT per USDC, BTCUSDT divided by q gives BTCUSDC. USD normalization prefers USDT/USD, then USDC/USD divided by q, then a marked unit-USDC proxy. The peg guard trips beyond 15 bps.
- `app/algo1` computes provisional assessments every two seconds. The first clock advance across a UTC boundary seals the last observed 15m candle and its evidence before processing the next event. A missing closing interval has no reference label or entry. The recorded close is the last available observation and may differ from a later exchange correction. REST repairs candle history only. Flow, books, sampled positions and historical signals are never synthesized. Disconnects and offline intervals are stored as gaps.
- `app/algo2` handles sizing, fills, funding and stops with Decimal quantities and cash. Risk checks run on mark, midpoint and book updates and on the supervisor timer. A single decision follows risk processing at each 15m close. Browser actions and config changes are serialized. Existing lots keep the entry policy.
- `app/storage/db.py` uses SQLite WAL, schema versioning, a serialized aiosqlite writer and transactions for checkpoints, ledger and observations. Restart verifies the cash identity and consecutive ledger entries, restores aggregates and open positions, and waits for fresh market data. New exchange events never replay hypothetical fills during downtime. Candle and interval caches retain two days at one minute and ten days at 15m on disk. Observations, outcomes, configurations, cash history, equity, alerts, resets and gaps are retained. Monitor disk and back up regularly.
- `app/static` is plain HTML, CSS and JavaScript. The chart is [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/) 4.2.3, Copyright © 2025 TradingView, Inc., distributed locally under [Apache 2.0](app/static/vendor/LICENSE). No Node runtime or frontend compilation is needed.

### Read the assessments

Select a card for the actual inputs, units, lookbacks, weight redistribution and opposing evidence. Coverage measures available original weight after quality discounts. Invalid values are excluded. Expanding rank and signed-scale baselines require 20 valid closed samples and use at most 672. Session scaling prefers the same eight-hour UTC block. Scores using direct ratios or explicit thresholds do not require an empirical baseline.

| Question | Interpretation |
| --- | --- |
| Direction | Positive is bullish. Above 30 or below −30 defines bias. The 12h and 24h contexts combine signed venue flow, volatility-scaled momentum, Coinbase premium, price/OI and a wallet sample. Conflicting horizons have no combined edge. |
| Pressure | Strength toward the shorter bias. Neutral bias leaves this unavailable. Symmetric impact probes stop at visible depth, up to $2M. Breadth counts independent venues. |
| Persistence | Positive supports the prevailing 4h trend. Above 35 suggests continuation, below −35 reversal risk. Reported liquidation activity is partial and venue-specific. |
| Patterns | Causal 16/48-bar sweeps, compression, two-close acceptance, absorption, wallet concentration, flags, and confirmed swings with weaker CVD. Inspect formation, invalidation and confirmation conditions. |
| Entry | Separate long and short quality. Rolling 24h typical-price VWAP, actual trade profile in $25 bins, local basis, peg, taker flow, depth change and costs. An initial score-70 sizing probe estimates cost. The final score triggers a fresh constrained solve. |
| Exit | Side-specific divergence, spot/OI withdrawal, visible resistance, absorption, wallet change, stretch, funding and reported liquidations. Closing a lot never implies an opposite entry. |

The top 30 public wallets are ranked by observed buyer and seller participation over approximately four hours in five-minute bins, from a bounded pool of 5,000 addresses. A matched poll pair must span at least 40 seconds. At least five matched wallets and 60% coverage are required. Finite reported liquidation prices are grouped within 1%, 2%, 3% and 5% of mark. These are sample exposures. Neither liquidation volumes nor opening intent can be inferred from net position changes. Binance force-order reports are snapshots. Bybit allLiquidation reports position side and a bankruptcy price. Order book updates are snapshots and cannot establish spoof intent.

**Cold start** can take more than 24 hours. The chart can populate from REST quickly. Entries require complete flow and profile windows, agreement between horizons, fresh target data, two external spots and two external perps, and 70% default evidence coverage for the core scores. Missing minutes, a restart or unavailable FX can extend warm-up. Only the configured paper switch enables new entries.

### Check the wallet

At entry, direction magnitude must reach 35, pressure 50, trend-aligned persistence 25 and aligned quality 65. Settings use fractions for rates and limits. Weight groups normalize to 100. Defaults include $200 starting equity, 10% allocation with $5–100 bounds, four lots, 60% locked margin, 10% open-risk cap, 15-minute cooldown and 0.35% same-side exclusion. Initial equity changes apply at reset.

The solver fixes a recent confirmed invalidation or 1.2 ATR stop with a spread floor. It searches lower leverage first in 10–15×, 16–25× or 26–40× bands, intersecting config and BTC tiers. It rounds quantity down and enforces $10 minimum entry notional. A book walk, 3 bps adverse slippage per fill, 4.5 bps taker fees, 10 bps gap and the greater of 2 bps or four hours of adverse funding inform the default $2–5 budget. Maker fees are unused. Depth is shared until a new book timestamp. Maintenance uses half the inverse tier leverage with cumulative deductions. The planned stop must fit within 65% of modeled liquidation distance.

Mark triggers liquidation first, then stops. The next executable depth determines actual fills. Insufficient exit depth leaves the remainder pending. A 60–79 urgency score and net executable gain above 0.5% of reserved margin permit one half exit. At 80, an opposing continuation, or linked invalidation, the lot closes subject to depth. Breakeven and 0.75 ATR trailing start at 1R and 1.5R of peak executable net gain. R uses initial stressed risk. Pause blocks entries while exits remain active. Manual close requests use the same depth ledger.

Cash equals initial funds plus realized gross price P&L plus signed funding less fees. Equity adds mark P&L. Free margin uses the lesser of cash and equity less reserves. A partial exit releases proportional reserves. The return denominator is original lot margin. Funding uses negative signed BTC times the observed boundary oracle times the hourly rate. Estimates are reconciled by cash deltas when history arrives. A missing boundary oracle cannot be recovered from an OHLC candle. Unpriced obligations block entries. Rate history is bounded to 500 hours. Reset requires closing all lots and typing RESET. It pauses entries and archives the prior session, including unresolved obligations without further adjustments.

### API and research

- `GET /healthz` checks liveness. Authenticated `GET /readyz` returns 503 while the target is unavailable.
- `GET /api/snapshot`, `/api/candles`, `/api/trades?limit=50&offset=0` and `/api/config` return JSON. `/ws/dashboard` delivers latest state every two seconds with a send deadline.
- Same-origin JSON POSTs to `/api/config` and `/api/actions` save settings and handle pause, close, close_all and reset.
- `/api/export/features.csv`, `/api/export/trades.csv` and `/api/export/equity.csv` stream rows. Optional `start` and `end` are inclusive UTC dates in YYYY-MM-DD. Time fields use Unix seconds. Structured evidence and accounting detail are JSON columns. Exact Decimal amounts inside stored JSON use a `$decimal` string wrapper.

A complete label requires the next 48 or 96 contiguous target candles. Return, long favorable and signed adverse excursions divide future close, high and low by the immutable reference and subtract one. Negate and swap extremes for shorts. Incomplete windows have null returns. Outcomes never enter the scoring path.

For future evaluation, freeze versions, split chronologically and walk forward. Purge observations whose outcome overlaps each validation boundary and embargo at least the label horizon. Compare against naive and cost-aware baselines, ablate each feature group, and report coverage, sample size, turnover, drawdown and uncertainty by regime. Fit any probability calibration on held-out historical folds only, then assess reliability and Brier scores on untouched later periods. No training or performance claims are included.

Unsupported optional modules include Deribit options and GEX, additional oracle venues, Ironflow, macro, ETF and chain flows, incremental order-event inference and user fill subscriptions.

### Protocol references for deployment checks

[Hyperliquid WS](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions) · [Info](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) · [Liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations) · [Fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees) · [Binance USD-M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect) · [Bybit](https://bybit-exchange.github.io/docs/v5/ws/connect) · [OKX](https://www.okx.com/docs-v5/en/) · [Coinbase](https://docs.cdp.coinbase.com/exchange/websocket-feed/channels)
