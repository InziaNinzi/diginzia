"""라이브러리 폴더 구조를 그대로 본뜬 rekordbox.xml 생성.

Rekordbox: 환경설정 > 고급 > 데이터베이스 > rekordbox xml 에 이 파일 지정
→ 왼쪽 트리 'rekordbox xml' 에서 플레이리스트 우클릭 > 가져오기.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET

from .organize import AUDIO_EXT


def _location(p: Path) -> str:
    return "file://localhost/" + quote(p.resolve().as_posix(), safe="/:")


def _audio_files(folder: Path) -> list[Path]:
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT]
    return sorted(files, key=lambda p: p.stat().st_mtime)  # 오래된 → 최신


def build(root: Path, out: Path, history: Path | None = None) -> int:
    root = root.resolve()
    tracks: dict[Path, int] = {}

    def tid(p: Path) -> int:
        p = p.resolve()
        if p not in tracks:
            tracks[p] = len(tracks) + 1
        return tracks[p]

    def node_for(folder: Path) -> ET.Element | None:
        subs = sorted([d for d in folder.iterdir() if d.is_dir()], key=lambda d: d.name.lower())
        children = [n for n in (node_for(d) for d in subs) if n is not None]
        files = _audio_files(folder)
        if not children and not files:
            return None
        if not children:
            el = ET.Element("NODE", Name=folder.name, Type="1", KeyType="0", Entries=str(len(files)))
            for f in files:
                ET.SubElement(el, "TRACK", Key=str(tid(f)))
            return el
        el = ET.Element("NODE", Name=folder.name, Type="0", Count=str(len(children) + (1 if files else 0)))
        if files:  # 폴더 바로 아래 파일은 '(이 폴더)' 플레이리스트로
            pl = ET.SubElement(el, "NODE", Name=f"{folder.name} (이 폴더)", Type="1", KeyType="0", Entries=str(len(files)))
            for f in files:
                ET.SubElement(pl, "TRACK", Key=str(tid(f)))
        el.extend(children)
        return el

    lib_node = node_for(root)

    recent_node = None
    if history and history.exists():
        recent = []
        for line in history.read_text(encoding="utf-8").splitlines():
            try:
                p = Path(json.loads(line)["dest"])
            except (ValueError, KeyError):
                continue
            if p.exists():
                recent.append(p)
        if recent:
            recent_node = ET.Element("NODE", Name="autodig 최근", Type="1", KeyType="0", Entries=str(len(recent)))
            for p in recent:
                ET.SubElement(recent_node, "TRACK", Key=str(tid(p)))

    dj = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    ET.SubElement(dj, "PRODUCT", Name="slsk-autodig", Version="1.0", Company="")
    coll = ET.SubElement(dj, "COLLECTION", Entries=str(len(tracks)))
    for p, i in tracks.items():
        added = time.strftime("%Y-%m-%d", time.localtime(p.stat().st_mtime))
        ET.SubElement(coll, "TRACK", TrackID=str(i), Name=p.stem, Kind=p.suffix.lstrip(".").upper() + " File",
                      Size=str(p.stat().st_size), DateAdded=added, Location=_location(p))
    playlists = ET.SubElement(dj, "PLAYLISTS")
    top_children = [n for n in (recent_node, lib_node) if n is not None]
    top = ET.SubElement(playlists, "NODE", Type="0", Name="ROOT", Count=str(len(top_children)))
    top.extend(top_children)

    ET.indent(dj)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(dj).write(out, encoding="UTF-8", xml_declaration=True)
    return len(tracks)
