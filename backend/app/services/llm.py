"""Answer generation: OpenAI / Gemini when configured, otherwise a local extractive 'mock LLM'."""
from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from ..config import get_settings
from .chunking import estimate_tokens
from .embeddings import tokenize
from .snippets import _overlap, sentence_spans

settings = get_settings()

SYSTEM_PROMPT = (
    "You are a precise document assistant. Answer the user's question using ONLY the numbered "
    "context passages provided. Cite the passages you rely on with bracketed numbers like [1] or "
    "[2][3] immediately after the claims they support. If the passages do not contain the answer, "
    "say so plainly instead of guessing. Be concise and use short paragraphs or bullet lists."
)


@dataclass
class Context:
    index: int
    document_name: str
    page: int | None
    section: str | None
    text: str
    score: float


@dataclass
class LLMResult:
    text: str
    tokens: int
    provider: str  # provider that actually produced the answer
    note: str | None = None


def _context_block(contexts: list[Context]) -> str:
    parts = []
    for c in contexts:
        loc = f"page {c.page}" if c.page else (f"section '{c.section}'" if c.section else "")
        header = f"[{c.index}] Document: {c.document_name}" + (f", {loc}" if loc else "")
        parts.append(f"{header}\n{c.text}")
    return "\n\n".join(parts)


def _messages(question: str, contexts: list[Context], history: list[dict]) -> list[dict]:
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}]
    msgs.extend(history[-6:])
    msgs.append(
        {
            "role": "user",
            "content": f"Context passages:\n\n{_context_block(contexts)}\n\nQuestion: {question}",
        }
    )
    return msgs


def generate_answer(question: str, contexts: list[Context], history: list[dict]) -> LLMResult:
    provider = settings.resolved_llm_provider
    try:
        if provider == "openai":
            return _openai(question, contexts, history)
        if provider == "gemini":
            return _gemini(question, contexts, history)
    except Exception as exc:  # noqa: BLE001 - never fail the chat because the LLM is down
        res = mock_answer(question, contexts)
        res.note = f"{provider} request failed ({str(exc)[:160]}); answered with the local extractive fallback."
        return res
    return mock_answer(question, contexts)


# ---- real providers ------------------------------------------------------------------
def _openai(question: str, contexts: list[Context], history: list[dict]) -> LLMResult:
    r = httpx.post(
        f"{settings.openai_base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {settings.openai_api_key}"},
        json={
            "model": settings.openai_chat_model,
            "messages": _messages(question, contexts, history),
            "temperature": 0.2,
        },
        timeout=90,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    text = data["choices"][0]["message"]["content"] or ""
    tokens = (data.get("usage") or {}).get("total_tokens") or estimate_tokens(text)
    return LLMResult(text.strip(), int(tokens), "openai")


def _gemini(question: str, contexts: list[Context], history: list[dict]) -> LLMResult:
    contents = []
    for m in history[-6:]:
        contents.append(
            {"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
        )
    contents.append(
        {
            "role": "user",
            "parts": [
                {"text": f"Context passages:\n\n{_context_block(contexts)}\n\nQuestion: {question}"}
            ],
        }
    )
    r = httpx.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_chat_model}:generateContent",
        headers={"x-goog-api-key": settings.gemini_api_key},
        json={
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.2},
        },
        timeout=90,
    )
    if r.status_code >= 300:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    parts = data["candidates"][0]["content"]["parts"]
    text = "".join(p.get("text", "") for p in parts)
    tokens = (data.get("usageMetadata") or {}).get("totalTokenCount") or estimate_tokens(text)
    return LLMResult(text.strip(), int(tokens), "gemini")


# ---- mock / local extractive LLM -------------------------------------------------------
_GREETING = re.compile(r"^\s*(hi|hello|hey|yo|good (morning|afternoon|evening)|thanks|thank you)\b", re.I)


def is_greeting(text: str) -> bool:
    return bool(_GREETING.match(text)) and len(text.split()) <= 6


def mock_answer(question: str, contexts: list[Context]) -> LLMResult:
    """Extractive answer: the most relevant sentences from the retrieved passages, cited."""
    terms = set(tokenize(question))
    candidates: list[tuple[float, int, int, str]] = []  # (score, ctx rank, pos, sentence)
    for rank, c in enumerate(contexts):
        for pos, (s, e) in enumerate(sentence_spans(c.text)):
            sent = c.text[s:e].strip()
            if len(sent) < 25:
                continue
            ov = _overlap(terms, sent)
            candidates.append((ov + c.score * 0.5 - rank * 0.02, rank, pos, sent))

    chosen: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    per_ctx: dict[int, int] = {}
    ranked = sorted(candidates, key=lambda t: -t[0])
    best = ranked[0][0] if ranked else 0.0
    for score, rank, pos, sent in ranked:
        if len(chosen) >= 4:
            break
        if sent in seen or per_ctx.get(rank, 0) >= 2:
            continue
        if chosen and score < max(0.25, best * 0.6):  # keep only clearly relevant sentences
            continue
        seen.add(sent)
        per_ctx[rank] = per_ctx.get(rank, 0) + 1
        chosen.append((rank, pos, sent))
    chosen.sort(key=lambda t: (t[0], t[1]))

    if not chosen:
        text = "I found related passages but none that clearly answer the question."
    else:
        lines = [f"- {sent} [{contexts[rank].index}]" for rank, _, sent in chosen]
        text = "Here is what your documents say about this:\n\n" + "\n".join(lines)
    prompt_tokens = estimate_tokens(question + _context_block(contexts))
    return LLMResult(text, prompt_tokens + estimate_tokens(text), "mock")
