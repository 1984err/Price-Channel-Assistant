# Security

## Secrets

Store API keys only in the local `.env` file. Never commit `.env`, Streamlit secrets, wallet seeds, private keys, database files, screenshots, or exported research records.

If a secret is committed, removing the file in a later commit is insufficient. Revoke or rotate the exposed credential immediately and remove it from Git history before publishing.

## Scope

Price Channel Assistant reads public market data and optional research APIs. It does not need wallet access, exchange trading permissions, seed phrases, or private keys.

Report security problems privately to the repository owner rather than opening a public issue containing sensitive details.
