"""Overlapping, boundary-aware text chunking that preserves page/section metadata."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .parsing import TextUnit

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_Piece = tuple[str, str]  # (text, separator that follows it when joined)


@dataclass
class ChunkData:
    text: str
    page: int | None
    section: str | None
    chunk_index: int  # 1-based, document-wide


def estimate_tokens(text: str) -> int:
    return max(1, round(len(text) / 4))


def _looks_like_heading(line: str) -> bool:
    return len(line) <= 60 and len(line.split()) <= 10 and not re.search(r"[.!?:;,]$", line)


def _pieces(text: str, size: int) -> list[_Piece]:
    out: list[_Piece] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        if _looks_like_heading(line):
            out.append((line, "\n"))  # keep headings on their own line
            continue
        for sent in _SENTENCE_SPLIT.split(line):
            sent = sent.strip()
            while len(sent) > size:  # hard-wrap pathological long runs
                cut = sent.rfind(" ", 0, size)
                cut = cut if cut > size // 2 else size
                out.append((sent[:cut].strip(), " "))
                sent = sent[cut:].strip()
            if sent:
                out.append((sent, " "))
    return out


def _join(pieces: list[_Piece]) -> str:
    return "".join(t + s for t, s in pieces[:-1]) + pieces[-1][0] if pieces else ""


def _length(pieces: list[_Piece]) -> int:
    return sum(len(t) + 1 for t, _ in pieces)


def chunk_unit(text: str, size: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    cur: list[_Piece] = []
    for piece in _pieces(text, size):
        if cur and _length(cur) + len(piece[0]) > size:
            chunks.append(_join(cur))
            carry: list[_Piece] = []
            carry_len = 0
            for prev in reversed(cur):  # trailing pieces become the overlap
                if carry_len + len(prev[0]) > overlap:
                    break
                carry.insert(0, prev)
                carry_len += len(prev[0]) + 1
            cur = carry
        cur.append(piece)
    if cur:
        tail = _join(cur)
        if not chunks or tail not in chunks[-1]:  # skip tails fully contained in the previous chunk
            chunks.append(tail)
    return chunks


def chunk_document(units: list[TextUnit], size: int = 900, overlap: int = 150) -> list[ChunkData]:
    overlap = min(overlap, size // 2)
    result: list[ChunkData] = []
    for unit in units:
        for text in chunk_unit(unit.text, size, overlap):
            result.append(ChunkData(text, unit.page, unit.section, len(result) + 1))
    return result
