"""검은 창 없이 켜는 시작점. 배포용 diginzia.exe 와 바탕화면 아이콘이 쓴다."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import traceback
import webbrowser

from . import pipeline, server, setup
from .cli import load_config


def _alert(text: str):
    import ctypes
    ctypes.windll.user32.MessageBoxW(0, text, "DigInzia", 0x10)


def run(port: int, change: bool = False):
    """change: 화면의 '설정' 을 눌러 다시 켠 경우."""
    config, url = pipeline.HOME / "config.toml", f"http://127.0.0.1:{port}"
    if change:
        for _ in range(40):  # 이전 프로그램이 꺼질 때까지
            if not server.already_running(url):
                break
            time.sleep(0.25)
    if server.already_running(url):
        webbrowser.open(url)
        return
    fresh = change or not config.exists()
    if fresh and not server.serve_setup(pipeline.HOME, port, open_browser=not change):
        return
    if server.serve(load_config(config), port, open_browser=not fresh, idle_sec=server.IDLE_SEC) == "setup":
        cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "diginzia.app"]
        subprocess.Popen([*cmd, "--setup"], cwd=pipeline.APP, env=os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"})


def main():
    pipeline.HOME.mkdir(parents=True, exist_ok=True)
    # 창이 없으면 출력할 곳도 없다. 문제를 볼 수 있게 파일에 남긴다
    sys.stdout = sys.stderr = (pipeline.HOME / "diginzia.log").open("w", encoding="utf-8", buffering=1)
    try:
        run(int(os.environ.get("DIGINZIA_PORT", 5031)), "--setup" in sys.argv[1:])
    except (Exception, SystemExit) as e:
        traceback.print_exc()
        _alert(f"DigInzia 를 켜지 못했어요.\n\n{e}\n\n자세한 내용: {pipeline.HOME / 'diginzia.log'}")


if __name__ == "__main__":
    main()
