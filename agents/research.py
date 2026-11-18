"""Step 2 — Extractor agent  +  Step 3 — Qualifier agent (adaptive loop).

The model judges evidence; the CODE owns the rubric weights, the threshold and the
iteration cap, so every verdict is reproducible and defensible.
"""
from __future__ import annotations

import json

from .core import llm_json, log, ProspectState
from . import scraper

# ---------------------------------------------------------------- Sprinto ICP rubric
# Researched from sprinto.com (customers, pricing tiers, case studies). See docs/SOLUTION.md
SIGNALS = {  # key: (weight, what the model must look for)
    "audit_in_progress":        (25, "Says SOC 2 / ISO 'in progress', 'observation period', 'audit underway', or certification 'on roadmap'"),
    "no_cert_sells_enterprise": (20, "No SOC 2/ISO 27001 claimed anywhere, yet sells to businesses/enterprises"),
    "only_one_framework":       (15, "Holds exactly one of SOC 2 or ISO 27001 (gap for the other, e.g. US vs EU buyers)"),
    "badges_unverified":        (5,  "Compliance badges shown but no security/trust page backing them"),
    "enterprise_tier_or_sso":   (10, "Enterprise pricing tier, 'contact sales', SSO/SAML, audit logs, or security reviews mentioned"),
    "enterprise_customers":     (10, "Named enterprise or regulated customers (banks, hospitals, large brands)"),
    "sensitive_data":           (10, "Product processes PII, financial, health or customer business data"),
    "security_questionnaires":  (5,  "Mentions security questionnaires, DPA on request, pentest planned/not done"),
    "hiring_security_devops":   (10, "Open roles in security, compliance, GRC, DevOps/SRE, or 5+ open roles overall"),
    "recent_series_a_b":        (10, "Seed+/Series A/B/C funding mentioned, esp. in last 18 months"),
    "sells_us_eu":              (5,  "Customers or expansion in US/EU markets"),
    "size_20_500":              (5,  "Roughly 20-500 employees"),
    "uses_competitor_grc":      (-10, "Trust page powered by Vanta/Drata/Secureframe/Delve/SafeBase (switch angle only)"),
    "soc2_type2_and_iso":       (-30, "Already holds BOTH SOC 2 Type II and ISO 27001"),
}
DISQUALIFIERS = {
    "not_b2b_saas":         "Not a B2B software/SaaS product (e-commerce, D2C, agency, services-only)",
    "too_big":              "Public company or clearly >1000 employees",
    "mature_trust_center":  "SOC 2 Type II + ISO 27001 + 2 or more further frameworks (ISO 27701, PCI, SOC 1/3, CSA STAR, FedRAMP)",
    "pre_product":          "Pre-product / waitlist only / <5 people",
    "is_compliance_vendor": "Is itself a compliance-automation vendor (Vanta, Drata, Secureframe, Sprinto...)",
}
PASS_SCORE = 55
STRONG_SCORE = 75
MAX_EXTRA_FETCHES = 4      # L4 Evidence Map: worst case 4 fetches beyond homepage
STANDARD_PATHS = ["/security", "/trust", "TRUST_SUBDOMAIN", "/careers", "/pricing", "/customers", "/about"]


def _pages_blob(state: ProspectState, per_page: int = 3500) -> str:
    return "\n\n".join(f"### PAGE {p}\n{t[:per_page]}" for p, t in state.pages.items() if t)


# ---------------------------------------------------------------- Step 2
def extract(state: ProspectState) -> ProspectState:
    prompt = f"""Extract structured company data for {state.domain} from its website text.
Only use facts present in the text; use null when unknown. Never guess funding or headcount.

Return JSON:
{{"name": str, "one_liner": str, "product": str, "who_buys_it": str,
  "is_b2b_software": true|false|null,
  "data_handled": [str], "certifications_claimed": [str],
  "certification_status_notes": str|null,
  "enterprise_signals": [str], "named_customers": [str],
  "regions": [str], "employee_estimate": str|null, "funding": str|null,
  "hiring_notes": str|null, "tone_of_voice": str,
  "notable_hooks": [str]   // specific recent/unique facts a salesperson could open with
}}

{_pages_blob(state)}"""
    data = llm_json(prompt)
    links = state.company.get("_known_links", [])
    state.company = {**data, "_known_links": links}
    state.decide("2-extract", "ok", f"{data.get('name')}: {data.get('one_liner')}")
    log("extract", f"{data.get('name')} — {data.get('one_liner', '')[:90]}")
    return state


# ---------------------------------------------------------------- Step 3
def _qualify_prompt(state: ProspectState, final: bool) -> str:
    sig = "\n".join(f'- "{k}": {d}' for k, (_, d) in SIGNALS.items())
    dq = "\n".join(f'- "{k}": {d}' for k, d in DISQUALIFIERS.items())
    fetched = list(state.pages.keys())
    candidates = [p.replace("TRUST_SUBDOMAIN", f"https://trust.{state.domain}") for p in STANDARD_PATHS]
    candidates += state.company.get("_known_links", [])
    remaining = MAX_EXTRA_FETCHES - state.fetches_used
    loop_rule = ("This is the FINAL pass: you must decide with what you have; set next_fetch to null."
                 if final else
                 f"You may request ONE more page if a material question is unanswered ({remaining} fetches left). "
                 "Prefer /security or trust.* for certification status, /careers for stage and hiring, "
                 "/pricing for enterprise tier. If the evidence is already sufficient, set next_fetch to null.")
    return f"""You qualify B2B companies for Sprinto, a compliance automation platform
(SOC 2, ISO 27001, GDPR, HIPAA). Ideal customer: B2B SaaS, roughly Seed to Series C,
preparing for a first/second certification or under pressure from enterprise buyers.

Company: {state.domain}
Extracted data: {json.dumps({k: v for k, v in state.company.items() if not k.startswith('_')}, ensure_ascii=False)}
Pages already fetched: {fetched}
Pages you could fetch next (full URL or path): {candidates[:30]}

For each SIGNAL answer true / false / null (null = no evidence either way) with a short evidence quote.
SIGNALS:
{sig}

DISQUALIFIERS (true only with clear evidence):
{dq}

{loop_rule}

Return JSON:
{{"signals": {{"<key>": {{"value": true|false|null, "evidence": str}}}},
  "disqualifiers": {{"<key>": {{"value": true|false, "evidence": str}}}},
  "open_questions": [str],
  "next_fetch": str|null,
  "next_fetch_reason": str|null,
  "summary": str}}

{_pages_blob(state)}"""


def _score(result: dict) -> tuple[int, list[str], list[str]]:
    score, hits = 0, []
    for k, (w, _) in SIGNALS.items():
        v = (result.get("signals", {}).get(k) or {}).get("value")
        if v is True:
            score += w
            hits.append(f"{k} ({w:+d})")
    dqs = [k for k, v in (result.get("disqualifiers") or {}).items()
           if k in DISQUALIFIERS and (v or {}).get("value") is True]
    return max(0, min(100, score)), hits, dqs


def _resolve(state: ProspectState, nxt: str) -> str:
    if nxt.startswith("http"):
        return nxt
    if "trust." in nxt or nxt == "TRUST_SUBDOMAIN":
        return f"https://trust.{state.domain}"
    return f"https://{state.domain}/{nxt.lstrip('/')}"


def qualify(state: ProspectState) -> ProspectState:
    result = {}
    while True:
        final = state.fetches_used >= MAX_EXTRA_FETCHES
        result = llm_json(_qualify_prompt(state, final), temperature=0.0)
        score, hits, dqs = _score(result)
        nxt = result.get("next_fetch")
        # short-circuit: a hard disqualifier ends the assessment (Evidence Map)
        if dqs:
            state.decide("3-qualify", "short-circuit", f"Disqualifier hit: {dqs}")
            break
        if final or not nxt:
            break
        url = _resolve(state, nxt)
        if url in state.pages:
            state.decide("3-qualify", "stop", "Model asked for a page already fetched — treating evidence as sufficient")
            break
        state.fetches_used += 1
        log("qualify", f"score so far {score}; fetch #{state.fetches_used}: {url} — {result.get('next_fetch_reason')}")
        state.decide("3-qualify", f"fetch {url}", result.get("next_fetch_reason") or "more evidence needed")
        text, links = scraper.fetch(url)
        state.pages[url] = text or "(page not reachable — treat as no evidence)"
        if text:
            state.company["_known_links"] = list(dict.fromkeys(
                state.company.get("_known_links", []) + scraper.discover_links(state.domain, links)))

    score, hits, dqs = _score(result)
    open_q = result.get("open_questions") or []
    if dqs:
        verdict = "disqualified"
    elif score >= PASS_SCORE:
        verdict = "qualified"
    elif score >= PASS_SCORE - 15 and open_q:
        verdict = "manual_review"   # worst case in L4: unknowns remain -> flag for a human
    else:
        verdict = "disqualified"
    tier = "strong" if score >= STRONG_SCORE else "moderate" if score >= PASS_SCORE else "weak"
    state.qualification = {"verdict": verdict, "score": score, "tier": tier, "signals_hit": hits,
                           "disqualifiers": dqs, "open_questions": open_q,
                           "summary": result.get("summary"), "raw": result,
                           "fetches_used": state.fetches_used}
    state.status = verdict
    state.decide("3-qualify", verdict, f"score {score}/100 ({tier}); hits={hits}; dq={dqs}; "
                                      f"fetches={state.fetches_used}/{MAX_EXTRA_FETCHES}. {result.get('summary', '')}")
    log("qualify", f"{verdict.upper()} score={score} hits={len(hits)} dq={dqs}")
    return state
