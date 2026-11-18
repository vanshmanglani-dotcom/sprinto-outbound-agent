#!/usr/bin/env python3
"""Sprinto outbound pipeline — orchestrator.

Usage:
  python3 run.py                       # all domains in domains.txt
  python3 run.py revspot.ai farseer.com
  python3 run.py --dry-run revspot.ai  # everything except the actual send

Each prospect flows through 7 agents sharing one state object. Gates:
  qualify != qualified -> stop (no PoC credit spent)
  no PoC               -> manual_review (human supplies via poc_overrides.json)
  MAX_SENDS_PER_RUN    -> cap on emails per run
"""
import os
import sys
import time
import traceback

from agents.core import ROOT, DATA, env, PermanentError, ProspectState
from agents import scraper, research, outreach


def process(domain: str, sends_left: int) -> ProspectState:
    s = ProspectState(domain=domain.strip().lower().replace("https://", "").replace("http://", "").strip("/"))
    print(f"\n=== {s.domain} " + "=" * (50 - len(s.domain)))
    try:
        scraper.run(s)                                  # 1 scrape
        if s.status == "error":
            return s
        research.extract(s)                             # 2 extract
        research.qualify(s)                             # 3 qualify (adaptive loop)
        if s.status == "manual_review" and outreach.human_approved(s.domain):
            s.status = "qualified"                      # human-in-the-loop decision (L4 worst case)
            s.qualification.update(verdict="qualified", human_approved=True)
            s.decide("3-qualify", "human_approved", "Flagged for review; Growth Lead approved via poc_overrides.json")
        if s.status != "qualified":
            return s
        outreach.find_poc(s)                            # 4 PoC
        if not s.poc:
            return s
        outreach.pain_points(s)                         # 5 pain points
        outreach.write_email(s)                         # 6 draft
        if sends_left <= 0:
            s.send_status = "skipped"
            s.decide("7-send", "skipped", "MAX_SENDS_PER_RUN reached")
        else:
            outreach.send(s)                            # 7 send
        s.status = "done"
    except PermanentError as e:
        s.status = "error"
        s.decide("pipeline", "abort", str(e))
        print(f"  ✗ permanent error: {e}")
    except Exception as e:
        s.status = "error"
        s.decide("pipeline", "error", f"{type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        s.save()
    return s


def report(states: list[ProspectState]) -> None:
    lines = ["# Run report — " + time.strftime("%Y-%m-%d %H:%M"), "",
             "| Domain | Verdict | Score | PoC | Subject | Sent |", "|---|---|---|---|---|---|"]
    for s in states:
        q = s.qualification
        poc = f"{s.poc.get('first_name', '')} {s.poc.get('last_name') or ''} ({s.poc.get('position', '')})" if s.poc else "—"
        lines.append(f"| {s.domain} | {q.get('verdict', s.status)} | {q.get('score', '—')} | {poc} | "
                     f"{s.email.get('subject', '—')} | {s.send_status} |")
    lines += ["", "## Decision trail"]
    for s in states:
        lines.append(f"\n### {s.domain}")
        for d in s.decisions:
            lines.append(f"- **{d['step']}** → `{d['decision']}` — {d['why']}")
        if s.email:
            lines += ["", "```", f"Subject: {s.email.get('subject')}", "", s.email.get("body", ""), "```"]
    p = DATA / "runs" / "REPORT.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines))
    print("\n" + "\n".join(lines[:4 + len(states)]))
    print(f"\nFull decision trail: {p}")


def main():
    args = sys.argv[1:]
    if "--dry-run" in args:
        os.environ["DRY_RUN"] = "true"
        args.remove("--dry-run")
    domains = args or [l.strip() for l in (ROOT / "domains.txt").read_text().splitlines()
                       if l.strip() and not l.startswith("#")]
    sends_left = int(env("MAX_SENDS_PER_RUN", "3"))
    states = []
    for d in domains:
        s = process(d, sends_left)
        if s.send_status in ("sent", "dry_run"):
            sends_left -= 1
        states.append(s)
    report(states)


if __name__ == "__main__":
    main()
