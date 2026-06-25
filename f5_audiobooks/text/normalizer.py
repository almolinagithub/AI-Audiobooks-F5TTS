from __future__ import annotations

import re
import unicodedata


TRANSLATE_CHARS = str.maketrans(
    {
        "“": '"',
        "”": '"',
        "„": '"',
        "«": '"',
        "»": '"',
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‐": "-",
        "‑": "-",
        "‒": "-",
        "–": "—",
        "―": "—",
        "\u00a0": " ",
        "\u200b": "",
        "\ufeff": "",
    }
)

LETTER_BY_LETTER = {
    "AI",
    "API",
    "CPU",
    "DNA",
    "GPU",
    "HTML",
    "PDF",
    "UI",
    "URL",
    "USB",
    "UX",
    "VR",
}


def _looks_like_structural_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if re.match(r"^([#*•]|\d+[.)])\s+", stripped):
        return True
    if re.match(r"^([—-]\s+|[\"']).+", stripped):
        return True
    if len(stripped) < 80 and stripped.isupper() and any(ch.isalpha() for ch in stripped):
        return True
    return False


def unwrap_single_newlines(text: str) -> str:
    blocks = re.split(r"\n{2,}", text)
    cleaned_blocks: list[str] = []

    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue

        if len(lines) == 1:
            cleaned_blocks.append(lines[0])
            continue

        if any(_looks_like_structural_line(line) for line in lines):
            cleaned_blocks.append("\n".join(lines))
        else:
            cleaned_blocks.append(" ".join(lines))

    return "\n\n".join(cleaned_blocks)


def fix_spacing_after_sentence_punctuation(text: str) -> str:
    # F5-TTS docs call out that sentence punctuation should have a following space.
    pattern = re.compile(r"([.!?…])([\"')\]}]*)(?=[A-Za-zÀ-ÖØ-öø-ÿ0-9])")

    def replace(match: re.Match[str]) -> str:
        mark = match.group(1)
        if mark == "." and _looks_like_url_or_domain_dot(text, match.start(), match.end()):
            return match.group(0)
        return f"{match.group(1)}{match.group(2)} "

    return pattern.sub(replace, text)


def _looks_like_url_or_domain_dot(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 32) : start]
    after = text[end : min(len(text), end + 32)]

    if re.search(r"(https?://|www\.)\S*$", before):
        return True

    if re.search(r"[A-Za-z0-9_-]+$", before) and re.match(r"[A-Za-z0-9_-]+(?:[/?#.:_-]|$)", after):
        return True

    return False


def fix_letter_acronyms(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        word = match.group(1)
        if word in LETTER_BY_LETTER:
            return ".".join(word) + "."
        return word

    return re.sub(r"(?<![A-Za-z0-9-])([A-Z]{2,5})(?![A-Za-z0-9-])", replace, text)


def normalize_numbers_for_speech(text: str, language: str) -> str:
    try:
        from num2words import num2words
    except Exception:
        return text

    lang = {
        "en": "en",
        "it": "it",
        "es": "es",
        "fr": "fr",
        "de": "de",
        "pt": "pt",
    }.get(language, "en")

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        if len(raw) > 6:
            return raw
        try:
            return num2words(int(raw), lang=lang)
        except Exception:
            return raw

    return re.sub(r"\b\d{1,6}\b", replace, text)


def normalize_text(
    text: str,
    *,
    language: str = "en",
    normalize_numbers: bool = False,
    fix_acronyms: bool = True,
) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(TRANSLATE_CHARS)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?<=\w)-\n(?=\w)", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = unwrap_single_newlines(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = fix_spacing_after_sentence_punctuation(text)

    if fix_acronyms:
        text = fix_letter_acronyms(text)

    if normalize_numbers:
        text = normalize_numbers_for_speech(text, language)

    return text.strip()
