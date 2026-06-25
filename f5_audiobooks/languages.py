from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Language:
    code: str
    name: str

    @property
    def slug(self) -> str:
        return language_slug(self.name)

    @property
    def prompt_name(self) -> str:
        return self.name


LANGUAGES: tuple[Language, ...] = (
    Language("en", "English"),
    Language("it", "Italian"),
    Language("es", "Spanish"),
    Language("fr", "French"),
    Language("de", "German"),
    Language("pt", "Portuguese"),
    Language("nl", "Dutch"),
    Language("pl", "Polish"),
    Language("ro", "Romanian"),
    Language("ru", "Russian"),
    Language("uk", "Ukrainian"),
    Language("tr", "Turkish"),
    Language("ar", "Arabic"),
    Language("hi", "Hindi"),
    Language("ja", "Japanese"),
    Language("ko", "Korean"),
    Language("zh", "Chinese"),
)


ALIASES = {
    "br": "pt",
    "brazilian": "pt",
    "brazilian portuguese": "pt",
    "cn": "zh",
    "mandarin": "zh",
    "chinese mandarin": "zh",
    "jp": "ja",
    "kr": "ko",
}


def language_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
    return slug or "language"


def list_languages() -> str:
    lines = []
    for index, language in enumerate(LANGUAGES, 1):
        lines.append(f"{index:2d}. {language.name} ({language.code})")
    return "\n".join(lines)


def resolve_language(value: str) -> Language:
    raw = value.strip()
    if not raw:
        raise ValueError("Empty language value.")

    if raw.isdigit():
        index = int(raw)
        if 1 <= index <= len(LANGUAGES):
            return LANGUAGES[index - 1]
        raise ValueError(f"Language number out of range: {raw}")

    key = raw.lower()
    key = ALIASES.get(key, key)

    for language in LANGUAGES:
        if key in {language.code.lower(), language.name.lower(), language.slug}:
            return language

    # Accept arbitrary language names too, so users can target languages not in
    # the quick menu while still getting a stable output folder.
    if re.fullmatch(r"[a-zA-Z][a-zA-Z ._-]{1,40}", raw):
        code = language_slug(raw)[:12]
        return Language(code=code, name=raw.title())

    raise ValueError(f"Unknown language: {value!r}")


def dedupe_languages(values: list[str]) -> list[Language]:
    seen: set[str] = set()
    languages: list[Language] = []

    for value in values:
        for part in value.split(","):
            part = part.strip()
            if not part:
                continue
            language = resolve_language(part)
            key = language.slug
            if key in seen:
                continue
            seen.add(key)
            languages.append(language)

    return languages


def ask_target_languages() -> list[Language]:
    print("\nAvailable output languages:")
    print(list_languages())

    while True:
        raw_count = input("\nHow many output languages do you want to produce? ").strip()
        try:
            count = int(raw_count)
        except ValueError:
            print("Please enter a number.")
            continue
        if count <= 0:
            print("Please choose at least one language.")
            continue
        break

    selected: list[Language] = []
    seen: set[str] = set()

    while len(selected) < count:
        raw = input(f"Language {len(selected) + 1}/{count} — enter number, code, or name: ").strip()
        try:
            language = resolve_language(raw)
        except ValueError as exc:
            print(exc)
            continue

        if language.slug in seen:
            print(f"{language.name} is already selected.")
            continue

        selected.append(language)
        seen.add(language.slug)

    print("\nSelected output languages:")
    for language in selected:
        print(f"- {language.name} ({language.code})")

    return selected

