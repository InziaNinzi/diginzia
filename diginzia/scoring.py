"""Soulseek 검색 결과 중 '내가 원한 그 음원'일 확률이 높은 파일을 고른다."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from rapidfuzz import fuzz

VERSION_WORDS = [
    "remix", "edit", "bootleg", "vip", "live", "acapella", "acappella",
    "instrumental", "extended", "radio", "dub", "rework", "flip", "mashup",
    "sped up", "slowed", "cover", "karaoke", "remaster", "clean", "dirty",
    "intro", "redrum", "refix",
]

AUDIO = {"mp3", "wav", "aiff", "aif", "flac", "m4a", "aac", "alac", "ogg", "opus", "wma"}

_TRACKNUM = re.compile(r"^\s*(\d{1,3}|[a-d]\d)\s*[-._)\s]\s*", re.I)
_NONWORD = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    text = text.lower().replace("_", " ")
    text = re.sub(r"\.(mp3|flac|wav|aiff?|m4a|ogg)$", "", text)
    text = _TRACKNUM.sub("", text)
    text = text.replace("&", " and ").replace(" feat. ", " ft ").replace(" feat ", " ft ")
    text = _NONWORD.sub(" ", text)
    return _SPACES.sub(" ", text).strip()


def search_texts(query: str) -> list[str]:
    """Soulseek 은 단어를 그대로 매칭하고 '-단어' 는 제외 연산자 → 구두점 제거.
    아포스트로피도 띄어쓰기로 바꾼다 (Don't 보다 Don t 가 결과가 많다).
    결과가 없을 때를 위해 괄호 내용을 뺀 느슨한 검색어도 함께 반환."""
    def clean(t: str) -> str:
        t = re.sub(r"[^\w\s]+", " ", t, flags=re.UNICODE)
        return _SPACES.sub(" ", t).strip()
    full = clean(query)
    loose = clean(re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", query))
    return [full] + ([loose] if loose and loose != full else [])


def version_words(norm: str) -> set[str]:
    return {w for w in VERSION_WORDS if re.search(rf"\b{re.escape(w)}\b", norm)}


def split_path(remote: str) -> tuple[str, str]:
    """Soulseek 경로(백슬래시)를 (상위 폴더명, 파일명)으로."""
    parts = re.split(r"[\\/]", remote)
    return (parts[-2] if len(parts) > 1 else ""), parts[-1]


@dataclass
class Candidate:
    username: str
    filename: str            # 원격 전체 경로
    size: int
    bitrate: int | None
    length: int | None       # 초
    extension: str
    free_slot: bool
    queue: int
    speed: int
    score: float = 0.0
    name_score: float = 0.0
    tier: int = 0            # 0 조건에 맞음, 1 음질이 낮거나 모름, 2 다른 형식
    notes: list[str] = field(default_factory=list)

    @property
    def basename(self) -> str:
        return split_path(self.filename)[1]


def candidates_from_responses(responses: list[dict]) -> list[Candidate]:
    out = []
    for r in responses:
        for f in r.get("files", []):
            if f.get("isLocked"):
                continue
            name = f.get("filename", "")
            # 상대가 알려주는 extension 은 틀릴 때가 있어 (.flac 을 mp3 라고) 파일 이름을 먼저 본다
            m = re.search(r"\.(\w{2,5})$", name)
            ext = (m.group(1) if m else f.get("extension") or "").lower().lstrip(".")
            out.append(Candidate(
                username=r.get("username", ""),
                filename=name,
                size=int(f.get("size") or 0),
                bitrate=f.get("bitRate"),
                length=f.get("length"),
                extension=ext,
                free_slot=bool(r.get("hasFreeUploadSlot")),
                queue=int(r.get("queueLength") or 0),
                speed=int(r.get("uploadSpeed") or 0),
            ))
    return out


def passes_filter(c: Candidate, extensions: list[str], min_bitrate: int) -> bool:
    if c.extension not in extensions:
        return False
    if c.size < 1_000_000:
        return False
    if c.extension == "mp3":
        # 비트레이트 정보가 없는 mp3 는 320 인지 알 수 없으니 제외
        return c.bitrate is not None and c.bitrate >= min_bitrate
    return True  # 무손실 포맷은 비트레이트 조건 없음


def rank(query: str, cands: list[Candidate], extensions: list[str], min_bitrate: int) -> list[Candidate]:
    """자동 선택용: 조건(확장자, 비트레이트)에 맞는 파일만."""
    return _score(query, [c for c in cands if passes_filter(c, extensions, min_bitrate)])


def rank_all(query: str, cands: list[Candidate], extensions: list[str], min_bitrate: int) -> list[Candidate]:
    """화면에서 고르기용: 음원은 모두 남기고 조건에 맞는 것, 음질이 낮은 것, 다른 형식 순서로."""
    pool = _score(query, [c for c in cands if c.extension in AUDIO and c.size >= 500_000])
    for c in pool:
        c.tier = 2 if c.extension not in extensions else 0 if passes_filter(c, extensions, min_bitrate) else 1
    pool.sort(key=lambda c: c.tier)  # 같은 단계 안에서는 점수 순서가 유지된다
    return pool


def _score(query: str, pool: list[Candidate]) -> list[Candidate]:
    q = normalize(query)
    q_versions = version_words(q)
    if not pool:
        return []

    for c in pool:
        folder, base = split_path(c.filename)
        nb = normalize(base)
        s_file = fuzz.token_set_ratio(q, nb)
        # 파일명이 "01 - Title.mp3" 처럼 아티스트가 폴더에만 있는 경우 대비
        s_both = fuzz.token_set_ratio(q, normalize(folder) + " " + nb)
        c.name_score = max(s_file, s_both - 5)
        c.score = c.name_score * 0.75
        f_versions = version_words(nb)
        extra = f_versions - q_versions
        missing = q_versions - f_versions
        if extra:
            c.score -= 25
            c.notes.append("다른 버전? " + ",".join(sorted(extra)))
        if missing:
            c.score -= 20
            c.notes.append("빠진 버전어 " + ",".join(sorted(missing)))

    # 이름이 잘 맞는 후보들의 길이 중앙값 = 대다수가 가진 '정답 버전' 길이
    good = [c.length for c in pool if c.length and c.name_score >= 80 and not (version_words(normalize(c.basename)) - q_versions)]
    median = statistics.median(good) if len(good) >= 2 else None
    for c in pool:
        if median and c.length:
            diff = abs(c.length - median)
            if diff <= 10:
                c.score += 15
            elif diff >= 30:
                c.score -= 15
                c.notes.append(f"길이 {diff:.0f}초 차이")
        else:
            c.score += 5
        c.score += 5 if c.free_slot else 0
        c.score += 3 if c.queue == 0 else (1 if c.queue < 5 else -3)
        c.score += 2 if c.speed > 1_000_000 else 0
        c.score = max(0.0, min(100.0, c.score))

    pool.sort(key=lambda c: (c.score, c.speed), reverse=True)
    return pool


def is_specific(query: str) -> bool:
    """'Artist - Title' 처럼 아티스트와 제목이 다 있거나 단어가 3개 이상이어야 자동 선택 대상.
    'Calabria' 처럼 한 단어면 그 단어가 들어간 모든 파일이 100점이 돼 버린다."""
    words = normalize(query).split()
    has_artist = bool(re.search(r"\s[-–]\s", query))
    return len(words) >= 3 or (has_artist and len(words) >= 2)


def is_confident(ranked: list[Candidate], threshold: float, query: str | None = None) -> bool:
    if query is not None and not is_specific(query):
        return False
    return bool(ranked) and ranked[0].score >= threshold and not ranked[0].notes
