"""autodig — Soulseek(slskd) 검색 → 최적 후보 선택 → 다운로드 → 검증 → 장르 폴더 정리 → rekordbox.xml."""
from __future__ import annotations

import argparse
import atexit
import json
import sys
import time
import tomllib
from pathlib import Path

from . import organize, pipeline, rekordbox_xml, scoring
from .pipeline import HISTORY, HOME
from .slskd_client import Slskd, SlskdError
from .upnp import PortMapper, UpnpError


def load_config(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"설정 파일이 없습니다: {path}\n  config.example.toml 을 config.toml 로 복사해 채우세요.")
    with path.open("rb") as f:
        return tomllib.load(f)


def fmt_len(sec):
    return f"{int(sec)//60}:{int(sec)%60:02d}" if sec else "?"


def show_table(ranked: list[scoring.Candidate], n: int = 5):
    for i, c in enumerate(ranked[:n], 1):
        mark = " ⚠ " + "; ".join(c.notes) if c.notes else ""
        print(f"  [{i}] {c.score:5.1f}점  {c.bitrate or '-'}kbps  {fmt_len(c.length)}  "
              f"{'슬롯O' if c.free_slot else f'대기{c.queue}'}  {c.basename}{mark}")
        print(f"       └ {c.username}")


def get_one(cfg: dict, api: Slskd, query: str, genre: str, auto: bool) -> str | None:
    print(f"\n🔎 {query}   →  {genre}")
    last = {"state": None}

    def notify(job: pipeline.Job):
        if job.state == "downloading":
            print(f"\r    {job.progress:5.1f}%  {job.message}      ", end="", flush=True)
            last["state"] = job.state
            return
        if last["state"] == "downloading":
            print()
        last["state"] = job.state
        if job.message:
            print(f"  [{pipeline.STATE_LABEL[job.state]}] {job.message}")

    def ask(job: pipeline.Job):
        show_table(job.ranked)
        if auto:
            print("  ✗ 확신 부족 → 건너뜀 (--auto)")
            return None
        ans = input("  번호 선택 (Enter=1, s=건너뛰기): ").strip().lower()
        if ans == "s":
            return None
        return int(ans) - 1 if ans.isdigit() and 1 <= int(ans) <= len(job.ranked) else 0

    job = pipeline.Job(query=query, genre=genre)
    dest = pipeline.run_job(job, cfg, api, ask, notify)
    for line in job.log:
        if line.startswith("✗"):
            print("   ", line)
    if dest:
        print(f"  ✓ 저장: {dest}")
    return dest


def write_xml(cfg: dict):
    out = Path(cfg["library"]["rekordbox_xml"])
    n = rekordbox_xml.build(Path(cfg["library"]["root"]), out, HISTORY)
    print(f"\n📀 rekordbox.xml 갱신 ({n}곡): {out}")


def parse_batch(path: Path) -> list[tuple[str, str]]:
    jobs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" not in line:
            print(f"  형식 오류(장르 | 곡) 무시: {line}")
            continue
        g, q = line.split("|", 1)
        jobs.append((g.strip(), q.strip()))
    return jobs


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="autodig")
    p.add_argument("--config", type=Path, default=HOME / "config.toml")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get", help="곡 하나 받기")
    g.add_argument("query")
    g.add_argument("-g", "--genre", required=True)
    g.add_argument("--auto", action="store_true", help="확신 없으면 묻지 않고 건너뜀")
    b = sub.add_parser("batch", help="'장르 | 곡' 줄 목록 파일 일괄 처리")
    b.add_argument("file", type=Path)
    b.add_argument("--auto", action="store_true")
    sub.add_parser("genres", help="장르 폴더 목록")
    sub.add_parser("xml", help="rekordbox.xml 다시 만들기")
    sub.add_parser("check", help="slskd 연결 확인")
    u = sub.add_parser("ui", help="웹 화면 열기 (slskd 도 자동 실행)")
    u.add_argument("--port", type=int, default=5031)
    u.add_argument("--no-browser", action="store_true")
    a = p.parse_args(argv)
    cfg = load_config(a.config)

    if a.cmd == "ui":
        from .server import serve
        serve(cfg, a.port, open_browser=not a.no_browser)
        return

    if a.cmd == "genres":
        root = Path(cfg["library"]["root"])
        for f in organize.genre_folders(root):
            print(" ", f)
        if cfg.get("genres"):
            print("\n별칭:", ", ".join(f"{k}→{v}" for k, v in cfg["genres"].items()))
        return
    if a.cmd == "xml":
        write_xml(cfg)
        return

    api = Slskd(cfg["slskd"]["url"], cfg["slskd"]["api_key"])
    try:
        if a.cmd == "check":
            st = api.server_state()
            print("slskd 연결 OK:", json.dumps(st, ensure_ascii=False))
            return
        port = PortMapper(cfg["slskd"].get("listen_port", 50300))
        try:
            port.open()
        except UpnpError as e:
            print(f"⚠ 공유기 포트를 열지 못해 검색 결과가 적을 수 있음: {e}")
        if not port.existed:  # 화면이 열어 둔 포트는 닫지 않는다
            atexit.register(port.close)
        if a.cmd == "get":
            got = get_one(cfg, api, a.query, a.genre, a.auto)
        else:
            jobs = parse_batch(a.file)
            ok, fail = [], []
            for genre, q in jobs:
                try:
                    (ok if get_one(cfg, api, q, genre, a.auto) else fail).append(q)
                except ValueError as e:
                    print("  ✗", e)
                    fail.append(q)
            print(f"\n완료 {len(ok)} / 실패·건너뜀 {len(fail)}")
            for q in fail:
                print("  -", q)
            got = ok
        if got:
            write_xml(cfg)
    except SlskdError as e:
        sys.exit(f"오류: {e}")
    except ValueError as e:
        sys.exit(f"오류: {e}")


if __name__ == "__main__":
    main()
