# Price Channel Assistant

Price Channel Assistant is a local Hyperliquid channel-reaction research app. It detects moving price channels, records what happens when markets reach their boundaries, and compares a current interaction with previously completed events.

It is research software, not an execution bot. It does not connect a wallet, place trades, or require exchange trading permissions.

## Current design

The Streamlit dashboard has three pages:

### Channel Assistant

1. Choose a Hyperliquid market and timeframe.
2. Select **Find channels**.
3. Choose the detected channel that best matches the structure being studied.
4. Select **Analyze reaction**.
5. Review the observed boundary behavior and provisional rejection, breakthrough, and unresolved estimates.

Guidance comes from completed comparable events. The system prefers exact-asset evidence, then asset class plus liquidity group, then the broader qualified universe. If the sample is inadequate, the app reports insufficient evidence instead of inventing a percentage.

### Boundary Opportunities

This page lists recently scanned markets currently within 0.75 ATR of a detected boundary. It shows:

- Asset and timeframe
- Upper or lower boundary
- Current distance in ATR
- Rejection, bounce, breakout, breakdown, or unresolved bias
- Historical projection percentage
- Comparable-event count and evidence maturity
- Last observation time

Results can be filtered and sorted by timeframe, boundary, distance, projection, evidence, or asset. Selecting a row carries its market and timeframe into Channel Assistant. This page reads the existing event database; it does not create a second dataset.

### Pattern Research

This page summarizes repeated behavior across completed channel contacts. It shows outcome rates and developing condition groups with sample size, evidence maturity, ATR-normalized movement, and resolution time.

Filters narrow the research by timeframe, boundary, asset class, liquidity group, market, and live versus backfilled source. Pattern cards are recalculated from current evidence and limited to the strongest results; they do not accumulate as permanent UI objects.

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

The Channel Assistant sidebar contains the normal controls:

- **Start / Stop** controls the independent collector.
- **Scan markets now** requests another full-universe scan.
- **Refresh status** only reloads the displayed state; it does not trigger a scan.
- **Run historical backfill** builds a price-only baseline in the background and safely skips duplicates.
- **Start automatically when I sign in** creates a user-level Windows Startup entry without requiring administrator access.

The collector survives browser and dashboard closure. Its supervisor restarts the collector after a crash and prevents duplicate instances.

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
- Fees, slippage, execution quality, and live risk management are not simulated.
