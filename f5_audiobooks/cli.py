from __future__ import annotations

import argparse
from pathlib import Path

from .pipeline import (
    PlanSettings,
    create_plan,
    load_segments,
    package_project,
    synthesize_project,
)
from .languages import ask_target_languages, dedupe_languages
from .translate import translate_segments_for_languages
from .tts.f5_engine import F5Settings


def _read_ref_text(args: argparse.Namespace) -> str:
    if args.ref_text_file:
        return Path(args.ref_text_file).read_text(encoding="utf-8").strip()
    if args.ref_text:
        return args.ref_text.strip()
    raise SystemExit("Provide --ref-text or --ref-text-file. F5-TTS works best with the exact reference transcript.")


def add_plan_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", required=True, type=Path, help="Input .txt book")
    parser.add_argument("--project", type=Path, help="Project output directory")
    parser.add_argument("--language", default="en", help="Parser language hint, e.g. en, it, es, fr")
    parser.add_argument("--target-bytes", type=int, default=520)
    parser.add_argument("--max-bytes", type=int, default=780)
    parser.add_argument("--target-speech-tokens", type=int, default=110)
    parser.add_argument("--max-speech-tokens", type=int, default=160)
    parser.add_argument("--min-chars", type=int, default=45)
    parser.add_argument("--normalize-numbers", action="store_true")
    parser.add_argument("--no-fix-acronyms", action="store_true")


def plan_settings_from_args(args: argparse.Namespace) -> PlanSettings:
    return PlanSettings(
        language=args.language,
        target_bytes=args.target_bytes,
        max_bytes=args.max_bytes,
        target_speech_tokens=args.target_speech_tokens,
        max_speech_tokens=args.max_speech_tokens,
        min_chars=args.min_chars,
        normalize_numbers=args.normalize_numbers,
        fix_acronyms=not args.no_fix_acronyms,
    )


def add_tts_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--ref-audio", required=True, type=Path)
    parser.add_argument("--ref-text")
    parser.add_argument("--ref-text-file", type=Path)
    parser.add_argument("--model", default="F5TTS_v1_Base")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--nfe-step", type=int, default=32)
    parser.add_argument("--cfg-strength", type=float, default=2.0)
    parser.add_argument("--cross-fade-duration", type=float, default=0.15)
    parser.add_argument("--remove-silence", action="store_true")
    parser.add_argument("--device", default="")
    parser.add_argument("--use-translated", action="store_true")
    parser.add_argument(
        "--translation",
        help="Translated language to synthesize, e.g. it, Italian, spanish. Implies --use-translated.",
    )
    parser.add_argument("--force", action="store_true")


def tts_settings_from_args(args: argparse.Namespace) -> F5Settings:
    return F5Settings(
        model=args.model,
        speed=args.speed,
        nfe_step=args.nfe_step,
        cfg_strength=args.cfg_strength,
        cross_fade_duration=args.cross_fade_duration,
        remove_silence=args.remove_silence,
        device=args.device or None,
    )


def cmd_plan(args: argparse.Namespace) -> None:
    project = create_plan(args.input, args.project, plan_settings_from_args(args))
    print(f"Plan created: {project}")


def cmd_synth(args: argparse.Namespace) -> None:
    wavs = synthesize_project(
        args.project,
        ref_audio=args.ref_audio,
        ref_text=_read_ref_text(args),
        settings=tts_settings_from_args(args),
        use_translated=args.use_translated or bool(args.translation),
        translation=args.translation,
        force=args.force,
    )
    print(f"Generated/verified {len(wavs)} WAV files.")


def cmd_package(args: argparse.Namespace) -> None:
    output = package_project(
        args.project,
        output_dir=args.output_dir,
        audio_format=args.format,
        bitrate=args.bitrate,
        use_translated=args.use_translated or bool(args.translation),
        translation=args.translation,
    )
    print(f"Packaged audiobook: {output}")


def cmd_run(args: argparse.Namespace) -> None:
    project = create_plan(args.input, args.project, plan_settings_from_args(args))
    synthesize_project(
        project,
        ref_audio=args.ref_audio,
        ref_text=_read_ref_text(args),
        settings=tts_settings_from_args(args),
        use_translated=False,
        force=args.force,
    )
    output = package_project(project, audio_format=args.format, bitrate=args.bitrate)
    print(f"Done: {output}")


def cmd_translate(args: argparse.Namespace) -> None:
    segments = load_segments(args.project)
    raw_targets = [*args.target_language, *args.target_languages]
    target_languages = dedupe_languages(raw_targets) if raw_targets else ask_target_languages()

    outputs = translate_segments_for_languages(
        args.project,
        segments,
        source_language=args.source_language,
        target_languages=target_languages,
        model=args.model,
    )

    print("\nTranslated outputs written:")
    for output in outputs:
        print(f"- {output}")


def cmd_gui(args: argparse.Namespace) -> None:
    from .gui import main as gui_main

    gui_args = ["--host", args.host, "--port", str(args.port)]
    if args.no_open:
        gui_args.append("--no-open")
    gui_main(gui_args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="f5-audiobook")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="Clean text and create chunk plan")
    add_plan_args(plan)
    plan.set_defaults(func=cmd_plan)

    synth = sub.add_parser("synth", help="Generate WAV chunks with F5-TTS")
    add_tts_args(synth)
    synth.set_defaults(func=cmd_synth)

    package = sub.add_parser("package", help="Package WAV chunks into m4b/mp3/wav")
    package.add_argument("--project", required=True, type=Path)
    package.add_argument("--output-dir", type=Path)
    package.add_argument("--format", choices=["m4b", "mp3", "wav"], default="m4b")
    package.add_argument("--bitrate", default="96k")
    package.add_argument("--use-translated", action="store_true")
    package.add_argument(
        "--translation",
        help="Translated language to package, e.g. it, Italian, spanish. Implies --use-translated.",
    )
    package.set_defaults(func=cmd_package)

    translate = sub.add_parser("translate", help="Translate planned chunks with local Ollama")
    translate.add_argument("--project", required=True, type=Path)
    translate.add_argument("--source-language", required=True)
    translate.add_argument(
        "--target-language",
        action="append",
        default=[],
        help="Target output language. Can be repeated, e.g. --target-language Italian --target-language Spanish.",
    )
    translate.add_argument(
        "--target-languages",
        nargs="+",
        default=[],
        help="Target output languages as names/codes/numbers, e.g. it es French.",
    )
    translate.add_argument("--model", default="qwen3:14b")
    translate.set_defaults(func=cmd_translate)

    gui = sub.add_parser("gui", help="Launch the browser GUI")
    gui.add_argument("--host", default="127.0.0.1")
    gui.add_argument("--port", type=int, default=8765)
    gui.add_argument("--no-open", action="store_true")
    gui.set_defaults(func=cmd_gui)

    run = sub.add_parser("run", help="Plan, synthesize, and package in one command")
    add_plan_args(run)
    run.add_argument("--ref-audio", required=True, type=Path)
    run.add_argument("--ref-text")
    run.add_argument("--ref-text-file", type=Path)
    run.add_argument("--model", default="F5TTS_v1_Base")
    run.add_argument("--speed", type=float, default=1.0)
    run.add_argument("--nfe-step", type=int, default=32)
    run.add_argument("--cfg-strength", type=float, default=2.0)
    run.add_argument("--cross-fade-duration", type=float, default=0.15)
    run.add_argument("--remove-silence", action="store_true")
    run.add_argument("--device", default="")
    run.add_argument("--force", action="store_true")
    run.add_argument("--format", choices=["m4b", "mp3", "wav"], default="m4b")
    run.add_argument("--bitrate", default="96k")
    run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
