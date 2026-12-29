"""받은 곡을 Rekordbox 컬렉션과 월별 플레이리스트(Genre/26.12)에 직접 추가한다.

Rekordbox 가 꺼져 있을 때만 쓴다. 쓰기 전에 DB 를 백업하고, 쓴 뒤 다시 열어 기존 내용이
그대로인지 확인한다. 다르면 백업으로 되돌린다. 곡과 플레이리스트를 더하기만 하고 지우지 않는다.
"""
from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

DB_FILES = ("master.db", "master.db-wal", "master.db-shm", "masterPlaylists6.xml")
SUPPORTED = {".mp3", ".wav", ".aiff", ".flac", ".m4a"}
KEEP_BACKUPS = 10
_BACKUP_NAME = re.compile(r"\d{8}-\d{6}")


class RekordboxError(RuntimeError):
    pass


@dataclass(frozen=True)
class Item:
    path: Path
    playlist: str


def default_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Pioneer" / "rekordbox"


def running() -> bool:
    import psutil

    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() in ("rekordbox.exe", "rekordbox"):
            return True
    return False


def _open(db_dir: Path):
    from pyrekordbox.masterdb import MasterDatabase

    return MasterDatabase(path=str(db_dir / "master.db"), db_dir=str(db_dir))


def _close(db):
    """연결까지 완전히 닫는다. close() 만으로는 파일이 잠겨 있어 백업으로 되돌릴 수 없다."""
    try:
        db.close()
    finally:
        db.engine.dispose()


# ---------- 백업 ----------
def backup(db_dir: Path, backup_root: Path) -> Path:
    dest = backup_root / time.strftime("%Y%m%d-%H%M%S")
    n = 2
    while dest.exists():
        dest = backup_root / f"{time.strftime('%Y%m%d-%H%M%S')}-{n}"
        n += 1
    dest.mkdir(parents=True)
    for name in DB_FILES:
        if (db_dir / name).exists():
            shutil.copy2(db_dir / name, dest / name)
    mine = sorted(d for d in backup_root.iterdir() if d.is_dir() and _BACKUP_NAME.match(d.name))
    for old in mine[:-KEEP_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)
    return dest


def restore(saved: Path, db_dir: Path):
    for name in DB_FILES:
        if (saved / name).exists():
            shutil.copy2(saved / name, db_dir / name)
        else:
            (db_dir / name).unlink(missing_ok=True)


# ---------- 확인 ----------
def snapshot(db) -> dict:
    """기존 내용이 그대로인지 비교할 값: 곡 경로, 큐, 플레이리스트에 든 곡."""
    cues: dict = {}
    for c in db.get_cue():
        cues.setdefault(c.ContentID, []).append((c.ID, c.InMsec, c.OutMsec, c.Kind))
    return {
        "content": {c.ID: c.FolderPath for c in db.get_content()},
        "cues": {k: sorted(v, key=str) for k, v in cues.items()},
        "playlists": {p.ID: (p.Name, p.ParentID, p.Attribute) for p in db.get_playlist()},
        "songs": {s.ID: (s.PlaylistID, s.ContentID, s.TrackNo) for s in db.get_playlist_songs()},
    }


def _kept(before: dict, after: dict) -> bool:
    if before["cues"] != after["cues"]:
        return False
    return all(after[part].get(k) == v for part in ("content", "playlists", "songs")
               for k, v in before[part].items())


# ---------- 추가 ----------
def _tags(path: Path) -> dict:
    from mutagen import File as MFile

    out = {"title": None, "artist": None, "album": None, "genre": None, "year": 0,
           "length": 0, "bitrate": 0, "rate": 0, "bits": 0}
    try:
        easy = MFile(path, easy=True)
    except Exception:
        return out
    if easy is None:
        return out
    i = easy.info
    out["length"] = int(getattr(i, "length", 0) or 0)
    out["bitrate"] = round((getattr(i, "bitrate", 0) or 0) / 1000)
    out["rate"] = int(getattr(i, "sample_rate", 0) or 0)
    out["bits"] = int(getattr(i, "bits_per_sample", 0) or getattr(i, "sample_size", 0) or 16)
    tags = easy.tags or {}

    def first(key, frame):
        try:  # WAV/AIFF 는 easy 태그가 없어 ID3 이름으로 읽는다
            v = tags.get(key) or (tags.get(frame) if frame in tags else None)
        except (KeyError, ValueError):
            v = None
        v = getattr(v, "text", v)
        v = v[0] if isinstance(v, (list, tuple)) and v else v
        return str(v).strip() or None if v else None

    out["title"], out["artist"] = first("title", "TIT2"), first("artist", "TPE1")
    out["album"], out["genre"] = first("album", "TALB"), first("genre", "TCON")
    m = re.match(r"\d{4}", first("date", "TDRC") or "")
    out["year"] = int(m.group()) if m else 0
    return out


def _named(db, getter, adder, name: str | None):
    if not name:
        return None
    found = getter(Name=name).first()
    return (found or adder(name)).ID


def _add_content(db, path: Path):
    t = _tags(path)
    artist, title = t["artist"], t["title"]
    if not title:  # 태그가 없으면 '아티스트 - 제목' 파일 이름에서
        a, sep, b = path.stem.partition(" - ")
        title, artist = (b, artist or a) if sep else (path.stem, artist)
    return db.add_content(
        path, Title=title, ArtistID=_named(db, db.get_artist, db.add_artist, artist),
        AlbumID=_named(db, db.get_album, db.add_album, t["album"]),
        GenreID=_named(db, db.get_genre, db.add_genre, t["genre"]),
        Length=t["length"], BitRate=t["bitrate"], SampleRate=t["rate"], BitDepth=t["bits"], ReleaseYear=t["year"],
        BPM=0, TrackNo=0, DiscNo=0, Rating=0, KeyID="0", ColorID="0", DJPlayCount=0, Analysed=0,
        DeliveryControl="on", SamplerTrackInfo=0, SamplerPlayOffset=0, SamplerGain=0.0, VideoAssociate="0",
        LyricStatus=0, ServiceID=0, ExtInfo="null")


def _playlist(db, name: str, folder: str):
    """folder 폴더 안의 name 플레이리스트. 없으면 폴더 맨 위에 만든다."""
    parents = [p for p in db.get_playlist(Name=folder, ParentID="root") if p.Attribute == 1]
    parent = parents[0] if parents else db.create_playlist_folder(folder)
    for p in db.get_playlist(Name=name, ParentID=parent.ID):
        if p.Attribute == 0:
            return p
    return db.create_playlist(name, parent=parent, seq=1)


def add_tracks(items: list[Item], db_dir: Path, backup_root: Path, folder: str = "Genre") -> dict:
    """곡을 컬렉션과 플레이리스트에 넣는다. 이미 있는 곡은 다시 만들지 않는다."""
    if not (db_dir / "master.db").exists():
        raise RekordboxError(f"Rekordbox 라이브러리를 찾지 못했어요: {db_dir}")
    if running():
        raise RekordboxError("Rekordbox 가 켜져 있어요.")
    saved = backup(db_dir, backup_root)
    added = linked = 0
    db = None
    try:
        db = _open(db_dir)
        before = snapshot(db)
        by_path = {(p or "").replace("\\", "/").lower(): i for i, p in before["content"].items()}
        paths = []
        for it in items:
            key = str(it.path).replace("\\", "/").lower()
            paths.append((key, it.playlist))
            if key in by_path:
                content = db.get_content(ID=by_path[key])
            else:
                content = _add_content(db, it.path)
                by_path[key] = content.ID
                added += 1
            pl = _playlist(db, it.playlist, folder)
            if not db.get_playlist_songs(PlaylistID=pl.ID, ContentID=content.ID).count():
                db.add_to_playlist(pl, content)
                linked += 1
        if added or linked:
            db.commit()
        _close(db)

        db = _open(db_dir)
        after = snapshot(db)
        have = {(p or "").replace("\\", "/").lower(): i for i, p in after["content"].items()}
        names = {i: v[0] for i, v in after["playlists"].items()}
        in_list = {(names.get(p), c) for p, c, _ in after["songs"].values()}
        if not _kept(before, after) or len(after["content"]) != len(before["content"]) + added \
                or any((name, have.get(key)) not in in_list for key, name in paths):
            raise RekordboxError("추가한 뒤 확인한 내용이 예상과 달라요.")
        _close(db)
        db = None
    except Exception as e:
        if db is not None:
            try:
                _close(db)
            except Exception:
                pass
        if running():
            raise RekordboxError(f"추가 중에 Rekordbox 가 켜졌어요. 백업: {saved}") from e
        restore(saved, db_dir)
        raise RekordboxError(f"Rekordbox 에 추가하지 못해 원래대로 되돌렸어요: {e}") from e
    return {"added": added, "linked": linked, "backup": str(saved)}
