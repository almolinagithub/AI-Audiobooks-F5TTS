from __future__ import annotations

from dataclasses import asdict, dataclass
import re

from .tokenizer import token_stats, utf8_len


ABBREVIATIONS = {
    "en": {
        "mr.",
        "mrs.",
        "ms.",
        "dr.",
        "prof.",
        "sr.",
        "jr.",
        "st.",
        "vs.",
        "etc.",
        "e.g.",
        "i.e.",
        "a.m.",
        "p.m.",
    },
    "it": {
        "sig.",
        "sig.ra",
        "dott.",
        "prof.",
        "ecc.",
        "es.",
        "ing.",
        "avv.",
    },
    "es": {"sr.", "sra.", "dr.", "dra.", "prof.", "etc.", "ej."},
    "fr": {"m.", "mme.", "mlle.", "dr.", "prof.", "etc."},
    "de": {"dr.", "prof.", "bzw.", "z.b.", "usw."},
    "pt": {"sr.", "sra.", "dr.", "dra.", "prof.", "etc."},
}

DOT = "<DOT>"


@dataclass(frozen=True)
class ChunkOptions:
    language: str = "en"
    target_bytes: int = 520
    max_bytes: int = 780
    target_speech_tokens: int = 110
    max_speech_tokens: int = 160
    min_chars: int = 45


@dataclass(frozen=True)
class TextChunk:
    id: str
    text: str
    chars: int
    bytes: int
    words: int
    punctuation: int
    speech_tokens: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def split_paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n{2,}", text) if part.strip()]


def _protect_periods(text: str, language: str) -> str:
    abbreviations = ABBREVIATIONS.get(language, set()) | ABBREVIATIONS["en"]

    def protect_abbrev(match: re.Match[str]) -> str:
        value = match.group(0)
        if value.lower() in abbreviations:
            return value.replace(".", DOT)
        return value

    text = re.sub(r"\b(?:[A-Za-zÀ-ÖØ-öø-ÿ]\.){2,}", lambda m: m.group(0).replace(".", DOT), text)
    text = re.sub(r"\b\w+\.", protect_abbrev, text)
    text = re.sub(r"(?<=\d)\.(?=\d)", DOT, text)
    return text


def _unprotect_periods(text: str) -> str:
    return text.replace(DOT, ".")


def split_sentences(paragraph: str, language: str = "en") -> list[str]:
    protected = _protect_periods(paragraph.strip(), language)
    if not protected:
        return []

    parts: list[str] = []
    start = 0
    pattern = re.compile(r"([.!?…][\"')\]}]*)\s+")

    for match in pattern.finditer(protected):
        end = match.end()
        sentence = protected[start:end].strip()
        if sentence:
            parts.append(_unprotect_periods(sentence))
        start = end

    tail = protected[start:].strip()
    if tail:
        parts.append(_unprotect_periods(tail))

    return parts or [_unprotect_periods(protected)]


def split_long_sentence(sentence: str, max_bytes: int) -> list[str]:
    if utf8_len(sentence) <= max_bytes:
        return [sentence.strip()]

    for separator in ("; ", ": ", " — ", ", "):
        pieces = _split_by_separator(sentence, separator, max_bytes)
        if all(utf8_len(piece) <= max_bytes for piece in pieces):
            return pieces

    return _split_by_words(sentence, max_bytes)


def _split_by_separator(text: str, separator: str, max_bytes: int) -> list[str]:
    raw_parts = text.split(separator)
    if len(raw_parts) == 1:
        return [text.strip()]

    pieces: list[str] = []
    current = ""
    joiner = separator.strip()

    for index, part in enumerate(raw_parts):
        part = part.strip()
        if not part:
            continue

        if index < len(raw_parts) - 1 and joiner not in {"—"}:
            part = part + separator.strip()

        candidate = f"{current} {part}".strip() if current else part
        if current and utf8_len(candidate) > max_bytes:
            pieces.append(current.strip())
            current = part
        else:
            current = candidate

    if current:
        pieces.append(current.strip())

    return pieces


def _split_by_words(text: str, max_bytes: int) -> list[str]:
    words = text.split()
    pieces: list[str] = []
    current: list[str] = []

    for word in words:
        candidate_words = current + [word]
        candidate = " ".join(candidate_words)
        if current and utf8_len(candidate) > max_bytes:
            pieces.append(" ".join(current).strip())
            current = [word]
        else:
            current = candidate_words

    if current:
        pieces.append(" ".join(current).strip())

    return pieces


def _join_units(units: list[str]) -> str:
    text = " ".join(unit.strip() for unit in units if unit.strip())
    text = re.sub(r"\s+([,;:.!?])", r"\1", text)
    return text.strip()


def _fits(text: str, options: ChunkOptions) -> bool:
    stats = token_stats(text)
    return stats.bytes <= options.max_bytes and stats.speech_tokens <= options.max_speech_tokens


def _should_flush_before_adding(current: str, addition: str, options: ChunkOptions) -> bool:
    if not current:
        return False

    candidate = _join_units([current, addition])
    if not _fits(candidate, options):
        return True

    current_stats = token_stats(current)
    addition_stats = token_stats(addition)
    if (
        current_stats.bytes >= options.target_bytes
        or current_stats.speech_tokens >= options.target_speech_tokens
    ) and addition_stats.chars >= options.min_chars:
        return True

    return False


def build_chunks(text: str, options: ChunkOptions | None = None) -> list[TextChunk]:
    options = options or ChunkOptions()
    sentence_units: list[str] = []

    for paragraph in split_paragraphs(text):
        for sentence in split_sentences(paragraph, options.language):
            sentence_units.extend(split_long_sentence(sentence, options.max_bytes))

    chunks: list[TextChunk] = []
    current_units: list[str] = []

    def flush() -> None:
        nonlocal current_units
        joined = _join_units(current_units)
        if not joined:
            current_units = []
            return
        stats = token_stats(joined)
        chunks.append(
            TextChunk(
                id=f"{len(chunks) + 1:06d}",
                text=joined,
                chars=stats.chars,
                bytes=stats.bytes,
                words=stats.words,
                punctuation=stats.punctuation,
                speech_tokens=stats.speech_tokens,
            )
        )
        current_units = []

    for unit in sentence_units:
        unit = unit.strip()
        if not unit:
            continue

        current_text = _join_units(current_units)
        if _should_flush_before_adding(current_text, unit, options):
            flush()

        if not _fits(unit, options):
            for piece in _split_by_words(unit, options.max_bytes):
                if current_units:
                    flush()
                current_units.append(piece)
                flush()
            continue

        current_units.append(unit)

    flush()
    return chunks

