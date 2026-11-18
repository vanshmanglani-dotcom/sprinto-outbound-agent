"""Shared plumbing: config, Gemini client, retry policy, state object, logging."""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
# writable data dir (Vercel only allows /tmp)
DATA = Path(os.environ.get("DATA_DIR") or ("/tmp/sprinto" if os.environ.get("VERCEL") else str(ROOT)))


# ---------------------------------------------------------------- config
def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name, default)
    return v if v not in ("", None) else default


def log(stage: str, msg: str) -> None:
    print(f"  [{stage:<9}] {msg}", flush=True)


# ---------------------------------------------------------------- state object
@dataclass
class ProspectState:
    """One state object per prospect. Every agent reads it and writes back.
    Fields are fixed up front (L6): empty means 'not done yet', never 'missing'."""
    domain: str
    pages: dict = field(default_factory=dict)          # path -> cleaned text
    company: dict = field(default_factory=dict)        # Step 2 output
    qualification: dict = field(default_factory=dict)  # Step 3 output
    fetches_used: int = 0                              # Step 3 loop counter
    poc: dict = field(default_factory=dict)            # Step 4 output
    pain_points: list = field(default_factory=list)    # Step 5 output
    email: dict = field(default_factory=dict)          # Step 6 output
    send_status: str = "not_sent"                      # not_sent|sent|dry_run|skipped|failed
    status: str = "new"                                # new|qualified|disqualified|manual_review|done|error
    decisions: list = field(default_factory=list)      # audit trail: why every decision was made

    def decide(self, step: str, decision: str, why: str) -> None:
        self.decisions.append({"step": step, "decision": decision, "why": why,
                               "at": time.strftime("%H:%M:%S")})

    def save(self) -> Path:
        out = DATA / "runs"
        out.mkdir(parents=True, exist_ok=True)
        p = out / f"{self.domain}.json"
        d = asdict(self)
        d["pages"] = {k: v[:1500] + ("…" if len(v) > 1500 else "") for k, v in self.pages.items()}
        p.write_text(json.dumps(d, indent=2, ensure_ascii=False))
        return p


# ---------------------------------------------------------------- retry policy (L6 grid)
class PermanentError(Exception):
    """Retrying won't help (bad key, 4xx, bounce)."""


def with_retry(fn, *, tries: int = 3, base: float = 2.0, what: str = "call"):
    """Transient errors (timeouts, 429, 5xx) retry with backoff; PermanentError raises at once."""
    last = None
    for i in range(tries):
        try:
            return fn()
        except (PermanentError, LookupError):
            raise
        except Exception as e:  # transient
            last = e
            if i < tries - 1:
                wait = base * (2 ** i)
                log("retry", f"{what} failed ({str(e)[:80]}); retry in {wait:.0f}s")
                time.sleep(wait)
    raise last


# ---------------------------------------------------------------- Gemini
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_FALLBACK_MODELS = ["gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash"]
_working_model: str | None = None


def _gemini_once(model: str, prompt: str, system: str, temperature: float) -> str:
    key = env("GEMINI_API_KEY")
    if not key:
        raise PermanentError("GEMINI_API_KEY missing in .env")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    r = requests.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": key}, json=body, timeout=90)
    if r.status_code == 404:
        raise LookupError(model)
    if r.status_code in (400, 401, 403):
        raise PermanentError(f"Gemini {r.status_code}: {r.text[:300]}")
    if r.status_code >= 300:
        raise RuntimeError(f"Gemini {r.status_code}: {r.text[:200]}")
    data = r.json()
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError):
        raise RuntimeError(f"Gemini empty response: {json.dumps(data)[:300]}")


def llm_json(prompt: str, system: str = "You are a precise B2B sales research analyst. Reply with JSON only.",
             temperature: float = 0.2) -> dict:
    """Call Gemini in JSON mode, with model fallback + transient retry."""
    global _working_model
    models = [_working_model] if _working_model else [env("GEMINI_MODEL", "gemini-2.5-flash")] + _FALLBACK_MODELS
    for m in dict.fromkeys(models):
        try:
            txt = with_retry(lambda: _gemini_once(m, prompt, system, temperature), what=f"gemini:{m}")
            _working_model = m
            return parse_json(txt)
        except LookupError:
            continue
    raise PermanentError("No Gemini model available — set GEMINI_MODEL in .env")


def parse_json(txt: str) -> dict:
    txt = txt.strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt, flags=re.S)
        if m:
            return json.loads(m.group(0))
        raise
