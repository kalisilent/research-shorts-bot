"""Upload to YouTube with a scheduled publish time (YouTube Data API v3)."""
from __future__ import annotations

import datetime as dt
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def client():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES,
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def publish_time(hhmm: str, tz: str, now: dt.datetime | None = None) -> dt.datetime | None:
    """Today's hh:mm in `tz` as UTC. None if that time has already passed (publish now)."""
    zone = ZoneInfo(tz)
    now = now or dt.datetime.now(zone)
    h, m = map(int, hhmm.split(":"))
    when = now.astimezone(zone).replace(hour=h, minute=m, second=0, microsecond=0)
    if when <= now + dt.timedelta(minutes=15):
        return None
    return when.astimezone(dt.timezone.utc)


def build_body(meta: dict, publish_at: dt.datetime | None, cfg: dict) -> dict:
    status = {"selfDeclaredMadeForKids": bool(cfg.get("made_for_kids", False))}
    if publish_at:
        status["privacyStatus"] = "private"          # required for scheduled publishing
        status["publishAt"] = publish_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        status["privacyStatus"] = "public"
    return {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta.get("tags", []),
            "categoryId": str(cfg.get("youtube_category_id", "28")),
            "defaultLanguage": cfg.get("default_language", "en"),
            "defaultAudioLanguage": cfg.get("default_language", "en"),
        },
        "status": status,
    }


def upload(yt, path: Path, meta: dict, publish_at: dt.datetime | None, cfg: dict) -> str:
    from googleapiclient.http import MediaFileUpload

    body = build_body(meta, publish_at, cfg)
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 << 20, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=True)
    resp = None
    while resp is None:
        _, resp = req.next_chunk(num_retries=5)
    vid = resp["id"]
    log.info("Uploaded %s -> https://youtu.be/%s (publish %s)", path.name, vid,
             body["status"].get("publishAt", "now"))
    return vid
