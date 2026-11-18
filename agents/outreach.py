"""Step 4 PoC finder · Step 5 pain points · Step 6 writer · Step 7 sender."""
from __future__ import annotations

import json
import re
import smtplib
from email.message import EmailMessage
from email.utils import formataddr

import requests

from .core import ROOT, DATA, env, llm_json, log, with_retry, PermanentError, ProspectState

# ================================================================ Step 4 — PoC finder (Hunter.io)
HUNTER_CACHE = DATA / "cache" / "hunter"
OVERRIDES = ROOT / "poc_overrides.json"   # Option B fallback: hand-entered PoCs (e.g. from Apollo)

# title priority by company size — who owns compliance at that stage (see docs/SOLUTION.md)
TITLE_PRIORITY = {
    "small": ["cto", "chief technology", "co-founder", "cofounder", "founder", "ceo", "chief executive",
              "head of engineering", "vp engineering"],
    "mid": ["cto", "chief technology", "ciso", "head of security", "security", "vp engineering",
            "head of engineering", "head of it", "devops", "co-founder", "founder", "ceo"],
    "large": ["ciso", "chief information security", "head of security", "security", "grc", "compliance",
              "risk", "vp engineering", "cto", "chief technology", "head of it", "infosec"],
}
REGULATED_FIRST = ["compliance", "risk", "grc"]


def _size_bucket(state: ProspectState, hunter_headcount: str | None) -> str:
    raw = f"{state.company.get('employee_estimate') or ''} {hunter_headcount or ''}"
    nums = [int(n) for n in re.findall(r"\d+", raw.replace(",", ""))]
    n = max(nums) if nums else None
    if n is None:
        return "small"
    return "small" if n <= 50 else "mid" if n <= 200 else "large"


def _hunter(domain: str) -> dict:
    HUNTER_CACHE.mkdir(parents=True, exist_ok=True)
    cp = HUNTER_CACHE / f"{domain}.json"
    if cp.exists():                       # free tier = 25 searches/month: never pay twice
        return json.loads(cp.read_text())
    key = env("HUNTER_API_KEY")
    if not key:
        raise PermanentError("HUNTER_API_KEY missing in .env")

    def call():
        r = requests.get("https://api.hunter.io/v2/domain-search",
                         params={"domain": domain, "api_key": key, "limit": 10, "type": "personal"}, timeout=30)
        if r.status_code in (401, 403):
            raise PermanentError(f"Hunter {r.status_code}: {r.text[:200]}")
        if r.status_code == 400:
            # free plan caps limit at 10; retry without it once
            r = requests.get("https://api.hunter.io/v2/domain-search",
                             params={"domain": domain, "api_key": key}, timeout=30)
        if r.status_code >= 300:
            raise RuntimeError(f"Hunter {r.status_code}: {r.text[:200]}")
        return r.json()

    data = with_retry(call, what="hunter")
    cp.write_text(json.dumps(data, indent=2))
    return data


def human_approved(domain: str) -> bool:
    if not OVERRIDES.exists():
        return False
    return bool(json.loads(OVERRIDES.read_text()).get(domain, {}).get("approve"))


def find_poc(state: ProspectState) -> ProspectState:
    if OVERRIDES.exists():
        ov = json.loads(OVERRIDES.read_text()).get(state.domain)
        if ov:
            state.poc = {**ov, "source": "manual override (Apollo)"}
            state.decide("4-poc", "override", f"{ov.get('first_name')} — {ov.get('position')} from poc_overrides.json")
            return state
    try:
        data = _hunter(state.domain).get("data", {})
    except Exception as e:
        state.status = "manual_review"
        state.decide("4-poc", "escalate", f"Hunter failed ({e}); human can supply PoC via poc_overrides.json")
        return state

    emails = [e for e in data.get("emails", []) if e.get("first_name") and e.get("value")]
    bucket = _size_bucket(state, data.get("headcount"))
    prio = TITLE_PRIORITY[bucket]
    if any(k in json.dumps(state.company).lower() for k in ["fintech", "health", "bank", "insur", "hipaa"]):
        prio = REGULATED_FIRST + prio

    def rank(e):
        title = (e.get("position") or "").lower()
        idx = next((i for i, k in enumerate(prio) if k in title), len(prio) + (0 if e.get("seniority") == "executive" else 5))
        return (idx, -(e.get("confidence") or 0))

    if not emails:
        state.status = "manual_review"
        state.decide("4-poc", "escalate", "Hunter returned no named contacts; human can add one to poc_overrides.json")
        return state
    best = sorted(emails, key=rank)[0]
    matched = next((k for k in prio if k in (best.get("position") or "").lower()), None)
    state.poc = {
        "first_name": best.get("first_name"), "last_name": best.get("last_name"),
        "email": best.get("value"), "position": best.get("position"),
        "seniority": best.get("seniority"), "department": best.get("department"),
        "confidence": best.get("confidence"), "linkedin": best.get("linkedin"),
        "source": "hunter.io domain-search", "size_bucket": bucket,
        "alternatives": [f"{e.get('first_name')} {e.get('last_name') or ''} — {e.get('position')}"
                         for e in sorted(emails, key=rank)[1:4]],
    }
    why = (f"Company size bucket '{bucket}' → priority {prio[:5]}…; picked {best.get('first_name')} "
           f"{best.get('last_name') or ''} ({best.get('position') or 'title unknown'}) "
           f"{'matching ' + repr(matched) if matched else 'as most senior available'}, "
           f"Hunter confidence {best.get('confidence')}%. {len(emails)} contacts considered.")
    state.decide("4-poc", "selected", why)
    log("poc", why[:140])
    return state


# ================================================================ Step 5 — pain points
def pain_points(state: ProspectState) -> ProspectState:
    q = state.qualification
    prompt = f"""Identify the TWO most likely compliance-related pain points for this specific person,
grounded in evidence from their company's website. Be concrete, not generic.

Person: {state.poc.get('first_name')} {state.poc.get('last_name') or ''}, {state.poc.get('position')}
Company: {json.dumps({k: v for k, v in state.company.items() if not k.startswith('_')}, ensure_ascii=False)}
Qualification signals: {q.get('signals_hit')} | Summary: {q.get('summary')}
Signal evidence: {json.dumps(q.get('raw', {}).get('signals', {}), ensure_ascii=False)[:3000]}

Sprinto helps by: automating SOC 2 / ISO 27001 / GDPR / HIPAA readiness (audit-ready in weeks),
continuous control monitoring, auto evidence collection from cloud/HR/code tools, policy templates,
trust center + answering security questionnaires faster, and adding a second framework cheaply.

Return JSON: {{"pain_points": [{{"pain": str, "evidence": str, "why_this_person_feels_it": str,
  "sprinto_angle": str}}, ...exactly 2]}}"""
    state.pain_points = llm_json(prompt).get("pain_points", [])[:2]
    state.decide("5-pain", "ok", " | ".join(p.get("pain", "") for p in state.pain_points))
    log("pain", " | ".join(p.get("pain", "")[:60] for p in state.pain_points))
    return state


# ================================================================ Step 6 — writer (with self-check)
BANNED = ["i hope this email finds you", "i hope you're well", "synergy", "revolutionize", "game-changer",
          "[", "]", "{", "}", "lorem", "your company"]


def _check(email: dict, first: str, company: str) -> list[str]:
    body, subj = email.get("body", ""), email.get("subject", "")
    issues = []
    if not body.lower().lstrip().startswith(("hi " + first.lower(), "hey " + first.lower(), first.lower())):
        issues.append(f"must open by addressing {first} by first name")
    wc = len(body.split())
    if wc > 150:
        issues.append(f"too long ({wc} words, max 140)")
    if wc < 50:
        issues.append(f"too short ({wc} words)")
    for b in BANNED:
        if b in body.lower() or b in subj.lower():
            issues.append(f"remove '{b}'")
    if len(subj) > 60:
        issues.append("subject over 60 chars")
    if body.count("?") > 2:
        issues.append("too many questions")
    return issues


def write_email(state: ProspectState) -> ProspectState:
    first = state.poc.get("first_name", "there")
    company = state.company.get("name") or state.domain
    sender = env("SENDER_NAME", "Vansh")
    base = f"""Write a cold email from {sender} at Sprinto to {first} {state.poc.get('last_name') or ''},
{state.poc.get('position')} at {company}.

Company facts: {json.dumps({k: v for k, v in state.company.items() if not k.startswith('_')}, ensure_ascii=False)}
Pain points: {json.dumps(state.pain_points, ensure_ascii=False)}

Rules:
- Open with "Hi {first}," then a SPECIFIC hook from the facts (a recent raise, an enterprise customer,
  a 'SOC 2 in progress' line on their security page, expansion, a hiring push). Quote or reference it precisely.
- Connect the hook to ONE pain point in their world, then one line on how Sprinto removes it
  (one concrete proof point, e.g. SOC 2 readiness in weeks, evidence auto-collected).
- 80-130 words. Plain text. Peer-to-peer tone, no hype, no buzzwords, no fake familiarity.
- One low-friction CTA (e.g. "Worth a 15-min look next week?").
- Subject: under 50 characters, specific to them, lowercase is fine, no clickbait.
- Sign off with just "{sender}\\nSprinto".
Return JSON: {{"subject": str, "body": str, "hook_used": str, "pain_point_used": str}}"""
    email = llm_json(base, temperature=0.6)
    issues = _check(email, first, company)
    if issues:  # one self-correction pass
        log("write", f"self-check failed {issues}; rewriting")
        email = llm_json(base + f"\n\nYour previous draft:\n{json.dumps(email)}\nFix these issues: {issues}",
                         temperature=0.4)
        issues = _check(email, first, company)
    email["self_check_issues"] = issues
    state.email = email
    state.decide("6-write", "ok" if not issues else "ok_with_warnings",
                 f"hook: {email.get('hook_used')} | pain: {email.get('pain_point_used')} | issues: {issues}")
    log("write", f"subject: {email.get('subject')}")
    return state


# ================================================================ Step 7 — sender (Gmail SMTP)
def send(state: ProspectState) -> ProspectState:
    to = env("SEND_TO")            # case rule: hardcoded to our own inbox
    user, pw = env("GMAIL_ADDRESS"), env("GMAIL_APP_PASSWORD")
    body = state.email["body"]
    if env("INCLUDE_AGENT_NOTES", "true").lower() == "true":
        q = state.qualification
        body += ("\n\n" + "-" * 40 + "\nAGENT NOTES (test build — not part of the real email)\n"
                 f"Intended recipient: {state.poc.get('first_name')} {state.poc.get('last_name') or ''} "
                 f"<{state.poc.get('email')}> — {state.poc.get('position')}\n"
                 f"Qualified: {q.get('verdict')} | score {q.get('score')}/100 ({q.get('tier')})\n"
                 f"Signals: {', '.join(q.get('signals_hit', []))}\n"
                 f"Hook: {state.email.get('hook_used')}\n")
    if env("DRY_RUN", "false").lower() == "true":
        state.send_status = "dry_run"
        state.decide("7-send", "dry_run", f"Would send to {to}")
        return state
    if not (to and user and pw):
        state.send_status = "failed"
        state.decide("7-send", "abort", "Missing SEND_TO / GMAIL_ADDRESS / GMAIL_APP_PASSWORD")
        return state
    msg = EmailMessage()
    msg["From"] = formataddr((env("SENDER_NAME", "Sprinto Outbound Agent"), user))
    msg["To"] = to
    msg["Subject"] = state.email["subject"]
    msg["X-Intended-Recipient"] = state.poc.get("email", "")
    msg.set_content(body)

    def smtp():
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                s.login(user, pw.replace(" ", ""))
                s.send_message(msg)
        except smtplib.SMTPAuthenticationError as e:
            raise PermanentError(f"Gmail auth failed — check app password: {e}")

    try:
        with_retry(smtp, tries=3, what="smtp")
        state.send_status = "sent"
        state.decide("7-send", "sent", f"Sent to {to} (intended: {state.poc.get('email')})")
        log("send", f"✓ sent to {to}")
    except Exception as e:
        state.send_status = "failed"
        state.decide("7-send", "abort", str(e)[:200])
        log("send", f"✗ {e}")
    return state
