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


# ---------------------------------------------------------------- step-by-step ride
# The browser drives the train: one request per station, so the rider sees each
# stop finish for real instead of waiting on one long call.
from agents.core import ProspectState, PermanentError  # noqa: E402
from agents import scraper, research, outreach  # noqa: E402

STAGES = ["scrape", "extract", "qualify", "poc", "pain", "write", "send"]


@app.post("/api/step")
def step():
    body = request.get_json(force=True, silent=True) or {}
    if env("APP_PASSCODE") and body.get("passcode") != env("APP_PASSCODE"):
        return jsonify({"error": "Wrong boarding code"}), 401
    stage = body.get("stage")
    if stage not in STAGES:
        return jsonify({"error": "Unknown stage"}), 400
    raw = body.get("state") or {}
    fields = ProspectState.__dataclass_fields__
    if stage == "scrape":
        domain = (body.get("domain") or "").strip().lower()
        if not domain or " " in domain or len(domain) > 100 or "." not in domain:
            return jsonify({"error": "Give one domain, e.g. revspot.ai"}), 400
        s = ProspectState(domain=domain)
    else:
        s = ProspectState(**{k: v for k, v in raw.items() if k in fields})
    os.environ["DRY_RUN"] = "true" if body.get("dry_run", True) else "false"
    name = (body.get("sender_name") or "").strip()[:60]
    if name:
        os.environ["SENDER_NAME"] = name
    try:
        if stage == "scrape":
            scraper.run(s)
        elif stage == "extract":
            research.extract(s)
        elif stage == "qualify":
            research.qualify(s)
            if s.status == "manual_review" and outreach.human_approved(s.domain):
                s.status = "qualified"
                s.qualification.update(verdict="qualified", human_approved=True)
                s.decide("3-qualify", "human_approved", "Close call; the Growth Lead approved it by hand")
        elif s.status != "qualified":
            return jsonify({"error": "This company didn't qualify, so the train stops here."}), 409
        elif stage == "poc":
            outreach.find_poc(s)
        elif stage == "pain":
            outreach.pain_points(s)
        elif stage == "write":
            outreach.write_email(s)
        elif stage == "send":
            if not s.email.get("body"):
                return jsonify({"error": "No email to send"}), 409
            outreach.send(s)
            s.status = "done" if s.send_status in ("sent", "dry_run") else s.status
    except PermanentError as e:
        s.status = "error"
        s.decide(stage, "abort", str(e)[:200])
    except Exception as e:  # keep the rider informed instead of a blank 500
        s.status = "error"
        s.decide(stage, "error", f"{type(e).__name__}: {str(e)[:180]}")
    return jsonify(asdict(s))
