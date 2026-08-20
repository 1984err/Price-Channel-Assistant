# Price Channel Assistant

Price Channel Assistant is a local Hyperliquid channel-reaction research app. It detects moving price channels, records what happens when markets reach their boundaries, and compares a current interaction with previously completed events.

It is research software, not an execution bot. It does not connect a wallet, place trades, or require exchange trading permissions.

## Current design

The dashboard is research-first. Its normal workflow is **detect events → measure outcomes → challenge patterns on later data → promote only durable setups**. It does not require loading a chart or manually requesting generic analysis.

### Strategy Report

The home page is written as an executive trading report. It answers whether the thesis has evidence of edge, shows each actual setup with its win rate and average result, separates promising and failing ideas, reports whether trades are available now, and tracks strategies saved by the user. Technical validation details are collapsed by default.

Controlled tests freeze the diagonal channel before the outcome is known. They evaluate both immediate entry and confirmed rejection-close entry, use candle-by-candle first-hit order, mark a candle that touches both stop and target as ambiguous, and deduct an estimated round-trip cost. Overlapping events for the same market, timeframe, and entry rule are excluded. The collector also records ordinary moments away from a boundary so channel contacts can be compared with a placebo baseline. `VALIDATION_ROUND_TRIP_BPS` sets the estimated all-in cost and defaults to 9 bps.

### Trade Watchlist

This page lists recently scanned markets currently within 0.75 ATR of a detected boundary. A saved diagonal channel must be redetected by the collector before it remains eligible; a price revisit cannot resurrect an obsolete line. Fifteen-minute opportunities use a tighter freshness window than slower timeframes. It shows:

- Asset and timeframe
- Upper or lower boundary
- Current distance in ATR
- Rejection, bounce, breakout, breakdown, or unresolved bias
- Historical projection percentage
- Research tier and later-sample validation status
- Cross-timeframe context and each timeframe's separate research horizon
- Last observation time

Results can be filtered and sorted by timeframe, boundary, distance, projection, evidence, or asset. Opposing channels detected on the same asset and timeframe are collapsed into one conflict row with directional guidance withheld. Selecting **Inspect** opens the saved event metadata without loading market data automatically.

Filters are placed inside an **Apply filters** form, so several choices can be changed without repeatedly reloading the page.

### Strategy Lab

This page tests historical return-into-channel setups rather than opening live paper trades. Its controls are submitted together with **Run this study**, preventing a full recalculation after every dropdown change. It reports decided trades, win rate, average result, simulated P&L, drawdown, asset results and a chronological 70/30 comparison.

**Find the best setup from these filters** is the automatic trade finder. It respects the timeframe, boundary and optional market filters currently selected. Candidate rules are discovered using only the first 70% of matching trades; the untouched later 30% is then displayed separately. Automatic searching currently uses fixed profit targets because older opposite-boundary paths are incomplete.

**Save setup to Strategy Report** freezes the exact filters and adds the strategy to the home report. The collector updates saved strategies hourly as new completed events become available; it never silently changes their definitions.

The automatic finder searches single and paired conditions, collapses near-identical nested results, and keeps discovery data separate from later validation data. Events without sufficient path evidence are excluded. If both stop and target were reached but compacted observations cannot establish which came first, the result is labeled ambiguous and excluded rather than guessed.

Discovered fixed-ATR patterns show their full timeframe, boundary, stop, target and filters and can be applied to the simulator with **Use this setup**. The simulator also exposes an opposite-channel-boundary target for constructing structural alerts, but older event paths often ended after the initial reaction and cannot yet validate a full channel crossing. That mode is visibly marked incomplete and is excluded from automated pattern ranking until extended paths exist.

Use **Create Telegram alert from this setup** to preserve the selected timeframe, boundary, asset, asset class, channel direction, liquidity, CVD and OI filters. Bot creation remains outside the app through Telegram's @BotFather. After pressing Start and messaging the bot once, paste its HTTP API token and select **Connect bot and find chat**; the app verifies the bot and discovers the chat ID automatically. Credentials are stored only in the local gitignored `.env`. Saved alerts can be renamed, paused or deleted. The collector sends at most one message per alert rule and boundary event, and Telegram failures do not interrupt research collection.

Boundary Simulator alerts always require the current fade bias tested by the setup: upper-boundary alerts require rejection and lower-boundary alerts require bounce. Breakout- or breakdown-biased opportunities cannot trigger these alerts.

Each alert includes the current scanned price, projected boundary-center reference entry, ATR, stop and target. Fixed-target rules use the saved ATR stop and reward/risk ratio. Structural rules target the projected opposite moving boundary. These are research reference levels, not guaranteed execution prices.

### Optional event detail

Charts are optional verification only. The inspector loads a saved frozen channel on demand and identifies the latest completed API candle. Hyperliquid's trading screen includes the live forming candle and can therefore show a different latest price or apparent contact. Automatically detected anchors may also differ from a user's manually drawn channel; neither visual is used as the source of the statistical result.

## Background research

The collector monitors a volume-ranked Hyperliquid universe on 15-minute, 4-hour, and daily channels. Each timeframe remains an independent event source. Nearby timeframe agreement or conflict is stored as context rather than required for activation.

An event activates within 0.75 ATR of a detected boundary. The collector stores normalized approach, contact, and after-contact measurements and later labels:

- Strong rejection
- Strong breakthrough
- Break then rejected
- Chop/control

Available public metrics include candles, mark/oracle basis, funding, open interest, taker-flow balance, visible order-book imbalance, spread, volume, and session context. Historical backfill is price-only because old order-flow and book snapshots cannot be reconstructed from the free source.

Collection and statistical guidance do not call an AI model or consume AI tokens. The compact export is designed for later statistical or AI-assisted pattern analysis, but AI-generated conclusions are not currently presented as validated evidence.

## Setup

Requirements: Windows and Python 3.11 or newer.

From CMD or the VS Code terminal:

```cmd
setup.cmd
run_dashboard.cmd
```

The dashboard binds only to `127.0.0.1` and chooses an available port from 8510–8599, allowing it to run beside other local apps.

Stop only the dashboard with:

```cmd
stop_dashboard.cmd
```

## Research controls

The Strategy Report sidebar contains the normal controls:

- **Start / Stop** controls the independent collector.
- **Check markets now** requests another full-universe scan.
- **Refresh** only reloads the displayed state; it does not trigger a scan.
- **Add historical data** builds a price-only baseline in the background and safely skips duplicates.
- **Start automatically when I sign in** creates a user-level Windows Startup entry without requiring administrator access.

The collector survives browser and dashboard closure. Its supervisor restarts the collector after a crash and prevents duplicate instances.

Hyperliquid requests are weight-paced to use roughly half of the documented IP allowance, leaving headroom for the trading interface. Shared market context is cached per DEX, market discovery is reused instead of repeated, slower outcome history is requested only while a 4-hour or daily event needs monitoring, and `429` responses honor Hyperliquid's retry delay. The app and browser still share the same public-IP allowance, so no client can guarantee that another program on the connection will never exhaust it.

The command-line alternatives are:

```cmd
collect_data.cmd
backfill_research.cmd
install_collector_autostart.cmd
uninstall_collector_autostart.cmd
```

## Configuration

`setup.cmd` creates an ignored `.env` file from `.env.example`. Available settings:

```text
RESEARCH_MARKETS=
RESEARCH_MAX_ASSETS=20
RESEARCH_MIN_DAILY_VOLUME=1000000
COLLECTOR_INTERVAL_SECONDS=300
BACKFILL_SCANS_PER_TIMEFRAME=80
FRED_API_KEY=
COINGLASS_API_KEY=
```

Leave `RESEARCH_MARKETS` blank to select qualified markets automatically by 24-hour Hyperliquid volume. Hyperliquid public market data requires no API key. FRED and CoinGlass keys are reserved for optional integrations and are not required by the current core workflow; an unpaid CoinGlass key may provide no usable endpoints.

Never put credentials in `.env.example` or commit `.env`.

## Storage retention

The local SQLite database is intentionally bounded:

- Detailed observations for completed events remain for 30 days.
- Older completed events become permanent one-row summaries containing identity, outcome, phase medians, metric changes, ATR excursions, resolution time, and sample metadata.
- Redundant detailed observations are deleted after successful summarization.
- Market snapshots retain 14 days of detail, reduced 15-minute samples through 180 days, and nothing older.
- Active or unresolved events are never compacted prematurely.

Pattern Research, guidance, and exports combine recent detailed events with permanent summaries automatically.

## Exporting research

Generate a compact one-row-per-event CSV with:

```cmd
export_pattern_dataset.cmd
```

The output is written under `data/exports/` and is excluded from Git because it can contain local research history.

## Tests

```cmd
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
```

## Repository and privacy safety

The repository ignores:

- `.env` and all non-example environment variants
- `.venv` and Python/test caches
- SQLite databases and support files
- Research exports and screenshots
- Collector heartbeats, locks, status, PID, and port files
- Logs and editor settings
- Private-key files and serialized local datasets

Before pushing:

```cmd
git status --short
git status --ignored
git diff --cached
```

Do not use `git add -f` on ignored credentials or research data. If a credential is ever committed, revoke it and remove it from Git history; deleting it in a later commit is insufficient.

## Important limitations

- Automatic channels are mathematical candidates, not objective market truth.
- Projections are descriptive frequencies, not guaranteed trade probabilities.
- Public order books can be spoofed and do not reconstruct historical depth.
- Free historical data cannot recreate old CVD, order-book, or spread conditions.
- Results require adequate samples, walk-forward testing, and holdout validation before any claim of edge.
- Controlled validation deducts a configurable fee/slippage estimate, but it cannot reproduce every user's execution quality or live risk management.
