from __future__ import annotations

import json
from pathlib import Path
import time
import urllib.request

from .languages import Language
from .progress import emit_progress, emit_warning
from .text import normalize_text


def clean_llm_translation(text: str) -> str:
    prefixes = [
        "translation:",
        "traduzione:",
        "here is the translation:",
        "ecco la traduzione:",
    ]
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").strip()
        for marker in ("text", "txt", "markdown"):
            if stripped.lower().startswith(marker):
                stripped = stripped[len(marker) :].strip()
    lower = stripped.lower()
    for prefix in prefixes:
        if lower.startswith(prefix):
            return stripped[len(prefix) :].strip()
    return stripped


def build_translation_prompt(source_language: str, target_language: str, text: str) -> str:
    return f"""
/no_think

Translate from {source_language} to {target_language}.
Return ONLY the translated text.
Preserve literary style, dialogue, paragraph intent, and punctuation rhythm.
Use natural {target_language} prose suitable for text-to-speech narration.
Do not return markdown.
Do not include code fences.
Do not include labels such as "Translation:".
Do not explain.
Do not summarize.

TEXT:
{text}
""".strip()


def ollama_generate(model: str, prompt: str, *, timeout: int = 900) -> str:
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0.2,
            "num_ctx": 8192,
        },
    }
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        "http://localhost:11434/api/generate",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    return result.get("response", "").strip()


def translate_segments(
    segments: list[dict[str, object]],
    *,
    source_language: str,
    target_language: str,
    model: str,
    sleep_seconds: float = 0.2,
) -> list[dict[str, object]]:
    translated: list[dict[str, object]] = []

    for index, segment in enumerate(segments, 1):
        text = str(segment["text"])
        prompt = build_translation_prompt(source_language, target_language, text)
        print(f"Translating segment {index}/{len(segments)}", flush=True)
        result = clean_llm_translation(ollama_generate(model, prompt))
        updated = dict(segment)
        updated["translated_text"] = result
        translated.append(updated)
        if sleep_seconds:
            time.sleep(sleep_seconds)

    return translated


def write_translated_chunks(
    project_dir: Path,
    segments: list[dict[str, object]],
    *,
    language: Language,
) -> Path:
    translation_dir = project_dir / "translations" / language.slug
    translated_dir = translation_dir / "chunks"
    translated_dir.mkdir(parents=True, exist_ok=True)

    jsonl_path = translation_dir / "segments.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for segment in segments:
            handle.write(json.dumps(segment, ensure_ascii=False) + "\n")
            chunk_id = str(segment["id"])
            text = str(segment.get("translated_text", "")).strip()
            if text:
                (translated_dir / f"{chunk_id}.txt").write_text(text, encoding="utf-8")

    manifest = {
        "language": language.name,
        "language_code": language.code,
        "language_slug": language.slug,
        "segment_count": len(segments),
        "failed_count": sum(1 for segment in segments if segment.get("translation_failed")),
    }
    (translation_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return jsonl_path


def translate_segments_for_languages(
    project_dir: Path,
    segments: list[dict[str, object]],
    *,
    source_language: str,
    target_languages: list[Language],
    model: str,
) -> list[Path]:
    outputs: list[Path] = []

    for language_index, language in enumerate(target_languages, 1):
        print(
            f"\n=== Translating to {language.name} "
            f"({language_index}/{len(target_languages)}) ===",
            flush=True,
        )
        outputs.append(
            translate_language_incremental(
                project_dir,
                segments,
                source_language=source_language,
                language=language,
                model=model,
            )
        )

    return outputs


def translate_language_incremental(
    project_dir: Path,
    segments: list[dict[str, object]],
    *,
    source_language: str,
    language: Language,
    model: str,
    sleep_seconds: float = 0.2,
) -> Path:
    translation_dir = project_dir / "translations" / language.slug
    chunks_dir = translation_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    translated: list[dict[str, object]] = []
    total = len(segments)

    for index, segment in enumerate(segments, 1):
        chunk_id = str(segment["id"])
        chunk_file = chunks_dir / f"{chunk_id}.txt"

        if chunk_file.exists() and chunk_file.read_text(encoding="utf-8").strip():
            result = chunk_file.read_text(encoding="utf-8").strip()
            updated = dict(segment)
            updated["translated_text"] = result
            updated["translation_failed"] = False
            translated.append(updated)
            print(
                f"Skipping translated segment {index}/{total} for {language.name}: {chunk_file.name}",
                flush=True,
            )
            emit_progress(
                phase="translate",
                status="skipped",
                current=index,
                total=total,
                item=chunk_file.name,
                language=language.name,
                detail="Existing translation chunk",
            )
            continue

        text = str(segment["text"])
        prompt = build_translation_prompt(source_language, language.prompt_name, text)
        print(f"Translating segment {index}/{total} to {language.name}", flush=True)
        emit_progress(
            phase="translate",
            status="started",
            current=index,
            total=total,
            item=chunk_file.name,
            language=language.name,
        )

        try:
            result = clean_llm_translation(ollama_generate(model, prompt))
            result = normalize_text(result, language=language.code, fix_acronyms=True)
            if not result:
                raise RuntimeError("The model returned an empty translation.")
            chunk_file.write_text(result, encoding="utf-8")
        except Exception as exc:
            user_detail = (
                f"Operation failed: translation. Language: {language.name}. "
                f"File/chunk: {chunk_file.name}. Reason: {exc}. "
                "Recovery: this chunk is marked failed and the job continues with the next chunk. "
                "Suggested action: make sure Ollama is running, verify the selected source language, "
                "and retry this language later."
            )
            print(
                user_detail,
                flush=True,
            )
            emit_progress(
                phase="translate",
                status="failed",
                current=index,
                total=total,
                item=chunk_file.name,
                language=language.name,
                detail=user_detail,
                extra={"suggested_action": "Start Ollama, check the model name, then rerun translation. Existing completed chunks will be skipped."},
            )
            updated = dict(segment)
            updated["translated_text"] = ""
            updated["translation_failed"] = True
            updated["failure_reason"] = str(exc)
            translated.append(updated)
            continue

        updated = dict(segment)
        updated["translated_text"] = result
        updated["translation_failed"] = False
        translated.append(updated)
        print(f"Completed segment {index}/{total} for {language.name}", flush=True)
        emit_progress(
            phase="translate",
            status="completed",
            current=index,
            total=total,
            item=chunk_file.name,
            language=language.name,
        )
        if sleep_seconds:
            time.sleep(sleep_seconds)

    failed = sum(1 for segment in translated if segment.get("translation_failed"))
    if failed:
        emit_warning(
            phase="translate",
            language=language.name,
            detail=(
                f"{failed} segment(s) failed for {language.name}. "
                "The language output was saved with the successful chunks only."
            ),
            suggested_action="Review the log, ensure Ollama is running, then rerun translation to fill missing chunks.",
        )

    return write_translated_chunks(project_dir, translated, language=language)
