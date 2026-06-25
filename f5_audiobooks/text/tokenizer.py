from __future__ import annotations

from dataclasses import dataclass

try:
    import regex as re

    TOKEN_RE = re.compile(
        r"[\p{L}\p{M}\p{N}]+(?:[’'\-][\p{L}\p{M}\p{N}]+)*|[^\s]",
        re.VERSION1,
    )
    WORD_RE = re.compile(
        r"[\p{L}\p{M}\p{N}]+(?:[’'\-][\p{L}\p{M}\p{N}]+)*",
        re.VERSION1,
    )
except Exception:  # pragma: no cover - only used before dependencies are installed
    import re  # type: ignore[no-redef]

    TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[’'\-][A-Za-z0-9]+)*|[^\s]")
    WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[’'\-][A-Za-z0-9]+)*")


PAUSE_CHARS = set(",;:—–-")
STOP_CHARS = set(".!?…")


@dataclass(frozen=True)
class TokenStats:
    chars: int
    bytes: int
    words: int
    punctuation: int
    speech_tokens: int


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def tokenize(text: str) -> list[str]:
    return TOKEN_RE.findall(text)


def estimate_speech_tokens(text: str) -> int:
    """Estimate spoken complexity, not LLM BPE tokens.

    F5-TTS uses character-oriented text handling internally. For audiobook chunking,
    character counts alone are too crude: punctuation and dense words affect pacing.
    This estimate gives words full weight, hard sentence stops extra weight, and
    softer pauses half weight.
    """

    tokens = tokenize(text)
    score = 0.0

    for token in tokens:
        if WORD_RE.fullmatch(token):
            score += 1.0
        elif token in STOP_CHARS:
            score += 1.0
        elif token in PAUSE_CHARS:
            score += 0.5
        else:
            score += 0.25

    # Very long UTF-8 strings with few spaces still need protection.
    score = max(score, utf8_len(text) / 7.0)
    return int(round(score))


def token_stats(text: str) -> TokenStats:
    tokens = tokenize(text)
    words = sum(1 for token in tokens if WORD_RE.fullmatch(token))
    punctuation = sum(1 for token in tokens if not WORD_RE.fullmatch(token))
    return TokenStats(
        chars=len(text),
        bytes=utf8_len(text),
        words=words,
        punctuation=punctuation,
        speech_tokens=estimate_speech_tokens(text),
    )

