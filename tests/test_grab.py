"""The fetch-ingest-render loop, with the browser played by an HTTP client."""
import http.client
import json
import os
import threading
import time

import pytest

from webnovel_audio import providers, sync
from webnovel_audio.config import Config
from webnovel_audio.db import DB
from webnovel_audio.grab import PROTOCOL, GrabLoop, PageCatcher

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "samples", "salvage-run-fiction.html")
pytestmark = pytest.mark.skipif(not os.path.exists(FIXTURE), reason="fixture missing")


def _page(chapter, body='<div class="chapter-content"><p>Hello there.</p></div>'):
    return ('<html><head><meta property="og:url" content="https://www.royalroad.com/fiction/'
            f'424242/salvage-run/chapter/{chapter}/x"></head><body>{body}</body></html>')


@pytest.fixture
def series(tmp_path, monkeypatch):
    fiction = open(FIXTURE, encoding="utf-8").read()
    monkeypatch.setattr(providers.RoyalRoadProvider, "_get", lambda self, url, ctx: fiction)
    monkeypatch.setattr(sync, "_cache_cover", lambda *a, **k: None)
    cfg = Config()
    cfg.library.state_db = str(tmp_path / "state.db")
    cfg.library.library_dir = str(tmp_path / "lib")
    sync.add_series(cfg, "https://www.royalroad.com/fiction/424242/salvage-run",
                    start="start", log=lambda *_: None)
    db = DB(cfg.library.state_db)
    ids = [c["source_id"] for c in db.chapters(db.get_series("salvage-run")["id"])]
    db.close()
    return cfg, ids


class Browser:
    """What the extension does: send pages, ask what next."""
    def __init__(self, loop, **headers):
        self.loop, self.headers = loop, headers

    def call(self, method, path, body=None, **over):
        h = {"X-Grab-Token": self.loop.token, "Host": f"127.0.0.1:{self.loop.port}",
             "X-Grab-Protocol": str(PROTOCOL),
             "Content-Type": "application/json", **self.headers, **over}
        h = {k: v for k, v in h.items() if v is not None}
        c = http.client.HTTPConnection("127.0.0.1", self.loop.port, timeout=10)
        c.putrequest(method, path, skip_host=True)
        for k, v in h.items():
            c.putheader(k, v)
        data = json.dumps(body).encode() if body is not None else b""
        c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out


def _series_page():
    return open(FIXTURE, encoding="utf-8").read()


def _open_series(b):
    """What the extension does first: load the series page the server names, send it."""
    code, nxt = b.call("GET", "/next")
    assert nxt["action"] == "fetch" and nxt["kind"] == "series"
    code, got = b.call("POST", "/page", {"html": _series_page()})
    assert got["ok"] and got["kind"] == "series"


def _start(loop):
    t = threading.Thread(target=loop.run, daemon=True)
    t.start()
    for _ in range(100):
        if loop.port:
            return t
        time.sleep(0.02)
    raise AssertionError("server did not start")


def _fake_render(cfg, delay=0.3):
    def render(series_id, number):
        time.sleep(delay)
        db = DB(cfg.library.state_db)
        row = db.con.execute("SELECT id FROM chapters WHERE series_id=? AND ord=?",
                             (series_id, number - 1)).fetchone()
        db.mark(row["id"], "rendered")
        db.close()
        return type("R", (), {"rendered": 1, "errors": 0})()
    return render


def test_loop_fetches_the_next_chapter_only_after_the_render(series):
    cfg, ids = series
    events = []
    loop = GrabLoop(cfg, "salvage-run", 2, emit=events.append, render=_fake_render(cfg))
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)

    code, nxt = b.call("GET", "/next")
    assert code == 200 and nxt["action"] == "fetch" and nxt["number"] == 1
    # asked again before the page arrived (a reload): the same chapter, not the next
    assert b.call("GET", "/next")[1]["number"] == 1
    code, got = b.call("POST", "/page", {"html": _page(ids[0])})
    assert got["ok"] and got["result"] == "ingested"

    # while chapter 1 renders the browser is told to wait, never given chapter 2
    code, nxt = b.call("GET", "/next")
    assert nxt["action"] in ("wait", "fetch")
    deadline = time.time() + 5
    while nxt["action"] == "wait" and time.time() < deadline:
        time.sleep(0.05)
        nxt = b.call("GET", "/next")[1]
    assert nxt["action"] == "fetch" and nxt["number"] == 2

    assert b.call("POST", "/page", {"html": _page(ids[1])})[1]["ok"]
    # everything is fetched, but the last render is still going: not "done" yet
    nxt = b.call("GET", "/next")[1]
    assert nxt["action"] == "wait" and "last render" in nxt["reason"]
    deadline = time.time() + 5
    while time.time() < deadline:
        nxt = b.call("GET", "/next")[1]
        if nxt["action"] == "done":
            break
        time.sleep(0.05)
    assert nxt["action"] == "done" and nxt["reason"] == "every series done"
    t.join(10)
    assert not t.is_alive()

    db = DB(cfg.library.state_db)
    st = [c["status"] for c in db.chapters(db.get_series("salvage-run")["id"])]
    db.close()
    assert st[:3] == ["rendered", "rendered", "new"]
    assert events[-1]["event"] == "done" and events[-1]["done"] == 2


def test_a_page_that_is_not_a_chapter_ends_the_loop_with_the_reason(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 5, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    b.call("GET", "/next")
    code, got = b.call("POST", "/page", {"html": _page(ids[0], '<script id="anubis_challenge"></script>')})
    assert not got["ok"] and got["result"] == "rejected"
    assert b.call("GET", "/next")[1]["action"] == "done"
    t.join(10)
    assert "bot-check" in loop.finished


def test_the_browser_can_stop_it(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 5, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    Browser(loop).call("POST", "/stop", {})
    t.join(10)
    assert not t.is_alive() and "stopped from the browser" in loop.finished


def test_silence_ends_it(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 5, idle_timeout=0.6, emit=lambda d: None)
    t = _start(loop)
    t.join(10)
    assert not t.is_alive() and "went quiet" in loop.finished


@pytest.mark.parametrize("headers, expect", [
    ({"X-Grab-Token": "wrong"}, "token"),
    ({"X-Grab-Token": None}, "token"),
    ({"Origin": "https://www.royalroad.com"}, "origin"),
    ({"Host": "evil.example:80"}, "host"),
])
def test_requests_that_do_not_come_from_the_extension_are_refused(series, headers, expect):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    try:
        code, out = Browser(loop).call("GET", "/next", **headers)
        assert code == 403 and expect in out["error"]
        code, out = Browser(loop).call("POST", "/page", {"html": _page(ids[0])}, **headers)
        assert code == 403
    finally:
        loop.finish("test over")
        t.join(10)
    db = DB(cfg.library.state_db)
    assert db.chapters(db.get_series("salvage-run")["id"])[0]["status"] == "new"
    db.close()


def test_an_extension_origin_with_the_token_is_accepted(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    try:
        code, out = Browser(loop, Origin="chrome-extension://abcdefgh").call("GET", "/next")
        assert code == 200 and out["action"] == "fetch" and out["kind"] == "series"
    finally:
        loop.finish("test over")
        t.join(10)


@pytest.mark.parametrize("theirs, message", [
    (None, "reload the extension"), (str(PROTOCOL - 1), "reload the extension"),
    (str(PROTOCOL + 1), "update webnovel-audio")])
def test_a_mismatched_extension_is_told_which_side_is_old(series, theirs, message):
    cfg, ids = series
    events = []
    loop = GrabLoop(cfg, "salvage-run", 1, emit=events.append, render=_fake_render(cfg))
    t = _start(loop)
    try:
        code, out = Browser(loop).call("GET", "/next", **{"X-Grab-Protocol": theirs})
        assert code == 426 and out["message"] == message and out["server"] == PROTOCOL
        assert Browser(loop).call("POST", "/page", {"html": _page(ids[0])},
                                  **{"X-Grab-Protocol": theirs})[0] == 426
        assert any("extension is" in e.get("message", "") for e in events)
    finally:
        loop.finish("test over")
        t.join(10)
    db = DB(cfg.library.state_db)
    assert db.chapters(db.get_series("salvage-run")["id"])[0]["status"] == "new"
    db.close()


def test_without_the_token_nothing_is_said_about_versions(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    try:
        code, out = Browser(loop).call("GET", "/next", **{"X-Grab-Token": "wrong",
                                                          "X-Grab-Protocol": "99"})
        assert code == 403 and "server" not in out
    finally:
        loop.finish("test over")
        t.join(10)


def test_one_chapter_renders_do_not_repeat_the_run_banners(series):
    cfg, ids = series
    events = []
    loop = GrabLoop(cfg, "salvage-run", 1, emit=events.append)
    for d in ({"event": "start"}, {"event": "series", "slug": "x"},
              {"event": "chapter_begin", "number": 1}, {"event": "chapter", "number": 1},
              {"event": "done"}):
        loop._render_emit(d)
    assert [e["event"] for e in events] == ["chapter_begin", "chapter"]


def _add_other_series(cfg, slug, provider, enabled):
    from webnovel_audio.providers import SeriesInfo
    db = DB(cfg.library.state_db)
    sid = db.upsert_series(SeriesInfo(provider=provider, source_id=slug, slug=slug,
                                      title=slug.title(), url=f"https://example/{slug}"))
    db.set_enabled(sid, enabled)
    db.close()


def test_scope_works_like_sync(series):
    """No scope: enabled series only, a paused one untouched (its chapter list
    included). A named series is worked on even when paused."""
    cfg, ids = series
    _add_other_series(cfg, "other-rr", "royalroad", enabled=False)
    _add_other_series(cfg, "elsewhere", "scribblehub", enabled=True)

    everything = GrabLoop(cfg)
    assert [s["slug"] for s in everything._pending] == ["salvage-run"]
    assert everything.skipped_other == ["elsewhere"]          # told to use sync

    named = GrabLoop(cfg, "other-rr")                          # paused, but asked for
    assert [s["slug"] for s in named._pending] == ["other-rr"]

    db = DB(cfg.library.state_db)
    db.set_enabled(db.get_series("salvage-run")["id"], False)
    db.close()
    assert GrabLoop(cfg)._pending == []                        # nothing to do at all

    with pytest.raises(SystemExit, match="not read through the browser"):
        GrabLoop(cfg, "elsewhere")
    with pytest.raises(SystemExit, match="no tracked series"):
        GrabLoop(cfg, "nope")


def test_each_series_gets_its_page_then_its_chapters_then_the_next_series(series):
    cfg, ids = series
    _add_other_series(cfg, "second", "royalroad", enabled=True)
    db = DB(cfg.library.state_db)
    from webnovel_audio.providers import ChapterRef
    sid = db.get_series("second")["id"]
    db.replace_chapters(sid, [ChapterRef(source_id="777", order=0, title="S1", slug="s1",
                                         url="https://example/second/1", unlocked=True)])
    db.close()
    loop = GrabLoop(cfg, None, 1, emit=lambda d: None, render=_fake_render(cfg, 0.05))
    t = _start(loop)
    b = Browser(loop)
    try:
        _open_series(b)                                        # salvage-run's page
        nxt = b.call("GET", "/next")[1]
        assert nxt["kind"] == "chapter" and nxt["number"] == 1
        assert b.call("POST", "/page", {"html": _page(ids[0])})[1]["ok"]
        deadline = time.time() + 5                              # limit 1: on to the next series
        while time.time() < deadline:
            nxt = b.call("GET", "/next")[1]
            if nxt["action"] == "fetch":
                break
            time.sleep(0.05)
        assert nxt["action"] == "fetch" and nxt["kind"] == "series"
        assert nxt["url"] == "https://example/second"
    finally:
        loop.finish("test over")
        t.join(10)


def test_a_series_page_resumes_chapters_fetched_but_never_rendered(series):
    """Chapters an earlier run fetched but did not render would otherwise hold the
    loop back forever (they count as unrendered but nothing would render them)."""
    cfg, ids = series
    rendered = []
    def render(series_id, number):
        rendered.append(number)
        db = DB(cfg.library.state_db)
        row = db.con.execute("SELECT id FROM chapters WHERE series_id=? AND ord=?",
                             (series_id, number - 1)).fetchone()
        db.mark(row["id"], "rendered")
        db.close()
    db = DB(cfg.library.state_db)
    sync.ingest_raw(cfg, db, _page(ids[0]))                    # fetched, not rendered
    db.close()
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=render)
    t = _start(loop)
    b = Browser(loop)
    try:
        _open_series(b)
        deadline = time.time() + 5
        # settled, not merely begun: the loop counts it done after render returns
        while (1 not in rendered or loop._inflight) and time.time() < deadline:
            time.sleep(0.05)
        assert rendered == [1]
        nxt = b.call("GET", "/next")[1]
        assert nxt["action"] == "fetch" and nxt["number"] == 2     # not stuck waiting
    finally:
        loop.finish("test over")
        t.join(10)


def test_the_page_catcher_hands_back_the_one_page(series):
    catcher = PageCatcher(idle_timeout=5)
    result = {}
    def go():
        result["page"] = catcher.run("https://example/x", on_ready=lambda u: result.setdefault("url", u))
    t = threading.Thread(target=go, daemon=True)
    t.start()
    for _ in range(100):
        if catcher.port:
            break
        time.sleep(0.02)
    assert result["url"].endswith(f"#wa={catcher.port}:{catcher.token}")
    b = Browser(catcher)
    assert b.call("POST", "/page", {"html": "<p>the page</p>"})[1]["ok"]
    assert b.call("GET", "/next")[1]["action"] == "done"
    t.join(10)
    assert result["page"] == "<p>the page</p>"


def test_the_page_catcher_gives_up_when_the_browser_is_silent():
    catcher = PageCatcher(idle_timeout=0.3)
    assert catcher.run("https://example/x") is None


def test_the_bundled_extension_is_described_and_zipped():
    import io
    import json
    import zipfile

    from webnovel_audio import grab

    d = grab.extension_dir()
    assert d and os.path.exists(os.path.join(d, "manifest.json"))
    assert grab.extension_version() == json.load(open(os.path.join(d, "manifest.json")))["version"]
    assert grab.version_tuple("0.10.2") > grab.version_tuple("0.9.9")
    page = grab.extension_page().decode()
    assert grab.extension_version() in page and d in page and "Update now" in page
    names = zipfile.ZipFile(io.BytesIO(grab.extension_zip())).namelist()
    assert {os.path.basename(n) for n in names} >= {"manifest.json", "content.js", "background.js",
                                                   "options.html", "announce.js"}
    assert not any(os.path.basename(n).startswith(".") for n in names)


def test_the_grab_server_hosts_the_extension_page_for_its_own_host_only(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    try:
        def raw(path, host):
            c = http.client.HTTPConnection("127.0.0.1", loop.port, timeout=5)
            c.request("GET", path, headers={"Host": host})      # no token
            r = c.getresponse()
            body = r.read()
            c.close()
            return r, body

        mine = f"127.0.0.1:{loop.port}"
        r, body = raw("/extension", mine)
        assert r.status == 200 and b"Page grabber extension" in body   # nothing secret in it
        assert raw("/extension", "evil.example:80")[0].status == 403
        r, body = raw("/extension.zip", mine)
        assert r.status == 200 and r.getheader("Content-Type") == "application/zip"
    finally:
        loop.finish("test over")
        t.join(10)


def test_next_carries_the_bundled_version_and_a_clean_finish_is_marked(series):
    from webnovel_audio import grab

    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=_fake_render(cfg, 0.05))
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    nxt = b.call("GET", "/next")[1]
    assert nxt["latest"] == grab.extension_version() and "clean" not in nxt
    b.call("POST", "/page", {"html": _page(ids[0])})
    deadline = time.time() + 5
    while time.time() < deadline:
        nxt = b.call("GET", "/next")[1]
        if nxt["action"] == "done":
            break
        time.sleep(0.05)
    assert nxt["action"] == "done" and nxt["clean"] is True
    t.join(10)

    stopped = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None)
    t = _start(stopped)
    Browser(stopped).call("POST", "/stop", {})
    assert Browser(stopped).call("GET", "/next")[1]["clean"] is False   # a stop does not close the tab
    t.join(10)


def test_a_missing_or_old_extension_is_named_in_the_log(series):
    from webnovel_audio import grab

    cfg, ids = series
    events = []
    loop = GrabLoop(cfg, "salvage-run", 1, emit=events.append, idle_timeout=1.2)
    loop.hint_after = 0.3                                    # not 20 s, for the test
    t = _start(loop)
    t.join(10)                                               # nobody ever answers
    said = [e["message"] for e in events if e.get("message")]
    assert any("Is the page-grabber extension installed" in m and "/extension" in m for m in said)

    events.clear()
    loop = GrabLoop(cfg, "salvage-run", 1, emit=events.append, render=_fake_render(cfg))
    t = _start(loop)
    try:
        b = Browser(loop, **{"X-Grab-Ext": "0.0.1"})
        b.call("GET", "/next")
        b.call("GET", "/next")                               # said once, not each request
    finally:
        loop.finish("test over")
        t.join(10)
    old = [e["message"] for e in events if "is 0.0.1" in e.get("message", "")]
    assert len(old) == 1 and grab.extension_version() in old[0]


def test_next_is_held_while_waiting_and_carries_the_text_to_show(series):
    """Protocol 2: the extension has no polling loop. /next?wait= is held until the
    answer is not "wait", and every answer says what to display."""
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 2, emit=lambda d: None, render=_fake_render(cfg, 0.6))
    t = _start(loop)
    b = Browser(loop)
    try:
        nxt = b.call("GET", "/next")[1]
        assert nxt["action"] == "fetch" and nxt["say"].startswith("Next series: ")
        b.call("POST", "/page", {"html": _series_page()})
        first = b.call("GET", "/next")[1]
        assert first["action"] == "fetch" and first["say"].startswith("Next: #1 ")
        b.call("POST", "/page", {"html": _page(ids[0])})
        # the render takes ~0.6 s: an unheld ask says wait, a held one comes back with the next chapter
        assert b.call("GET", "/next")[1]["action"] == "wait"
        t0 = time.time()
        held = b.call("GET", "/next?wait=5")[1]
        assert held["action"] == "fetch" and held["number"] == 2
        assert 0.1 < time.time() - t0 < 4
        # a held request that runs out of time answers wait, with text
        b.call("POST", "/page", {"html": _page(ids[1])})
        late = b.call("GET", "/next?wait=0.1")[1]
        assert late["action"] in ("wait", "done") and late["say"]
    finally:
        loop.finish("test over")
        t.join(10)


def test_next_ignores_a_bad_wait(series):
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    try:
        assert Browser(loop).call("GET", "/next?wait=soon")[0] == 200
    finally:
        loop.finish("test over")
        t.join(10)


# -- failures: what a run does when something is wrong ---------------------------


def _run_to_done(loop, b, seconds=8):
    """Ask /next the way the extension would, until the server says done."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        nxt = b.call("GET", "/next?wait=1")[1]
        if nxt["action"] == "done":
            return nxt
    raise AssertionError("never said done")


def test_a_render_that_blows_up_ends_the_run_with_the_reason(series):
    """The tagger-missing wedge: a render that raises SystemExit used to leave the
    chapter 'parsed' and the loop answering 'wait: rendering' for ever."""
    cfg, ids = series

    def render(series_id, number):
        raise SystemExit("the POS tagger (en_core_web_sm) is not installed")

    events = []
    loop = GrabLoop(cfg, "salvage-run", 2, emit=events.append, render=render)
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    b.call("GET", "/next")
    b.call("POST", "/page", {"html": _page(ids[0])})
    nxt = _run_to_done(loop, b)
    assert nxt["clean"] is False and "POS tagger" in nxt["reason"]
    t.join(10)
    assert not t.is_alive()


def test_another_series_leftovers_do_not_hold_the_fetch(series):
    """Pacing is the loop's own backlog, not a count of rows in the database."""
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 2, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    b = Browser(loop)
    try:
        _open_series(b)
        db = DB(cfg.library.state_db)
        sid = db.get_series("salvage-run")["id"]
        row = db.con.execute("SELECT id FROM chapters WHERE series_id=? AND ord=5", (sid,)).fetchone()
        db.mark(row["id"], "parsed")                      # a chapter nothing is rendering
        db.close()
        assert b.call("GET", "/next")[1]["action"] == "fetch"
    finally:
        loop.finish("test over")
        t.join(10)


def test_an_errored_chapter_that_is_held_is_retried_once_per_run(series, tmp_path):
    cfg, ids = series
    db = DB(cfg.library.state_db)
    sid = db.get_series("salvage-run")["id"]
    row = db.con.execute("SELECT id FROM chapters WHERE series_id=? AND ord=0", (sid,)).fetchone()
    raw = tmp_path / "held.html"
    raw.write_text("<html></html>")
    db.mark(row["id"], "error", error="boom", error_stage="render", raw_path=str(raw))
    db.close()
    calls = []
    inner = _fake_render(cfg, 0.05)

    def render(series_id, number):
        calls.append(number)
        return inner(series_id, number)

    loop = GrabLoop(cfg, "salvage-run", 1, emit=lambda d: None, render=render)
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    deadline = time.time() + 5
    while 1 not in calls and time.time() < deadline:
        time.sleep(0.05)
    loop.finish("test over")
    t.join(10)
    assert calls.count(1) == 1


def test_a_render_that_never_returns_is_given_up_on(series):
    cfg, ids = series
    gate = threading.Event()

    def render(series_id, number):
        gate.wait(30)

    events = []
    loop = GrabLoop(cfg, "salvage-run", 2, emit=events.append, render=render, stall_timeout=0.6)
    t = _start(loop)
    b = Browser(loop)
    try:
        _open_series(b)
        b.call("GET", "/next")
        b.call("POST", "/page", {"html": _page(ids[0])})
        nxt = _run_to_done(loop, b)
        assert nxt["clean"] is False and nxt["reason"] == "render stalled"
        t.join(10)
        assert not t.is_alive()
        assert any("made no progress" in e.get("message", "") for e in events)
    finally:
        gate.set()


def test_a_broken_environment_stops_before_the_browser_is_opened(series, monkeypatch):
    from webnovel_audio.errors import DependencyMissing

    cfg, ids = series

    def broken(self):
        raise DependencyMissing("the POS tagger (en_core_web_sm) is not installed")

    monkeypatch.setattr(GrabLoop, "_real_preflight", broken)
    events, opened = [], []
    loop = GrabLoop(cfg, "salvage-run", 1, emit=events.append)
    assert loop.run(on_ready=opened.append) == 1
    assert opened == []
    assert any("cannot render" in e.get("message", "") for e in events)


def test_the_series_page_grab_opened_is_not_asked_for_again(series):
    """`grab` opens the first series page itself and the browser sends it unprompted;
    the next instruction is then a chapter, not the same page again (which a browser
    would treat as a fragment navigation and not load)."""
    cfg, ids = series
    loop = GrabLoop(cfg, "salvage-run", 2, emit=lambda d: None, render=_fake_render(cfg))
    t = _start(loop)
    b = Browser(loop)
    try:
        code, got = b.call("POST", "/page", {"html": _series_page()})
        assert got["ok"] and got["kind"] == "series"
        nxt = b.call("GET", "/next")[1]
        assert nxt["action"] == "fetch" and nxt["kind"] == "chapter" and nxt["number"] == 1
    finally:
        loop.finish("test over")
        t.join(10)


# -- one fetch action: a range and a stop stage -------------------------------

def _drive(b, ids, deadline_s=10.0):
    """Play the browser to the end: the chapter numbers it was sent to."""
    asked, deadline = [], time.time() + deadline_s
    while time.time() < deadline:
        nxt = b.call("GET", "/next")[1]
        if nxt["action"] == "done":
            return asked
        if nxt["action"] == "fetch" and nxt["kind"] == "chapter":
            asked.append(nxt["number"])
            assert b.call("POST", "/page", {"html": _page(ids[nxt["number"] - 1])})[1]["ok"]
        else:
            time.sleep(0.05)
    raise AssertionError(f"never finished (asked {asked})")


def _recorder(cfg, done):
    inner = _fake_render(cfg, delay=0.05)

    def render(series_id, number):
        done.append(number)
        return inner(series_id, number)
    return render


def _statuses(cfg):
    db = DB(cfg.library.state_db)
    try:
        return [c["status"] for c in db.chapters(db.get_series("salvage-run")["id"])]
    finally:
        db.close()


def test_a_range_visits_only_its_pageless_chapters_and_queues_the_held_ones(series):
    cfg, ids = series
    db = DB(cfg.library.state_db)
    sync.ingest_raw(cfg, db, _page(ids[1]))                    # #2's page is held
    db.close()
    rendered = []
    loop = GrabLoop(cfg, "salvage-run", spans=[(1, 3)], emit=lambda d: None,
                    render=_recorder(cfg, rendered))
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    assert _drive(b, ids) == [1, 3]                            # never #2, never #4
    t.join(10)
    assert sorted(rendered) == [1, 2, 3]
    assert _statuses(cfg)[:4] == ["rendered"] * 3 + ["new"]


def test_a_range_takes_error_chapters_with_no_page(series):
    cfg, ids = series
    db = DB(cfg.library.state_db)
    sid = db.get_series("salvage-run")["id"]
    first = db.chapters(sid)[0]
    db.mark(first["id"], "error", error="Royal Road", error_stage="fetched")
    db.close()
    rendered = []
    loop = GrabLoop(cfg, "salvage-run", spans=[(1, 1)], emit=lambda d: None,
                    render=_recorder(cfg, rendered))
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    assert _drive(b, ids) == [1]
    t.join(10)
    assert rendered == [1] and _statuses(cfg)[0] == "rendered"


def test_upto_fetched_never_renders_and_reads_held_pages_again(series):
    cfg, ids = series
    db = DB(cfg.library.state_db)
    sync.ingest_raw(cfg, db, _page(ids[0]))
    db.close()
    rendered, events = [], []
    loop = GrabLoop(cfg, "salvage-run", spans=[(1, 2)], upto="fetched",
                    emit=events.append, render=_recorder(cfg, rendered))
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    assert _drive(b, ids) == [1, 2]                            # #1 again: fetch re-reads
    t.join(10)
    assert rendered == []
    assert _statuses(cfg)[:3] == ["fetched", "fetched", "new"]
    chs = [e for e in events if e.get("event") == "chapter"]
    assert [(e["number"], e["stage"], e["status"]) for e in chs] == [
        (1, "fetched", "fetched"), (2, "fetched", "fetched")]
    assert events[-1] == {"event": "done", "stage": "fetched", "done": 2,
                          "errors": 0, "skipped": 0}


def test_upto_parsed_runs_the_parse_stage_not_the_render(series, monkeypatch):
    cfg, ids = series
    calls = []

    def run_stage(cfg_, stage, key, *, lo, hi, **kw):
        calls.append((stage, key, lo, hi))
        return sync.SyncResult(rendered=1)
    monkeypatch.setattr(sync, "run_stage", run_stage)
    loop = GrabLoop(cfg, "salvage-run", spans=[(2, 2)], upto="parsed", emit=lambda d: None)
    t = _start(loop)
    b = Browser(loop)
    _open_series(b)
    assert _drive(b, ids) == [2]
    t.join(10)
    assert calls == [("parsed", "salvage-run", 2, 2)]


def test_a_range_needs_one_series(series):
    cfg, _ = series
    with pytest.raises(SystemExit, match="--scope"):
        GrabLoop(cfg, None, spans=[(1, 2)])


def test_a_chapter_the_browser_must_bring_is_not_marked_an_error(series, monkeypatch):
    cfg, _ = series
    monkeypatch.setattr(providers.RoyalRoadProvider, "_get",
                        lambda self, url, ctx: (_ for _ in ()).throw(
                            providers.BrowserOnly("Royal Road")))
    events, lines = [], []
    res = sync.run_stage(cfg, "fetched", "salvage-run", lo=1, hi=2,
                         emit=events.append, log=lambda *a: lines.append(" ".join(map(str, a))))
    assert res.errors == 0 and res.needs_browser == 2
    assert _statuses(cfg)[:2] == ["new", "new"]
    chs = [e for e in events if e.get("event") == "chapter"]
    assert [e["result"] for e in chs] == ["needs-browser"] * 2
    assert any("fetch --target salvage-run --range 1-2" in ln for ln in lines)


def _cli_config(cfg, tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(f'[library]\nstate_db = "{cfg.library.state_db}"\n'
                 f'library_dir = "{cfg.library.library_dir}"\n')
    return str(p)


def test_stage_verbs_take_a_browser_series_through_the_grab(series, tmp_path, monkeypatch):
    from webnovel_audio import cli

    cfg, ids = series
    conf = _cli_config(cfg, tmp_path)
    grabs, stages = [], []
    monkeypatch.setattr(cli, "_run_grab",
                        lambda cfg_, scope, **kw: grabs.append((scope, kw["spans"], kw["upto"])) or 0)
    monkeypatch.setattr(sync, "run_stage",
                        lambda *a, **kw: stages.append(a[1]) or sync.SyncResult())

    assert cli.main(["render", "--config", conf, "--target", "salvage-run",
                     "--range", "1-2"]) == 0
    assert grabs == [("salvage-run", [(1, 2)], "rendered")] and stages == []

    db = DB(cfg.library.state_db)                              # every selected page held
    for i in ids[:2]:
        sync.ingest_raw(cfg, db, _page(i))
    db.close()
    grabs.clear()
    assert cli.main(["render", "--config", conf, "--target", "salvage-run",
                     "--range", "1-2"]) == 0
    assert grabs == [] and stages == ["rendered"]
    # fetch reads them again, which only the browser can do
    assert cli.main(["fetch", "--config", conf, "--target", "salvage-run",
                     "--range", "1-2"]) == 0
    assert grabs == [("salvage-run", [(1, 2)], "fetched")]


def test_grab_range_without_a_scope_is_refused(series, tmp_path):
    from webnovel_audio import cli

    cfg, _ = series
    assert cli.main(["grab", "--config", _cli_config(cfg, tmp_path), "--range", "1-2",
                     "--no-open"]) == 1


def test_a_skipped_chapter_in_a_selection_does_not_open_the_browser(series):
    cfg, _ = series
    db = DB(cfg.library.state_db)
    s = db.get_series("salvage-run")
    db.mark(db.chapters(s["id"])[1]["id"], "skipped")
    assert [c["ord"] + 1 for c in sync.needs_browser(cfg, db, s, "rendered", [(1, 2)])] == [1]
    assert [c["ord"] + 1 for c in sync.needs_browser(cfg, db, s, "fetched", [(2, 2)])] == []
    db.close()
