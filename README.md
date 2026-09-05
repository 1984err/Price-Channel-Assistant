# Strategy Designer

Strategy Designer is a local research assistant for testing trading ideas. It helps answer a narrower and more useful question than “find me a strategy”:

> Does this clearly defined idea show evidence of an advantage after costs, ordinary-market comparison, later-period testing, and live paper observation—or should we stop studying it?

It does not place trades, connect a wallet, or promise an edge.

## What the app does

1. You describe a measurable thesis in ordinary language.
2. Hermes critiques the idea like a skeptical research committee. It may reject the idea, identify missing data, or map it to an executable study module.
3. The deterministic validator checks the proposed event, outcome, control, costs, evidence minimum, and search budget. AI cannot bypass these rules.
4. You freeze the definition. Any material change creates a new permanent version.
5. Supported studies run with chronological validation, matched controls, modeled costs, conservative candle sequencing, and correlated-market adjustment.
6. The research board gives a plain-language result: stop, redesign, keep collecting, or begin automatic paper validation.
7. Hermes can later review new evidence for one selected study. It remains advisory and cannot change code, alerts, or study state.

Historical simulations are filters for weak ideas, not real fills. A study must survive later untouched evidence before it can enter live paper validation.

## Pages

- **Research board** — the current answer, evidence, comparison, stability, and next decision for every study.
- **Create a study** — thesis critique, frozen definitions, controlled discovery, historical results, paper validation, and study-specific Telegram controls.
- **VWAP return zone** — the preserved specialized VWAP excursion study.
- **Channel study** — the preserved channel-versus-ordinary-price experiment. Channel geometry is measured, not assumed to create an advantage.
- **AI research inbox** — manual, study-specific Hermes reviews with prior memo memory.
- **Settings** — collector health, data quality, storage, public-data connections, Telegram credentials, and migration integrity.

## Research standard

Every reusable study must define these items before results are evaluated:

- the event and trade direction;
- the outcome horizon, target, and stop;
- fees, slippage, and any carry;
- a behavior-specific ordinary-market control;
- minimum events and market days;
- chronological discovery and untouched validation periods;
- an independent evidence unit that prevents one broad market move from counting as many separate confirmations;
- a fixed experiment-family search budget and stopping rules.

The final report uses four evidence levels: **no evidence**, **weak evidence**, **promising but unconfirmed**, or **prospectively supported**. Favorable results never overwrite stopped or failed versions.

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
- compact prospective VWAP, channel, order-flow, and paper-validation outcomes;
- optional Coinalyze derivatives evidence when a key is supplied.

Compressed Parquet stores shared market measurements once. SQLite stores study definitions, lifecycle decisions, evidence references, compact outcomes, alerts, and AI memos. Missing or misaligned intervals are recorded and cannot silently count as valid evidence.

The default storage limit is 10 GB with 180-day retention for shared snapshot partitions. Permanent study definitions and compact outcomes remain. Earlier failed and superseded evidence is catalogued as archived rather than deleted.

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
RESEARCH_RETENTION_DAYS=180
```

Leaving `RESEARCH_MARKETS` blank uses the current high-volume eligible Hyperliquid universe.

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
