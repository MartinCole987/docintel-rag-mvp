"""Sentence utilities used to pick *exact* quoted snippets for citations."""
from __future__ import annotations

import re

from .embeddings import tokenize

_SENT_RE = re.compile(r"\S.*?(?:(?<=[.!?])(?=\s|$)|$)")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _SENT_RE.finditer(text) if m.group().strip()]


def _overlap(terms: set[str], sentence: str) -> float:
    if not terms:
        return 0.0
    toks = set(tokenize(sentence))
    return len(terms & toks) / (len(terms) ** 0.5)


def best_snippet(question: str, text: str, max_chars: int = 320) -> str:
    """Return the span of `text` (always an exact substring) that best matches the question."""
    spans = sentence_spans(text)
    if not spans:
        return text[:max_chars].strip()
    terms = set(tokenize(question))
    scored = [(_overlap(terms, text[s:e]), i) for i, (s, e) in enumerate(spans)]
    _, best = max(scored, key=lambda t: (t[0], -t[1]))
    start, end = spans[best]
    # extend with the following sentence if it also matches and still fits
    if best + 1 < len(spans):
        nxt_s, nxt_e = spans[best + 1]
        if end - start < max_chars * 0.5 and nxt_e - start <= max_chars and _overlap(terms, text[nxt_s:nxt_e]) > 0:
            end = nxt_e
    snippet = text[start:end]
    if len(snippet) > max_chars:
        cut = snippet.rfind(" ", 0, max_chars)
        snippet = snippet[: cut if cut > max_chars // 2 else max_chars]
    return snippet.strip()
