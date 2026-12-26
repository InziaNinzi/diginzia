"""음악 폴더 구조 백업, 월별 이동, 복원. 표준 라이브러리만 쓰므로 백업 폴더에 복사해 두고 단독으로 실행할 수 있다.

  python library_layout.py backup  <라이브러리> <백업폴더> [--dates dates.tsv]
  python library_layout.py plan    <백업폴더>
  python library_layout.py apply   <백업폴더> [--month 26.04]   # Rekordbox 가 꺼져 있어야 함
  python library_layout.py restore <백업폴더>      # 원래 폴더로 되돌림
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

AUDIO = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".wma"}
FIELDS = ["path", "month", "month_from", "size", "mtime", "ctime", "hash"]


def quick_hash(p: Path) -> str:
    """크기 + 앞뒤 256KB. 이름이 바뀌어도 같은 파일인지 알아보는 용도."""
    size = p.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with p.open("rb") as f:
        h.update(f.read(262144))
        if size > 524288:
            f.seek(-262144, 2)
            h.update(f.read())
    return h.hexdigest()


def key(p) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def load_dates(path: Path | None) -> dict[str, str]:
    """전체경로<TAB>YYYY-MM-DD (Rekordbox 에 추가한 날짜)."""
    if not path:
        return {}
    rows = (l.split("\t") for l in path.read_text(encoding="utf-8").splitlines() if "\t" in l)
    return {key(a): b.strip() for a, b in rows}


def backup(root: Path, out: Path, dates: dict[str, str]) -> list[dict]:
    if (out / "files.tsv").exists():
        raise SystemExit(f"이미 백업이 있어 덮어쓰지 않음: {out}")
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        s, added = p.stat(), dates.get(key(p))
        # 압축을 풀면 mtime 은 제작 날짜가 되므로, Rekordbox 기록이 없으면 이 PC 에 생긴 날을 쓴다
        month = added[2:4] + "." + added[5:7] if added else time.strftime("%y.%m", time.localtime(s.st_ctime))
        rows.append(dict(path=p.relative_to(root).as_posix(), month=month, month_from="rekordbox" if added else "file",
                         size=s.st_size, mtime=s.st_mtime, ctime=s.st_ctime, hash=quick_hash(p)))
    with (out / "files.tsv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, FIELDS, delimiter="\t")
        w.writeheader()
        w.writerows(rows)
    dirs = sorted(d.relative_to(root).as_posix() for d in root.rglob("*") if d.is_dir())
    (out / "info.json").write_text(json.dumps(dict(root=str(root), created=time.strftime("%Y-%m-%d %H:%M"), dirs=dirs),
                                              ensure_ascii=False, indent=1), encoding="utf-8")
    write_md(out, root, rows)
    return rows


def write_md(out: Path, root: Path, rows: list[dict]):
    by = defaultdict(list)
    for r in rows:
        by[r["path"].rpartition("/")[0] or "(맨 위)"].append(r["path"].rpartition("/")[2])
    md = [f"# 음악 폴더 구조 백업", "", f"- 위치: `{root}`", f"- 만든 때: {time.strftime('%Y-%m-%d %H:%M')}",
          f"- 파일 {len(rows)}개. 되돌리는 방법은 `복원 방법.txt`", "", "| 폴더 | 파일 수 |", "|---|---|"]
    md += [f"| {d} | {len(by[d])} |" for d in sorted(by)]
    for d in sorted(by):
        md += ["", f"## {d} ({len(by[d])})", ""] + [f"- {n}" for n in by[d]]
    (out / "폴더 구조.md").write_text("\n".join(md) + "\n", encoding="utf-8")


def read_backup(out: Path) -> tuple[Path, list[dict], dict]:
    info = json.loads((out / "info.json").read_text(encoding="utf-8"))
    with (out / "files.tsv").open(encoding="utf-8-sig", newline="") as f:
        return Path(info["root"]), list(csv.DictReader(f, delimiter="\t")), info


def make_plan(rows: list[dict]) -> list[tuple[str, str]]:
    """(원래 상대경로, 새 상대경로). 맨 위 파일과 음악이 아닌 파일은 그대로 둔다."""
    used = {r["path"].lower() for r in rows}
    moves = []
    for r in rows:
        src = Path(r["path"])
        if src.suffix.lower() not in AUDIO or len(src.parts) == 1:
            continue
        dest, i = f"{r['month']}/{src.name}", 2
        while dest.lower() in used:
            dest, i = f"{r['month']}/{src.stem} ({i}){src.suffix}", i + 1
        used.add(dest.lower())
        moves.append((r["path"], dest))
    return moves


def rekordbox_running() -> bool:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq rekordbox.exe", "/NH"], capture_output=True).stdout
    return b"rekordbox.exe" in out.lower()


def apply(out: Path, month: str | None = None) -> int:
    root, rows, _ = read_backup(out)
    # 이미 옮긴 것은 건너뛰므로 한 달씩 나눠 하거나 중단 후 이어서 할 수 있다
    moves = [(s, d) for s, d in make_plan(rows) if month in (None, d.split("/")[0])
             and not ((root / d).is_file() and not (root / s).exists())]
    size = {r["path"]: int(r["size"]) for r in rows}
    # 하나라도 백업과 다르면 시작하지 않는다
    bad = [s for s, _ in moves if not (root / s).is_file() or (root / s).stat().st_size != size[s]]
    bad += [d for _, d in moves if (root / d).exists()]
    if bad:
        raise SystemExit(f"백업 후 바뀐 파일 {len(bad)}개가 있어 중단: {bad[:5]}")
    n = 0
    with (out / "moves.jsonl").open("a", encoding="utf-8") as log:
        for s, d in moves:
            (root / d).parent.mkdir(exist_ok=True)
            log.write(json.dumps([s, d], ensure_ascii=False) + "\n")  # 옮기기 전에 기록
            log.flush()
            os.rename(root / s, root / d)  # 같은 드라이브 안 이름 변경: 내용과 날짜는 그대로
            n += 1
    for folder in sorted({(root / s).parent for s, _ in moves}, key=lambda p: -len(p.parts)):
        remove_empty(folder, root)
    return n


def remove_empty(folder: Path, root: Path):
    while folder != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def restore(out: Path) -> tuple[int, list[str]]:
    root, rows, info = read_backup(out)
    for d in info["dirs"]:
        (root / d).mkdir(parents=True, exist_ok=True)
    log = out / "moves.jsonl"
    moved = dict(json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()) if log.exists() else {}
    known = {key(root / r["path"]) for r in rows}
    index = None
    n, lost, touched = 0, [], set()
    for r in rows:
        dest = root / r["path"]
        if dest.exists():
            continue
        src = root / moved[r["path"]] if r["path"] in moved else None
        if not (src and src.is_file() and src.stat().st_size == int(r["size"])):
            if index is None:  # 이름이나 폴더가 바뀐 파일은 내용으로 찾는다
                sizes = {int(x["size"]) for x in rows}
                index = defaultdict(list)
                for p in root.rglob("*"):
                    if p.is_file() and key(p) not in known and p.stat().st_size in sizes:
                        index[quick_hash(p)].append(p)
            src = next((p for p in index.get(r["hash"], []) if p.exists()), None)
        if not src:
            lost.append(r["path"])
            continue
        os.rename(src, dest)
        touched.add(src.parent)
        n += 1
    for f in touched:
        remove_empty(f, root)
    return n, lost


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["backup", "plan", "apply", "restore"])
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--dates", type=Path)
    ap.add_argument("--month", help="이 달만 옮기기")
    a = ap.parse_args()
    if a.cmd == "backup":
        rows = backup(a.paths[0], a.paths[1], load_dates(a.dates))
        print(f"백업 {len(rows)}개 → {a.paths[1]}")
        return
    out = a.paths[0]
    if a.cmd == "plan":
        _, rows, _ = read_backup(out)
        moves = make_plan(rows)
        (out / "이동 계획.tsv").write_text("".join(f"{s}\t{d}\n" for s, d in moves), encoding="utf-8-sig")
        for m, c in sorted(Counter(d.split("/")[0] for _, d in moves).items()):
            print(m, c)
        print(f"이동 {len(moves)}개, 그대로 {len(rows) - len(moves)}개")
        return
    if rekordbox_running():
        raise SystemExit("Rekordbox 를 끄고 다시 실행하세요.")
    if a.cmd == "apply":
        print(f"이동 {apply(out, a.month)}개 완료")
    else:
        n, lost = restore(out)
        print(f"복원 {n}개, 찾지 못함 {len(lost)}개", *lost, sep="\n  ")


if __name__ == "__main__":
    main()
