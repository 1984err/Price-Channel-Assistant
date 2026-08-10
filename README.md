# Price Channel Assistant

Local research dashboard for evaluating reactions at moving price-channel boundaries on Hyperliquid perpetual markets.

It does not place trades, connect a wallet, or require exchange credentials.

## What it does

1. Finds and ranks rising, falling, and flat channel candidates.
2. Determines whether price is near the upper boundary, lower boundary, or middle.
3. Evaluates an observed rejection or bounce using price behavior and public Hyperliquid data.
4. Records setups and forward outcomes locally for research.
5. Optionally adds FRED macro context and a local Hermes review.

The app avoids recommending trades in the middle of a channel. A warning about breakout pressure means to avoid the expected rejection trade; it is not a recommendation to chase the breakout.

## Windows setup

Requirements: Windows and Python 3.11 or newer.

From CMD or the VS Code terminal:

```cmd
setup.cmd
```

This creates `.venv`, installs the packages in `requirements.txt`, and creates a private `.env` from the safe template if one does not already exist.

Start the dashboard:

```cmd
run_dashboard.cmd
```

Stop it:

```cmd
stop_dashboard.cmd
```

The launcher binds only to `127.0.0.1` and selects an available port from 8510–8599, so it can run beside other local applications.

## Optional API keys

Open `.env` in VS Code and add only the keys you have:

```text
FRED_API_KEY=
COINGLASS_API_KEY=
HERMES_API_URL=
HERMES_API_KEY=
HERMES_MODEL=hermes
```

Hyperliquid market data does not require a key. An unpaid CoinGlass key may return `Upgrade plan` and provide no additional data.

Never commit `.env`. It is intentionally ignored by Git. `.env.example` contains names only and is safe to commit.

## Using the app

1. Choose a Hyperliquid market.
2. Choose a timeframe.
3. Select **Find channels**.
4. Review the ranked channel candidates.
5. Select the channel that best matches the visible structure.
6. Select **Analyze selected channel**.

## Tests

```cmd
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
```

## Local files and privacy

These files remain on the computer and are excluded from Git:

- `.env` and other environment variants
- `.venv`
- `data/channel_edge.db` and its SQLite support files
- captured screenshots and exports
- process/port files, caches, logs and editor settings

The database contains saved market snapshots, analyzed setups and forward outcomes. Back it up separately if the research history matters to you.

Before publishing, verify ignored files with:

```cmd
git status --ignored
```

Do not use `git add -f` on ignored secrets or database files.

## Data currently used

- Hyperliquid completed candles
- Mark and oracle prices
- Funding and open interest
- Recent market-order flow
- Visible order-book imbalance and spread
- Market volume and session context
- Optional FRED macro series

Hermes can explain or challenge a setup, but it cannot alter the deterministic score or journal record.

## Important limitations

- This is research software, not financial advice.
- Automatic channels are mathematical candidates, not objective market truth.
- Public order-book snapshots can be spoofed and do not reconstruct historical depth.
- Open-interest history accumulates locally from first use.
- Probabilities require enough recorded comparable outcomes and proper forward validation.
- Fees, slippage and live execution are not included.

## Repository safety checklist

Before the first GitHub push:

1. Confirm `.env` is ignored.
2. Confirm `data/channel_edge.db` is ignored.
3. Review `git diff --cached` for keys or personal data.
4. Keep the repository private while experimenting if desired.
5. Never add wallet seeds, private keys or exchange trading credentials—the app does not need them.
