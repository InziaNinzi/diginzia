"""로컬 웹 UI 서버 (127.0.0.1 전용). 표준 라이브러리만 사용."""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import pipeline, rekordbox_db, rekordbox_xml, setup
from .slskd_client import Slskd, SlskdError
from .upnp import LEASE_SEC, PortMapper, UpnpError

WEB = Path(__file__).resolve().parent / "web"
SLSKD_EXE = pipeline.APP / "slskd" / "slskd.exe"
SLSKD_DIR = pipeline.HOME / "slskd-data"
PREVIEW_DIR = SLSKD_DIR / "preview"
BACKUP_DIR = pipeline.HOME / "rekordbox-backup"
IDLE_SEC = 1800  # 창이 없어 켜진 줄 모를 수 있으니, 화면을 닫고 이만큼 지나면 스스로 끈다
AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".m4a": "audio/mp4",
               ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".aiff": "audio/aiff"}


def stop_slskd():
    """우리 데이터 폴더로 켠 slskd 만 끈다. 켜 두면 같은 계정의 SoulseekQt 가 접속하지 못한다."""
    import psutil

    for p in psutil.process_iter(["name", "cmdline"]):
        if (p.info["name"] or "").lower() == "slskd.exe" and str(SLSKD_DIR) in (p.info["cmdline"] or []):
            try:
                p.terminate()
                p.wait(10)
            except psutil.Error:
                pass


class Manager:
    def __init__(self, cfg: dict, workers: int = 3):
        self.cfg = cfg
        self.jobs: dict[str, pipeline.Job] = {}
        self.q: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.xml_lock = threading.Lock()
        rb = cfg.get("rekordbox", {})
        self.rb_dir = Path(rb["db_dir"]) if rb.get("db_dir") else rekordbox_db.default_dir()
        self.rb_folder = rb.get("playlist_folder", "Genre")
        self.rb_info: dict = {"state": "ok", "pending": 0, "message": ""}
        self.xml_info = {"time": None, "count": None, "path": cfg["library"]["rekordbox_xml"]}
        self.slskd_state: dict = {"ok": False, "message": "확인 중"}
        self.port = PortMapper(cfg["slskd"].get("listen_port", 50300))
        self.port_error: str | None = None
        self.seen = time.time()          # 화면이 마지막으로 상태를 물은 때
        self.exit: str | None = None     # 끄는 이유: quit, setup, idle
        self.can_quit = False
        self.editable = setup.managed(pipeline.HOME / "config.toml")
        self.has_rekordbox = (self.rb_dir / "master.db").exists()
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
        started, proc = False, None
        while not self.exit:
            try:
                srv = self.api().server_state().get("server") or {}
                ok = bool(srv.get("isLoggedIn"))
                if ok:
                    self._keep_port_open()
                self.slskd_state = {"ok": ok, "warn": self.port_error, "message": "Soulseek 접속됨" if ok else
                                    ("로그인 중…" if srv.get("isConnecting") or srv.get("isLoggingIn") else "Soulseek 미접속 · 계정이 맞는지, SoulseekQt를 껐는지 확인")}
            except SlskdError:
                self.slskd_state = {"ok": False, "message": "slskd 꺼짐"}
                if proc and proc.poll() is not None:  # slskd 는 PC 에서 하나만 켜진다
                    self.slskd_state["message"] = "Soulseek 연결 프로그램이 바로 꺼졌어요. 다른 slskd가 켜져 있으면 끄고 다시 켜 주세요"
                if not started and not self.exit and SLSKD_EXE.exists():
                    started = True
                    self.slskd_state["message"] = "slskd 실행 중…"
                    extra = ["--no-connect"] if os.environ.get("DIGINZIA_NO_CONNECT") else []  # 시험용
                    proc = subprocess.Popen([str(SLSKD_EXE), "--app-dir", str(SLSKD_DIR), *extra],
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            time.sleep(3)

    # ----- rekordbox -----
    def sync_rekordbox(self) -> bool:
        """아직 안 넣은 곡을 Rekordbox 에 넣는다. 켜져 있으면 꺼질 때까지 미룬다."""
        todo = pipeline.rekordbox_pending(Path(self.cfg["library"]["root"]), rekordbox_db.SUPPORTED)
        if not todo:
            self.rb_info = {"state": "ok", "pending": 0, "message": self.rb_info["message"]}
            return True
        if rekordbox_db.running():
            self.rb_info = {"state": "waiting", "pending": len(todo), "message": f"Rekordbox를 끄면 {len(todo)}곡 추가"}
            return True
        self.rb_info = {"state": "working", "pending": len(todo), "message": f"Rekordbox에 {len(todo)}곡 추가 중"}
        try:
            rekordbox_db.add_tracks([rekordbox_db.Item(t["path"], t["playlist"]) for t in todo],
                                    self.rb_dir, BACKUP_DIR, self.rb_folder)
        except Exception as e:
            self.rb_info = {"state": "error", "pending": len(todo), "message": f"Rekordbox 추가 실패: {e}"}
            return False
        pipeline.rekordbox_mark(todo)
        self.rb_info = {"state": "ok", "pending": 0, "message": f"Rekordbox에 {len(todo)}곡 추가함"}
        return True

    def _watch_rekordbox(self):
        while not self.exit:
            try:
                ok = self.sync_rekordbox()
            except Exception as e:
                self.rb_info = {"state": "error", "pending": 0, "message": f"Rekordbox 확인 실패: {e}"}
                ok = False
            time.sleep(3 if ok else 600)  # 실패하면 백업만 쌓이지 않게 천천히 다시

    # ----- 미리 듣기 -----
    def preview(self, job_id: str, index: int):
        job = self.jobs[job_id]
        with self.lock:
            if not 0 <= index < len(job.ranked):
                raise ValueError("없는 후보예요.")
            p = job.previews.get(index)
            if p and p.state != "failed":
                return
            if job.state not in ("choosing",) + pipeline.FINISHED:
                raise ValueError("받는 중에는 미리 들을 수 없어요.")
            for j in self.jobs.values():  # 한 번에 하나만 받는다
                for q in j.previews.values():
                    if q.state == "loading" and j.state in ("choosing",) + pipeline.FINISHED:
                        q.cancel.set()
            p = job.previews[index] = pipeline.Preview()
        threading.Thread(target=pipeline.fetch_preview, args=(job, index, p, self.cfg, self.api(), PREVIEW_DIR),
                         daemon=True).start()

    def preview_stop(self, job_id: str, index: int):
        p = self.jobs[job_id].previews.get(index)
        if p:
            p.cancel.set()

    def preview_path(self, job_id: str, index: int) -> Path:
        job = self.jobs[job_id]
        p = job.previews.get(index)
        if p and p.path and p.path.exists():
            return p.path
        if job.dest and job.chosen == index and Path(job.dest).exists():  # 받은 뒤에도 이어서 재생
            return Path(job.dest)
        raise ValueError("미리 듣기 파일이 없어요.")

    @staticmethod
    def _drop_previews(job: pipeline.Job):
        for p in job.previews.values():
            p.cancel.set()
            if p.path:
                try:
                    p.path.unlink(missing_ok=True)
                except OSError:
                    pass  # 재생 중. 다음에 켤 때 지운다

    # ----- jobs -----
    def add(self, query: str, deep: bool = False) -> pipeline.Job:
        job = pipeline.Job(query=query.strip(), deep=deep)
        with self.lock:
            self.jobs[job.id] = job
        self.q.put(job.id)
        return job

    def pick(self, job_id: str, index):
        """목록에서 고른 파일을 받는다. index 가 None 이면 건너뛴다."""
        job = self.jobs[job_id]
        with self.lock:
            if job.state != "choosing":
                raise ValueError("선택을 기다리는 작업이 아닙니다.")
            if index is None:
                job.set("skipped", "건너뜀")
                return
            job.chosen = index
            job.set("queued", "받기 대기")
        self.q.put(job.id)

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
            if job.state in ("queued", "choosing"):  # 실행 중이 아니면 바로 끝낸다
                job.set("cancelled", "취소했어요.")

    def remove(self, job_id: str):
        if job_id in self.jobs:
            self.cancel(job_id)  # 목록에서만 사라지고 계속 받는 일이 없게
        with self.lock:
            job = self.jobs.pop(job_id, None)
        if job:
            self._drop_previews(job)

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
                dest = pipeline.run_browse(job, self.cfg, self.api())
            except Exception as e:  # 작업 하나가 서버 전체를 죽이지 않게
                job.set("failed", f"예상치 못한 오류: {e}")
                dest = None
            if dest:
                self.rebuild_xml()

    def rebuild_xml(self):
        with self.xml_lock:
            n = rekordbox_xml.build(Path(self.cfg["library"]["root"]), Path(self.cfg["library"]["rekordbox_xml"]),
                                    pipeline.HISTORY)
            self.xml_info.update(time=time.strftime("%H:%M:%S"), count=n)

    def idle(self, sec: float) -> bool:
        """화면이 닫힌 지 sec 가 지났고 하던 일도 없는지."""
        busy = self.rb_info["pending"] or any(j.state in ("queued", "searching", "downloading", "verifying")
                                              for j in list(self.jobs.values()))
        return not busy and time.time() - self.seen > sec

    def state(self) -> dict:
        with self.lock:
            jobs = [j.to_dict() for j in sorted(self.jobs.values(), key=lambda j: j.created, reverse=True)]
        return {"slskd": self.slskd_state, "jobs": jobs, "xml": self.xml_info, "rekordbox": self.rb_info,
                "app": {"quit": self.can_quit, "edit": self.can_quit and self.editable, "rekordbox": self.has_rekordbox,
                        "auto": self.has_rekordbox and self.cfg.get("rekordbox", {}).get("auto_add", True)}}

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


class Base(BaseHTTPRequestHandler):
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
        if urlparse("//" + host).hostname not in ("127.0.0.1", "localhost") or origin and urlparse(origin).netloc != host:
            self._json({"error": "forbidden"}, 403)
            return False
        return True

    def _file(self, p: Path, ranged: bool = False):
        size = p.stat().st_size
        ctype = AUDIO_TYPES.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        start, end = 0, size - 1
        rng = self.headers.get("Range") if ranged else None
        if rng and rng.startswith("bytes="):
            a, _, z = rng[6:].partition("-")
            if a:
                start, end = int(a), min(int(z), size - 1) if z else size - 1
            else:  # bytes=-500 은 끝에서 500바이트
                start = max(0, size - int(z))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")  # 예전 화면이 남아 보이지 않게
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


def make_handler(mgr: Manager):
    class H(Base):
        def do_GET(self):
            u = urlparse(self.path)
            try:
                if u.path in ("/", "/index.html"):
                    return self._file(WEB / "index.html")
                if u.path == "/api/state":
                    mgr.seen = time.time()
                    return self._json(mgr.state())
                if u.path == "/favicon.ico":
                    return self._file(WEB / "diginzia.ico")
                if u.path == "/api/library":
                    return self._json(mgr.library())
                if u.path == "/preview":
                    qs = parse_qs(u.query)
                    return self._file(mgr.preview_path(qs["job"][0], int(qs["i"][0])), ranged=True)
                if u.path == "/audio":
                    p = _in_library(mgr.cfg, parse_qs(u.query).get("path", [""])[0])
                    return self._file(p, ranged=True)
                self._json({"error": "not found"}, 404)
            except (ValueError, KeyError) as e:
                self._json({"error": str(e)}, 400)

        def do_POST(self):
            if not self._local_only():
                return
            u = urlparse(self.path)
            parts = u.path.strip("/").split("/")
            try:
                b = self._body()
                if u.path == "/api/jobs":
                    queries = [q.strip() for q in b.get("queries", []) if q.strip()]
                    if not queries:
                        raise ValueError("곡 이름을 입력해주세요.")
                    return self._json({"jobs": [mgr.add(q, bool(b.get("deep"))).id for q in queries]})
                if len(parts) == 4 and parts[:2] == ["api", "jobs"]:
                    jid, action = parts[2], parts[3]
                    if action == "pick":
                        mgr.pick(jid, b.get("index"))
                    elif action == "preview":
                        mgr.preview(jid, int(b["index"]))
                    elif action == "preview-stop":
                        mgr.preview_stop(jid, int(b["index"]))
                    elif action == "retry":
                        mgr.retry(jid, b.get("index"))
                    elif action == "cancel":
                        mgr.cancel(jid)
                    elif action == "remove":
                        mgr.remove(jid)
                    return self._json({"ok": True})
                if u.path in ("/api/quit", "/api/settings"):
                    if not mgr.can_quit or u.path == "/api/settings" and not mgr.editable:
                        raise ValueError("여기서는 할 수 없어요.")
                    mgr.exit = "quit" if u.path == "/api/quit" else "setup"
                    self._json({"ok": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if u.path == "/api/clear":
                    for j in list(mgr.jobs.values()):
                        if j.state in pipeline.FINISHED:
                            mgr.remove(j.id)
                    return self._json({"ok": True})
                if u.path == "/api/reveal":
                    p = _in_library(mgr.cfg, b.get("path", ""))
                    subprocess.Popen(f'explorer /select,"{p}"')
                    return self._json({"ok": True})
                if u.path == "/api/xml":
                    mgr.rebuild_xml()
                    return self._json(mgr.xml_info)
                self._json({"error": "not found"}, 404)
            except (ValueError, KeyError) as e:
                self._json({"error": str(e)}, 400)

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


def already_running(url: str) -> bool:
    """같은 주소에 DigInzia 가 이미 떠 있는지. Windows 는 같은 포트를 두 번 열어도 막지 않는다."""
    try:
        with urllib.request.urlopen(url + "/api/state", timeout=3) as r:
            return "jobs" in json.load(r)
    except (OSError, ValueError):
        return False


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows 에서 켜 두면 남이 쓰는 포트도 겹쳐서 열린다


def _bind(port: int, handler) -> Server:
    try:
        return Server(("127.0.0.1", port), handler)
    except OSError as e:
        raise RuntimeError(f"다른 프로그램이 {port} 포트를 쓰고 있어요.") from e


def _stop_when(httpd: Server, idle):
    def watch():
        while not idle():
            time.sleep(5)
        httpd.shutdown()
    threading.Thread(target=watch, daemon=True).start()


def serve_setup(home: Path, port: int, open_browser: bool = True, idle_sec: float = IDLE_SEC) -> bool:
    """처음 설정 화면. 저장하면 True, 하지 않고 닫으면 False."""
    stop_slskd()
    result = {"saved": False, "seen": time.time()}

    class H(Base):
        def do_GET(self):
            result["seen"] = time.time()
            if self.path == "/api/state":
                return self._json({"setup": True, "jobs": []})
            if self.path == "/api/setup":
                return self._json(setup.current(home))
            self._file(WEB / "setup.html")

        def do_POST(self):
            if not self._local_only():
                return
            try:
                b = self._body()
                if self.path == "/api/pick-folder":
                    return self._json({"path": setup.pick_folder()})
                if self.path != "/api/setup":
                    return self._json({"error": "not found"}, 404)
                setup.save(home, port, b.get("username", ""), b.get("password", ""), b.get("music", ""), bool(b.get("rekordbox")))
                if b.get("shortcut") and pipeline.FROZEN:
                    setup.make_shortcut(pipeline.APP / "diginzia.exe")
            except (ValueError, OSError) as e:
                return self._json({"error": str(e)}, 400)
            result["saved"] = True
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    httpd = _bind(port, H)
    _stop_when(httpd, lambda: time.time() - result["seen"] > idle_sec)
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}")
    httpd.serve_forever()
    httpd.server_close()
    return result["saved"]


def serve(cfg: dict, port: int = 5031, open_browser: bool = True, idle_sec: float | None = None) -> str | None:
    """idle_sec: 창 없이 켠 경우. 화면에서 끌 수 있고, 오래 쓰지 않으면 스스로 끈다. 끈 이유를 반환."""
    url = f"http://127.0.0.1:{port}"
    if already_running(url):
        print(f"DigInzia 가 이미 켜져 있어요: {url}")
        if open_browser:
            webbrowser.open(url)
        return None
    httpd = _bind(port, BaseHTTPRequestHandler)  # 포트를 먼저 잡아 두 번 켜지지 않게 한다
    shutil.rmtree(PREVIEW_DIR, ignore_errors=True)  # 지난번에 들어보기만 한 파일
    mgr = Manager(cfg)
    mgr.can_quit = idle_sec is not None
    if cfg.get("rekordbox", {}).get("auto_add", True):  # 실제 DB 를 쓰므로 화면을 켤 때만 시작한다
        threading.Thread(target=mgr._watch_rekordbox, daemon=True).start()
    httpd.RequestHandlerClass = make_handler(mgr)
    if idle_sec:
        _stop_when(httpd, lambda: mgr.idle(idle_sec))
    print(f"DigInzia 화면: {url}  (끄려면 이 창을 닫거나 Ctrl+C)")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    _on_console_close(mgr.port.close)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        mgr.exit = mgr.exit or "idle"
        for _ in range(120):  # Rekordbox 에 쓰는 중이면 끝날 때까지 기다린다
            if mgr.rb_info["state"] != "working":
                break
            time.sleep(0.5)
        mgr.port.close()
        if idle_sec:
            for j in list(mgr.jobs.values()):
                mgr.cancel(j.id)
            stop_slskd()
    return mgr.exit
