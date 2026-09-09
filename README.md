# Market Research Hub

**Explore ideas. Test with data. Understand the evidence.**

https://github.com/user-attachments/assets/8cdc7661-be0c-43b0-9213-ca9bedd12192

Market Research Hub is a local workspace for evaluating market theories. Bring a question, make it measurable, explore recorded data, and decide whether it deserves a test on fresh observations. Keep the question, evidence, limitations and next decision together.

Its purpose is to help you understand what the evidence means, including when it is too weak or incomplete to answer. Strategy development is a possible later step; a positive average is not proof of a useful relationship or a profitable strategy.

## What it does today

| Area | What you can do |
|---|---|
| **Ask & Explore** | Save questions and clarifications, review a supported measurement, and run a descriptive check against local data. Optional Hermes assistance is manual. |
| **Forward Tests** | Review and freeze a behavior comparison, collect fresh observations, inspect missingness and matching, and receive one decision at a fixed end date. |
| **Research Library** | Find questions, explorations, tests and archived studies; inspect evidence and stopping reasons; create linked follow-up questions. |
| **Data & Settings** | Check collection health, source coverage, storage and optional connections; start or stop collection. |

The primary exploration and behavior-test workflow supports BTC and ETH, one measurement with an above/below threshold, and 1-, 4- or 24-hour price outcomes. Exploration periods are 7, 30, 60 or 90 days. Availability depends on what has actually been collected.

Interpretation uses a limited set of local rules and editable choices. It does not understand or implement arbitrary theories. Unsupported first-touch events, complex sequences or multiple conditions need a suitable detector or study module; the original question remains saved.

Opening a page, saving a question or creating a follow-up does not start an AI call or a forward test. Collection is an independent local process. The app does not place orders or connect a wallet.

## From a theory to an answer

1. **Ask and clarify.** Preserve the original idea and review what the app proposes to measure.
2. **Explore recorded data.** Inspect the comparison, sample size, missing observations and alternative explanations. That period is recorded as viewed evidence.
3. **Review a forward contract.** Choose the direction, useful difference and duration before fresh observations arrive. Starting requires an explicit action.
4. **Follow the evidence.** Check collection, admitted observations, eligible matches and unresolved outcomes. Interim numbers remain descriptive.
5. **Finish and learn.** Read the fixed decision and limitations. A follow-up needs a new definition and fresh evidence.

With insufficient pilot history, the app creates a **calibration run**. It helps measure comparison frequency and variation; it cannot confirm the idea even if its observed difference is positive. A confirmation test has additional planning, evidence-quality and uncertainty requirements.

Behavior outcomes are sampled Hyperliquid mark-price changes. They do not model executable entries, fees, slippage or profit. Missing outcomes stay missing; later prices cannot repair an expired outcome. Stopping early does not reject the theory.

The intended longer-term path is **theory → critical review → quick data check → fresh test → strategy model → paper validation**. A unified path through all these stages is not yet implemented. See [ROADMAP.md](ROADMAP.md) for priorities and boundaries.

## Studies and critical review

The library retains original evidence types, lifecycle reasons and links between related questions. Old VWAP and channel bookmarks open archived library records; those built-in collectors remain retired. Historical reports are not recertified by the newer forward-test engine.

Secondary tools retain legacy study definitions, simulations, paper-validation records and manual AI reviews. Reusable historical modules include band excursions, breakouts, reclaims, momentum, relative strength, participation and fixed two-condition sequences. A prospective order-flow transition module uses live synchronized measurements. These capabilities do not mean every natural-language theory can be tested automatically.

Hermes reviews are instructed to challenge mechanisms, data leakage, selection bias, costs and competing explanations. They are advisory and run only when requested. They cannot activate a study or promote a result. A consistent critical research brief for every theory is planned, not yet universal.

## Data that works together

Shared collection records Hyperliquid candles and market measurements, funding, open interest, trades and visible order-book information. Binance spot and USD-M futures public streams contribute where exact symbol mappings exist. Cross-exchange buckets retain source timestamps, latency and alignment validity. Optional Coinalyze integration adds derivatives context.

Compact context adapters cover:

- DefiLlama USD stablecoin supply;
- official Treasury 2-year and 10-year yields and the New York Fed effective federal funds rate;
- partial ETF holdings-based estimates, plus reported ETF-flow CSV imports with provenance;
- BTC/ETH latest ETF report snapshots and market/BTC volatility through a configured CryptoDataAPI key.

Provider availability and account entitlements can change. Data & Settings shows actual source and series freshness. ETF holdings estimates are partial and may be stale; they do not measure all institutional activity. CryptoDataAPI ETF snapshots have an unverified trading date: capture time and provider time are separate, repeated snapshots are not summed, and an unchanged report does not mean zero inflow. Volatility coverage depends on the supplied series; missing values are not filled with invented values.

A measurement date is not necessarily its availability date. Context retains first-capture timestamps and append-only revisions. Exploration and forward consumers use availability-aware queries; downloading historical values today does not make them available to a past test.

### Storage and continuity

Shared market snapshots use compressed Parquet. SQLite stores definitions, evidence references, compact results and research history. Default budgets include 10 GiB for canonical storage, 4 GiB for raw snapshots, 256 MiB for context, 256 MiB for exploration archives and 128 MiB for forward evidence. These are separate write guards, not one filesystem-wide quota.

Raw snapshots normally expire after 45 days. Budget pressure may remove older unpinned partitions sooner while retaining the most recent two days. Available fields are summarized before removal; summaries cannot reconstruct full order flow. Forward contracts preserve compact admission and outcome inputs so their evidence does not depend on keeping every raw order-book snapshot.

Keep the computer awake and connected during local collection. The supervisor can recover an exited or stalled collector while the machine is running; it cannot collect through sleep, shutdown or loss of connectivity. Collection and ordinary test processing make no AI calls and do not require an open chat or dashboard.

## Install and run

Windows with Python 3.11 or newer:

```cmd
setup.cmd
run_dashboard.cmd
```

The dashboard normally opens at `http://127.0.0.1:8510`. In **Data & Settings**, check the collector and use **Start collection** if it is stopped. Enable **Start research automatically when I sign in** if desired. Opening the dashboard alone does not start collection.

To run a collector directly in a terminal instead of the managed background service:

```cmd
collect_data.cmd
```

Avoid starting a second collector alongside an existing managed instance. Stop the dashboard with `stop_dashboard.cmd`; manage the independent collector through Data & Settings.

Setup creates the ignored `.env` from [.env.example](.env.example). Optional keys can also be entered in Data & Settings. No wallet or exchange-trading credentials are required. Common controls include:

| Setting | Default / purpose |
|---|---|
| `RESEARCH_MARKETS` | Blank selects eligible high-volume markets at collector startup. |
| `RESEARCH_MAX_ASSETS` | 12 markets in the shared collection universe; primary question comparisons remain BTC/ETH. |
| `COLLECTOR_INTERVAL_SECONDS` | 300 seconds between main scans. |
| `CANONICAL_FLOW_SECONDS` | 30-second cross-exchange buckets. |
| `CROSS_EXCHANGE_MAX_SKEW_SECONDS` | 10-second alignment allowance. |
| `RESEARCH_RAW_RETENTION_DAYS` | 45 days of raw retention, subject to budgets. |
| `RESEARCH_STORAGE_CAP_GB` | 10 GiB canonical storage guard. |
| `RESEARCH_RAW_STORAGE_CAP_GB` | 4 GiB raw snapshot guard. |
| `CONTEXT_STORAGE_CAP_MB` | 256 MiB context limit. |

Restart collection deliberately to refresh universe membership. `RESEARCH_RAW_RETENTION_DAYS` replaces the older `RESEARCH_RETENTION_DAYS` setting.

## Privacy, optional services and limitations

The dashboard binds to localhost with CORS and XSRF protection. It has no multi-user authentication and should not be exposed publicly without an authenticated access layer. Credentials, databases, logs, local phase reports and research exports stay outside Git. See [SECURITY.md](SECURITY.md).

Optional Hermes actions send selected questions or research to the configured provider; a local Hermes process may itself use a remote model. Explicitly enabled legacy Telegram notifications send paper-research messages, never orders. The primary behavior-test engine sends neither alerts nor AI requests automatically.

Historical candle simulations cannot establish queue position or exact intrabar sequence. Historical full-depth order flow cannot be reconstructed from candles. Current-universe research may have survivorship limitations. Statistical safeguards do not eliminate false positives or establish causation. Real-money execution is outside the app.

## Development and compatibility

Install development dependencies and run checks:

```cmd
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe system_audit.py
```

The system audit performs an idempotent migration, disables retired generic alert rules, catalogs evidence and checks database integrity. Data & Settings exposes its report.

Older database filenames, migration keys, Windows startup identifiers, repository URL and legacy bookmark routes remain compatible with existing installations. The product name is **Market Research Hub**; this branding change does not rewrite saved contracts or historical research records.
