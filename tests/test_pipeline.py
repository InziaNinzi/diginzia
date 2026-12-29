import time
from pathlib import Path

import pytest

from diginzia import organize, pipeline, scoring, slskd_client
from diginzia.server import Manager
from diginzia.slskd_client import Cancelled, Slskd, SlskdBusy, SlskdError


def cand(user, name="Artist - Song.mp3"):
    return scoring.Candidate(username=user, filename=rf"@@{user}\dir\{name}", size=5_000_000, bitrate=320, length=200,
                             extension="mp3", free_slot=True, queue=0, speed=1, score=95)


class FakeApi:
    """download() 가 실제로 파일을 만들어 주는 가짜 slskd."""

    def __init__(self, dl: Path, fail=(), block=False):
        self.dl, self.fail, self.block, self.calls = dl, set(fail), block, []
        self.found = []

    def search(self, text, timeout, cancel=None, on_count=None, quick=False):
        self.quick = quick
        return self.found

    def download(self, user, filename, size, timeout, on_progress=None, cancel=None):
        self.calls.append(user)
        if self.block:
            assert cancel.wait(5)
            raise Cancelled()
        if user in self.fail:
            raise SlskdError("실패")
        d = self.dl / "dir"
        d.mkdir(parents=True, exist_ok=True)
        (d / filename.split("\\")[-1]).write_bytes(user.encode())
        return {}


@pytest.fixture
def env(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    (lib / "25.07").mkdir(parents=True)
    monkeypatch.setattr(pipeline, "HISTORY", tmp_path / "history.jsonl")
    monkeypatch.setattr(organize, "verify", lambda *a: [])
    trashed = []

    def fake_trash(p):
        trashed.append((p.name, p.read_bytes()))
        p.unlink()

    monkeypatch.setattr(organize, "trash", fake_trash)
    cfg = {"slskd": {"downloads_dir": str(tmp_path / "dl"), "url": "http://127.0.0.1:9", "api_key": "x"},
           "match": {"extensions": ["mp3"], "min_bitrate": 320, "auto_threshold": 80, "max_attempts": 3},
           "library": {"root": str(lib), "rekordbox_xml": str(tmp_path / "rb.xml")}}
    return cfg, tmp_path / "dl", lib, trashed


def found(*files):
    """slskd 검색 응답. files: (사람, 파일 이름, 비트레이트)"""
    return [{"username": u, "hasFreeUploadSlot": True, "files": [
        {"filename": rf"@@{u}\dir\{n}", "size": 5_000_000, "bitRate": br, "length": 200}]} for u, n, br in files]


def make_job(**kw):
    return pipeline.Job(query="Artist - Song", ranked=[cand("a"), cand("b"), cand("c")], **kw)


def test_download_and_fallback(env):
    cfg, dl, lib, trashed = env
    api = FakeApi(dl, fail=["a"])
    job = make_job()
    assert pipeline.run_job(job, cfg, api, lambda j: None) == str(lib / time.strftime("%y.%m") / "Artist - Song.mp3")
    assert api.calls == ["a", "b"] and job.state == "done" and not trashed


def replace_job(lib, chosen):
    old = lib / "25.07" / "Artist - Song.mp3"
    old.write_bytes(b"old")
    pipeline.append_history({"query": "Artist - Song", "dest": str(old)})
    return old, make_job(replaces=str(old), chosen=chosen, tried={0})


def test_replace_trashes_old_and_keeps_name(env):
    cfg, dl, lib, trashed = env
    old, job = replace_job(lib, 1)
    assert pipeline.run_browse(job, cfg, FakeApi(dl)) == str(old)
    assert trashed == [("Artist - Song.mp3", b"old")] and old.read_bytes() == b"b"
    assert [e["dest"] for e in pipeline.read_history()] == [str(old)]
    assert len(list((lib / "25.07").iterdir())) == 1


def test_failed_replace_keeps_old_and_tries_only_chosen(env):
    cfg, dl, lib, trashed = env
    old, job = replace_job(lib, 1)
    api = FakeApi(dl, fail=["b"])
    assert pipeline.run_browse(job, cfg, api) is None
    assert api.calls == ["b"] and old.read_bytes() == b"old" and not trashed and job.state == "failed"


def test_never_trashes_outside_library(env, tmp_path):
    cfg, dl, lib, trashed = env
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"x")
    pipeline.run_browse(make_job(replaces=str(outside), chosen=1), cfg, FakeApi(dl))
    assert outside.exists() and not trashed


def wait_state(job, state):
    end = time.time() + 5
    while job.state != state and time.time() < end:
        time.sleep(0.02)
    assert job.state == state


def manager(env, monkeypatch, api, workers=1):
    monkeypatch.setattr(Manager, "_watch_slskd", lambda self: None)  # slskd 를 켜지 않게
    monkeypatch.setattr(Manager, "api", lambda self: api)
    return Manager(env[0], workers=workers)


def put(mgr, job):
    mgr.jobs[job.id] = job
    mgr.q.put(job.id)
    return job


def test_cancel_running_queued_and_choosing(env, monkeypatch):
    api = FakeApi(env[1], block=True)
    mgr = manager(env, monkeypatch, api)
    running, queued = put(mgr, make_job(chosen=0)), put(mgr, make_job(chosen=0))
    wait_state(running, "downloading")
    mgr.cancel(queued.id)
    assert queued.state == "cancelled"
    mgr.cancel(running.id)
    wait_state(running, "cancelled")
    api.found = found(("x", "Artist - Song.mp3", 320))
    choosing = put(mgr, pipeline.Job(query="Artist - Song"))
    wait_state(choosing, "choosing")
    mgr.cancel(choosing.id)
    wait_state(choosing, "cancelled")
    assert api.calls == ["a"]  # 대기 중 취소한 곡은 받지 않음


def test_remove_stops_download_and_retry_replaces(env, monkeypatch):
    cfg, dl, lib, trashed = env
    api = FakeApi(dl, block=True)
    mgr = manager(env, monkeypatch, api)
    job = put(mgr, make_job(chosen=0))
    wait_state(job, "downloading")
    mgr.remove(job.id)
    wait_state(job, "cancelled")
    assert job.id not in mgr.jobs
    api.block = False
    job2 = put(mgr, make_job(chosen=0))
    wait_state(job2, "done")
    mgr.retry(job2.id, 2)
    wait_state(job2, "done")
    assert len(trashed) == 1 and Path(job2.dest).read_bytes() == b"c"


class FakeSlskd(Slskd):
    """전송 목록만 흉내 내는 HTTP 대역."""

    def __init__(self, new_state):
        self.items = [{"id": "old", "filename": "f", "state": "Completed, Succeeded"}]
        self.new_state, self.deleted = new_state, []

    def _req(self, method, path, **kw):
        if method == "POST":
            self.items.append({"id": "new", "filename": "f", "state": self.new_state})
        elif method == "DELETE":
            self.deleted.append(path.rsplit("/", 1)[-1])
            self.items[-1]["state"] = "Completed, Cancelled"
        elif path.endswith("/new"):
            return self.items[-1]
        else:
            return {"directories": [{"files": self.items}]}


def test_old_transfer_record_is_ignored():
    with pytest.raises(SlskdError, match="Errored"):
        FakeSlskd("Completed, Errored").download("u", "f", 1, 5)


def test_timeout_and_cancel_stop_transfer():
    api = FakeSlskd("InProgress")
    with pytest.raises(SlskdError, match="시간 초과"):
        api.download("u", "f", 1, 0.5)
    assert api.deleted == ["new"]
    import threading
    ev = threading.Event()
    ev.set()
    api = FakeSlskd("InProgress")
    with pytest.raises(Cancelled):
        api.download("u", "f", 1, 5, cancel=ev)
    assert api.deleted == ["new"]


class FakeSearch(Slskd):
    """처음엔 다른 검색 때문에 거절하고, 멈추라고 할 때까지 끝나지 않으며, 끝나야 결과를 저장하는 slskd."""

    def __init__(self):
        self.busy, self.ended, self.deleted = 2, False, False

    def _req(self, method, path, **kw):
        if method == "POST" and self.busy:
            self.busy -= 1
            raise SlskdBusy("429")
        if method == "PUT":
            self.ended = True
        elif method == "DELETE":
            assert self.ended  # 저장 전에 지우면 결과가 사라진다
            self.deleted = True
        elif path.endswith("/responses"):
            return [{"username": "u"}] if self.ended else []
        elif method == "GET":
            return {"endedAt": "t" if self.ended else None}


def test_long_search_is_stopped_before_reading(monkeypatch):
    monkeypatch.setattr(slskd_client, "_pause", lambda sec, cancel: None)
    api = FakeSearch()
    assert api.search("Artist Song", -10) == [{"username": "u"}]  # 제한 시간이 바로 지나게
    assert api.deleted


def test_quick_search_stops_when_enough_or_quiet():
    done = slskd_client._quick_done
    assert done(150, 1, 0)                                # 충분히 찾음
    assert not done(5, 3, 2.5) and done(5, 5, 2)          # 드문 곡은 5초는 기다린다
    assert not done(5, 5, 1) and done(5, 8, 0)            # 응답이 이어지면 8초까지
    assert not done(0, 7, 7) and done(0, 8, 8)


def test_quick_search_does_not_wait_for_the_time_limit(monkeypatch):
    monkeypatch.setattr(slskd_client, "_pause", lambda sec, cancel: time.sleep(0.01))
    monkeypatch.setattr(slskd_client, "QUICK_MAX", 0.1)
    started = time.time()
    assert FakeSearch().search("Artist Song", 15, quick=True) == [{"username": "u"}]
    assert time.time() - started < 5


def test_deep_search_is_not_cut_short(env, monkeypatch):
    api = FakeApi(env[1])
    api.found = found(("hi", "Artist - Song.mp3", 320))
    mgr = manager(env, monkeypatch, api)
    wait_state(mgr.add("Artist - Song"), "choosing")
    assert api.quick
    wait_state(mgr.add("Artist - Song", deep=True), "choosing")
    assert not api.quick


def test_browse_shows_every_audio_format_without_downloading(env, monkeypatch):
    api = FakeApi(env[1])
    api.found = found(("w", "Artist - Song.wav", None), ("low", "Artist - Song.mp3", 128), ("j", "cover.jpg", None),
                      ("hi", "Artist - Song.mp3", 320), ("v", "Artist - Song.mp3", None))
    mgr = manager(env, monkeypatch, api)
    job = mgr.add("Artist - Song")
    wait_state(job, "choosing")
    got = [(c["user"], c["tier"]) for c in job.to_dict()["candidates"]]
    assert got[0] == ("hi", 0) and got[-1] == ("w", 2) and {u for u, t in got if t == 1} == {"low", "v"}
    assert not api.calls and len(got) == 4
    # 고르기를 기다리는 동안 다른 검색이 막히지 않는다 (작업자 1명)
    other = mgr.add("Artist - Song")
    wait_state(other, "choosing")
    mgr.pick(job.id, [u for u, _ in got].index("low"))
    wait_state(job, "done")
    assert api.calls == ["low"] and Path(job.dest).read_bytes() == b"low"


def test_failed_pick_does_not_take_another_file(env, monkeypatch):
    api = FakeApi(env[1], fail=["a"])
    mgr = manager(env, monkeypatch, api)
    job = put(mgr, make_job(chosen=0))
    wait_state(job, "failed")
    assert api.calls == ["a"] and job.to_dict()["candidates"][0]["tried"]


def test_preview_is_reused_and_removed(env, monkeypatch, tmp_path):
    from diginzia import server
    monkeypatch.setattr(server, "PREVIEW_DIR", tmp_path / "preview")
    monkeypatch.setattr(organize, "inspect", lambda p: {"broken": False, "artist": None, "title": None})
    cfg, dl, lib, _ = env
    api = FakeApi(dl)
    mgr = manager(env, monkeypatch, api)
    job = make_job(state="choosing")
    mgr.jobs[job.id] = job
    mgr.preview(job.id, 1)
    assert job.previews[1].done.wait(5) and job.previews[1].state == "ready"
    assert not list(lib.rglob("*.mp3")) and not pipeline.read_history()  # 듣기만 해서는 저장하지 않는다
    with mgr.preview_path(job.id, 1).open("rb"):  # 재생 중에 받아도 된다
        mgr.pick(job.id, 1)
        wait_state(job, "done")
    assert api.calls == ["b"] and Path(job.dest).read_bytes() == b"b"
    temp = job.previews[1].path
    mgr.remove(job.id)
    assert not temp.exists() and Path(job.dest).exists()


def test_new_preview_stops_the_loading_one(env, monkeypatch, tmp_path):
    from diginzia import server
    monkeypatch.setattr(server, "PREVIEW_DIR", tmp_path / "preview")
    api = FakeApi(env[1], block=True)
    mgr = manager(env, monkeypatch, api)
    job = make_job(state="choosing")
    mgr.jobs[job.id] = job
    mgr.preview(job.id, 0)
    mgr.preview(job.id, 1)
    assert job.previews[0].done.wait(5) and job.previews[0].state == "failed"
    mgr.preview_stop(job.id, 1)
    assert job.previews[1].done.wait(5)


def test_searches_wait_for_a_free_slot(monkeypatch):
    import threading
    now, most, lock = [0], [0], threading.Lock()

    def slow(self, *a):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.05)
        with lock:
            now[0] -= 1
        return []

    monkeypatch.setattr(Slskd, "_search", slow)
    ts = [threading.Thread(target=Slskd("http://x", "k").search, args=("a",)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert most[0] == 2


def test_apostrophe_becomes_space():
    assert scoring.search_texts("Fred again.. - Don't Judge Me") == ["Fred again Don t Judge Me"]


def test_rekordbox_waits_then_adds_once(env, monkeypatch):
    from diginzia import rekordbox_db
    cfg, dl, lib, _ = env
    mgr = manager(env, monkeypatch, FakeApi(dl))
    song = lib / "26.12" / "A - B.mp3"
    song.parent.mkdir()
    song.write_bytes(b"x")
    pipeline.append_history({"time": "2026-12-27 10:00:00", "query": "q", "dest": str(song)})
    pipeline.append_history({"time": "2026-12-27 10:00:00", "query": "q", "dest": str(lib / "26.12" / "gone.mp3")})
    calls, on = [], [True]
    monkeypatch.setattr(rekordbox_db, "running", lambda: on[0])
    monkeypatch.setattr(rekordbox_db, "add_tracks", lambda items, *a: calls.append(items))
    assert mgr.sync_rekordbox() and mgr.rb_info["state"] == "waiting" and not calls
    on[0] = False
    assert mgr.sync_rekordbox() and calls == [[rekordbox_db.Item(song, "26.12")]]
    assert mgr.sync_rekordbox() and len(calls) == 1 and mgr.rb_info["pending"] == 0


def test_rekordbox_failure_keeps_song_pending(env, monkeypatch):
    from diginzia import rekordbox_db
    mgr = manager(env, monkeypatch, FakeApi(env[1]))
    song = env[2] / "25.07" / "A.mp3"
    song.write_bytes(b"x")
    pipeline.append_history({"time": "2026-12-27 10:00:00", "query": "q", "dest": str(song)})
    monkeypatch.setattr(rekordbox_db, "running", lambda: False)

    def boom(*a):
        raise rekordbox_db.RekordboxError("x")

    monkeypatch.setattr(rekordbox_db, "add_tracks", boom)
    assert not mgr.sync_rekordbox() and mgr.rb_info["state"] == "error"
    assert len(pipeline.rekordbox_pending(env[2], {".mp3"})) == 1


def test_second_start_opens_the_running_screen(env, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer
    from diginzia import server
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(manager(env, monkeypatch, FakeApi(env[1]))))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port, opened = httpd.server_address[1], []
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    monkeypatch.setattr(server, "Manager", lambda cfg: pytest.fail("두 번 켜짐"))
    server.serve(env[0], port)
    assert opened == [f"http://127.0.0.1:{port}"]
    httpd.shutdown()
    httpd.server_close()
    assert not server.already_running(opened[0])
