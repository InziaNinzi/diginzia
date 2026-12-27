"""받은 파일 검증 → 이름 정리 → 라이브러리 폴더로 이동."""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from rapidfuzz import fuzz

from .scoring import normalize, split_path

AUDIO_EXT = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a"}
_TRACK_PREFIX = re.compile(r"^\s*(\d{1,3}\s*[-.)_]|0\d\s)\s*")  # '01 ', '12 - ', '3.' (21 Savage 는 그대로)
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# ---------- 받은 파일 찾기 ----------
def find_downloaded(downloads_dir: Path, remote_filename: str, since: float) -> Path | None:
    """slskd 는 downloads/<원격 상위폴더>/<파일명> 에 저장. 혹시 몰라 이름으로도 찾는다."""
    folder, base = split_path(remote_filename)
    direct = downloads_dir / folder / base
    if direct.exists():
        return direct
    best = None
    for p in downloads_dir.rglob("*"):
        if p.is_file() and p.name == base and p.stat().st_mtime >= since - 5:
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
    return best


# ---------- 검증 ----------
def inspect(path: Path) -> dict:
    """mutagen 으로 실제 오디오 정보와 태그 읽기."""
    from mutagen import File as MFile

    info = {"bitrate": None, "length": None, "artist": None, "title": None, "broken": False}
    try:
        m = MFile(path, easy=True)
    except Exception:
        info["broken"] = True
        return info
    if m is None:
        return info
    if getattr(m, "info", None):
        br = getattr(m.info, "bitrate", None)
        info["bitrate"] = round(br / 1000) if br else None
        info["length"] = getattr(m.info, "length", None)
    tags = m.tags or {}
    def first(k):
        v = tags.get(k)
        return v[0] if isinstance(v, list) and v else (v if isinstance(v, str) else None)
    info["artist"] = first("artist")
    info["title"] = first("title")
    return info


def verify(path: Path, query: str, expect_len: int | None, min_bitrate: int) -> list[str]:
    """문제 목록 반환 (빈 리스트면 통과)."""
    problems = []
    info = inspect(path)
    if info["broken"]:
        return ["오디오 파일로 읽을 수 없음 (손상/가짜 파일)"]
    if path.suffix.lower() == ".mp3" and info["bitrate"] and info["bitrate"] < min_bitrate - 5:
        problems.append(f"실제 비트레이트 {info['bitrate']}kbps (표시와 다름)")
    if expect_len and info["length"] and abs(info["length"] - expect_len) > 15:
        problems.append(f"길이 {info['length']:.0f}초, 검색결과는 {expect_len}초")
    if info["artist"] or info["title"]:
        tag_text = normalize(f"{info['artist'] or ''} {info['title'] or ''}")
        if fuzz.token_set_ratio(normalize(query), tag_text) < 50 and \
           fuzz.token_set_ratio(normalize(query), normalize(path.name)) < 60:
            problems.append(f"태그가 쿼리와 다름: {info['artist']} - {info['title']}")
    return problems


# ---------- 이름/이동 ----------
def clean_name(path: Path, query: str) -> str:
    info = inspect(path)
    if info["artist"] and info["title"]:
        stem = f"{info['artist']} - {info['title']}"
    else:  # 태그가 없으면 '아티스트 - 제목' 꼴인 원래 파일 이름, 그것도 아니면 검색어
        name = _TRACK_PREFIX.sub("", path.stem).strip()
        stem = name if " - " in name else query.strip()
    stem = _BAD.sub("", stem).strip(" .")
    ext = path.suffix.lower()
    return stem[:180] + (".aiff" if ext == ".aif" else ext)


def unique_path(dest: Path) -> Path:
    if not dest.exists():
        return dest
    i = 2
    while True:
        p = dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if not p.exists():
            return p
        i += 1


def trash(path: Path) -> None:
    """완전 삭제 대신 휴지통으로."""
    from send2trash import send2trash

    send2trash(str(path))


def move_to_library(src: Path, folder: Path, query: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = unique_path(folder / clean_name(src, query))
    shutil.move(str(src), dest)
    now = time.time()
    os.utime(dest, (now, now))  # 시간순 정렬에서 맨 뒤로
    # 빈 다운로드 폴더 정리
    try:
        src.parent.rmdir()
    except OSError:
        pass
    return dest
