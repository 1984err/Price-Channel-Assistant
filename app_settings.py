from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"


def save_secret(name: str, value: str) -> None:
    """Update one .env value without displaying or returning any other secrets."""
    clean = value.strip()
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    replacement = f"{name}={clean}"
    updated: list[str] = []
    found = False
    for line in lines:
        if line.strip().startswith(f"{name}="):
            updated.append(replacement)
            found = True
        else:
            updated.append(line)
    if not found:
        updated.append(replacement)
    temporary = ENV_FILE.with_suffix(".env.tmp")
    temporary.write_text("\n".join(updated).rstrip() + "\n", encoding="utf-8")
    os.replace(temporary, ENV_FILE)
    os.environ[name] = clean
    load_dotenv(ENV_FILE, override=True)
