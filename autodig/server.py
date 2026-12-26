"""로컬 웹 UI 서버 (127.0.0.1 전용). 표준 라이브러리만 사용."""
from __future__ import annotations

import json
import mimetypes
import queue
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import organize, pipeline, rekordbox_xml
from .slskd_client import Slskd, SlskdError
from .upnp import LEASE_SEC, PortMapper, UpnpError

WEB = Path(__file__).resolve().parent / "web"
SLSKD_EXE = pipeline.HOME / "slskd" / "slskd.exe"
SLSKD_DIR = pipeline.HOME / "slskd-data"


class Manager:
    def __init__(self, cfg: dict, workers: int = 3):
        self.cfg = cfg
        self.jobs: dict[str, pipeline.Job] = {}
        self.q: queue.Queue = queue.Queue()
        self.picks: dict[str, queue.Queue] = {}
        self.lock = threading.Lock()
        self.xml_lock = threading.Lock()
        self.xml_info = {"time": None, "count": None, "path": cfg["library"]["rekordbox_xml"]}
        self.slskd_state: dict = {"ok": False, "message": "확인 중"}
        self.port = PortMapper(cfg["slskd"].get("listen_port", 50300))
        self.port_error: str | None = None
        self.port_next = 0.0
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._watch_slskd, daemon=True).start()

    def api(self) -> Slskd:
        return Slskd(self.cfg["slskd"]["url"], self.cfg["slskd"]["api_key"])

    # ----- slskd -----
    def _keep_port_open(self):
        if time.time() < self.port_next:
            return
        try:
            self.port.open()
            self.port_error = None
            self.port_next = time.time() + LEASE_SEC / 3
        except UpnpError as e:
            self.port_error = str(e)
            self.port_next = time.time() + 120

    def _watch_slskd(self):
        started = False
        while True:
            try:
                srv = self.api().server_state().get("server") or {}
                ok = bool(srv.get("isLoggedIn"))
                if ok:
                    self._keep_port_open()
                self.slskd_state = {"ok": ok, "warn": self.port_error, "message": "Soulseek 접속됨" if ok else
                                    ("로그인 중…" if srv.get("isConnecting") or srv.get("isLoggingIn") else "Soulseek 미접속 (계정 확인)")}
            except SlskdError:
                self.slskd_state = {"ok": False, "message": "slskd 꺼짐"}
                if not started and SLSKD_EXE.exists():
                    started = True
                    self.slskd_state["message"] = "slskd 실행 중…"
                    subprocess.Popen([str(SLSKD_EXE), "--app-dir", str(SLSKD_DIR)],
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            time.sleep(3)

    # ----- jobs -----
    def add(self, query: str, genre: str) -> pipeline.Job:
        job = pipeline.Job(query=query.strip(), genre=genre)
        with self.lock:
            self.jobs[job.id] = job
        self.q.put(job.id)
        return job

    def _ask(self, job: pipeline.Job):
        box: queue.Queue = queue.Queue()
        self.picks[job.id] = box
        if job.cancel.is_set():  # 창이 뜨는 순간 취소된 경우
            self.picks.pop(job.id, None)
            return None
        return box.get()

    def pick(self, job_id: str, index):
        box = self.picks.pop(job_id, None)
        if not box:
            raise ValueError("선택을 기다리는 작업이 아닙니다.")
        box.put(index)

    def retry(self, job_id: str, index=None):
        job = self.jobs[job_id]
        with self.lock:
            if job.state not in pipeline.FINISHED:
                raise ValueError("진행 중인 작업입니다.")
            job.cancel.clear()
            job.chosen = index
            job.progress = 0
            if job.dest:
                job.replaces, job.dest = job.dest, None
            job.set("queued", "다시 시도 대기")
        self.q.put(job.id)

    def cancel(self, job_id: str):
        job = self.jobs[job_id]
        with self.lock:
            if job.state in pipeline.FINISHED:
                return
            job.cancel.set()
            if job.state == "queued":  # 아직 시작 전이면 바로 끝낸다
                job.set("cancelled", "취소했어요.")
        box = self.picks.pop(job_id, None)
        if box:
            box.put(None)

    def remove(self, job_id: str):
        if job_id in self.jobs:
            self.cancel(job_id)  # 목록에서만 사라지고 계속 받는 일이 없게
        with self.lock:
            self.jobs.pop(job_id, None)

    def _worker(self):
        while True:
            job_id = self.q.get()
            job = self.jobs.get(job_id)
            if not job:
                continue
            with self.lock:  # 취소됐거나 다른 워커가 이미 맡은 작업은 건너뜀
                if job.state != "queued":
                    continue
                job.state = "searching"
            try:
                dest = pipeline.run_job(job, self.cfg, self.api(), self._ask)
            except Exception as e:  # 작업 하나가 서버 전체를 죽이지 않게
                job.set("failed", f"예상치 못한 오류: {e}")
                dest = None
            if dest:
                self.rebuild_xml()

    def moved(self, old: str, new: str, genre: str):
        """장르를 옮긴 곡의 카드도 새 위치를 가리키게 한다."""
        with self.lock:
            for j in self.jobs.values():
                if j.dest and Path(j.dest) == Path(old):
                    j.dest, j.genre = new, genre
                elif j.replaces and Path(j.replaces) == Path(old):
                    j.replaces, j.genre = new, genre

    def rebuild_xml(self):
        with self.xml_lock:
            n = rekordbox_xml.build(Path(self.cfg["library"]["root"]), Path(self.cfg["library"]["rekordbox_xml"]),
                                    pipeline.HISTORY)
            self.xml_info.update(time=time.strftime("%H:%M:%S"), count=n)

    def state(self) -> dict:
        with self.lock:
            jobs = [j.to_dict() for j in sorted(self.jobs.values(), key=lambda j: j.created, reverse=True)]
        return {"slskd": self.slskd_state, "jobs": jobs, "xml": self.xml_info}

    def genres(self) -> dict:
        root = Path(self.cfg["library"]["root"])
        return {"folders": organize.genre_folders(root), "aliases": self.cfg.get("genres", {})}

    def library(self, limit: int = 200) -> list[dict]:
        out = []
        root = Path(self.cfg["library"]["root"]).resolve()
        for e in reversed(pipeline.read_history()[-limit:]):
            p = Path(e.get("dest", ""))
            e = dict(e)
            e["exists"] = p.exists()
            e["name"] = p.stem
            try:
                e["folder"] = p.parent.resolve().relative_to(root).as_posix()
            except ValueError:
                e["folder"] = str(p.parent)
            out.append(e)
        return out


def _in_library(cfg: dict, path: str) -> Path:
    root = Path(cfg["library"]["root"]).resolve()
    p = Path(path).resolve()
    if root not in p.parents or not p.is_file():
        raise ValueError("라이브러리 안의 파일만 열 수 있습니다.")
    return p


def make_handler(mgr: Manager):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, data, code=200):
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def _local_only(self) -> bool:
            # 다른 사이트가 이 로컬 서버를 조종하지 못하게 Origin 확인
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if origin and urlparse(origin).netloc != host:
                self._json({"error": "forbidden"}, 403)
                return False
            return True

        def do_GET(self):
            u = urlparse(self.path)
            try:
                if u.path in ("/", "/index.html"):
                    return self._file(WEB / "index.html")
                if u.path == "/api/state":
                    return self._json(mgr.state())
                if u.path == "/api/genres":
                    return self._json(mgr.genres())
                if u.path == "/api/library":
                    return self._json(mgr.library())
                if u.path == "/audio":
                    p = _in_library(mgr.cfg, parse_qs(u.query).get("path", [""])[0])
                    return self._file(p, ranged=True)
                self._json({"error": "not found"}, 404)
            except ValueError as e:
                self._json({"error": str(e)}, 400)

        def do_POST(self):
            if not self._local_only():
                return
            u = urlparse(self.path)
            parts = u.path.strip("/").split("/")
            try:
                b = self._body()
                if u.path == "/api/jobs":
                    genre = b.get("genre") or ""
                    if not genre:
                        raise ValueError("장르를 골라주세요.")
                    organize.resolve_genre(genre, Path(mgr.cfg["library"]["root"]), mgr.cfg.get("genres", {}))
                    queries = [q.strip() for q in b.get("queries", []) if q.strip()]
                    if not queries:
                        raise ValueError("곡 이름을 입력해주세요.")
                    return self._json({"jobs": [mgr.add(q, genre).id for q in queries]})
                if len(parts) == 4 and parts[:2] == ["api", "jobs"]:
                    jid, action = parts[2], parts[3]
                    if action == "pick":
                        mgr.pick(jid, b.get("index"))
                    elif action == "retry":
                        mgr.retry(jid, b.get("index"))
                    elif action == "cancel":
                        mgr.cancel(jid)
                    elif action == "remove":
                        mgr.remove(jid)
                    return self._json({"ok": True})
                if u.path == "/api/clear":
                    for j in list(mgr.jobs.values()):
                        if j.state in pipeline.FINISHED:
                            mgr.remove(j.id)
                    return self._json({"ok": True})
                if u.path == "/api/reveal":
                    p = _in_library(mgr.cfg, b.get("path", ""))
                    subprocess.Popen(f'explorer /select,"{p}"')
                    return self._json({"ok": True})
                if u.path == "/api/move":
                    _in_library(mgr.cfg, b.get("path", ""))
                    dest = pipeline.move_genre(mgr.cfg, b["path"], b["genre"])
                    mgr.moved(b["path"], dest, b["genre"])
                    mgr.rebuild_xml()
                    return self._json({"dest": dest})
                if u.path == "/api/xml":
                    mgr.rebuild_xml()
                    return self._json(mgr.xml_info)
                self._json({"error": "not found"}, 404)
            except (ValueError, KeyError) as e:
                self._json({"error": str(e)}, 400)

        def _file(self, p: Path, ranged: bool = False):
            size = p.stat().st_size
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            start, end = 0, size - 1
            rng = self.headers.get("Range") if ranged else None
            if rng and rng.startswith("bytes="):
                a, _, z = rng[6:].partition("-")
                start = int(a) if a else 0
                end = int(z) if z else size - 1
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with p.open("rb") as f:
                f.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = f.read(min(65536, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    pass

    return H


_console_handler = None  # 가비지 컬렉션 방지


def _on_console_close(fn):
    """창의 X 로 닫을 때도 fn 을 실행한다 (Windows)."""
    global _console_handler
    import ctypes

    if not hasattr(ctypes, "WinDLL"):
        return

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    def handler(event):
        if event >= 2:  # 창 닫기, 로그오프, 종료 (Ctrl+C 는 위에서 처리)
            fn()
        return 0

    _console_handler = handler
    ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(handler, 1)


def serve(cfg: dict, port: int = 5031, open_browser: bool = True):
    mgr = Manager(cfg)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(mgr))
    url = f"http://127.0.0.1:{port}"
    print(f"autodig 화면: {url}  (끄려면 이 창을 닫거나 Ctrl+C)")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    _on_console_close(mgr.port.close)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        mgr.port.close()
