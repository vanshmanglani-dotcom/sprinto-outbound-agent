"""Vercel entrypoint: web UI + JSON API around the same 7-agent pipeline."""
import os
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import Flask, jsonify, request, send_file  # noqa: E402

from agents.core import env  # noqa: E402
import run as pipeline  # noqa: E402

app = Flask(__name__)
UI = Path(__file__).resolve().parent.parent / "public_ui" / "index.html"


@app.get("/")
def home():
    return send_file(UI)


@app.get("/api/health")
def health():
    keys = {k: bool(env(k)) for k in ["GEMINI_API_KEY", "HUNTER_API_KEY", "GMAIL_ADDRESS",
                                      "GMAIL_APP_PASSWORD", "SEND_TO"]}
    return jsonify({"ok": all(keys.values()), "keys_configured": keys,
                    "passcode_required": bool(env("APP_PASSCODE")),
                    "send_to_masked": (env("SEND_TO") or "")[:3] + "***"})


@app.post("/api/run")
def run_one():
    body = request.get_json(force=True, silent=True) or {}
    if env("APP_PASSCODE") and body.get("passcode") != env("APP_PASSCODE"):
        return jsonify({"error": "Wrong passcode"}), 401
    domain = (body.get("domain") or "").strip()
    if not domain or " " in domain or len(domain) > 100:
        return jsonify({"error": "Give one domain, e.g. revspot.ai"}), 400
    os.environ["DRY_RUN"] = "true" if body.get("dry_run", True) else "false"
    name = (body.get("sender_name") or "").strip()[:60]
    if name:
        os.environ["SENDER_NAME"] = name
    state = pipeline.process(domain, sends_left=1)   # one email max per request
    d = asdict(state)
    d["pages"] = {k: len(v.split()) for k, v in state.pages.items()}   # word counts only
    return jsonify(d)
