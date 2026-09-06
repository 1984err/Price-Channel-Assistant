# Research workspace

A neutral workspace for market questions: clarify an observation, explore available data, and decide whether fresh testing is worthwhile. Strategy research is optional. A positive average or an unclear result should not be mistaken for a reliable finding.

The question workflow, frozen forward tests and searchable research library are implemented. Local rebuild reports and handoff notes are excluded from Git because they contain actual research records and machine details.

## Four places to work

- **Ask & Explore** is the landing page. Save questions, clarify measurements, and run descriptive local-data explorations. Hermes is optional and manual. The old `/Ask_Explore` bookmark still works.
- **Forward Tests** reviews and freezes behavior contracts, collects fresh matched comparisons, explains uncertainty and missingness, and makes one scheduled decision. Insufficient pilot history produces a calibration run that cannot confirm the relationship.
- **Research Library** searches saved questions, explorations, forward tests, archived studies, frozen legacy definitions and unfrozen proposals. Records retain their evidence type, limitations and lifecycle reason. A distinct follow-up links back to its source without reusing old evidence as untouched confirmation.
- **Data & Settings** shows collection health, coverage, storage, source connections and operational controls.

VWAP and channel pages have been replaced by library records. Their old bookmarks open the corresponding record, without retired study controls. Useful observations remain; neither retirement nor stopping early is treated as proof that a relationship failed. The library also links to the older study workshop and saved AI reviews as secondary tools. Those pages are not part of the main navigation.

Nothing about opening the workspace, browsing the library or making a follow-up starts an AI call or a forward test. Shared background collection runs independently and is controlled in Data & Settings. The app does not place trades, connect a wallet or promise profits.

## Interpreting results

Exploration describes viewed data. A behavior test compares sampled price changes with ordinary periods under a frozen definition; it does not model fills or profitability. Missing data remains missing, and later prices cannot repair expired outcomes. A final range can support a useful difference, rule out the chosen useful improvement, or remain inconclusive. Statistical assumptions and the actual amount of evidence still matter.

The legacy trading workshop retains its separate requirements for explicit entries, stops, targets, fees, slippage, carry, controls, chronological validation, independence and search budgets. Its old reports are historical context; a positive live-paper average alone can no longer promote a study.

## Supported study structures

Reusable historical modules currently support:

- band excursion and mean reversion;
- compression and breakout;
- reference cross or reclaim;
- momentum continuation or reversal;
- relative-strength continuation or convergence;
- unusual volume and participation;
- a fixed two-condition sequence.

A prospective order-flow transition module is also available. It uses synchronized live measurements because the app cannot reconstruct historical full-depth order flow from candles.

The specialized VWAP and channel studies keep their own evaluators and pages. A fundamentally different thesis requires a tested reusable module; the app will not force it into an invalid template.

## Data collection

The shared collector records:

- Hyperliquid candles, market universe, liquidity, funding, open interest, oracle basis, trades, spread, visible depth, and book imbalance;
- Binance spot and USD-M futures public streams where an exact symbol mapping exists;
- synchronized 30-second cross-exchange buckets with source timestamps, latency, and alignment validity;
- compact outcomes for eligible active user studies; the retired built-in VWAP and channel studies stay stopped;
- optional Coinalyze derivatives evidence when a key is supplied.

Daily context adds free DefiLlama USD stablecoin supply, official Treasury 2-year/10-year yields, the New York Fed effective federal funds rate, and Xoomar BTC/ETH ETF holdings-based estimates. ETF estimates cover only some funds and several fund series are stale. They are separate from reported ETF net flows and do not represent all institutional activity. Settings shows each fund's latest date and supports reported-flow CSV imports with provenance. No paid subscription is required for these integrations.

With `CRYPTODATA_API_KEY` configured, the collector also stores BTC/ETH latest ETF report snapshots every six hours and market/BTC volatility daily. The tested free plan provides these endpoints. ETF `time` is not a verified trading date, so our capture date and the provider timestamp are stored separately and repeated snapshots are never summed as daily flows. The app does not infer that an unchanged report means zero flow. Missing volatility remains missing; the free volatility endpoint supplies BTC-specific and market-wide values, not ETH-specific implied volatility.

The separate `data/context.db` keeps first-capture timestamps and append-only revisions. Historical measurements downloaded today are not treated as information available to an earlier forward test. Missing values remain missing. Exploration and forward-test consumers must use the availability-aware query interface when those workflows are built.

Compressed Parquet stores shared market measurements once. SQLite stores study definitions, lifecycle decisions, evidence references, compact outcomes, alerts, and AI memos. Missing or misaligned intervals are recorded and cannot silently count as valid evidence.

Default operating budgets are 10 GiB overall, 4 GiB for raw Parquet snapshots, and 256 MiB for contextual data. Raw snapshots expire after 45 days; raw-budget pressure can remove older unpinned partitions sooner while retaining the most recent two days. Available normalized fields are summarized before removal. Explicitly pinned raw partitions, study definitions and compact outcomes remain. These summaries cannot reconstruct full order flow. Future forward-test workflows must register their evidence pins. Budgets check writes and are not filesystem quotas; temporary files and one in-flight write can exceed the nominal limits.

Settings distinguishes live process status, completed-scan freshness, individual source freshness, and expected-versus-received observation slots. Coverage begins when the updated collector first records expectations and includes later outages. Hourly storage samples include SQLite, Parquet and context; growth estimates require at least 24 hours. The Windows supervisor restarts an exited collector and restarts its child process tree after 20 minutes without scan progress.

## Alerts and paper validation

Telegram credentials are stored once under **Settings**. Each frozen study controls its own alert option.

A study-specific paper alert is available only when:

- the study is in **Live validation**;
- its frozen historical result beat its untouched control after costs;
- it contains an explicit positive horizon, target, stop, fee, and slippage definition.

Messages state the frozen study version, paper entry, stop, target, expiration, and modeled cost. They never place an order. The older generic opportunity-alert system is retired and cannot send messages. Optional channel-study observation messages remain clearly labeled as research observations rather than trades.

## Hermes

Hermes runs only when requested. A study review receives that study’s frozen versions, completed experiments, controlled-search ledger, current evidence, and its prior eight memos. It is instructed to challenge the mechanism, leakage, selection bias, correlated evidence, costs, and alternative explanations.

Hermes may recommend no action. It cannot execute a study, change a threshold, promote a result, or manufacture unavailable data.

## Install and run

From Command Prompt:

```cmd
setup.cmd
run_dashboard.cmd
```

The dashboard normally opens at `http://127.0.0.1:8510`. The collector starts automatically unless it was manually stopped.

To run only the collector:

```cmd
collect_data.cmd
```

Copy `.env.example` to `.env` if setup has not already done so. The real `.env`, databases, logs, process files, screenshots, Parquet data, and research exports are ignored by Git.

Useful settings:

```env
COINALYZE_API_KEY=
CRYPTODATA_API_KEY=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
RESEARCH_MARKETS=
RESEARCH_MAX_ASSETS=12
RESEARCH_MIN_DAILY_VOLUME=1000000
COLLECTOR_INTERVAL_SECONDS=300
FOCUSED_WATCH_SECONDS=60
SECONDARY_RESEARCH_SECONDS=3600
CANONICAL_FLOW_SECONDS=30
CROSS_EXCHANGE_MAX_SKEW_SECONDS=10
RESEARCH_STORAGE_CAP_GB=10
RESEARCH_RAW_RETENTION_DAYS=45
RESEARCH_RAW_STORAGE_CAP_GB=4
CONTEXT_STORAGE_CAP_MB=256
```

Leaving `RESEARCH_MARKETS` blank selects the high-volume eligible Hyperliquid universe at startup. Restart collection to refresh membership; subscriptions and coverage expectations remain consistent during a run. `RESEARCH_RETENTION_DAYS` is superseded by `RESEARCH_RAW_RETENTION_DAYS`.

## Important limitations

- Candle simulations cannot establish limit-order queue position or exact intrabar sequence.
- Historical full-depth order book and rich order flow from before collection cannot be recreated.
- Current-universe historical tests may still have survivorship limitations where old universe membership was not recorded.
- Public-data availability and Hyperliquid HIP-3 history vary by market.
- Statistical safeguards reduce false discoveries; they cannot prove that future performance will match a backtest.
- Real-money execution testing remains outside this application.

## Migration and development

`system_audit.py` performs the final idempotent Strategy Designer cutover. It disables retired generic alert rules, catalogs active and archived evidence, and verifies database integrity without deleting research history. **Settings → System integrity** shows the result. The database keeps its older internal filename for compatibility; this does not affect the product or Git safety.

Run the checks with:

```cmd
.venv\Scripts\python.exe system_audit.py
.venv\Scripts\python.exe -m pytest -q
```

See [SECURITY.md](SECURITY.md) for credential and disclosure guidance.
