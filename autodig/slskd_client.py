"""slskd REST API (v0) 최소 클라이언트."""
from __future__ import annotations

import time
import uuid

import requests


class SlskdError(RuntimeError):
    pass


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
        if r.status_code == 401:
            raise SlskdError("API 키가 맞지 않습니다 (config.toml 과 slskd.yml 확인).")
        if r.status_code >= 400:
            raise SlskdError(f"{method} {path} → {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    def server_state(self) -> dict:
        """readwrite 키는 /server 접근 불가(403) → /application 의 server 정보 사용."""
        app = self._req("GET", "/application") or {}
        return {"version": app.get("version", {}).get("current"), "server": app.get("server")}

    def search(self, text: str, timeout_sec: int = 15) -> list[dict]:
        sid = str(uuid.uuid4())
        self._req("POST", "/searches", json={
            "id": sid,
            "searchText": text,
            "searchTimeout": timeout_sec * 1000,
            "responseLimit": 200,
            "fileLimit": 5000,
            "filterResponses": True,
        })
        deadline = time.time() + timeout_sec + 10
        while time.time() < deadline:
            st = self._req("GET", f"/searches/{sid}")
            if st.get("isComplete"):
                break
            time.sleep(1)
        responses = self._req("GET", f"/searches/{sid}/responses") or []
        try:
            self._req("DELETE", f"/searches/{sid}")
        except SlskdError:
            pass
        return responses

    def enqueue(self, username: str, filename: str, size: int) -> None:
        self._req("POST", f"/transfers/downloads/{requests.utils.quote(username, safe='')}",
                  json=[{"filename": filename, "size": size}])

    def transfer(self, username: str, filename: str) -> dict | None:
        data = self._req("GET", f"/transfers/downloads/{requests.utils.quote(username, safe='')}")
        for d in (data or {}).get("directories", []):
            for f in d.get("files", []):
                if f.get("filename") == filename:
                    return f
        return None

    def wait_download(self, username: str, filename: str, timeout_sec: int, on_progress=None) -> dict:
        """완료되면 transfer dict 반환, 실패면 SlskdError."""
        deadline = time.time() + timeout_sec
        last = None
        while time.time() < deadline:
            t = self.transfer(username, filename)
            if t:
                last = t
                state = t.get("state", "")
                if on_progress:
                    on_progress(t)
                if state.startswith("Completed"):
                    if "Succeeded" in state:
                        return t
                    raise SlskdError(f"다운로드 실패: {state}")
            time.sleep(2)
        raise SlskdError(f"다운로드 시간 초과 (상태: {last.get('state') if last else '없음'})")
