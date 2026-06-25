from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from typing import Iterable

from .audio import package_audio
from .languages import language_slug, resolve_language
from .progress import emit_progress
from .text import ChunkOptions, build_chunks, normalize_text
from .tts import F5Engine
from .tts.f5_engine import F5Settings


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROJECTS_DIR = PROJECT_ROOT / "projects"
DEFAULT_OUTPUTS_DIR = PROJECT_ROOT / "outputs"


@dataclass(frozen=True)
class PlanSettings:
    language: str = "en"
    target_bytes: int = 520
    max_bytes: int = 780
    target_speech_tokens: int = 110
    max_speech_tokens: int = 160
    min_chars: int = 45
    normalize_numbers: bool = False
    fix_acronyms: bool = True


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")
    return cleaned or "book"


def default_project_dir(input_path: Path) -> Path:
    return DEFAULT_PROJECTS_DIR / safe_name(input_path.stem)


def write_jsonl(path: Path, rows: Iterable[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, object]]:
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def create_plan(input_path: Path, project_dir: Path | None, settings: PlanSettings) -> Path:
    input_path = input_path.resolve()
    project_dir = (project_dir or default_project_dir(input_path)).resolve()
    chunks_dir = project_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    raw_text = input_path.read_text(encoding="utf-8", errors="ignore")
    clean_text = normalize_text(
        raw_text,
        language=settings.language,
        normalize_numbers=settings.normalize_numbers,
        fix_acronyms=settings.fix_acronyms,
    )

    options = ChunkOptions(
        language=settings.language,
        target_bytes=settings.target_bytes,
        max_bytes=settings.max_bytes,
        target_speech_tokens=settings.target_speech_tokens,
        max_speech_tokens=settings.max_speech_tokens,
        min_chars=settings.min_chars,
    )
    chunks = build_chunks(clean_text, options)

    (project_dir / "clean_text.txt").write_text(clean_text, encoding="utf-8")

    rows = []
    for chunk in chunks:
        row = chunk.to_dict()
        rows.append(row)
        (chunks_dir / f"{chunk.id}.txt").write_text(chunk.text, encoding="utf-8")

    write_jsonl(project_dir / "segments.jsonl", rows)

    manifest = {
        "input": str(input_path),
        "project": str(project_dir),
        "settings": asdict(settings),
        "chunk_count": len(chunks),
        "total_chars": sum(chunk.chars for chunk in chunks),
        "total_bytes": sum(chunk.bytes for chunk in chunks),
        "total_words": sum(chunk.words for chunk in chunks),
    }
    (project_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    emit_progress(
        phase="plan",
        status="completed",
        current=1,
        total=1,
        item=project_dir.name,
        detail=f"Created {len(chunks)} chunks",
    )

    return project_dir


def resolve_translation_dir(project_dir: Path, translation: str | None) -> Path:
    translations_dir = project_dir / "translations"
    if not translations_dir.exists():
        raise FileNotFoundError(f"No translations directory found: {translations_dir}")

    if translation:
        candidate_slugs = [language_slug(translation)]
        try:
            candidate_slugs.append(resolve_language(translation).slug)
        except ValueError:
            pass

        for slug in dict.fromkeys(candidate_slugs):
            path = translations_dir / slug
            if path.exists():
                return path

        candidates = [child.name for child in sorted(translations_dir.iterdir()) if child.is_dir()]
        raise FileNotFoundError(
            f"Translation {translation!r} was not found. "
            f"Available translations: {', '.join(candidates) or 'none'}"
        )

    candidates = [child for child in sorted(translations_dir.iterdir()) if child.is_dir()]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise FileNotFoundError(f"No translations found in {translations_dir}")
    raise RuntimeError(
        "Multiple translations exist. Choose one with --translation. "
        f"Available: {', '.join(child.name for child in candidates)}"
    )


def load_segments(
    project_dir: Path,
    *,
    use_translated: bool = False,
    translation: str | None = None,
) -> list[dict[str, object]]:
    if use_translated or translation:
        path = resolve_translation_dir(project_dir, translation) / "segments.jsonl"
    else:
        path = project_dir / "segments.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"Missing segment plan: {path}")
    return read_jsonl(path)


def synthesize_project(
    project_dir: Path,
    *,
    ref_audio: Path,
    ref_text: str,
    settings: F5Settings,
    use_translated: bool = False,
    translation: str | None = None,
    force: bool = False,
) -> list[Path]:
    segments = load_segments(project_dir, use_translated=use_translated, translation=translation)
    if use_translated or translation:
        translation_dir = resolve_translation_dir(project_dir, translation)
        wav_dir = project_dir / "wav_translations" / translation_dir.name
    else:
        wav_dir = project_dir / "wav"
    wav_dir.mkdir(parents=True, exist_ok=True)

    engine = F5Engine(settings)
    generated: list[Path] = []

    for index, segment in enumerate(segments, 1):
        chunk_id = str(segment["id"])
        text_key = "translated_text" if (use_translated or translation) else "text"
        text = str(segment[text_key]).strip()
        output_wav = wav_dir / f"{chunk_id}.wav"

        if output_wav.exists() and not force:
            print(f"Skipping existing {output_wav.name} ({index}/{len(segments)})", flush=True)
            emit_progress(
                phase="synth",
                status="skipped",
                current=index,
                total=len(segments),
                item=output_wav.name,
                detail="WAV already exists",
            )
            generated.append(output_wav)
            continue

        print(f"Synthesizing {output_wav.name} ({index}/{len(segments)})", flush=True)
        emit_progress(
            phase="synth",
            status="started",
            current=index,
            total=len(segments),
            item=output_wav.name,
        )
        try:
            engine.synthesize(
                text=text,
                ref_audio=ref_audio,
                ref_text=ref_text,
                output_wav=output_wav,
            )
        except Exception as exc:
            print(f"Failed {output_wav.name} ({index}/{len(segments)}): {exc}", flush=True)
            emit_progress(
                phase="synth",
                status="failed",
                current=index,
                total=len(segments),
                item=output_wav.name,
                detail=str(exc),
            )
            raise
        print(f"Completed {output_wav.name} ({index}/{len(segments)})", flush=True)
        emit_progress(
            phase="synth",
            status="completed",
            current=index,
            total=len(segments),
            item=output_wav.name,
        )
        generated.append(output_wav)

    return generated


def package_project(
    project_dir: Path,
    *,
    output_dir: Path | None = None,
    audio_format: str = "m4b",
    bitrate: str = "96k",
    use_translated: bool = False,
    translation: str | None = None,
) -> Path:
    output_suffix = ""
    if use_translated or translation:
        translation_dir = resolve_translation_dir(project_dir, translation)
        wav_dir = project_dir / "wav_translations" / translation_dir.name
        output_suffix = f"_{translation_dir.name}"
    else:
        wav_dir = project_dir / "wav"
    wav_files = sorted(wav_dir.glob("*.wav"))
    if not wav_files:
        raise RuntimeError(f"No WAV files found in {wav_dir}")

    output_dir = output_dir or DEFAULT_OUTPUTS_DIR
    output_name = f"{project_dir.name}{output_suffix}.{audio_format}"
    emit_progress(
        phase="package",
        status="started",
        current=0,
        total=len(wav_files),
        item=output_name,
        detail=f"Packaging {len(wav_files)} WAV files",
    )
    output = package_audio(
        wav_files,
        output_dir / output_name,
        bitrate=bitrate,
        audio_format=audio_format,
    )
    emit_progress(
        phase="package",
        status="completed",
        current=len(wav_files),
        total=len(wav_files),
        item=output.name,
        detail=str(output),
    )
    return output
