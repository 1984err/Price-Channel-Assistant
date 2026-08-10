from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Any

import requests

HERMES_ROOT = Path(os.getenv("LOCALAPPDATA", "")) / "hermes" / "hermes-agent"
HERMES_PYTHON = HERMES_ROOT / "venv" / "Scripts" / "python.exe"
HERMES_LAUNCHER = HERMES_ROOT / "hermes"


def configured() -> bool:
    return local_available() or bool(os.getenv("HERMES_API_URL"))


def local_available() -> bool:
    return HERMES_PYTHON.exists() and HERMES_LAUNCHER.exists()


def _prompt(payload: dict[str, Any]) -> str:
    return (
        "You are the adversarial reviewer for a trading research tool. Use clear, direct trade language and avoid "
        "jargon such as fade, risk-on, confluence, or conviction. Do not change the numeric score, "
        "invent data, or give personalized financial advice. Return a concise review with exactly three "
        "headings: Thesis, Strongest failure case, Missing evidence. Explicitly flag correlated signals.\n\n"
        + json.dumps(payload, default=str)
    )


def _review_local(prompt: str) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    completed = subprocess.run(
        [str(HERMES_PYTHON), str(HERMES_LAUNCHER), "--oneshot", prompt, "--ignore-rules"],
        cwd=str(HERMES_ROOT), capture_output=True, text=True, timeout=120,
        creationflags=flags,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()[-1] if completed.stderr.strip() else "unknown local error"
        raise RuntimeError(f"Local Hermes failed: {detail}")
    return completed.stdout.strip()


def review_setup(payload: dict[str, Any]) -> str:
    """Call an OpenAI-compatible Hermes endpoint. Numerical scoring remains local."""
    prompt = _prompt(payload)
    if local_available():
        return _review_local(prompt)
    url = os.environ["HERMES_API_URL"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if os.getenv("HERMES_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['HERMES_API_KEY']}"
    response = requests.post(url, headers=headers, json={
        "model": os.getenv("HERMES_MODEL", "hermes"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
    }, timeout=45)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]
