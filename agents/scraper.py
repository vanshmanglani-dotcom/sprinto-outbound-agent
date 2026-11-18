"""Step 1 — Scraper agent: turn a domain's public pages into clean text signal.

Ladder (L4): plain HTTP + BeautifulSoup -> if thin (<200 words, JS site) -> Jina Reader.
Caches every response so re-runs cost nothing and we don't hammer sites.
"""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .core import DATA, log, ProspectState

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
CACHE = DATA / "cache" / "pages"
THIN_WORDS = 200
MAX_CHARS = 6000

# keywords that tell us which internal links are worth knowing about
LINK_HINTS = ["security", "trust", "compliance", "privacy", "careers", "jobs", "pricing",
              "customers", "case-stud", "about", "company", "enterprise", "team", "gdpr", "soc"]
GRC_VENDORS = ["vanta", "drata", "secureframe", "delve", "safebase", "sprinto", "thoropass", "scrut"]


def _cache_path(url: str) -> Path:
    return CACHE / (hashlib.md5(url.encode()).hexdigest() + ".txt")


def _clean(html: str, base: str) -> tuple[str, list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "iframe"]):
        t.decompose()
    # badge images carry signal only in alt text / filenames (e.g. soc2-badge.png)
    badges = []
    for img in soup.find_all("img"):
        s = f"{img.get('alt', '')} {img.get('src', '')}".lower()
        if any(k in s for k in ["soc", "iso", "gdpr", "hipaa", "aicpa", "27001", "pci"]):
            badges.append(img.get("alt") or img.get("src", "").split("/")[-1])
    links = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base, a["href"]).split("#")[0]
        if any(v in href.lower() for v in GRC_VENDORS):
            badges.append(f"link:{href}")
        links.append(href)
    text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    if badges:
        text += " | BADGES/LINKS: " + ", ".join(dict.fromkeys(badges))
    return text, links


def _http(url: str) -> tuple[str, list[str]]:
    r = requests.get(url, headers={"User-Agent": UA}, timeout=20, allow_redirects=True)
    if r.status_code >= 400:
        raise requests.HTTPError(f"{r.status_code}")
    return _clean(r.text, r.url)


def _jina(url: str) -> str:
    r = requests.get(f"https://r.jina.ai/{url}", headers={"User-Agent": UA, "X-Return-Format": "markdown"},
                     timeout=45)
    r.raise_for_status()
    return re.sub(r"\s+", " ", r.text).strip()


def fetch(url: str) -> tuple[str, list[str]]:
    """Return (clean_text, links). Empty text means the page couldn't be read."""
    cp = _cache_path(url)
    if cp.exists():
        raw = cp.read_text()
        text, _, links = raw.partition("\n@@LINKS@@\n")
        return text, links.splitlines()
    text, links, method = "", [], "http"
    try:
        text, links = _http(url)
    except Exception as e:
        log("scrape", f"http failed {url}: {str(e)[:60]}")
    if len(text.split()) < THIN_WORDS:  # thin or blocked -> headless reader
        try:
            jt = _jina(url)
            if len(jt.split()) > len(text.split()):
                text, method = jt, "jina"
                links = links or re.findall(r"\((https?://[^)\s]+)\)", jt)
        except Exception as e:
            log("scrape", f"jina failed {url}: {str(e)[:60]}")
    text = text[:MAX_CHARS]
    if text:
        CACHE.mkdir(parents=True, exist_ok=True)
        cp.write_text(text + "\n@@LINKS@@\n" + "\n".join(links))
        log("scrape", f"{url} -> {len(text.split())} words via {method}")
    time.sleep(0.5)  # be polite
    return text, links


def discover_links(domain: str, links: list[str]) -> list[str]:
    """Internal pages worth fetching later, ranked by hint, plus trust.<domain>."""
    host = domain.lower()
    out = []
    for l in links:
        p = urlparse(l)
        if not p.netloc.lower().endswith(host):
            continue
        if any(h in l.lower() for h in LINK_HINTS):
            out.append(l.rstrip("/"))
    return list(dict.fromkeys(out))[:25]


def run(state: ProspectState) -> ProspectState:
    url = f"https://{state.domain}"
    text, links = fetch(url)
    if not text:
        text, links = fetch(f"https://www.{state.domain}")
    state.pages["/"] = text
    state.company["_known_links"] = discover_links(state.domain, links)
    if not text:
        state.status = "error"
        state.decide("1-scrape", "error", "Homepage unreachable via HTTP and Jina Reader")
    else:
        state.decide("1-scrape", "ok", f"Homepage {len(text.split())} words; "
                                       f"{len(state.company['_known_links'])} candidate internal links")
    return state
