from __future__ import annotations

from pathlib import Path
import shutil
import subprocess


def require_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg was not found. Install it with: brew install ffmpeg")
    return ffmpeg


def _ffmpeg_concat_escape(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def write_concat_file(wav_files: list[Path], concat_file: Path) -> None:
    lines = [f"file '{_ffmpeg_concat_escape(path)}'" for path in wav_files]
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def package_audio(
    wav_files: list[Path],
    output_file: Path,
    *,
    bitrate: str = "96k",
    audio_format: str = "m4b",
) -> Path:
    if not wav_files:
        raise RuntimeError("No WAV files were provided for packaging.")

    ffmpeg = require_ffmpeg()
    output_file.parent.mkdir(parents=True, exist_ok=True)
    concat_file = output_file.with_suffix(".concat.txt")
    write_concat_file(wav_files, concat_file)

    if audio_format == "wav":
        codec_args = ["-c", "copy"]
    elif audio_format == "mp3":
        codec_args = ["-c:a", "libmp3lame", "-b:a", bitrate]
    else:
        codec_args = ["-c:a", "aac", "-b:a", bitrate]

    command = [
        ffmpeg,
        "-hide_banner",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_file),
        *codec_args,
        str(output_file),
    ]

    subprocess.run(command, check=True)
    return output_file

