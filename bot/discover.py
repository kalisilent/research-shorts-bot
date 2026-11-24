"""Find today's most interesting AI / ML / DL papers.

Sources:
  1. Hugging Face Daily Papers: community-upvoted, so a good "is this interesting?" signal.
  2. arXiv API: fresh submissions in the configured categories (used to fill gaps).

Returns a ranked list of Paper objects, skipping anything already posted.
"""
from __future__ import annotations

import datetime as dt
import logging
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import requests

log = logging.getLogger(__name__)

HF_URL = "https://huggingface.co/api/daily_papers"
ARXIV_URL = "https://export.arxiv.org/api/query"
UA = {"User-Agent": "research-shorts-bot/1.0"}
ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")


@dataclass
class Paper:
    arxiv_id: str
    title: str
    abstract: str
    authors: list[str] = field(default_factory=list)
    upvotes: int = 0
    source: str = ""
    score: float = 0.0

    @property
    def abs_url(self) -> str:
        return f"https://arxiv.org/abs/{self.arxiv_id}"


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def parse_hf(items: list[dict]) -> list[Paper]:
    out = []
    for it in items or []:
        p = it.get("paper") or it
        m = ARXIV_ID_RE.search(str(p.get("id", "")))
        if not m:
            continue
        out.append(Paper(
            arxiv_id=m.group(1),
            title=_clean(p.get("title") or it.get("title", "")),
            abstract=_clean(p.get("summary") or it.get("summary", "")),
            authors=[a.get("name", "") for a in p.get("authors", []) if isinstance(a, dict) and a.get("name")],
            upvotes=int(p.get("upvotes") or 0),
            source="huggingface",
        ))
    return out


def parse_arxiv(xml_text: str) -> list[Paper]:
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(xml_text)
    out = []
    for e in root.findall("a:entry", ns):
        m = ARXIV_ID_RE.search(e.findtext("a:id", "", ns))
        if not m:
            continue
        out.append(Paper(
            arxiv_id=m.group(1),
            title=_clean(e.findtext("a:title", "", ns)),
            abstract=_clean(e.findtext("a:summary", "", ns)),
            authors=[_clean(a.findtext("a:name", "", ns)) for a in e.findall("a:author", ns)],
            source="arxiv",
        ))
    return out


def fetch_hf(days_back: int = 3) -> list[Paper]:
    papers: list[Paper] = []
    today = dt.date.today()
    for d in range(days_back):
        day = (today - dt.timedelta(days=d)).isoformat()
        try:
            r = requests.get(HF_URL, params={"date": day}, headers=UA, timeout=30)
            r.raise_for_status()
            papers += parse_hf(r.json())
        except Exception as e:  # noqa: BLE001  (one bad day shouldn't stop the run)
            log.warning("Hugging Face daily papers %s failed: %s", day, e)
    return papers


def fetch_arxiv(categories: list[str], max_results: int = 80) -> list[Paper]:
    query = " OR ".join(f"cat:{c}" for c in categories)
    try:
        r = requests.get(ARXIV_URL, params={
            "search_query": query, "sortBy": "submittedDate", "sortOrder": "descending",
            "max_results": max_results}, headers=UA, timeout=60)
        r.raise_for_status()
        return parse_arxiv(r.text)
    except Exception as e:  # noqa: BLE001
        log.warning("arXiv query failed: %s", e)
        return []


def score(p: Paper, boost_terms: list[str]) -> float:
    text = f"{p.title} {p.abstract}".lower()
    hits = sum(1 for t in boost_terms if t.lower() in text)
    s = 2.0 * hits
    if p.source == "huggingface":
        s += 5 + 4 * math.log1p(p.upvotes)      # community interest dominates
    if len(p.abstract) < 300:                    # too thin to make a good video
        s -= 5
    if re.search(r"\b(survey|erratum|corrigendum|workshop proceedings)\b", text):
        s -= 3
    return s


def find_papers(cfg: dict, already_posted: set[str], need: int) -> list[Paper]:
    hf = [p for p in fetch_hf() if p.upvotes >= cfg.get("min_hf_upvotes", 0)]
    ax = fetch_arxiv(cfg.get("arxiv_categories", ["cs.LG"]))
    return rank(hf + ax, cfg.get("topics_boost", []), already_posted, need)


def rank(candidates: list[Paper], boost_terms: list[str], already_posted: set[str], need: int) -> list[Paper]:
    seen: dict[str, Paper] = {}
    for p in candidates:
        if p.arxiv_id in already_posted or not p.title:
            continue
        cur = seen.get(p.arxiv_id)
        if cur is None or (p.source == "huggingface" and cur.source != "huggingface"):
            seen[p.arxiv_id] = p
    for p in seen.values():
        p.score = score(p, boost_terms)
    ranked = sorted(seen.values(), key=lambda p: p.score, reverse=True)
    log.info("Found %d new candidate papers; taking %d", len(ranked), need)
    return ranked[:need]
