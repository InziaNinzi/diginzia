import os
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from diginzia import cli, organize, rekordbox_xml, scoring


def resp(user, files, free=True, queue=0, speed=2_000_000):
    return {"username": user, "hasFreeUploadSlot": free, "queueLength": queue, "uploadSpeed": speed,
            "files": [{"filename": f, "size": s, "bitRate": br, "length": ln, "extension": "mp3"}
                      for f, s, br, ln in files]}


RESPONSES = [
    resp("a", [(r"@@x\Music\Reform (IT)\01 - Reform (IT) - Sick Bounce (Original Mix).mp3", 12_000_000, 320, 380)]),
    resp("b", [(r"@@y\dl\Reform - Sick Bounce (Someone Remix).mp3", 11_000_000, 320, 410)]),
    resp("c", [(r"@@z\Reform (IT) - Sick Bounce.mp3", 6_000_000, 192, 380)]),  # 저음질
    resp("d", [(r"@@w\techno\Reform (IT) - Sick Bounce.mp3", 12_100_000, 320, 381)], free=False, queue=30),
    resp("e", [(r"@@v\Sick Bounce\02 Sick Bounce.mp3", 12_000_000, 320, 379)]),
]


def ranked(query="Reform (IT) - Sick Bounce"):
    return scoring.rank(query, scoring.candidates_from_responses(RESPONSES), ["mp3"], 320)


def test_filters_low_bitrate():
    assert all(c.bitrate == 320 for c in ranked())


def test_filename_extension_wins():
    r = [resp("x", [(r"@@x\Reform - Sick Bounce.flac", 25_000_000, 849, 380)])]  # extension 은 "mp3"
    assert scoring.rank("Reform - Sick Bounce", scoring.candidates_from_responses(r), ["mp3"], 320) == []


def test_original_beats_remix():
    r = ranked()
    assert r[0].username in {"a", "d", "e"}
    remix = next(c for c in r if c.username == "b")
    assert remix.score < r[0].score - 20
    assert any("remix" in n for n in remix.notes)


def test_remix_query_prefers_remix():
    r = ranked("Reform - Sick Bounce Someone Remix")
    assert r[0].username == "b"


def test_confident_auto_pick():
    assert scoring.is_confident(ranked(), 80)


def test_vague_query_never_auto():
    assert not scoring.is_specific("Calabria")
    assert not scoring.is_specific("Sick Bounce")
    assert scoring.is_specific("Reform - Sick Bounce")
    assert scoring.is_specific("Enur Calabria 2007")
    assert not scoring.is_confident(ranked("Sick Bounce"), 80, "Sick Bounce")


def test_search_texts():
    assert scoring.search_texts("Reform (IT) - Sick Bounce") == ["Reform IT Sick Bounce", "Reform Sick Bounce"]
    assert scoring.search_texts("Artist - Song") == ["Artist Song"]


def test_normalize_strips_track_numbers():
    assert scoring.normalize("01 - Artist - Song.mp3") == "artist song"
    assert scoring.normalize("A1. Artist_Song.flac") == "artist song"


@pytest.fixture
def lib(tmp_path):
    for rel in ["26.11", "26.12"]:
        (tmp_path / rel).mkdir(parents=True)
    return tmp_path


def test_move_and_xml(lib, tmp_path):
    dl = tmp_path / "_dl" / "Reform (IT)"
    dl.mkdir(parents=True)
    src = dl / "01 - Reform (IT) - Sick Bounce.mp3"
    src.write_bytes(b"\x00" * 2000)  # 태그 없음 → 쿼리로 이름
    old = lib / "26.12/Old Track.mp3"
    old.write_bytes(b"\x00" * 100)
    os.utime(old, (time.time() - 1000,) * 2)

    assert organize.verify(src, "Reform (IT) - Sick Bounce", 380, 320) == ["오디오 파일로 읽을 수 없음 (손상/가짜 파일)"]
    found = organize.find_downloaded(tmp_path / "_dl", r"@@x\Reform (IT)\01 - Reform (IT) - Sick Bounce.mp3", time.time())
    assert found == src
    dest = organize.move_to_library(src, lib / "26.12", "Reform (IT) - Sick Bounce")
    assert dest.name == "Reform (IT) - Sick Bounce.mp3"
    assert not dl.exists()  # 빈 폴더 정리

    out = tmp_path / "rb.xml"
    n = rekordbox_xml.build(lib, out)
    assert n == 2
    root = ET.parse(out).getroot()
    month = next(nd for nd in root.iter("NODE") if nd.get("Name") == "26.12")
    keys = [t.get("Key") for t in month.findall("TRACK")]
    coll = {t.get("TrackID"): t.get("Name") for t in root.find("COLLECTION")}
    assert [coll[k] for k in keys] == ["Old Track", "Reform (IT) - Sick Bounce"]  # 시간순
    loc = root.find("COLLECTION/TRACK").get("Location")
    assert loc.startswith("file://localhost/") and "%20" in loc


def test_batch_one_song_per_line(tmp_path):
    f = tmp_path / "wants.txt"
    f.write_text("# 메모\nReform - Sick Bounce\n\ntechno | Artist - Song\n", encoding="utf-8")
    assert cli.parse_batch(f) == ["Reform - Sick Bounce", "Artist - Song"]


def test_untagged_name_uses_original_file_name(monkeypatch):
    monkeypatch.setattr(organize, "inspect", lambda p: {"artist": None, "title": None})
    name = lambda f: organize.clean_name(Path(f), "my query")
    assert name("01 - A - B (C Remix).wav") == "A - B (C Remix).wav"
    assert name("21 Savage - Song.MP3") == "21 Savage - Song.mp3"
    assert name("06 TAKA.mp3") == "my query.mp3"
    assert name("A - B.aif") == "A - B.aiff"
