# Security

## Secrets

Store API keys only in the local `.env` file. Never commit `.env`, Streamlit secrets, wallet seeds, private keys, database files or sidecars, serialized datasets, screenshots, or exported research records. These local artifacts are covered by `.gitignore`; do not bypass it with `git add -f`.

If a secret is committed, removing the file in a later commit is insufficient. Revoke or rotate the exposed credential immediately and remove it from Git history before publishing.

## Scope

Strategy Designer reads public market data and optional research APIs. It does not need wallet access, exchange trading permissions, seed phrases, or private keys.

Historical simulations and live-validation entries are paper research records. The application does not place orders, connect a wallet, or request exchange-trading credentials. Thesis text, frozen definitions, experiment results and paper entries may reveal private strategy information and remain inside the Git-ignored local database.

Report security problems privately to the repository owner rather than opening a public issue containing sensitive details.
