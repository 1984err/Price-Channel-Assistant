# Price Channel Assistant

Price Channel Assistant is a local, research-first monitor for three connected questions:

> Do mechanically detected channel boundaries add information? What conditions separate respected boundaries from failed ones? When do those relationships persist or disappear?

The app does not assume that a clearer line, an older line, or a line with more contacts is more likely to hold. Those values describe geometry only. The active research focuses on approach behavior, order flow, liquidity, positioning, broader regime, and post-contact behavior. Matched ordinary-price controls are required to determine whether the line contributed anything.

## Current workflow

1. Scan the most liquid Hyperliquid crypto markets for 15-minute lower channels.
2. Mechanically estimate a boundary from at least two separated pivots using only candles available before the newest two candles.
3. Record line clarity, contacts, age, error, violations, and fake-line comparisons as variables—not trade filters.
4. Recheck every nearby detected boundary approximately once per minute.
5. Record the final approach, boundary contact, and whether price returns inside.
6. Capture Hyperliquid, Binance, and optional Coinalyze conditions around contact without approving or rejecting the event from geometry.
7. Send a follow-up when price returns inside after contact.
8. Measure the direct result without imposing a trade: moved at least one ATR inside, accepted at least 0.55 ATR below, or no decisive reaction within 12 hours.
9. Freeze ordinary-price events while price is at least one ATR away from the detected boundary.
10. Match each later boundary contact to an earlier event from the same market using only pre-outcome momentum, volatility, liquidity, spread, and time-block information.
11. Compare recovery rates only after both members of a pair complete the same 12-hour outcome test.

## Main research page

The front page reports the study in trading language rather than exposing collector internals. It shows boundary contacts, completed outcomes, complete streaming-order-flow cases, market/day coverage, conditions currently being mapped, any measurements that separate recoveries from failures, live markets near a boundary, and recent completed cases. A condition remains labeled **Collecting** until enough completed cases exist; exploratory differences require at least five recoveries and five failures and are never presented as validated alert rules.

The **Does the trendline add useful information?** panel monitors the frozen matched-control experiment. Controls must come from the same market, trend regime, liquidity group, and UTC time block; weak matches are rejected. Both paths are evaluated on the same five-minute grid with the same 12-hour outcome rules. The panel reports completed comparisons, independent contact days, recovery rates, market-day-adjusted uncertainty, and average results after a fixed 13-basis-point fee-and-slippage allowance.

The first formal decision occurs after at least 100 completed pairs across 20 market days. If the result remains statistically inconclusive, collection may continue to a maximum of 200 pairs across 40 days. A trendline effect must exceed comparable ordinary-price behavior, survive market-day clustering, and improve net results. Otherwise the predictive trendline thesis is retired; channels may remain available as a visual tool without being presented as evidence of edge.

## Line clarity is not reaction quality

A boundary needs at least two separated pivots so a line can be estimated. The stored clarity measurements include:

- number and age of prior contacts;
- typical contact error normalized by ATR;
- projection stability when individual contacts are removed;
- error when the latest prior contact is held out;
- material violation episodes;
- stability of the parallel upper structure when available;
- performance versus deliberately perturbed fake lines.

These measurements help determine whether the system located a coherent structure. They do not imply that another bounce is more likely. Additional contacts may be helpful, irrelevant, or evidence that available liquidity is being consumed; the data must decide.

Earlier qualified/unqualified records remain stored for audit but do not control the current study, collection, or alerts. Spread and other earlier leads also remain measurements rather than active theses until later untouched evidence supports them.

## Install and run

From Command Prompt:

```cmd
setup.cmd
run_dashboard.cmd
```

The dashboard normally opens at `http://127.0.0.1:8510`. The collector starts automatically unless it has been manually stopped.

To start collection directly:

```cmd
collect_data.cmd
```

## Configuration

Copy `.env.example` to `.env`. The real `.env`, database, logs, process files, and exported research data are ignored by Git.

```env
RESEARCH_MAX_ASSETS=12
RESEARCH_MIN_DAILY_VOLUME=1000000
COLLECTOR_INTERVAL_SECONDS=300
FOCUSED_WATCH_SECONDS=60
SECONDARY_RESEARCH_SECONDS=3600
```

`RESEARCH_MARKETS=BTC,ETH,SOL` may be used to override the volume-ranked universe.

Telegram credentials are optional:

```env
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

Existing credentials from the previous app remain usable. A separate follow-up is sent after an inward recovery is observed.

## Data and privacy

- Primary market data: Hyperliquid public API.
- Optional delivery: Telegram Bot API.
- Historical research remains in `data/channel_edge.db` but is not mixed into the new focused tables.
- New tables begin with `lower_channel_`.
- No API keys are committed.
- The dashboard binds to localhost.

## Why the research was redesigned

An earlier sample suggested stronger geometry separated some outcomes, but that relationship was not stable enough to justify treating line quality as trade quality. The redesigned collector observes all detected contacts and asks what conditions actually separate respect from failure. It also requires a comparison with matched non-boundary behavior before attributing a move to the channel.

## Secondary research

The dashboard includes a separate **Secondary research** page. Crypto 4-hour lower channels, equity 15-minute lower channels, equity daily upper channels, and index 15-minute upper channels currently receive priority tracking but are not validated theses. Remaining asset, timeframe, and boundary cohorts stay visible as early or contradictory studies.

Secondary collection runs at lower frequency and never creates primary Telegram alerts. A cohort can move to the primary page only after reaching the published sample, breadth, later-period, and control-comparison requirements.

## AI Research Inbox

The **AI Research Inbox** gives Hermes a controlled view of the accumulated research. Hermes does not run continuously. The page shows when a review is worthwhile, and it runs only after **Run AI Review** is pressed.

Review readiness is based on independent evidence rather than database growth. A review is recommended after at least ten new matched comparisons across three new market days, or ten new completed boundary outcomes across three new contact days. A weekly review is shown only when meaningful new cases span at least two additional days. Repeated passive observations remain visible as collection activity but never trigger AI usage by themselves.

## Order-flow and derivatives evidence

The focused 15-minute crypto study now records synchronized Hyperliquid execution evidence near each tracked lower boundary: spread, book imbalance, depth within 5/10/25 basis points, top-of-book liquidity, recent taker imbalance, open interest, funding, and oracle basis. These are measurements for later pattern testing; none is treated as a proven signal by itself.

The collector also maintains a continuous Hyperliquid WebSocket stream for the research universe. Raw messages remain in memory and are reduced to 5-second, 30-second, 2-minute, 5-minute, and 15-minute windows when a boundary observation is saved. Stored features include aggressive buy/sell imbalance, traded notional, price response, largest trade, spread behavior, bid-depth changes, and bid liquidity added or removed. This captures the sequence surrounding contact without retaining an indefinitely growing raw order-book archive.

An optional free **Coinalyze** connection adds an external Binance-perpetual reference at boundary interactions: open-interest change, liquidations, long/short positioning, volume, and taker-buy share. Open **Data connections** in the app sidebar, paste the API key, and select **Save and test**. The key is stored only in the ignored local `.env` file and is never written to the research database or repository.

After connecting, **Backfill and retest evidence** enriches eligible recorded contacts that remain within Coinalyze's intraday retention and creates `data/derivatives-evidence-test.json`. The report is exploratory and must be forward-validated before it affects alerts. Hyperliquid HIP-3 markets such as equity and commodity perps are intentionally excluded from Coinalyze enrichment because a crypto-perpetual reference would not represent their underlying order flow.

Each review receives compressed, evidence-based summaries of geometry, contact conditions, outcomes, priority secondary studies, matched controls, recent changes, and collector health. Hermes is explicitly instructed to challenge the channel premise, seek alternative explanations, identify selection bias or leakage, and recommend retiring weak ideas. It produces a saved memo with a proposed frozen test; it cannot change the application itself.

Every review also receives the permanent research mission and a bounded history of the previous eight memos, their evidence cutoffs, sample totals, and review statuses. Hermes must report what changed, revisit earlier recommendations by memo number, and avoid repeating an unchanged idea. After the user asks Codex to review a memo, Codex records whether the recommendation was approved for testing, rejected, or kept under observation. No dashboard decision step is required. This is persistent research memory, not model retraining; current evidence always takes priority over an older memo.

The AI cannot change code, alerts, thresholds, studies, or stored market evidence. A delayed review does not lose data because the deterministic collector continues recording observations independently. If Hermes saves a completed memo but its command-line response returns only a session identifier, the app safely recovers the final assistant response from Hermes's local session database. New memos are automatically ready for discussion with Codex; no separate marking step is required.

## Auto Channel

The **Auto Channel** page is a separate manual charting utility. Select any available Hyperliquid market, timeframe, chart window, and optional slope direction, then press **Draw channel**. It draws one automatic parallel channel with anchors, midpoint, zoom, pan, and price/time hover tools. It produces no probability, analysis, recommendation, research event, or alert.

## Development

```cmd
.venv\Scripts\python.exe -m pytest -q
```

See [SECURITY.md](SECURITY.md) for credential and disclosure guidance.
