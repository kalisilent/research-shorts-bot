"""Drive SARAL AI (github.com/DemocratiseResearch/SARAL) through its REST API.

Two ways to connect:
  * hosted   - log in to YOUR account on saral.democratiseresearch.in with email + password and use
               Saral's own servers (no AI keys needed). Same API the website itself uses.
  * selfhost - a local copy started by scripts/start_saral.sh (needs your own Gemini + Sarvam keys);
               local mode accepts an X-User-ID header instead of a login.

Flow (from SARAL's gateway code):
  ingest:  POST /api/papers/arxiv {arxiv_url}               -> paper_id, run_id; wait pdf_extract
  reel:    POST /api/papertoreel/start {paper_id, language} -> run_id
           wait reel_script_gen -> POST .../avatars {pair} -> POST .../finalize
           wait reel_video_gen  -> GET  .../download
  video:   POST /api/papertovideo/{ingest_run}/generate-video -> run_id
           wait script_gen -> POST .../script/confirm
           wait ffmpeg_stitch -> GET .../download
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

log = logging.getLogger(__name__)
UA = "Mozilla/5.0 (research-shorts-bot; personal automation for my own Saral account)"


class SaralError(RuntimeError):
    pass


def _is_gateway(base: str) -> bool:
    try:
        r = requests.get(base.rstrip("/") + "/health", timeout=15, headers={"User-Agent": UA})
        return r.ok and (r.json().get("data") or {}).get("status") == "ok"
    except Exception:  # noqa: BLE001
        return False


def find_gateway(site: str, pages=("/", "/login", "/dashboard")) -> str:
    """Find the API server the Saral website talks to.

    The website's JavaScript has the server address baked in at build time. We collect the
    https:// addresses that appear in the site's JS bundles and keep the one that answers
    SARAL's /health check.
    """
    site = site.rstrip("/")
    s = requests.Session()
    s.headers["User-Agent"] = UA
    scripts: list[str] = []
    for page in pages:
        try:
            html = s.get(site + page, timeout=30).text
        except requests.RequestException:
            continue
        for src in re.findall(r'(?:src|href)="([^"]+\.js)"', html):
            u = urljoin(site + "/", src)
            if u not in scripts:
                scripts.append(u)
    skip = ("googleapis.com", "gstatic.com", "google.com", "firebaseapp.com", "github.com", "w3.org",
            "nextjs.org", "reactjs.org", "youtube.com", "linkedin.com", "x.com", "twitter.com", "googletagmanager")
    candidates: list[str] = []
    for u in scripts:
        try:
            js = s.get(u, timeout=30).text
        except requests.RequestException:
            continue
        if "/api/paper" not in js and "localhost:8080" not in js:
            continue
        for m in re.findall(r"https?://[A-Za-z0-9.-]+(?::\d+)?", js):
            host = urlparse(m).hostname or ""
            if not any(host.endswith(k) for k in skip) and m not in candidates:
                candidates.append(m)
    candidates.append(site)                       # some deployments proxy the API on the same domain
    for c in candidates:
        if _is_gateway(c):
            log.info("Saral API server: %s", c)
            return c
    raise SaralError("Couldn't find Saral's API server automatically. Set saral_api_url in config.yaml "
                     f"(checked {len(scripts)} scripts, {len(candidates)} candidates) - see README.")


class Saral:
    def __init__(self, base_url: str, user: str | None = None, email: str | None = None,
                 password: str | None = None, poll_s: float = 15.0, timeout_s: float = 3600.0):
        self.base = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.email, self.password = email, password
        if email and password:
            self.login()
        elif user:
            self.s.headers["X-User-ID"] = user      # self-hosted local mode
        else:
            raise SaralError("Saral needs either email+password (hosted) or a user id (self-hosted)")
        self.poll_s = poll_s
        self.timeout_s = timeout_s

    # ── auth ────────────────────────────────────────────────
    def login(self):
        r = self.s.post(f"{self.base}/auth/email/signin", json={"email": self.email, "password": self.password},
                        timeout=60)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if not r.ok or not body.get("success"):
            code = (body.get("error") or {}).get("code", r.status_code)
            raise SaralError(f"Saral login failed ({code}). Check SARAL_EMAIL / SARAL_PASSWORD - see README.")
        self.s.headers["Authorization"] = f"Bearer {body['data']['access_token']}"
        log.info("Logged in to Saral as %s", body["data"].get("user", {}).get("email", self.email))

    # ── low level ───────────────────────────────────────────
    def _req(self, method: str, path: str, _retry: bool = True, **kw):
        r = self.s.request(method, f"{self.base}{path}", timeout=120, **kw)
        if r.status_code == 401 and self.email and _retry:        # login tokens last ~1 hour
            self.login()
            return self._req(method, path, _retry=False, **kw)
        if r.status_code in (429, 502, 503, 504) and _retry:      # busy server: wait and try once more
            time.sleep(60)
            return self._req(method, path, _retry=False, **kw)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or body.get("success") is False:
            err = (body.get("error") or {}).get("message") or r.text[:300]
            raise SaralError(f"{method} {path} -> {r.status_code}: {err}")
        return body.get("data", body)

    def health(self) -> bool:
        try:
            return self.s.get(f"{self.base}/health", timeout=10).ok
        except requests.RequestException:
            return False

    def wait_healthy(self, timeout_s: float = 300):
        end = time.time() + timeout_s
        while time.time() < end:
            if self.health():
                return
            time.sleep(5)
        raise SaralError(f"SARAL server at {self.base} is not responding")

    def status(self, kind: str, run_id: str) -> dict:
        return self._req("GET", f"/api/{kind}/{run_id}/status")

    @staticmethod
    def _latest(steps: list[dict], name: str) -> dict | None:
        found = [s for s in steps or [] if s.get("name") == name]
        return found[-1] if found else None

    def wait_step(self, kind: str, run_id: str, step: str) -> dict:
        """Block until the latest `step` is completed. Raises if it (or the run) fails."""
        end = time.time() + self.timeout_s
        while time.time() < end:
            run = self.status(kind, run_id)
            st = self._latest(run.get("steps", []), step)
            if st and st.get("status") == "completed":
                return run
            if st and st.get("status") == "failed":
                raise SaralError(f"{kind} run {run_id}: step {step} failed: {st.get('error_message', '')}")
            if run.get("status") == "failed":
                raise SaralError(f"{kind} run {run_id} failed at {run.get('current_step')}: {run.get('error_message', '')}")
            time.sleep(self.poll_s)
        raise SaralError(f"{kind} run {run_id}: timed out waiting for {step}")

    def _download(self, path: str, dest: Path, _retry: bool = True) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self.s.get(f"{self.base}{path}", stream=True, timeout=600) as r:
            if r.status_code == 401 and self.email and _retry:
                self.login()
                return self._download(path, dest, _retry=False)
            if r.status_code >= 400:
                raise SaralError(f"download {path} -> {r.status_code}: {r.text[:200]}")
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        if dest.stat().st_size < 10_000:
            raise SaralError(f"download {path} looks empty ({dest.stat().st_size} bytes)")
        return dest

    # ── high level ──────────────────────────────────────────
    def set_keys(self, gemini_key: str | None, sarvam_key: str | None):
        body = {k: v for k, v in {"gemini_key": gemini_key, "sarvam_key": sarvam_key}.items() if v}
        if body:
            self._req("PUT", "/api/user/keys", json=body)

    def ingest(self, arxiv_id: str) -> tuple[str, str]:
        d = self._req("POST", "/api/papers/arxiv", json={"arxiv_url": f"https://arxiv.org/abs/{arxiv_id}"})
        paper_id, run_id = d["paper_id"], d["run_id"]
        self.wait_step("papertovideo", run_id, "pdf_extract")
        try:  # title/author extraction is nice-to-have; don't fail the paper over it
            self.wait_step("papertovideo", run_id, "metadata_extract")
        except SaralError as e:
            log.warning("metadata_extract for %s: %s", arxiv_id, e)
        return paper_id, run_id

    def make_reel(self, paper_id: str, dest: Path, language: str, avatar_pair: str) -> tuple[Path, dict]:
        run_id = self._req("POST", "/api/papertoreel/start", json={"paper_id": paper_id, "language": language})["run_id"]
        self.wait_step("papertoreel", run_id, "reel_script_gen")
        script = self._req("GET", f"/api/papertoreel/{run_id}/script")
        self._req("POST", f"/api/papertoreel/{run_id}/avatars", json={"pair": avatar_pair})
        self._req("POST", f"/api/papertoreel/{run_id}/finalize", json={"output_format": "mp4"})
        self.wait_step("papertoreel", run_id, "reel_video_gen")
        return self._download(f"/api/papertoreel/{run_id}/download", dest), script

    def make_video(self, ingest_run_id: str, dest: Path, language: str, voice: str,
                   audience: str, tone: str) -> tuple[Path, str]:
        d = self._req("POST", f"/api/papertovideo/{ingest_run_id}/generate-video",
                      json={"audience_level": audience, "tone": tone})
        run_id = d["run_id"]
        self.wait_step("papertovideo", run_id, "script_gen")
        self._req("POST", f"/api/papertovideo/{run_id}/script/confirm",
                  json={"output_format": "beamer_pdf", "voice_gender": voice, "language": language})
        self.wait_step("papertovideo", run_id, "ffmpeg_stitch")
        return self._download(f"/api/papertovideo/{run_id}/download", dest), run_id

    def share_youtube(self, video_run_id: str, title: str, description: str, visibility: str = "public") -> dict:
        """Saral's own 'Share to YouTube' (16:9 videos only; YouTube must be connected in Saral first)."""
        for _ in range(20):                       # run is marked completed a moment after ffmpeg finishes
            if self.status("papertovideo", video_run_id).get("status") == "completed":
                break
            time.sleep(self.poll_s)
        return self._req("POST", f"/api/papertovideo/{video_run_id}/share/youtube",
                         json={"title": title[:100], "description": description[:5000], "visibility": visibility})
