"""한 곡 처리 엔진: 검색 → 후보 선택 → 다운로드 → 검증 → 이번 달 폴더로 이동 → 기록.

CLI 는 run_job (확실하면 자동 선택, 아니면 ask(job) 으로 물음),
웹 UI 는 run_browse (모든 음원을 보여주고 사람이 들어본 뒤 고름) 를 쓴다.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import organize, scoring
from .slskd_client import Cancelled, Slskd, SlskdError

FROZEN = getattr(sys, "frozen", False)   # 배포용 exe 로 실행 중
APP = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent.parent  # 프로그램 파일
# 설정과 기록. exe 는 프로그램 폴더를 바꿔도 남도록 사용자 폴더에 둔다
HOME = (Path(os.environ["DIGINZIA_HOME"]) if os.environ.get("DIGINZIA_HOME")
        else Path(os.environ.get("LOCALAPPDATA", Path.home())) / "diginzia" if FROZEN else APP)
HISTORY = HOME / "history.jsonl"
_hist_lock = threading.Lock()

STATE_LABEL = {
    "queued": "대기", "searching": "검색 중", "choosing": "고르기", "downloading": "다운로드 중",
    "verifying": "확인 중", "done": "완료", "failed": "실패", "skipped": "건너뜀",
    "cancelled": "취소됨",
}
FINISHED = ("done", "failed", "skipped", "cancelled")
SHOWN = 80                       # 화면에 보내는 후보 수
PLAYABLE = {"mp3", "wav", "flac", "m4a", "aac", "ogg", "opus"}  # 브라우저가 재생하는 형식


@dataclass
class Preview:
    """들어보려고 임시 폴더에 받는 파일. 받기를 누르면 이 파일을 그대로 쓴다."""
    state: str = "loading"       # loading, ready, failed
    message: str = "연결 중"
    progress: float = 0.0
    path: Path | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict:
        return {"state": self.state, "message": self.message, "progress": round(self.progress)}


@dataclass
class Job:
    query: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    state: str = "queued"
    message: str = ""
    progress: float = 0.0
    created: float = field(default_factory=time.time)
    dest: str | None = None
    chosen: int | None = None
    ranked: list = field(default_factory=list)
    tried: set = field(default_factory=set)
    log: list = field(default_factory=list)
    replaces: str | None = None      # 새 파일을 받으면 휴지통으로 보낼 이전 파일
    previews: dict = field(default_factory=dict)  # 후보 번호 → Preview
    hidden: int = 0                  # 목록에 다 싣지 못한 후보 수
    deep: bool = False               # 일찍 끊지 않고 끝까지 검색
    cancel: threading.Event = field(default_factory=threading.Event)

    def set(self, state: str, message: str = "", notify: Callable | None = None):
        self.state, self.message = state, message
        if message:
            self.log.append(message)
        if notify:
            notify(self)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "query": self.query, "state": self.state,
            "label": STATE_LABEL.get(self.state, self.state), "message": self.message,
            "progress": round(self.progress, 1), "created": self.created, "dest": self.dest,
            "chosen": self.chosen, "replaces": self.replaces, "cancelling": self.cancel.is_set(), "log": self.log[-6:],
            "candidates": [self._cand(i, c) for i, c in enumerate(self.ranked[:SHOWN])],
            "hidden": self.hidden, "deep": self.deep,
        }

    def _cand(self, i: int, c: scoring.Candidate) -> dict:
        p = self.previews.get(i)
        return cand_dict(c, i, i in self.tried) | {"preview": p.to_dict() if p else None}


def cand_dict(c: scoring.Candidate, i: int, tried: bool = False) -> dict:
    return {
        "i": i, "user": c.username, "name": c.basename, "folder": scoring.split_path(c.filename)[0],
        "score": round(c.score, 1), "bitrate": c.bitrate, "length": c.length, "size": c.size,
        "free": c.free_slot, "queue": c.queue, "notes": c.notes, "ext": c.extension, "tried": tried,
        "tier": c.tier, "playable": c.extension in PLAYABLE,
    }


# ---------- 기록 ----------
def read_history() -> list[dict]:
    if not HISTORY.exists():
        return []
    out = []
    for line in HISTORY.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def append_history(entry: dict):
    with _hist_lock, HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _edit_history(change: Callable[[list[dict]], list[dict]]):
    with _hist_lock:
        entries = change(read_history())
        HISTORY.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")


def save_dir(lib_root: Path, replaces: str | None = None) -> Path:
    """새 곡은 이번 달 폴더(26.12). 바꾸는 곡은 Rekordbox 연결이 유지되게 원래 폴더."""
    if replaces:
        folder = Path(replaces).resolve().parent
        if lib_root.resolve() in folder.parents:
            return folder
    return lib_root / time.strftime("%y.%m")


def _drop_replaced(job: Job, lib_root: Path, dest: Path) -> Path:
    """새 파일을 받은 뒤 이전 파일을 휴지통으로 보낸다. 새 파일의 최종 경로를 반환."""
    old = Path(job.replaces).resolve()
    job.replaces = None
    if old == dest.resolve() or lib_root.resolve() not in old.parents:
        return dest
    if old.exists():
        try:
            organize.trash(old)
        except OSError as e:
            job.log.append(f"✗ 이전 파일을 휴지통으로 못 보냄: {e}")
            return dest
        job.log.append("이전 파일은 휴지통으로 보냄")
    _edit_history(lambda es: [e for e in es if Path(e.get("dest", "")).resolve() != old])
    # 형식이 같으면 이전 파일 이름을 이어받아 Rekordbox 연결과 큐를 유지한다
    want = old if old.suffix.lower() == dest.suffix.lower() else dest.with_name(organize.clean_name(dest, job.query))
    if want != dest and not want.exists():
        dest = dest.rename(want)
    return dest


# ---------- 실행 ----------
def _search(job: Job, cfg: dict, api: Slskd, rank: Callable, notify: Callable) -> int:
    """검색해서 job.ranked 를 채운다. 응답한 사람 수를 반환."""
    m = cfg["match"]
    responses: list = []
    for text in scoring.search_texts(job.query):
        job.set("searching", f"'{text}' 검색 중…", notify)

        def count(n, text=text):
            job.message = f"'{text}' 검색 중… 지금까지 {n}명 응답"
            notify(job)

        responses += api.search(text, cfg["slskd"].get("search_timeout_sec", 15), cancel=job.cancel, on_count=count,
                                quick=not job.deep)
        job.ranked = rank(job.query, scoring.candidates_from_responses(responses), m["extensions"], m["min_bitrate"])
        if job.ranked:
            break
    return len(responses)


def _progress(job: Job, c: scoring.Candidate, notify: Callable) -> Callable:
    def prog(t):
        job.progress = float(t.get("percentComplete") or 0)
        job.message = "상대 대기열에서 기다리는 중" if "Queued" in t.get("state", "") else f"{c.username} 에게서 받는 중"
        notify(job)
    return prog


def _fetch(job: Job, cfg: dict, api: Slskd, i: int, notify: Callable) -> Path | None:
    """후보 i 의 파일을 준비한다. 들어본 파일이 있으면 다시 받지 않는다."""
    c, sl = job.ranked[i], cfg["slskd"]
    dl_dir = Path(sl["downloads_dir"])
    p = job.previews.get(i)
    if p:
        while not p.done.wait(0.3):
            if job.cancel.is_set():
                p.cancel.set()
                raise Cancelled()
            job.progress, job.message = p.progress, p.message
            notify(job)
        if p.path and p.path.exists():
            src = dl_dir / f"diginzia-{job.id}" / c.basename
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p.path, src)  # 재생 중이면 옮길 수 없어 복사한다
            return src
    started = time.time()
    try:
        api.download(c.username, c.filename, c.size, sl.get("download_timeout_sec", 300),
                     on_progress=_progress(job, c, notify), cancel=job.cancel)
    except SlskdError as e:
        job.log.append(f"✗ {c.username}: {e}")
        return None
    src = organize.find_downloaded(dl_dir, c.filename, started)
    if not src:
        job.log.append("✗ 받은 파일을 찾지 못함")
    return src


def _receive(job: Job, cfg: dict, api: Slskd, i: int, notify: Callable, picked: bool) -> str | None:
    """후보 하나를 받아 라이브러리에 넣는다. picked: 사람이 직접 고른 파일."""
    m, lib_root = cfg["match"], Path(cfg["library"]["root"])
    if job.cancel.is_set():
        raise Cancelled()
    c = job.ranked[i]
    job.tried.add(i)
    job.chosen = i
    job.progress = 0
    job.set("downloading", f"{c.username} 에게서 받는 중", notify)
    src = _fetch(job, cfg, api, i, notify)
    if not src:
        return None
    if job.cancel.is_set():
        src.unlink(missing_ok=True)
        raise Cancelled()
    job.set("verifying", "음질·길이·태그 확인 중", notify)
    problems = organize.verify(src, job.query, c.length, min(m["min_bitrate"], c.bitrate or 0) if picked else m["min_bitrate"])
    if picked and problems and not organize.inspect(src)["broken"]:
        job.log.append("참고: " + "; ".join(problems))  # 직접 고른 파일은 알려주기만 한다
        problems = []
    if problems:
        job.log.append("✗ 검증 실패: " + "; ".join(problems))
        src.unlink(missing_ok=True)
        return None
    dest = organize.move_to_library(src, save_dir(lib_root, job.replaces), job.query)
    if job.replaces:
        dest = _drop_replaced(job, lib_root, dest)
    append_history({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "query": job.query,
                    "user": c.username, "remote": c.filename, "score": round(c.score, 1),
                    "dest": str(dest)})
    job.dest = str(dest)
    job.progress = 100
    job.set("done", f"{dest.parent.name} 폴더에 저장", notify)
    return str(dest)


def _guard(job: Job, notify: Callable, work: Callable[[], str | None]) -> str | None:
    try:
        return work()
    except Cancelled:
        job.progress = 0
        job.set("cancelled", "취소했어요. 기존 파일은 그대로 있어요." if job.replaces else "취소했어요.", notify)
    except SlskdError as e:
        job.set("failed", str(e), notify)
    return None


def run_browse(job: Job, cfg: dict, api: Slskd, notify: Callable[[Job], None] = lambda j: None) -> str | None:
    """웹 화면용. 고른 파일이 없으면 검색해서 '고르기' 상태로 끝내고, 있으면 그 파일만 받는다."""
    def work():
        if job.chosen is None:
            n = _search(job, cfg, api, scoring.rank_all, notify)
            if not job.ranked:
                job.set("failed", "응답한 사람이 없어요. 단어를 줄여서 다시 검색해 보세요." if not n
                        else f"{n}명이 응답했지만 음원 파일이 없어요.", notify)
                return None
            job.hidden = max(0, len(job.ranked) - SHOWN)
            tiers = [c.tier for c in job.ranked]
            parts = [f"{name} {tiers.count(t)}개" for t, name in enumerate(("MP3 320", "그 외 MP3", "다른 형식")) if t in tiers]
            job.set("choosing", " · ".join(parts), notify)
            return None
        if not 0 <= job.chosen < len(job.ranked):
            job.set("failed", "없는 후보예요.", notify)
            return None
        dest = _receive(job, cfg, api, job.chosen, notify, picked=True)
        if not dest:
            job.set("failed", "받지 못했어요. 기존 파일은 그대로 있어요." if job.replaces
                    else "받지 못했어요. 다른 파일을 골라주세요.", notify)
        return dest
    return _guard(job, notify, work)


def run_job(job: Job, cfg: dict, api: Slskd, ask: Callable[[Job], int | None],
            notify: Callable[[Job], None] = lambda j: None) -> str | None:
    """터미널용. 확실하면 자동으로 고르고, 실패하면 다음 후보로 넘어간다."""
    m = cfg["match"]

    def work():
        if not job.ranked:
            n = _search(job, cfg, api, scoring.rank, notify)
            if not job.ranked:
                job.set("failed", f"조건({'/'.join(m['extensions'])} {m['min_bitrate']}kbps)에 맞는 파일 없음 · 응답 {n}명", notify)
                return None
            job.log.append(f"응답 {n}명 · 후보 {len(job.ranked)}개")

        if scoring.is_confident(job.ranked, m["auto_threshold"], job.query):
            first = 0
            job.log.append(f"자동 선택 ({job.ranked[0].score:.0f}점)")
        else:
            job.set("choosing", "확신이 낮아요. 맞는 파일을 골라주세요." if scoring.is_specific(job.query) else
                    "검색어가 짧아서 자동으로 못 골랐어요. 맞는 파일을 골라주세요. (다음엔 '아티스트 - 곡명'으로)", notify)
            first = ask(job)
            if job.cancel.is_set():
                raise Cancelled()
            if first is None:
                job.set("skipped", "건너뜀", notify)
                return None
        order = [first] + [i for i in range(len(job.ranked)) if i != first]
        for i in order[:m.get("max_attempts", 3)]:
            dest = _receive(job, cfg, api, i, notify, picked=False)
            if dest:
                return dest
        job.set("failed", "시도한 후보가 모두 실패.", notify)
        return None
    return _guard(job, notify, work)


def fetch_preview(job: Job, i: int, p: Preview, cfg: dict, api: Slskd, folder: Path):
    """후보 i 를 임시 폴더에 받아 p 에 결과를 남긴다."""
    c, sl = job.ranked[i], cfg["slskd"]

    def prog(t):
        p.progress = float(t.get("percentComplete") or 0)
        p.message = "상대 대기열에서 기다리는 중" if "Queued" in t.get("state", "") else "받는 중"

    try:
        started = time.time()
        api.download(c.username, c.filename, c.size, sl.get("download_timeout_sec", 300), on_progress=prog, cancel=p.cancel)
        src = organize.find_downloaded(Path(sl["downloads_dir"]), c.filename, started)
        if not src:
            raise SlskdError("받은 파일을 찾지 못함")
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{job.id}-{i}.{c.extension}"
        shutil.move(str(src), dest)
        try:
            src.parent.rmdir()
        except OSError:
            pass
        if organize.inspect(dest)["broken"]:
            dest.unlink(missing_ok=True)
            raise SlskdError("손상된 파일이에요")
        p.path, p.progress, p.state, p.message = dest, 100, "ready", ""
    except Cancelled:
        p.state, p.message = "failed", "멈춤"
    except Exception as e:
        p.state = "failed"
        p.message = "상대가 응답하지 않아요" if "다운로드" in str(e) else str(e)
    finally:
        p.done.set()


# ---------- Rekordbox 에 넣을 곡 ----------
def rekordbox_pending(lib_root: Path, supported: set[str]) -> list[dict]:
    """받았지만 아직 Rekordbox 에 넣지 않은 곡. 플레이리스트 이름은 받은 달(26.12)."""
    out, seen = [], set()
    for e in read_history():
        p = Path(e.get("dest") or "")
        t = e.get("time") or ""
        if e.get("rekordbox") or len(t) < 7 or str(p).lower() in seen:
            continue
        if p.suffix.lower() in supported and p.is_file() and lib_root.resolve() in p.resolve().parents:
            seen.add(str(p).lower())
            out.append({"path": p, "playlist": f"{t[2:4]}.{t[5:7]}"})
    return out


def rekordbox_mark(done: list[dict]):
    names = {str(d["path"]): d["playlist"] for d in done}

    def change(entries):
        for e in entries:
            if e.get("dest") in names:
                e["rekordbox"] = names[e["dest"]]
        return entries
    _edit_history(change)
