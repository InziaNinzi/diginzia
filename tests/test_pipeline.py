import time
from pathlib import Path

import pytest

from autodig import organize, pipeline, scoring, slskd_client
from autodig.server import Manager
from autodig.slskd_client import Cancelled, Slskd, SlskdBusy, SlskdError


def cand(user, name="Artist - Song.mp3"):
    return scoring.Candidate(username=user, filename=rf"@@{user}\dir\{name}", size=5_000_000, bitrate=320, length=200,
                             extension="mp3", free_slot=True, queue=0, speed=1, score=95)


class FakeApi:
    """download() 가 실제로 파일을 만들어 주는 가짜 slskd."""

    def __init__(self, dl: Path, fail=(), block=False):
        self.dl, self.fail, self.block, self.calls = dl, set(fail), block, []

    def search(self, text, timeout, cancel=None):
        return []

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
    assert pipeline.run_job(job, cfg, FakeApi(dl), lambda j: None) == str(old)
    assert trashed == [("Artist - Song.mp3", b"old")] and old.read_bytes() == b"b"
    assert [e["dest"] for e in pipeline.read_history()] == [str(old)]
    assert len(list((lib / "25.07").iterdir())) == 1


def test_failed_replace_keeps_old_and_tries_only_chosen(env):
    cfg, dl, lib, trashed = env
    old, job = replace_job(lib, 1)
    api = FakeApi(dl, fail=["b"])
    assert pipeline.run_job(job, cfg, api, lambda j: None) is None
    assert api.calls == ["b"] and old.read_bytes() == b"old" and not trashed and job.state == "failed"


def test_never_trashes_outside_library(env, tmp_path):
    cfg, dl, lib, trashed = env
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"x")
    pipeline.run_job(make_job(replaces=str(outside), chosen=1), cfg, FakeApi(dl), lambda j: None)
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
    running, queued = put(mgr, make_job()), put(mgr, make_job())
    wait_state(running, "downloading")
    mgr.cancel(queued.id)
    assert queued.state == "cancelled"
    mgr.cancel(running.id)
    wait_state(running, "cancelled")
    choosing = make_job()
    choosing.ranked[0].score = 10
    put(mgr, choosing)
    wait_state(choosing, "choosing")
    mgr.cancel(choosing.id)
    wait_state(choosing, "cancelled")
    assert api.calls == ["a"]  # 대기 중 취소한 곡은 받지 않음


def test_remove_stops_download_and_retry_replaces(env, monkeypatch):
    cfg, dl, lib, trashed = env
    api = FakeApi(dl, block=True)
    mgr = manager(env, monkeypatch, api)
    job = put(mgr, make_job())
    wait_state(job, "downloading")
    mgr.remove(job.id)
    wait_state(job, "cancelled")
    assert job.id not in mgr.jobs
    api.block = False
    job2 = put(mgr, make_job())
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
