"""Offline tests: paper parsing/ranking, metadata, scheduling, and the full daily run
against a fake SARAL gateway that mimics the real API's step-by-step behaviour."""
import datetime as dt
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import pytest

from bot import discover, main as botmain, metadata, youtube
from bot.saral import Saral, SaralError

HF_SAMPLE = [
    {"paper": {"id": "2511.01234", "title": "Reasoning Agents Learn to Plan with Diffusion",
               "summary": "We show that a diffusion model can act as a planner for LLM agents. " * 8,
               "upvotes": 42, "authors": [{"name": "A. Rao"}, {"name": "B. Sen"}]}},
    {"paper": {"id": "2511.05555", "title": "Low-interest paper", "summary": "Short.", "upvotes": 1, "authors": []}},
]
ARXIV_SAMPLE = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>http://arxiv.org/abs/2511.09999v2</id><title>A Transformer for
  Protein Folding</title><summary>Deep learning transformer neural network results. """ + "x " * 200 + """</summary>
<author><name>C. Iyer</name></author></entry>
<entry><id>http://arxiv.org/abs/2511.01234v1</id><title>Reasoning Agents Learn to Plan with Diffusion</title>
<summary>dup</summary><author><name>A. Rao</name></author></entry></feed>"""


def test_parse_and_rank():
    hf = discover.parse_hf(HF_SAMPLE)
    ax = discover.parse_arxiv(ARXIV_SAMPLE)
    assert [p.arxiv_id for p in ax] == ["2511.09999", "2511.01234"]
    assert ax[0].title == "A Transformer for Protein Folding"
    ranked = discover.rank(hf + ax, ["diffusion", "agent", "transformer"], {"2511.05555"}, 5)
    ids = [p.arxiv_id for p in ranked]
    assert ids[0] == "2511.01234" and "2511.05555" not in ids and len(ids) == 2
    assert ranked[0].source == "huggingface"          # HF copy wins over arXiv duplicate


def test_metadata_finalize():
    p = discover.parse_hf(HF_SAMPLE)[0]
    m = metadata.finalize({"title": "LLM Agents <now> plan with diffusion", "description": "Hook.",
                           "hashtags": ["LLM", "#AI Agents"], "tags": ["llm", "a,b", "x" * 600]}, p, True)
    assert "<" not in m["title"] and m["description"].startswith("Hook.")
    assert "#Shorts #LLM #AIAgents" in m["description"] and "arxiv.org/abs/2511.01234" in m["description"]
    assert m["tags"] == ["llm", "ab"]
    fb = metadata.build(p, "video", {}, None)         # no GEMINI_API_KEY -> built from paper/script
    assert fb["title"].endswith("| Paper Explained") and "#Shorts" not in fb["description"]


def test_rule_based_titles_from_saral_script(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    p = discover.Paper("2511.07777", "TinyPlanner: Small Models That Plan Like Large Ones",
                       "We show a 1B large language model agent matches 70B models on planning. " * 5,
                       ["A", "B", "C", "D", "E", "F"])
    script = {"turns": [{"speaker": "Person1", "text": "A 1B model just matched 70B models at planning. How?"},
                        {"speaker": "Person2", "text": "Smart search beats raw size, at least for planning."}]}
    short = metadata.build(p, "short", {}, script)
    assert short["title"] == "LLMs: A 1B model just matched 70B models at planning"
    assert short["description"].startswith("A 1B model just matched 70B models at planning. How?")
    assert "Smart search beats raw size" in short["description"] and "et al." in short["description"]
    assert "#Shorts" in short["description"] and "#LLMs" in short["description"]
    assert "TinyPlanner" in short["tags"] and "llm" in short["tags"]
    vague = metadata.build(p, "short", {}, {"turns": [{"text": "Ever wondered how planning works in AI?"}]})
    assert vague["title"].startswith("LLMs: TinyPlanner")            # vague hook -> keyword + paper title
    assert len(vague["title"]) <= 70


def test_publish_time():
    ist = ZoneInfo("Asia/Kolkata")
    now = dt.datetime(2026, 11, 4, 1, 0, tzinfo=ist)
    t = youtube.publish_time("08:00", "Asia/Kolkata", now)
    assert t == dt.datetime(2026, 11, 4, 2, 30, tzinfo=dt.timezone.utc)
    assert youtube.publish_time("00:30", "Asia/Kolkata", now) is None
    body = youtube.build_body({"title": "t", "description": "d"}, t, {})
    assert body["status"] == {"selfDeclaredMadeForKids": False, "privacyStatus": "private",
                              "publishAt": "2026-11-04T02:30:00Z"}


# ── Fake SARAL gateway ───────────────────────────────────────────────
class FakeSaral:
    """Each step completes after 2 status polls, mirroring the real pause points."""

    def __init__(self, fail_reel_for=None, expire_every=0):
        self.runs, self.papers, self.fail_reel_for = {}, {}, fail_reel_for
        self.expire_every, self.req_count, self.logins, self.token = expire_every, 0, 0, None
        self.lock = threading.Lock()
        self.calls = []

    def new_run(self, paper_id, steps, kind):
        rid = str(uuid.uuid4())
        self.runs[rid] = {"paper_id": paper_id, "kind": kind, "queue": list(steps), "steps": [], "polls": 0,
                          "status": "processing", "extra": {}}
        self._advance(rid)
        return rid

    def _advance(self, rid):
        r = self.runs[rid]
        if r["queue"] and (not r["steps"] or r["steps"][-1]["status"] == "completed"):
            name = r["queue"].pop(0)
            if name == "PAUSE":
                return
            r["steps"].append({"name": name, "status": "processing"})
            r["polls"] = 0

    def tick(self, rid):
        r = self.runs[rid]
        r["polls"] += 1
        if r["steps"] and r["steps"][-1]["status"] == "processing" and r["polls"] >= 2:
            st = r["steps"][-1]
            arx = self.papers[r["paper_id"]]
            if st["name"] == "reel_video_gen" and arx == self.fail_reel_for:
                st["status"], st["error_message"], r["status"] = "failed", "ffmpeg boom", "failed"
                return
            st["status"] = "completed"
            if not r["queue"]:
                r["status"] = "completed"
            self._advance(rid)

    def resume(self, rid):
        r = self.runs[rid]
        if r["queue"] and r["queue"][0] == "PAUSE":
            r["queue"].pop(0)
        r["status"] = "processing"
        self._advance(rid)


def make_handler(fake: FakeSaral):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, data=None, raw=None):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(raw if raw is not None else json.dumps({"success": code < 400, "data": data,
                             "error": None if code < 400 else {"code": "x", "message": str(data)}}).encode())

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def _authed(self):
            if self.headers.get("X-User-ID") == "ronak-bot":
                return True
            fake.req_count += 1
            if fake.expire_every and fake.req_count % fake.expire_every == 0:
                fake.token = None                                  # token "expires"
            return fake.token and self.headers.get("Authorization") == f"Bearer {fake.token}"

        def do_GET(self):
            p = self.path.split("/")
            with fake.lock:
                if self.path == "/health":
                    return self._send(200, {"status": "ok"})
                if not self._authed():
                    return self._send(401, "unauthorized")
                if p[-1] == "status":
                    rid = p[3]
                    fake.tick(rid)
                    r = fake.runs[rid]
                    return self._send(200, {"id": rid, "status": r["status"], "steps": r["steps"],
                                            "current_step": r["steps"][-1]["name"] if r["steps"] else ""})
                if p[-1] == "script":
                    return self._send(200, {"turns": [{"speaker": "Person1", "text": "Hi"}]})
                if p[-1] == "download":
                    return self._send(200, raw=b"\x00" * 20000)
            self._send(404, "nope")

        def do_PUT(self):
            fake.calls.append(("PUT", self.path, self._body()))
            self._send(200, {"ok": True})

        def do_POST(self):
            body, p = self._body(), self.path.split("/")
            with fake.lock:
                if self.path == "/auth/email/signin":
                    if body != {"email": "me@gmail.com", "password": "pw"}:
                        return self._send(401, "invalid email or password")
                    fake.logins += 1
                    fake.token = f"tok{fake.logins}"
                    return self._send(200, {"access_token": fake.token, "user": {"email": "me@gmail.com"}})
                if not self._authed():
                    return self._send(401, "unauthorized")
                fake.calls.append(("POST", self.path, body))
                if self.path == "/api/papers/arxiv":
                    pid = str(uuid.uuid4())
                    fake.papers[pid] = body["arxiv_url"].rsplit("/", 1)[-1]
                    rid = fake.new_run(pid, ["pdf_extract", "metadata_extract"], "video")
                    return self._send(202, {"run_id": rid, "paper_id": pid})
                if self.path == "/api/papertoreel/start":
                    rid = fake.new_run(body["paper_id"], ["reel_script_gen", "PAUSE", "reel_audio_gen",
                                                          "reel_video_gen"], "reel")
                    return self._send(202, {"run_id": rid})
                if p[-1] == "avatars":
                    assert body == {"pair": "male1_female1"}
                    return self._send(200, {})
                if p[-1] in ("finalize", "confirm"):
                    fake.resume(p[3])
                    return self._send(202, {})
                if p[-1] == "generate-video":
                    src = fake.runs[p[3]]
                    rid = fake.new_run(src["paper_id"], ["script_gen", "PAUSE", "beamer_compile", "audio_gen",
                                                         "ffmpeg_stitch"], "video")
                    return self._send(202, {"run_id": rid})
            self._send(404, "nope")
    return H


@pytest.fixture
def server():
    def start(fake):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(fake))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv
    servers = []
    yield lambda fake: servers.append(start(fake)) or servers[-1]
    for s in servers:
        s.shutdown()


def test_saral_failed_step_raises(server, tmp_path):
    fake = FakeSaral(fail_reel_for="2511.00001")
    srv = server(fake)
    s = Saral(f"http://127.0.0.1:{srv.server_port}", "ronak-bot", poll_s=0.01, timeout_s=10)
    pid, _ = s.ingest("2511.00001")
    with pytest.raises(SaralError, match="ffmpeg boom"):
        s.make_reel(pid, tmp_path / "r.mp4", "english", "male1_female1")


def test_hosted_login_and_relogin(server, tmp_path):
    fake = FakeSaral(expire_every=7)
    srv = server(fake)
    base = f"http://127.0.0.1:{srv.server_port}"
    with pytest.raises(SaralError, match="login failed"):
        Saral(base, email="me@gmail.com", password="wrong")
    s = Saral(base, email="me@gmail.com", password="pw", poll_s=0.01, timeout_s=10)
    pid, run = s.ingest("2511.00003")
    path, _ = s.make_reel(pid, tmp_path / "r.mp4", "english", "male1_female1")
    path2, vrun = s.make_video(run, tmp_path / "v.mp4", "english", "male", "intermediate", "formal")
    assert path.stat().st_size == path2.stat().st_size == 20000 and fake.logins > 2


def test_find_gateway(server):
    fake = FakeSaral()
    gw = server(fake)
    gw_url = f"http://127.0.0.1:{gw.server_port}"

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            pages = {"/": b'<html><script src="/_next/static/chunks/main-abc.js"></script>'
                          b'<script src="/_next/static/chunks/app-def.js"></script></html>',
                     "/_next/static/chunks/main-abc.js": b'var x="https://www.w3.org/2000/svg";',
                     "/_next/static/chunks/app-def.js": (
                         'let a="https://fonts.googleapis.com",b="http://127.0.0.1:1",c="%s";'
                         'fetch(c+"/api/papertovideo/upload")' % gw_url).encode()}
            body = pages.get(self.path)
            self.send_response(200 if body else 404)
            self.end_headers()
            self.wfile.write(body or b"")
    site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    try:
        from bot.saral import find_gateway
        assert find_gateway(f"http://127.0.0.1:{site.server_port}") == gw_url
    finally:
        site.shutdown()


@pytest.mark.parametrize("reels,videos,failed_paper", [(6, 2, "2511.00002"), (1, 0, None)])
def test_full_day_dry_run(server, tmp_path, monkeypatch, reels, videos, failed_paper):
    cfg = botmain.yaml.safe_load((botmain.ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfg.update(reels_per_day=reels, videos_per_day=videos,
               reel_times=["08:00", "11:00", "13:30", "16:00", "19:00", "21:30"][:reels],
               video_times=["18:00", "20:30"][:videos])
    (tmp_path / "config.yaml").write_text(botmain.yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setattr(botmain, "ROOT", tmp_path)
    expected_reels, expected_videos = reels, videos
    fake = FakeSaral(fail_reel_for=failed_paper)   # one paper fails -> its slot goes to a spare paper
    srv = server(fake)
    cands = [discover.Paper(f"2511.0000{i}", f"Paper {i} on LLM agents", "abstract " * 60,
                            ["X"], upvotes=50 - i, source="huggingface") for i in range(1, 10)]
    monkeypatch.setattr(discover, "fetch_hf", lambda *a, **k: cands)
    monkeypatch.setattr(discover, "fetch_arxiv", lambda *a, **k: [])
    monkeypatch.setattr(botmain, "OUT", tmp_path / "out")
    monkeypatch.setattr(botmain, "HISTORY", tmp_path / "history.json")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("SARAL_EMAIL", "me@gmail.com")
    monkeypatch.setenv("SARAL_PASSWORD", "pw")
    monkeypatch.setattr(botmain, "find_gateway", lambda site: f"http://127.0.0.1:{srv.server_port}")
    real_init = Saral.__init__

    def fast_init(self, base, **kw):
        real_init(self, base, **{**kw, "poll_s": 0.01, "timeout_s": 20})
    monkeypatch.setattr(Saral, "__init__", fast_init)

    rc = botmain.main(["--dry-run"])                      # hosted mode -> one paper at a time
    assert rc == 0
    outs = sorted(p.name for p in (tmp_path / "out").rglob("*.mp4"))
    reels = [o for o in outs if o.endswith("_reel.mp4")]
    videos = [o for o in outs if o.endswith("_video.mp4")]
    assert len(reels) == expected_reels and len(videos) == expected_videos, outs
    assert "2511.00002_reel.mp4" not in outs
    assert not expected_videos or {"2511.00001_video.mp4"} <= set(videos)           # top-ranked paper gets a long video
    metas = [json.loads(p.read_text(encoding="utf-8")) for p in (tmp_path / "out").rglob("*_reel.json")]
    assert all("#Shorts" in m["description"] for m in metas)
    confirm = [c for c in fake.calls if c[1].endswith("/script/confirm")]
    if expected_videos:
        assert confirm[0][2] == {"output_format": "beamer_pdf", "voice_gender": "male", "language": "english"}
    else:
        assert not confirm
        assert not any(c[1].endswith("/generate-video") for c in fake.calls)
        assert sum(c[1] == "/api/papertoreel/start" for c in fake.calls) == 1
