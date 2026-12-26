import os
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from autodig import organize, rekordbox_xml, scoring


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
    for rel in ["ELECTRONIC/Techno", "ELECTRONIC/House Disco Moombathon Bigroom", "HIP HOP", "KPOP"]:
        (tmp_path / rel).mkdir(parents=True)
    return tmp_path


def test_resolve_genre(lib):
    assert organize.resolve_genre("techno", lib, {}) == lib / "ELECTRONIC/Techno"
    assert organize.resolve_genre("house", lib, {}) == lib / "ELECTRONIC/House Disco Moombathon Bigroom"
    assert organize.resolve_genre("hiphop", lib, {"hiphop": "HIP HOP"}) == lib / "HIP HOP"
    with pytest.raises(ValueError):
        organize.resolve_genre("classical", lib, {})


def test_move_and_xml(lib, tmp_path):
    dl = tmp_path / "_dl" / "Reform (IT)"
    dl.mkdir(parents=True)
    src = dl / "01 - Reform (IT) - Sick Bounce.mp3"
    src.write_bytes(b"\x00" * 2000)  # 태그 없음 → 쿼리로 이름
    old = lib / "ELECTRONIC/Techno/Old Track.mp3"
    old.write_bytes(b"\x00" * 100)
    os.utime(old, (time.time() - 1000,) * 2)

    assert organize.verify(src, "Reform (IT) - Sick Bounce", 380, 320) == ["오디오 파일로 읽을 수 없음 (손상/가짜 파일)"]
    found = organize.find_downloaded(tmp_path / "_dl", r"@@x\Reform (IT)\01 - Reform (IT) - Sick Bounce.mp3", time.time())
    assert found == src
    dest = organize.move_to_library(src, lib / "ELECTRONIC/Techno", "Reform (IT) - Sick Bounce")
    assert dest.name == "Reform (IT) - Sick Bounce.mp3"
    assert not dl.exists()  # 빈 폴더 정리

    out = tmp_path / "rb.xml"
    n = rekordbox_xml.build(lib, out)
    assert n == 2
    root = ET.parse(out).getroot()
    techno = next(nd for nd in root.iter("NODE") if nd.get("Name") == "Techno")
    keys = [t.get("Key") for t in techno.findall("TRACK")]
    coll = {t.get("TrackID"): t.get("Name") for t in root.find("COLLECTION")}
    assert [coll[k] for k in keys] == ["Old Track", "Reform (IT) - Sick Bounce"]  # 시간순
    loc = root.find("COLLECTION/TRACK").get("Location")
    assert loc.startswith("file://localhost/") and "%20" in loc
