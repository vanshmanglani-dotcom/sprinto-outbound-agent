# Sprinto: Cold Outreach at Scale (Solution Statement)

## 1. Problem
Sprinto's Growth Lead does outbound by hand. For each company she researches the business, finds who to contact and writes the first email. That takes 15–20 minutes per company, for 8–15 companies a week. By the end of the list, quality drops because she is tired, not because the companies fit worse.

The ICP is clear: B2B SaaS, roughly Series A–C, that is preparing for an audit or being pushed by enterprise buyers to get certified. The hard part is finding which companies are at that stage right now, and who owns the problem there. That research is what doesn't scale.

## 2. Solution
This is a repeatable multi-agent pipeline. You give it a list of domains and it runs end to end with no human decisions in between. Each prospect is handled by **7 single-purpose agents**. They share **one state object** (`ProspectState`), and every agent records *why* it decided what it did.

| # | Agent | What it does | How it does it |
|---|---|---|---|
| 1 | **Scraper** | Turns the homepage into clean text | Plain HTTP + BeautifulSoup. If the page has fewer than 200 words (a JS-rendered site), it switches to **Jina Reader**. It keeps badge alt-text and links to competitor GRC tools. Results are cached. |
| 2 | **Extractor** | Turns raw text into structured company data | Gemini in JSON mode: product, buyer, data handled, certifications claimed, enterprise signals, customers, funding, hooks |
| 3 | **Qualifier** (*adaptive loop*) | Scores the company against Sprinto's ICP | The model looks at the evidence and asks for **one more page** when a question is still open (`/security`, `trust.<domain>`, `/careers`, `/pricing`…). It gets at most **4 extra fetches** (the Evidence Map worst case from L4). The **code** holds the weights, the threshold and the cap. |
| 4 | **PoC Finder** | Picks the right decision-maker | **Hunter.io** Domain Search. Contacts are ranked by a title-priority list that depends on company size. Results are cached so we don't burn the 25 free searches. `poc_overrides.json` is the Apollo fallback (Option B). |
| 5 | **Pain-Point** agent | Finds the 2 most likely pains *for this person* | Each pain must point to evidence from the site and say how Sprinto helps |
| 6 | **Writer** | Drafts a personalised email | Opens with their first name and a specific hook, connects it to one pain and one proof point, 80–130 words, one soft CTA. A **code self-check** runs (name present, length, banned phrases, no placeholders) and allows 1 rewrite. |
| 7 | **Sender** | Sends the email | Gmail SMTP with an app password. It is **hardcoded to our own inbox** (`SEND_TO`), with `MAX_SENDS_PER_RUN` as a cap and `--dry-run` available |

## 3. What counts as the "right company" (researched ICP)
This comes from sprinto.com. They list 4,000+ customers, case studies such as HackerRank, Spendflo, Zipy, Nium and Fresha, and pricing tiers Foundation, Growth and Platform, where Foundation is "for startups on their first certification".

**Sweet spot:** B2B SaaS, about 20–500 employees, Seed to Series C, selling into US/EU mid-market or enterprise. What triggers a purchase is either a **first certification** or the need to **add a second framework** (for example, a company with ISO that now needs SOC 2 for US buyers).

**Hard disqualifiers** (these end the assessment immediately):
- not B2B SaaS
- public company or more than 1,000 employees
- a mature trust center (SOC 2 Type II + ISO + 2 or more other frameworks)
- pre-product
- is itself a compliance vendor

**Scored signals** (the code adds them up; pass at 55 or more, strong at 75 or more):

| Signal | Weight |
|---|---|
| SOC 2 / ISO "in progress" or "observation period" | +25 |
| No certification but sells to enterprise | +20 |
| Holds only one framework | +15 |
| Enterprise tier, SSO or security reviews | +10 |
| Enterprise or regulated customers | +10 |
| Handles PII, financial or health data | +10 |
| Hiring security or DevOps | +10 |
| Series A/B | +10 |
| Badges with no trust page | +5 |
| Security questionnaires | +5 |
| US/EU market | +5 |
| 20–500 employees | +5 |
| Already on a competitor GRC platform | −10 |
| Already holds SOC 2 Type II **and** ISO | −30 |

**The worst case from L4** (some questions still unanswered): if the score is within 15 of the threshold and questions remain open, the company goes to `manual_review` instead of being dropped.

## 4. Who is the "right person"
Compliance is owned by different people depending on company size:

- **≤ 50 people:** CTO → CEO / co-founder
- **51–200:** CTO → CISO / Head of Security → VP Engineering
- **200+:** CISO / Head of Security / GRC → VP Engineering / CTO
- **Fintech / health:** Compliance and Risk roles come first at any size.

Ties are broken by Hunter's confidence score.

## 5. Failure handling (the L6 retry/abort grid)
| Tool | Failure | Policy |
|---|---|---|
| Page fetch | timeout or blocked | Try Jina Reader. If that also fails, record "no evidence" and continue. *Transient, nothing downstream depends on it, so skip.* |
| Gemini | 429 / 5xx | Retry ×3 with backoff, falling back to another model. A 4xx (bad key) aborts. |
| Hunter | no contacts or API down | **Escalate** to `manual_review`, since a human can supply the contact via `poc_overrides.json`. |
| Gmail | auth error | **Abort**, because this is permanent. A timeout is retried ×3. |

## 6. Why it's defensible
Each run writes `runs/<domain>.json`, which holds the full state object and the decision trail, plus `runs/REPORT.md`. For every company you can show three things:
- **why it qualified:** each signal with its evidence quote and weight, the score, and which pages the loop chose to fetch and why
- **why this person:** the size bucket, the title priority list, Hunter's confidence, and the alternatives that were considered
- **why this email:** the hook used, the pain point used, and the self-check result

## 7. Tech stack
| Layer | Choice | Why |
|---|---|---|
| Language | Python 3 with `requests` and `beautifulsoup4` only | Two dependencies, runs anywhere |
| LLM | **Gemini 2.5 Flash** via REST in JSON mode | Free tier, fast, and structured output |
| Scraping | requests + BS4 → **Jina Reader** fallback | L4 escalation ladder, no key needed |
| Contacts | **Hunter.io** Domain Search API | Option A, fully automatic |
| Email | **Gmail SMTP** with an app password | Simplest reliable send |
| Orchestration | Hand-built agents + a shared state object | The L6 rule of thumb: complex tools with a simple loop means you write it yourself. The only loop is Step 3, and it has one counter and a cap, so LangGraph isn't needed. The reply-handling Sequence 2 would be the point to move to LangGraph. |
| Version control | GitHub (private repo) | `.env` is git-ignored |

## 8. Nine Checks → limits
The system only researches, drafts and sends to **our own inbox**. Before anything reaches a real prospect, the Growth Lead reviews it.

**Kill criterion:** the Growth Lead rewrites more than 50% of emails, or contact accuracy falls below 60%.

## 9. Next steps (beyond tonight)
- Sequence 1/2 reply agent using LangGraph: classify the reply → check the calendar → book the meeting → update the CRM.
- Push results into a CRM instead of an inbox.
- An ICP that improves itself based on which emails get replies (the L5 feedback loop).
