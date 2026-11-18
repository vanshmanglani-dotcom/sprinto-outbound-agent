# Sprinto Outbound Agent (MESA Case 02)

You give it a list of domains, and for each one it scrapes the site, extracts the details, qualifies it (using an adaptive loop), finds the right contact with Hunter.io, identifies two pain points, writes a personalised email and sends it through Gmail **to your own inbox**.

The solution statement, ICP, rubric and tech stack are in [`docs/SOLUTION.md`](docs/SOLUTION.md).

## Setup (2 min)
```bash
git clone https://github.com/vanshmanglani-dotcom/sprinto-outbound-agent.git
cd sprinto-outbound-agent
python3 -m pip install -r requirements.txt
cp .env.example .env        # then fill in the keys
```
| Key | Where to get it |
|---|---|
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey |
| `HUNTER_API_KEY` | https://hunter.io/api-keys |
| `GMAIL_APP_PASSWORD` | https://myaccount.google.com/apppasswords (needs 2-Step Verification) |
| `GMAIL_ADDRESS`, `SEND_TO` | your Gmail address |

## Run
```bash
python3 run.py --dry-run revspot.ai     # whole pipeline, no email sent
python3 run.py revspot.ai farseer.com   # sends to SEND_TO
python3 run.py                          # every domain in domains.txt
```
Outputs:
- `runs/REPORT.md`: a summary table, the full decision trail and every email
- `runs/<domain>.json`: the complete state object for each prospect

## Layout
```
run.py               orchestrator (gates, send cap, report)
agents/core.py       config, Gemini client, retry policy, ProspectState
agents/scraper.py    Step 1  scraper (HTTP → Jina Reader fallback)
agents/research.py   Step 2  extractor · Step 3 qualifier loop + ICP rubric
agents/outreach.py   Step 4  PoC (Hunter) · 5 pain points · 6 writer · 7 Gmail sender
poc_overrides.json   optional manual PoCs (Apollo fallback)
```

## Live web app (Vercel)
`api/index.py` wraps the same pipeline in a Flask app, with a UI at `/`, `POST /api/run {domain, dry_run}` and `GET /api/health`.

To deploy: import this repo at vercel.com/new and add these Environment Variables: `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-flash-latest`, `HUNTER_API_KEY`, `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`, `SEND_TO`, and optionally `APP_PASSCODE`, which locks the app so strangers can't spend your Hunter credits.

Each request processes one domain and sends at most one email (functions can run for up to 300s).
