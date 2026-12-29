import json
import re
import threading
import time
import tomllib

import pytest
import requests

from diginzia import server, setup


def test_saved_settings_survive_odd_characters(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "has_rekordbox", lambda: True)
    pw = 'a"b\\c: #\'한글'
    setup.save(tmp_path, 5131, " me ", pw, str(tmp_path / "음악"), True)
    cfg = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    yml = (tmp_path / "slskd-data" / "slskd.yml").read_text(encoding="utf-8")
    assert cfg["slskd"]["url"].endswith(":5130") and cfg["slskd"]["api_key"] in yml
    assert cfg["library"]["root"] == str(tmp_path / "음악") and cfg["rekordbox"]["auto_add"]
    assert json.loads(re.search(r"password: (.+)", yml)[1]) == pw
    now = setup.current(tmp_path)
    assert now["username"] == "me" and pw not in json.dumps(now, ensure_ascii=False)
    # 비밀번호를 비우면 그대로 두고, 아이디가 바뀌면 다시 받는다
    setup.save(tmp_path, 5131, "me", "", str(tmp_path / "음악"))
    assert setup._account(tmp_path / "slskd-data" / "slskd.yml")["password"] == pw
    with pytest.raises(ValueError):
        setup.save(tmp_path, 5131, "other", "", str(tmp_path / "음악"))


def test_hand_written_config_is_never_replaced(tmp_path):
    (tmp_path / "config.toml").write_text("[slskd]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        setup.save(tmp_path, 5131, "me", "pw", str(tmp_path / "m"))
    assert (tmp_path / "config.toml").read_text() == "[slskd]\n" and not (tmp_path / "slskd-data").exists()


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(url):
    for _ in range(100):
        try:
            return requests.get(url + "/api/state", timeout=2).json()
        except requests.RequestException:
            time.sleep(0.05)
    raise AssertionError("안 켜짐")


def test_setup_screen_then_quit(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "stop_slskd", lambda: None)
    monkeypatch.setattr(server, "SLSKD_EXE", tmp_path / "none.exe")
    monkeypatch.setattr(server, "PREVIEW_DIR", tmp_path / "preview")
    port = _free_port()
    url, out = f"http://127.0.0.1:{port}", []
    t = threading.Thread(target=lambda: out.append(server.serve_setup(tmp_path, port, open_browser=False)))
    t.start()
    assert _wait(url)["setup"] and "비밀번호" in requests.get(url).content.decode()
    body = {"username": "me", "password": "pw", "music": str(tmp_path / "m")}
    assert requests.post(url + "/api/setup", json=body, headers={"Origin": "http://evil.test"}).status_code == 403
    assert requests.post(url + "/api/setup", json=body, headers={"Host": "evil.test"}).status_code == 403
    assert requests.post(url + "/api/setup", json=body | {"password": ""}).status_code == 400
    assert requests.post(url + "/api/setup", json=body).ok
    t.join(5)
    assert out == [True]

    cfg = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    t = threading.Thread(target=lambda: out.append(server.serve(cfg, port, open_browser=False, idle_sec=60)))
    t.start()
    assert _wait(url)["app"]["quit"]
    with pytest.raises(RuntimeError):  # 같은 포트를 겹쳐 열지 않는다
        server._bind(port, server.Base)
    assert requests.post(url + "/api/quit", json={}).ok
    t.join(5)
    assert out == [True, "quit"]
