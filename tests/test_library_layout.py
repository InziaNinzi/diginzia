import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("ll", Path(__file__).parents[1] / "tools" / "library_layout.py")
ll = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ll)


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "Music"
    for rel, data in {"E/Techno/a.mp3": b"1", "E/House/a.mp3": b"22", "E/House/b.wav": b"333", "POP/desktop.ini": b"x",
                      "POP/c.flac": b"4444", "Sep.wav": b"5"}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (root / "Empty").mkdir()
    dates = {ll.key(root / p): "2025-10-18" for p in ("E/Techno/a.mp3", "E/House/a.mp3", "E/House/b.wav", "POP/c.flac")}
    ll.backup(root, tmp_path / "bk", dates)
    return root, tmp_path / "bk"


def snap(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime) if p.is_file() else None
            for p in root.rglob("*")}


def test_move_and_restore_roundtrip(lib):
    root, bk = lib
    before = snap(root)
    assert ll.apply(bk) == 4
    after = {k for k, v in snap(root).items() if v}
    assert after == {"25.10/a.mp3", "25.10/a (2).mp3", "25.10/b.wav", "25.10/c.flac", "POP/desktop.ini", "Sep.wav"}
    assert not (root / "E").exists()
    assert ll.restore(bk) == (4, [])
    assert snap(root) == before


def test_restore_finds_renamed_and_reports_lost(lib):
    root, bk = lib
    ll.apply(bk)
    (root / "New").mkdir()
    (root / "25.10/b.wav").rename(root / "New/renamed.wav")
    (root / "25.10/c.flac").unlink()
    n, lost = ll.restore(bk)
    assert n == 3 and lost == ["POP/c.flac"] and (root / "E/House/b.wav").read_bytes() == b"333"


def test_restore_after_interrupted_move(lib, monkeypatch):
    root, bk = lib
    before, real, calls = snap(root), ll.os.rename, []

    def flaky(a, b):
        calls.append(a)
        if len(calls) == 3:
            raise PermissionError("사용 중")
        real(a, b)

    monkeypatch.setattr(ll.os, "rename", flaky)
    with pytest.raises(PermissionError):
        ll.apply(bk)
    monkeypatch.setattr(ll.os, "rename", real)
    ll.restore(bk)
    assert snap(root) == before


def test_one_month_first_then_rest(lib):
    root, bk = lib
    before, tsv = snap(root), bk / "files.tsv"
    tsv.write_text(tsv.read_text(encoding="utf-8-sig").replace("POP/c.flac\t25.10", "POP/c.flac\t26.04"), encoding="utf-8-sig")
    assert ll.apply(bk, "26.04") == 1 and (root / "26.04/c.flac").exists() and (root / "E/House/b.wav").exists()
    assert ll.apply(bk) == 3 and ll.apply(bk) == 0
    ll.restore(bk)
    assert snap(root) == before


def test_refuses_when_library_changed(lib):
    root, bk = lib
    (root / "POP/c.flac").write_bytes(b"changed")
    with pytest.raises(SystemExit):
        ll.apply(bk)
    assert (root / "E/Techno/a.mp3").exists()
    with pytest.raises(SystemExit):
        ll.backup(root, bk, {})
