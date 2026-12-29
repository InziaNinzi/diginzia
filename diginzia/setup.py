"""처음 켤 때 Soulseek 계정과 음악 폴더를 받아 설정 파일을 만든다 (배포용 프로그램)."""
from __future__ import annotations

import json
import re
import secrets
import subprocess
import tomllib
from pathlib import Path

from . import rekordbox_db

MARK = "# DigInzia 가 만든 설정. 화면의 '설정' 에서 바꾸면 새로 쓴다."


def managed(config: Path) -> bool:
    """우리가 만든 설정이면 True. 직접 쓴 설정은 덮어쓰지 않는다."""
    return config.exists() and config.read_text(encoding="utf-8").startswith(MARK)


def has_rekordbox() -> bool:
    return (rekordbox_db.default_dir() / "master.db").exists()


def _account(yml: Path) -> dict:
    out = {"username": "", "password": ""}
    if yml.exists():
        for k, v in re.findall(r'^  (username|password): (".*")$', yml.read_text(encoding="utf-8"), re.M):
            out[k] = json.loads(v)
    return out


def current(home: Path) -> dict:
    """설정 화면에 미리 채울 값. 비밀번호는 보내지 않는다."""
    got = {"username": "", "music": str(Path.home() / "Music" / "DigInzia"), "rekordbox": False}
    if managed(home / "config.toml"):
        cfg = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
        got.update(music=cfg["library"]["root"], rekordbox=cfg["rekordbox"]["auto_add"],
                   username=_account(home / "slskd-data" / "slskd.yml")["username"])
    got["saved"] = bool(got["username"])
    got["has_rekordbox"] = has_rekordbox()
    return got


def save(home: Path, port: int, username: str, password: str, music: str, rekordbox: bool = False):
    config, data = home / "config.toml", home / "slskd-data"
    if config.exists() and not managed(config):
        raise ValueError("직접 만든 config.toml 이 있어서 바꾸지 않았어요.")
    old = _account(data / "slskd.yml")
    username = username.strip()
    if not password and username == old["username"]:
        password = old["password"]
    if not username or not password:
        raise ValueError("Soulseek 아이디와 비밀번호를 입력해 주세요.")
    root = Path(music.strip().strip('"'))
    if not music.strip() or not root.is_absolute():
        raise ValueError("음악 폴더는 C:\\ 로 시작하는 전체 경로로 적어 주세요.")
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".diginzia-test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise ValueError(f"이 폴더에는 저장할 수 없어요: {root}") from e

    def q(v) -> str:  # TOML 과 YAML 의 큰따옴표 문자열은 JSON 과 같은 방식으로 적을 수 있다
        return json.dumps(str(v), ensure_ascii=False)

    key = secrets.token_hex(24)
    data.mkdir(parents=True, exist_ok=True)
    (data / "slskd.yml").write_text(f"""soulseek:
  username: {q(username)}
  password: {q(password)}
  listen_port: 50300
web:
  port: {port - 1}
  https:
    disabled: true
  authentication:
    disabled: false
    api_keys:
      diginzia:
        key: {key}
        role: readwrite
        cidr: 127.0.0.1/32,::1/128
directories:
  downloads: {q(data / "downloads")}
  incomplete: {q(data / "incomplete")}
shares:
  directories: []
""", encoding="utf-8")
    config.write_text(f"""{MARK}
[slskd]
url = "http://127.0.0.1:{port - 1}"
api_key = "{key}"
downloads_dir = {q(data / "downloads")}
search_timeout_sec = 15
listen_port = 50300
download_timeout_sec = 300

[match]
extensions = ["mp3"]
min_bitrate = 320
auto_threshold = 80
max_attempts = 3

[library]
root = {q(root)}
rekordbox_xml = {q(root / "diginzia_rekordbox.xml")}

[rekordbox]
auto_add = {"true" if rekordbox and has_rekordbox() else "false"}
playlist_folder = "DigInzia"
""", encoding="utf-8")


def _powershell(script: str, *args: str) -> str:
    """값은 환경 변수로 넘겨 따옴표 문제를 피한다."""
    import os
    env = os.environ | {f"AD_{i}": a for i, a in enumerate(args)}
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script],
                       capture_output=True, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout.decode("utf-8", "replace").strip()


def pick_folder() -> str:
    return _powershell("Add-Type -AssemblyName System.Windows.Forms;"
                       "$o=New-Object Windows.Forms.Form -Property @{TopMost=$true};"
                       "$d=New-Object Windows.Forms.FolderBrowserDialog;$d.Description='음악을 저장할 폴더';"
                       "if($d.ShowDialog($o) -eq 'OK'){$d.SelectedPath}")


def make_shortcut(exe: Path):
    _powershell("$d=[Environment]::GetFolderPath('Desktop');"
                "$l=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'DigInzia.lnk'));"
                "$l.TargetPath=$env:AD_0;$l.WorkingDirectory=$env:AD_1;$l.Save()", str(exe), str(exe.parent))
