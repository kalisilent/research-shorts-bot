"""Daily run: find papers -> SARAL reels/videos -> titles -> scheduled YouTube uploads.

  python -m bot.main               # full run (needs SARAL running + secrets in env)
  python -m bot.main --dry-run     # make the videos + metadata into out/, no YouTube upload
  python -m bot.main --list-only   # just print today's picked papers
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from . import discover, metadata, youtube
from .saral import Saral, SaralError, find_gateway

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "history.json"
OUT = ROOT / "out"
log = logging.getLogger("bot")


def load_history() -> dict:
    if HISTORY.exists():
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    return {"posted": {}}


class Day:
    """Shared state for one run: free publish slots + history, guarded by a lock."""

    def __init__(self, cfg: dict, history: dict, dry_run: bool, deadline: float):
        self.cfg, self.history, self.dry_run, self.deadline = cfg, history, dry_run, deadline
        self.lock = threading.Lock()
        self.reel_slots = list(cfg["reel_times"][: cfg["reels_per_day"]])
        self.video_slots = list(cfg["video_times"][: cfg["videos_per_day"]])
        self.results: list[dict] = []

    def claim(self, slots: list[str]) -> str | None:
        with self.lock:
            return slots.pop(0) if slots else None

    def release(self, slots: list[str], t: str):
        with self.lock:
            slots.append(t)
            slots.sort()

    def record(self, p: discover.Paper, entry: dict):
        with self.lock:
            rec = self.history["posted"].setdefault(p.arxiv_id, {"title": p.title, "date": dt.date.today().isoformat()})
            rec.update(entry)
            self.results.append({"arxiv_id": p.arxiv_id, **entry})
            if not self.dry_run:
                HISTORY.write_text(json.dumps(self.history, indent=1, ensure_ascii=False), encoding="utf-8")


def publish(day: Day, path: Path, meta: dict, hhmm: str) -> str:
    (path.with_suffix(".json")).write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    if day.dry_run:
        return "dry-run"
    when = youtube.publish_time(hhmm, day.cfg["timezone"])
    return youtube.upload(youtube.client(), path, meta, when, day.cfg)


def process(day: Day, saral: Saral, p: discover.Paper):
    if time.time() > day.deadline:
        return
    reel_t = day.claim(day.reel_slots)
    if reel_t is None:
        return
    video_t = day.claim(day.video_slots)
    cfg, stem = day.cfg, OUT / dt.date.today().isoformat() / p.arxiv_id
    log.info("▶ %s  %s  (score %.1f)", p.arxiv_id, p.title[:70], p.score)
    try:
        paper_id, ingest_run = saral.ingest(p.arxiv_id)
    except SaralError as e:
        log.error("✗ ingest %s: %s", p.arxiv_id, e)
        day.release(day.reel_slots, reel_t)
        if video_t:
            day.release(day.video_slots, video_t)
        return

    # Reel (Short)
    script = None
    try:
        path, script = saral.make_reel(paper_id, stem.with_name(stem.name + "_reel.mp4"),
                                       cfg["language"], cfg["reel_avatar_pair"])
        meta = metadata.build(p, "short", cfg, script)
        vid = publish(day, path, meta, reel_t)
        day.record(p, {"short": {"youtube_id": vid, "title": meta["title"], "publish": reel_t}})
        log.info("✓ short %s: %s", p.arxiv_id, meta["title"])
    except Exception as e:  # noqa: BLE001
        log.error("✗ reel %s: %s", p.arxiv_id, e)
        day.release(day.reel_slots, reel_t)

    # Long video
    if video_t:
        try:
            path, video_run = saral.make_video(ingest_run, stem.with_name(stem.name + "_video.mp4"), cfg["language"],
                                               cfg["video_voice_gender"], cfg["video_audience"], cfg["video_tone"])
            meta = metadata.build(p, "video", cfg, script)
            if cfg.get("long_video_upload") == "saral_share" and not day.dry_run:
                path.with_suffix(".json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
                vid = saral.share_youtube(video_run, meta["title"], meta["description"]).get("id", "?")
                video_t = "now (Saral share)"
            else:
                vid = publish(day, path, meta, video_t)
            day.record(p, {"video": {"youtube_id": vid, "title": meta["title"], "publish": video_t}})
            log.info("✓ video %s: %s", p.arxiv_id, meta["title"])
        except Exception as e:  # noqa: BLE001
            log.error("✗ video %s: %s", p.arxiv_id, e)
            day.release(day.video_slots, video_t)


def connect(cfg: dict) -> Saral:
    if cfg.get("saral_mode", "hosted") == "selfhost":
        saral = Saral(cfg["selfhost_url"], user=cfg["selfhost_user"])
        saral.wait_healthy()
        saral.set_keys(os.environ.get("GEMINI_API_KEY"), os.environ.get("SARVAM_API_KEY"))
        return saral
    email, password = os.environ.get("SARAL_EMAIL"), os.environ.get("SARAL_PASSWORD")
    if not (email and password):
        raise SystemExit("Add the SARAL_EMAIL and SARAL_PASSWORD secrets (see README step 2).")
    base = cfg.get("saral_api_url") or find_gateway(cfg["saral_site"])
    return Saral(base, email=email, password=password)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list-only", action="store_true")
    ap.add_argument("--workers", type=int, default=int(os.environ.get("BOT_WORKERS", 0)) or None)
    ap.add_argument("--hours", type=float, default=float(os.environ.get("BOT_MAX_HOURS", 4.5)))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    history = load_history()
    need = cfg["reels_per_day"] * 2 + 2          # extra candidates in case some fail
    papers = discover.find_papers(cfg, set(history["posted"]), need)
    for i, p in enumerate(papers, 1):
        log.info("%2d. [%5.1f] %s  %s", i, p.score, p.arxiv_id, p.title[:90])
    if args.list_only or not papers:
        return 0 if papers else 1

    saral = connect(cfg)

    day = Day(cfg, history, args.dry_run, time.time() + args.hours * 3600)
    # Be gentle with Saral's free servers: one paper at a time when using your account
    workers = args.workers or (1 if cfg.get("saral_mode", "hosted") == "hosted" else 3)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda p: process(day, saral, p), papers))

    shorts = sum(1 for r in day.results if "short" in r)
    videos = sum(1 for r in day.results if "video" in r)
    log.info("Done: %d/%d shorts, %d/%d videos", shorts, cfg["reels_per_day"], videos, cfg["videos_per_day"])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"## {dt.date.today()} — {shorts} shorts, {videos} videos\n\n")
            for r in day.results:
                for k in ("short", "video"):
                    if k in r:
                        f.write(f"- **{k}** {r[k]['publish']} — [{r[k]['title']}](https://youtu.be/{r[k]['youtube_id']}) "
                                f"(arXiv {r['arxiv_id']})\n")
    return 0 if shorts else 2


if __name__ == "__main__":
    raise SystemExit(main())
