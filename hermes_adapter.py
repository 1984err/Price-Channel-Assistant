from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from typing import Any

import requests

HERMES_ROOT = Path(os.getenv("LOCALAPPDATA", "")) / "hermes" / "hermes-agent"
HERMES_PYTHON = HERMES_ROOT / "venv" / "Scripts" / "python.exe"
HERMES_LAUNCHER = HERMES_ROOT / "hermes"
HERMES_STATE_DB = Path(os.getenv("LOCALAPPDATA", "")) / "hermes" / "state.db"
SESSION_ID_PATTERN = re.compile(r"session_id:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)


def configured() -> bool:
    return local_available() or bool(os.getenv("HERMES_API_URL"))


def local_available() -> bool:
    return HERMES_PYTHON.exists() and HERMES_LAUNCHER.exists()


def _prompt(payload: dict[str, Any]) -> str:
    return (
        "You summarize a completed boundary observation for a market research tool. Use clear language and avoid "
        "trading recommendations. Do not invent data, probabilities, causes, or predictive claims. Return a concise "
        "summary with exactly three headings: Observed behavior, Alternative explanation, Missing evidence. "
        "Explicitly flag correlated measurements.\n\n"
        + json.dumps(payload, default=str)
    )


def _saved_session_memo(session_id: str) -> str:
    """Recover the final saved assistant response when Hermes prints only a session id."""
    if not session_id or not HERMES_STATE_DB.exists():
        return ""
    for attempt in range(4):
        try:
            uri = HERMES_STATE_DB.as_uri() + "?mode=ro"
            with sqlite3.connect(uri, uri=True, timeout=3) as conn:
                row = conn.execute(
                    """SELECT content FROM messages
                       WHERE session_id=? AND role='assistant' AND active=1
                         AND content IS NOT NULL AND trim(content)<>''
                       ORDER BY id DESC LIMIT 1""",
                    (session_id,),
                ).fetchone()
            if row and str(row[0] or "").strip():
                return str(row[0]).strip()
        except (OSError, sqlite3.Error):
            pass
        if attempt < 3:
            time.sleep(.25)
    return ""


def _review_local(prompt: str) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    completed = subprocess.run(
        [str(HERMES_PYTHON), str(HERMES_LAUNCHER), "chat", "-Q", "--query-file", "-",
         "--ignore-rules", "--source", "tool"],
        cwd=str(HERMES_ROOT), input=prompt, capture_output=True, text=True, timeout=120,
        creationflags=flags,
    )
    stdout = completed.stdout if isinstance(completed.stdout, str) else ""
    stderr = completed.stderr if isinstance(completed.stderr, str) else ""
    if completed.returncode != 0:
        detail = stderr.strip().splitlines()[-1] if stderr.strip() else "unknown local error"
        raise RuntimeError(f"Local Hermes failed: {detail}")
    review = stdout.strip()
    combined = "\n".join(item for item in (stdout, stderr) if item)
    session_match = SESSION_ID_PATTERN.search(combined)
    # Some Hermes versions persist the answer correctly but print only the
    # session identifier in non-interactive mode. Treat that as a locator, not
    # as memo content.
    if session_match and (not review or review.lower().startswith("session_id:")):
        review = _saved_session_memo(session_match.group(1))
    if not review:
        detail = stderr.strip().splitlines()[-1] if stderr.strip() else "Hermes produced no output"
        raise RuntimeError(f"Local Hermes returned no research memo: {detail}")
    return review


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


def review_strategy_change(payload: dict[str, Any]) -> str:
    """Explain validated measurements; Hermes cannot promote a rule or alter health."""
    prompt = (
        "You are investigating why one precisely defined boundary strategy changed performance. "
        "Use only the supplied measurements. Do not recommend a trade, invent causality, or treat correlation as proof. "
        "Compare winners with losers and recent performance with the earlier baseline. Return three short sections: "
        "What changed, Best testable explanation, What would disprove it. Use ordinary trading language.\n\n"
        + json.dumps(payload, default=str)
    )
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
        "messages": [{"role": "user", "content": prompt}], "temperature": 0.1,
    }, timeout=45)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def review_research_director(payload: dict[str, Any]) -> str:
    """Create a manual research memo; the model has no mutation authority."""
    prompt = (
        "You are a skeptical quantitative investment committee whose goal is finding durable edge, not defending a channel thesis. "
        "The supplied mission is permanent unless a human changes its version. Treat every assumption as unproven and "
        "actively try to falsify it. Ask whether the same behavior occurs without a line and whether regime, momentum, "
        "liquidity, positioning, asset selection, or measurement design explains the result better. Line clarity and "
        "touch count are descriptive geometry, never automatic evidence that a reaction should hold. "
        "Treat prior research memos and their human statuses as the study's institutional memory. "
        "Analyze only the supplied aggregate evidence. Do not repeat an earlier finding or experiment unless new evidence "
        "materially changes its support; if it remains unchanged, say so briefly and move on. Explicitly identify what is "
        "new since the last memo, which earlier recommendation is supported, weakened, contradicted, completed, or still "
        "waiting for enough evidence, and cite its memo number. New evidence overrides prior opinion. "
        "Do not make a trade recommendation, invent missing measurements, imply causality, or recommend changing live "
        "alerts directly. Distinguish independent cases from repeated passive observations and flag small, correlated, "
        "or regime-concentrated samples. Look for contradictions, deteriorating relationships, operational data problems, "
        "selection bias, leakage, circular definitions, multiple testing, insufficient statistical power, repeated-event "
        "dependence, regime concentration, venue mismatch, latency, fees, slippage, and worthwhile new leads. Determine "
        "whether the line adds incremental information beyond matched ordinary-price controls; order flow that works equally "
        "well away from a line is not trendline edge. You must recommend retiring or "
        "redesigning a premise when contrary evidence warrants it; agreement with the current study receives no priority. "
        "Do not hide behind generic cautions. Make a committee decision using exactly one label: REJECT, REBUILD, CONTINUE "
        "COLLECTING, or READY FOR FROZEN TEST. Explain the strongest reason the study may be wasting time and what evidence "
        "would change that judgment. Return a concise memo with exactly these headings: Committee decision, Thesis flaw, "
        "Identification and controls, Data integrity, Statistical validity, Market-microstructure validity, Economic and "
        "execution validity, What the evidence actually supports, What to stop doing, Highest-value frozen experiment, "
        "Evidence that would change the decision, Urgency. Every proposed adjustment must remain pending human review and "
        "require later untouched validation.\n\n"
        + json.dumps(payload, default=str)
    )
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
        "messages": [{"role": "user", "content": prompt}], "temperature": 0.1,
    }, timeout=120)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]
