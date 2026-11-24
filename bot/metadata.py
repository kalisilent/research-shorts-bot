"""YouTube titles, descriptions and tags.

Default (no keys): built from Saral's own reel script. Saral's reel writer is told to open with a hook
built on a specific number or claim from the paper and to end with a one-line takeaway, which is exactly
what a title and the first lines of a description need. We add the searchable topic words people type
("LLMs", "AI Agents", "Diffusion Models"...) plus full author credits.

Optional: if a (free) GEMINI_API_KEY secret exists, Gemini writes the metadata instead.
"""
from __future__ import annotations

import json
import logging
import os
import re

import requests

from .discover import Paper

log = logging.getLogger(__name__)
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

TOPICS = [  # (pattern, label people search for, extra tags)
    (r"\bLLMs?\b|large language model", "LLMs", ["llm", "large language models", "chatgpt"]),
    (r"\bagent(s|ic)?\b", "AI Agents", ["ai agents", "agentic ai"]),
    (r"diffusion", "Diffusion Models", ["diffusion models", "generative ai"]),
    (r"reinforcement learning|\bRLHF\b|\bRL\b", "Reinforcement Learning", ["reinforcement learning"]),
    (r"vision[- ]language|multimodal|\bVLMs?\b|\bMLLMs?\b", "Multimodal AI", ["multimodal ai", "vision language model"]),
    (r"\brobot", "Robotics AI", ["robotics", "robot learning"]),
    (r"video generation|text-to-video", "AI Video", ["ai video generation"]),
    (r"reasoning|chain[- ]of[- ]thought", "AI Reasoning", ["ai reasoning", "chain of thought"]),
    (r"transformer|attention", "Transformers", ["transformers", "attention mechanism"]),
    (r"speech|audio|\bTTS\b", "Speech AI", ["speech ai", "audio ai"]),
    (r"graph neural|\bGNNs?\b", "Graph Neural Networks", ["graph neural networks"]),
]
GENERAL_TAGS = ["ai research", "machine learning", "deep learning", "artificial intelligence",
                "research paper explained", "arxiv", "new ai paper"]


def topic_of(p: Paper) -> tuple[str, list[str]]:
    for text in (p.title, p.abstract):
        for pat, label, tags in TOPICS:
            if re.search(pat, text, re.I):
                return label, tags
    return "AI Research", []


def _cut(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip().rstrip(".")
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def _turns(script: dict | None) -> list[str]:
    return [t.get("text", "").strip() for t in (script or {}).get("turns", []) if isinstance(t, dict) and t.get("text")]


def _first_sentence(s: str) -> str:
    m = re.match(r"(.+?[.!?])(\s|$)", s.strip())
    return (m.group(1) if m else s).strip()


def rule_based(p: Paper, kind: str, script: dict | None) -> dict:
    is_short = kind == "short"
    topic, topic_tags = topic_of(p)
    turns = _turns(script)
    hook = _first_sentence(turns[0]) if turns else ""
    takeaway = turns[-1] if len(turns) > 1 else ""

    paper_t = p.title.rstrip(".")
    has_topic = any(w.lower() in paper_t.lower() for w in topic.replace("AI ", "").split())
    base = paper_t if has_topic else f"{topic}: {paper_t}"
    if is_short:
        # Hook line as the title when it is title-sized and not just a vague question
        if 25 <= len(hook) <= 75 and re.search(r"\d|%|\b(beats?|faster|cheaper|smaller|without|only)\b", hook, re.I):
            title = _cut(hook, 90) if topic.split()[0].lower() in hook.lower() else _cut(f"{topic}: {hook}", 90)
        else:
            title = _cut(base, 70)
    else:
        title = _cut(base, 75) + " | Paper Explained"

    lines = []
    if hook:
        lines.append(hook if len(turns[0]) == len(hook) else turns[0])
    if takeaway:
        lines.append(takeaway)
    if not lines:
        lines.append(_cut(p.abstract, 300))
    if not is_short:
        lines.append(f"In this video: what the researchers did, the key results, and why it matters, "
                     f"explained simply from the paper \"{paper_t}\".")
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9-]{5,}", paper_t)
             if w.lower() not in {"towards", "learning", "models", "through", "without", "efficient", "improving"}]
    name = paper_t.split(":")[0].strip() if ":" in paper_t and len(paper_t.split(":")[0]) <= 30 else ""
    tags = topic_tags + ([name] if name else []) + GENERAL_TAGS + [w.lower() for w in words[:4]]
    hashtags = ["#" + re.sub(r"\W", "", topic), "#AI", "#MachineLearning", "#DeepLearning"]
    return {"title": title, "description": "\n\n".join(lines), "hashtags": hashtags, "tags": tags}


PROMPT = """You write YouTube metadata for an AI/ML research explainer channel ("{channel}").
Make a {kind} about this paper. Viewers find us by searching topics like
"LLM", "AI agents", "diffusion models", "deep learning explained", "new AI research".

PAPER TITLE: {title}
AUTHORS: {authors}
ABSTRACT: {abstract}
{extra}
Rules:
- title: max {title_max} characters. Start with the searchable topic words (e.g. "LLMs", "AI Agents",
  "Diffusion Models", "Transformers"), then the hook: the single most surprising, TRUE finding.
  Curiosity is good; exaggeration is not: every claim must be supported by the abstract.
  No ALL CAPS words, no emojis, no "You won't believe", no hashtags in the title.
- description: 3 short paragraphs. (1) one-line hook restating the key result in plain words,
  (2) 2-3 sentences explaining what the researchers did and why it matters,
  (3) leave out credits/links (they are added automatically).
- hashtags: 3-5 topical hashtags without spaces, e.g. "#LLM".
- tags: 10-15 search phrases people would type, mixing specific (method names) and broad.
Return JSON: {{"title": str, "description": str, "hashtags": [str], "tags": [str]}}"""


def _call_gemini(prompt: str, model: str, key: str) -> dict:
    r = requests.post(GEMINI_URL.format(model=model), params={"key": key}, timeout=90, json={
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.8},
    })
    r.raise_for_status()
    text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(re.sub(r"^```(?:json)?|```$", "", text.strip()).strip())


def build(p: Paper, kind: str, cfg: dict, script: dict | None = None) -> dict:
    """kind: 'short' or 'video'. Returns dict(title, description, tags) ready for YouTube."""
    is_short = kind == "short"
    meta = None
    key = os.environ.get("GEMINI_API_KEY", "")
    if key:
        turns = " ".join(_turns(script))
        prompt = PROMPT.format(channel=cfg.get("channel_name", ""), kind="60-second YouTube Short" if is_short
                               else "4-minute YouTube explainer video", title=p.title,
                               authors=", ".join(p.authors[:6]), abstract=p.abstract[:3000],
                               extra=f"NARRATION (for context): {turns[:1500]}\n" if turns else "",
                               title_max=60 if is_short else 80)
        try:
            meta = _call_gemini(prompt, cfg.get("gemini_model", "gemini-flash-latest"), key)
        except Exception as e:  # noqa: BLE001
            log.warning("Gemini metadata failed for %s (%s); using Saral's script instead", p.arxiv_id, e)
    return finalize(meta or rule_based(p, kind, script), p, is_short)


def finalize(meta: dict, p: Paper, is_short: bool) -> dict:
    title = re.sub(r"[<>]", "", str(meta.get("title") or p.title)).strip()[:100]
    tags_h = [h if h.startswith("#") else f"#{h}" for h in meta.get("hashtags", [])][:5]
    tags_h = [re.sub(r"\s+", "", h) for h in tags_h]
    if is_short and "#Shorts" not in tags_h:
        tags_h.insert(0, "#Shorts")
    authors = ", ".join(p.authors[:5]) + (" et al." if len(p.authors) > 5 else "")
    desc = (
        f"{str(meta.get('description', '')).strip()}\n\n"
        f"📄 Paper: {p.title}\n"
        f"✍️ Authors: {authors}\n"
        f"🔗 {p.abs_url}\n\n"
        f"All credit for the research goes to the authors. This is an AI-assisted summary "
        f"made with SARAL AI (saral.democratiseresearch.in) and may simplify details; read the paper for the full picture.\n\n"
        f"{' '.join(tags_h)}"
    )
    desc = re.sub(r"[<>]", "", desc)[:4900]
    tags, total, seen = [], 0, set()
    for t in meta.get("tags", []):
        t = re.sub(r"[<>,#]", "", str(t)).strip()
        if t and t.lower() not in seen and total + len(t) + 1 <= 450:   # YouTube caps all tags at 500 chars
            tags.append(t)
            seen.add(t.lower())
            total += len(t) + 1
    return {"title": title, "description": desc, "tags": tags}
