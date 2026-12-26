"""한 곡 처리 엔진: 검색 → 후보 선택 → 다운로드 → 검증 → 장르 폴더 이동 → 기록.

CLI 와 웹 UI 가 같이 쓴다. 사람이 골라야 할 때는 ask(job) 콜백으로 묻는다.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import organize, scoring
from .slskd_client import Cancelled, Slskd, SlskdError

HOME = Path(__file__).resolve().parent.parent
HISTORY = HOME / "history.jsonl"
_hist_lock = threading.Lock()

STATE_LABEL = {
    "queued": "대기", "searching": "검색 중", "choosing": "선택 필요", "downloading": "다운로드 중",
    "verifying": "확인 중", "done": "완료", "failed": "실패", "skipped": "건너뜀",
    "cancelled": "취소됨",
}
FINISHED = ("done", "failed", "skipped", "cancelled")


@dataclass
class Job:
    query: str
    genre: str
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
    cancel: threading.Event = field(default_factory=threading.Event)

    def set(self, state: str, message: str = "", notify: Callable | None = None):
        self.state, self.message = state, message
        if message:
            self.log.append(message)
        if notify:
            notify(self)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "query": self.query, "genre": self.genre, "state": self.state,
            "label": STATE_LABEL.get(self.state, self.state), "message": self.message,
            "progress": round(self.progress, 1), "created": self.created, "dest": self.dest,
            "chosen": self.chosen, "replaces": self.replaces, "cancelling": self.cancel.is_set(), "log": self.log[-6:],
            "candidates": [cand_dict(c, i, i in self.tried) for i, c in enumerate(self.ranked[:10])],
        }


def cand_dict(c: scoring.Candidate, i: int, tried: bool = False) -> dict:
    return {
        "i": i, "user": c.username, "name": c.basename, "folder": scoring.split_path(c.filename)[0],
        "score": round(c.score, 1), "bitrate": c.bitrate, "length": c.length, "size": c.size,
        "free": c.free_slot, "queue": c.queue, "notes": c.notes, "ext": c.extension, "tried": tried,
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


def move_genre(cfg: dict, path: str, genre: str) -> str:
    """받은 곡을 다른 장르 폴더로 옮기고 기록도 갱신."""
    root = Path(cfg["library"]["root"]).resolve()
    src = Path(path).resolve()
    if root not in src.parents or not src.exists():
        raise ValueError("라이브러리 밖의 파일이거나 없는 파일입니다.")
    target_dir = organize.resolve_genre(genre, root, cfg.get("genres", {}))
    if src.parent == target_dir.resolve():
        return str(src)
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = organize.unique_path(target_dir / src.name)
    shutil.move(str(src), dest)

    def change(entries):
        for e in entries:
            if Path(e.get("dest", "")).resolve() == src:
                e["dest"], e["genre"] = str(dest), genre
        return entries

    _edit_history(change)
    return str(dest)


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
    # 이전 파일 때문에 붙은 ' (2)' 를 떼어낸다
    want = dest.with_name(organize.clean_name(dest, job.query))
    if want != dest and not want.exists():
        dest = dest.rename(want)
    return dest


# ---------- 실행 ----------
def run_job(job: Job, cfg: dict, api: Slskd, ask: Callable[[Job], int | None],
            notify: Callable[[Job], None] = lambda j: None) -> str | None:
    m, sl = cfg["match"], cfg["slskd"]
    lib_root = Path(cfg["library"]["root"])
    try:
        genre_dir = organize.resolve_genre(job.genre, lib_root, cfg.get("genres", {}))
    except ValueError as e:
        job.set("failed", str(e), notify)
        return None

    try:
        if not job.ranked:
            responses: list = []
            ranked: list = []
            for text in scoring.search_texts(job.query):
                job.set("searching", f"'{text}' 검색 중…", notify)
                responses += api.search(text, sl.get("search_timeout_sec", 15), cancel=job.cancel)
                ranked = scoring.rank(job.query, scoring.candidates_from_responses(responses),
                                      m["extensions"], m["min_bitrate"])
                if ranked:
                    break
            job.ranked = ranked
            if not ranked:
                job.set("failed", f"조건({'/'.join(m['extensions'])} {m['min_bitrate']}kbps)에 맞는 파일 없음 · 응답 {len(responses)}명", notify)
                return None
            job.log.append(f"응답 {len(responses)}명 · 후보 {len(ranked)}개")

        picked = job.chosen is not None and 0 <= job.chosen < len(job.ranked)
        remaining = [i for i in range(len(job.ranked)) if i not in job.tried]
        if not remaining and not picked:
            job.set("failed", "더 시도할 후보가 없음", notify)
            return None

        if picked:  # 직접 고른 파일은 전에 실패했어도 다시 받는다
            first = job.chosen
        elif not job.tried and scoring.is_confident(job.ranked, m["auto_threshold"], job.query):
            first = remaining[0]
            job.log.append(f"자동 선택 ({job.ranked[first].score:.0f}점)")
        else:
            if job.tried:
                why = "다른 후보를 골라주세요."
            elif not scoring.is_specific(job.query):
                why = "검색어가 짧아서 자동으로 못 골랐어요. 맞는 파일을 골라주세요. (다음엔 '아티스트 - 곡명'으로)"
            else:
                why = "확신이 낮아요. 맞는 파일을 골라주세요."
            job.set("choosing", why, notify)
            first = ask(job)
            if job.cancel.is_set():
                raise Cancelled()
            if first is None:
                job.set("skipped", "건너뜀", notify)
                return None
        order = [first] + [i for i in remaining if i != first]
        if job.replaces:  # 바꾸기는 고른 파일만. 엉뚱한 후보로 멀쩡한 파일을 대체하지 않는다
            order = [first]

        dl_dir = Path(sl["downloads_dir"])
        for attempt, i in enumerate(order):
            if attempt >= m.get("max_attempts", 3):
                break
            if job.cancel.is_set():
                raise Cancelled()
            c = job.ranked[i]
            job.tried.add(i)
            job.chosen = i
            job.progress = 0
            job.set("downloading", f"{c.username} 에게서 받는 중", notify)
            started = time.time()

            def prog(t, job=job):
                job.progress = float(t.get("percentComplete") or 0)
                state = t.get("state", "")
                job.message = "상대 대기열에서 기다리는 중" if "Queued" in state else f"{c.username} 에게서 받는 중"
                notify(job)

            try:
                api.download(c.username, c.filename, c.size, sl.get("download_timeout_sec", 300),
                             on_progress=prog, cancel=job.cancel)
            except SlskdError as e:
                job.log.append(f"✗ {c.username}: {e}")
                continue
            src = organize.find_downloaded(dl_dir, c.filename, started)
            if not src:
                job.log.append(f"✗ 받은 파일을 찾지 못함")
                continue
            if job.cancel.is_set():
                src.unlink(missing_ok=True)
                raise Cancelled()
            job.set("verifying", "음질·길이·태그 확인 중", notify)
            problems = organize.verify(src, job.query, c.length, m["min_bitrate"])
            if problems:
                job.log.append("✗ 검증 실패: " + "; ".join(problems))
                src.unlink(missing_ok=True)
                continue
            dest = organize.move_to_library(src, genre_dir, job.query)
            if job.replaces:
                dest = _drop_replaced(job, lib_root, dest)
            append_history({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "query": job.query, "genre": job.genre,
                            "user": c.username, "remote": c.filename, "score": round(c.score, 1),
                            "dest": str(dest)})
            job.dest = str(dest)
            job.progress = 100
            job.set("done", f"{dest.parent.name} 폴더에 저장", notify)
            return str(dest)

        job.set("failed", "받지 못했어요. 기존 파일은 그대로 있어요." if job.replaces
                else "시도한 후보가 모두 실패. '다른 후보'로 다시 시도할 수 있어요.", notify)
        return None
    except Cancelled:
        job.progress = 0
        job.set("cancelled", "취소했어요. 기존 파일은 그대로 있어요." if job.replaces else "취소했어요.", notify)
        return None
    except SlskdError as e:
        job.set("failed", str(e), notify)
        return None
