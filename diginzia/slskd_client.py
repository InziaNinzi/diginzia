"""slskd REST API (v0) 최소 클라이언트."""
from __future__ import annotations

import threading
import time
import uuid

import requests


class SlskdError(RuntimeError):
    pass


class SlskdBusy(SlskdError):
    """slskd 가 다른 요청을 처리 중 (429)."""


class Cancelled(Exception):
    """사용자가 작업을 취소함."""


def _pause(sec: float, cancel: threading.Event | None):
    """sec 만큼 쉬되 취소되면 바로 Cancelled."""
    if cancel is None:
        time.sleep(sec)
    elif cancel.wait(sec):
        raise Cancelled()


# slskd 는 검색을 두 개씩만 실행한다. 더 보내면 기다리는 동안 우리 제한 시간이 지나 결과를 잃는다.
_search_slots = threading.Semaphore(2)

# 빠른 검색을 끝내는 기준. 재보니 첫 응답은 2초 안에, 대부분은 5초 안에 왔다.
ENOUGH = 150      # 이만큼 응답하면 바로 끝낸다
QUICK_MIN = 5     # 초. 이 뒤로 새 응답이 뜸하면 끝낸다
QUICK_MAX = 8     # 초. 아무도 응답하지 않아도 여기서 끝낸다
QUIET = 2         # 초. 이 동안 새 응답이 없으면 뜸한 것


def _quick_done(count: int, elapsed: float, quiet: float) -> bool:
    return count >= ENOUGH or elapsed >= QUICK_MAX or (count > 0 and elapsed >= QUICK_MIN and quiet >= QUIET)


class Slskd:
    def __init__(self, url: str, api_key: str):
        self.base = url.rstrip("/") + "/api/v0"
        self.s = requests.Session()
        self.s.headers["X-API-Key"] = api_key

    def _req(self, method: str, path: str, **kw):
        try:
            r = self.s.request(method, self.base + path, timeout=30, **kw)
        except requests.ConnectionError as e:
            raise SlskdError("slskd 에 연결할 수 없습니다. slskd 가 실행 중인지 확인하세요.") from e
        except requests.RequestException as e:
            raise SlskdError(f"slskd 응답 없음: {method} {path}") from e
        if r.status_code == 401:
            raise SlskdError("API 키가 맞지 않습니다 (config.toml 과 slskd.yml 확인).")
        if r.status_code == 429:
            raise SlskdBusy(f"slskd 가 다른 검색을 처리 중입니다: {method} {path}")
        if r.status_code >= 400:
            raise SlskdError(f"{method} {path} → {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    def server_state(self) -> dict:
        """readwrite 키는 /server 접근 불가(403) → /application 의 server 정보 사용."""
        app = self._req("GET", "/application") or {}
        return {"version": app.get("version", {}).get("current"), "server": app.get("server")}

    def search(self, text: str, timeout_sec: int = 15, cancel: threading.Event | None = None,
               on_count=None, quick: bool = False) -> list[dict]:
        """on_count(n): 지금까지 응답한 사람 수. quick: 충분히 찾으면 제한 시간을 채우지 않고 끝낸다."""
        while not _search_slots.acquire(blocking=False):
            _pause(0.3, cancel)
        try:
            return self._search(text, timeout_sec, cancel, on_count, quick)
        finally:
            _search_slots.release()

    def _search(self, text: str, timeout_sec: int, cancel: threading.Event | None, on_count,
                quick: bool = False) -> list[dict]:
        sid = str(uuid.uuid4())
        body = {
            "id": sid,
            "searchText": text,
            "searchTimeout": timeout_sec * 1000,
            "responseLimit": 1000,
            "fileLimit": 20000,
            "filterResponses": True,
        }
        give_up = time.time() + 120
        while True:  # slskd 는 검색 시작 요청을 한 번에 하나만 받는다
            try:
                self._req("POST", "/searches", json=body)
                break
            except SlskdBusy:
                if time.time() > give_up:
                    raise
                _pause(0.5, cancel)
        def stop():
            try:
                self._req("PUT", f"/searches/{sid}")
            except SlskdError:
                pass

        # slskd 의 제한 시간은 응답이 올 때마다 늘어난다. 너무 길어지면 멈추고,
        # 결과는 끝난 뒤에야 저장되므로 endedAt 이 찍힐 때까지 기다렸다가 읽는다.
        started = last_new = time.time()
        count = 0
        stop_at = started + timeout_sec + 10
        give_up = stop_at + 15
        stopped = False
        try:
            while time.time() < give_up:
                s = self._req("GET", f"/searches/{sid}")
                now, n = time.time(), s.get("responseCount") or 0
                if n > count:
                    count, last_new = n, now
                if on_count:
                    on_count(n)
                if s.get("endedAt"):
                    break
                if not stopped and (now > stop_at or quick and _quick_done(count, now - started, now - last_new)):
                    stop()
                    stopped = True
                _pause(0.3, cancel)
        except Cancelled:
            stop()
            raise
        responses = self._req("GET", f"/searches/{sid}/responses") or []
        try:
            self._req("DELETE", f"/searches/{sid}")
        except SlskdError:
            pass
        return responses

    # ---------- 전송 ----------
    @staticmethod
    def _user_path(username: str) -> str:
        return f"/transfers/downloads/{requests.utils.quote(username, safe='')}"

    def _transfers(self, username: str, filename: str) -> list[dict]:
        try:
            data = self._req("GET", self._user_path(username))
        except SlskdError as e:
            if "→ 404" in str(e):  # 이 유저에게 받은 적이 없음
                return []
            raise
        return [f for d in (data or {}).get("directories", []) for f in d.get("files", [])
                if f.get("filename") == filename]

    def cancel_download(self, username: str, transfer_id: str, wait_sec: float = 10) -> bool:
        """전송을 멈춘다. 실제로 끝난 상태가 되면 True."""
        path = f"{self._user_path(username)}/{transfer_id}"
        deadline = time.time() + wait_sec
        try:
            self._req("DELETE", path)
            while time.time() < deadline:
                if (self._req("GET", path) or {}).get("state", "").startswith("Completed"):
                    return True
                time.sleep(0.5)
        except SlskdError as e:
            return "→ 404" in str(e)
        return False

    def download(self, username: str, filename: str, size: int, timeout_sec: int,
                 on_progress=None, cancel: threading.Event | None = None) -> dict:
        """받기를 요청하고 끝날 때까지 기다린다. 실패·시간 초과·취소면 전송도 멈춘다."""
        # 같은 파일의 예전 기록을 이번 결과로 읽지 않도록 이미 있던 id 는 무시
        old = {t.get("id") for t in self._transfers(username, filename)}
        current: dict | None = None
        finished = False
        try:
            self._req("POST", self._user_path(username), json=[{"filename": filename, "size": size}])
            deadline = time.time() + timeout_sec
            while time.time() < deadline:
                new = [t for t in self._transfers(username, filename) if t.get("id") not in old]
                if new:
                    current = new[-1]
                    state = current.get("state", "")
                    if on_progress:
                        on_progress(current)
                    if state.startswith("Completed"):
                        finished = True
                        if "Succeeded" in state:
                            return current
                        raise SlskdError(f"다운로드 실패: {state}")
                _pause(1, cancel)
            raise SlskdError(f"다운로드 시간 초과 (상태: {current.get('state') if current else '없음'})")
        finally:
            if not finished:
                self._stop_new(username, filename, old)

    def _stop_new(self, username: str, filename: str, old: set):
        try:
            for t in self._transfers(username, filename):
                if t.get("id") not in old and not t.get("state", "").startswith("Completed"):
                    self.cancel_download(username, t["id"])
        except SlskdError:
            pass
