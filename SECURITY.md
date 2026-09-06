# Market Research Hub security

## Secrets

Store API keys only in the local `.env` file. Never commit `.env`, Streamlit secrets, wallet seeds, private keys, database files or sidecars, serialized datasets, screenshots, or exported research records. These local artifacts are covered by `.gitignore`; do not bypass it with `git add -f`.

If a secret is committed, removing the file in a later commit is insufficient. Revoke or rotate the exposed credential immediately and remove it from Git history before publishing.

## Scope

Market Research Hub reads public market data and optional research APIs. It does not need wallet access, exchange trading permissions, seed phrases, or private keys.

Historical simulations and live-validation entries are paper research records. The application does not place orders, connect a wallet, or request exchange-trading credentials. Thesis text, frozen definitions, experiment results and paper entries may reveal private strategy information and remain inside the Git-ignored local database.

Report security problems privately to the repository owner rather than opening a public issue containing sensitive details.

## Local access and outbound data

The dashboard binds to 127.0.0.1 by default with CORS and XSRF protections enabled. It has no multi-user authentication and must not be exposed through a public listener or tunnel without a separate authenticated access layer.

Market collectors request public measurements from the configured data providers. Credentials stay in the ignored local .env file. Authenticated provider requests do not follow redirects. Optional Hermes buttons send the selected question or research payload to the configured provider; a local Hermes process may itself use a remote model. Telegram sends research messages only through explicitly enabled notification features. Neither service is needed for ordinary local exploration or forward processing.

Local handoff notes, phase reports and rebuild planning documents are excluded from publication because they can contain actual research records and machine details. Downloads remain the user's responsibility to share deliberately.

## Security verification

Before publication, scan candidate files and Git history for credentials, inspect outbound requests and error handling, run the tests, and check installed dependencies against current advisories. Scanner reports belong under the ignored data directory. A clean scan reduces risk; it is not a guarantee that no vulnerabilities exist.
