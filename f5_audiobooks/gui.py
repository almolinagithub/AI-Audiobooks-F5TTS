from __future__ import annotations

from dataclasses import dataclass, field
import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.parse
import webbrowser

from .languages import LANGUAGES, resolve_language
from .progress import parse_progress_line


APP_ROOT = Path(__file__).resolve().parent.parent
INPUTS_DIR = APP_ROOT / "inputs"
PROJECTS_DIR = APP_ROOT / "projects"
SPEAKERS_DIR = APP_ROOT / "speakers"
OUTPUTS_DIR = APP_ROOT / "outputs"
MEDIA_ROOTS = (OUTPUTS_DIR.resolve(), PROJECTS_DIR.resolve())


def backend_python() -> str:
    for candidate in (APP_ROOT / "f5-env" / "bin" / "python", APP_ROOT / ".venv" / "bin" / "python"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def relpath(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(APP_ROOT))
    except ValueError:
        return str(path)


def safe_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def project_name_from_input(input_value: str) -> str:
    return f"projects/{Path(input_value).stem}" if input_value else "projects/book"


def resolve_inside_app(value: str) -> Path:
    path = (APP_ROOT / value).resolve()
    root = APP_ROOT.resolve()
    if path != root and root not in path.parents:
        raise ValueError(f"Path escapes project root: {value}")
    return path


def language_from_value(value: str) -> tuple[str, str]:
    try:
        language = resolve_language(value)
        return language.code, language.name
    except ValueError:
        normalized = value.strip()
        return normalized.lower(), normalized.title()


def language_matches(source_language: str, target_code_or_name: str) -> bool:
    source_code, source_name = language_from_value(source_language)
    target_code, target_name = language_from_value(target_code_or_name)
    return source_code == target_code or source_name.lower() == target_name.lower()


def language_display(value: str) -> str:
    return language_from_value(value)[1]


def count_jsonl(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8") as handle:
        return sum(1 for line in handle if line.strip())


def count_segments(project_value: str, translation: str | None = None) -> int:
    project = resolve_inside_app(project_value)
    if translation and translation != "Original":
        slug = resolve_language(translation).slug
        return count_jsonl(project / "translations" / slug / "segments.jsonl")
    return count_jsonl(project / "segments.jsonl")


def count_wavs(project_value: str, translation: str | None = None) -> int:
    project = resolve_inside_app(project_value)
    if translation and translation != "Original":
        slug = resolve_language(translation).slug
        wav_dir = project / "wav_translations" / slug
    else:
        wav_dir = project / "wav"
    return len(list(wav_dir.glob("*.wav"))) if wav_dir.exists() else 0


LANGUAGE_HINTS = {
    "Italian": ("it", [" il ", " lo ", " la ", " gli ", " che ", " per ", " non ", " una ", " della ", " quando ", " perché "]),
    "English": ("en", [" the ", " and ", " of ", " to ", " in ", " that ", " with ", " for ", " was ", " said "]),
    "Spanish": ("es", [" el ", " la ", " los ", " que ", " para ", " una ", " cuando ", " porque ", " estaba "]),
    "French": ("fr", [" le ", " la ", " les ", " que ", " pour ", " une ", " dans ", " quand ", " parce "]),
}


def guess_source_language(input_value: str) -> tuple[str, str]:
    if not input_value:
        return "English", "en"
    try:
        text = resolve_inside_app(input_value).read_text(encoding="utf-8", errors="ignore")[:12000].lower()
    except Exception:
        return "English", "en"
    padded = " " + re.sub(r"\s+", " ", text) + " "
    scores = {
        language: sum(padded.count(marker) for marker in markers)
        for language, (_code, markers) in LANGUAGE_HINTS.items()
    }
    language = max(scores, key=scores.get)
    if scores[language] <= 0:
        return "English", "en"
    code = LANGUAGE_HINTS[language][0]
    return language, code


def cli_command(args: list[str]) -> list[str]:
    return [backend_python(), "-u", "-m", "f5_audiobooks", *args]


def format_command(command: list[str]) -> str:
    return " ".join(shlex.quote(part) for part in command)


def fmt_error(operation: str, reason: str, item: str = "", language: str = "", recovery: str = "", action: str = "") -> str:
    parts = [f"Operation failed: {operation}.", f"Reason: {reason}."]
    if item:
        parts.append(f"File/item: {item}.")
    if language:
        parts.append(f"Language: {language}.")
    if recovery:
        parts.append(f"Recovery: {recovery}.")
    if action:
        parts.append(f"Suggested action: {action}.")
    return " ".join(parts)


@dataclass
class Step:
    label: str
    command: list[str]
    continue_on_failure: bool = False


@dataclass
class JobSpec:
    label: str
    steps: list[Step]
    total: int
    unit: str = "tasks"
    dynamic_full: bool = False
    values: dict[str, Any] = field(default_factory=dict)


@dataclass
class Job:
    label: str
    steps: list[Step]
    total: int
    unit: str = "tasks"
    status: str = "running"
    completed: int = 0
    skipped: int = 0
    failed: int = 0
    warnings: int = 0
    phase: str = ""
    current_item: str = ""
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    exit_code: int | None = None
    logs: list[str] = field(default_factory=list)
    process: subprocess.Popen[str] | None = field(default=None, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_log(self, line: str) -> None:
        with self.lock:
            self.logs.append(line)
            if len(self.logs) > 2500:
                self.logs = self.logs[-2500:]

    def add_total(self, amount: int) -> None:
        if amount <= 0:
            return
        with self.lock:
            self.total += amount

    def note_progress(self, event: dict[str, Any]) -> None:
        status = safe_str(event.get("status"))
        phase = safe_str(event.get("phase"))
        item = safe_str(event.get("item"))
        language = safe_str(event.get("language"))
        detail = safe_str(event.get("detail"))
        suggested = safe_str(event.get("suggested_action"))

        with self.lock:
            if phase:
                self.phase = phase
            if item:
                self.current_item = f"{language}: {item}" if language else item

            prefix = {
                "started": "▶",
                "completed": "✓",
                "skipped": "↷",
                "failed": "✗",
                "warning": "⚠",
            }.get(status, "•")
            message_bits = [prefix, phase or "task", status]
            if language:
                message_bits.append(f"[{language}]")
            if item:
                message_bits.append(item)
            if detail:
                message_bits.append(f"— {detail}")
            if suggested:
                message_bits.append(f"Suggested: {suggested}")
            self.logs.append(" ".join(message_bits))

            if status == "warning":
                self.warnings += 1
                return

            if status in {"completed", "skipped", "failed"}:
                if status == "skipped":
                    self.skipped += 1
                if status == "failed":
                    self.failed += 1
                advance = event.get("advance", 1)
                if not isinstance(advance, int) or advance < 1:
                    advance = 1
                self.completed += advance
                if self.total > 0:
                    self.completed = min(self.completed, self.total)

            if len(self.logs) > 2500:
                self.logs = self.logs[-2500:]

    def finish(self, exit_code: int) -> None:
        with self.lock:
            self.exit_code = exit_code
            self.ended_at = time.time()
            self.status = "done" if exit_code == 0 else "failed"
            if exit_code == 0 and self.total and self.completed > self.total:
                self.completed = self.total

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            now = self.ended_at or time.time()
            elapsed = max(0.0, now - self.started_at)
            speed = self.completed / elapsed if elapsed > 0 and self.completed > 0 else 0.0
            remaining = max(0, self.total - self.completed)
            eta = remaining / speed if speed > 0 and self.status == "running" else 0.0
            percentage = (self.completed / self.total * 100.0) if self.total else 0.0
            if self.status == "done" and self.total and self.failed == 0:
                percentage = 100.0
            return {
                "label": self.label,
                "status": self.status,
                "phase": self.phase,
                "current_item": self.current_item,
                "completed": self.completed,
                "total": self.total,
                "unit": self.unit,
                "percentage": round(min(100.0, percentage), 1),
                "elapsed": elapsed,
                "eta": eta,
                "speed": speed,
                "skipped": self.skipped,
                "failed": self.failed,
                "warnings": self.warnings,
                "exit_code": self.exit_code,
                "logs": self.logs[-700:],
            }


class JobManager:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.job: Job | None = None

    def start(self, spec: JobSpec) -> Job:
        with self.lock:
            if self.job and self.job.status == "running":
                raise RuntimeError("A job is already running. Stop it or wait for it to finish.")
            job = Job(spec.label, spec.steps, max(0, spec.total), spec.unit)
            self.job = job
        threading.Thread(target=self._run_job, args=(job, spec), daemon=True).start()
        return job

    def _run_job(self, job: Job, spec: JobSpec) -> None:
        exit_code = 0
        try:
            steps = list(spec.steps)
            index = 0
            while index < len(steps):
                step = steps[index]
                ok = self._run_step(job, step)
                if not ok:
                    exit_code = 1
                    if not step.continue_on_failure:
                        break

                if spec.dynamic_full and index == 0:
                    dynamic_steps, dynamic_total = build_full_followup_steps(spec.values)
                    job.add_total(dynamic_total)
                    steps.extend(dynamic_steps)

                index += 1
        except Exception as exc:
            job.add_log(fmt_error("job orchestration", str(exc), recovery="The running job was stopped safely", action="Check settings and retry"))
            exit_code = 1
        finally:
            if job.failed and exit_code == 0:
                job.add_log("⚠ Finished with recoverable item failures. Successful files were kept; failed items can be retried.")
            job.finish(exit_code)

    def _run_step(self, job: Job, step: Step) -> bool:
        job.add_log("")
        job.add_log(f"▶ {step.label}")
        job.add_log(f"$ {format_command(step.command)}")
        try:
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            process = subprocess.Popen(
                step.command,
                cwd=APP_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            job.process = process
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.rstrip()
                event = parse_progress_line(line)
                if event:
                    job.note_progress(event)
                elif line:
                    job.add_log(line)
            code = process.wait()
            job.process = None
            if code == 0:
                job.add_log(f"✓ Step finished: {step.label}")
                return True
            job.failed += 1
            job.add_log(
                fmt_error(
                    step.label,
                    f"process exited with code {code}",
                    recovery="The app will continue with the next independent step if possible" if step.continue_on_failure else "The job was stopped",
                    action="Read the preceding log lines, fix the problem, then rerun. Completed chunks are skipped.",
                )
            )
            return False
        except Exception as exc:
            job.process = None
            job.failed += 1
            job.add_log(
                fmt_error(
                    step.label,
                    str(exc),
                    recovery="The app will continue with the next independent step if possible" if step.continue_on_failure else "The job was stopped",
                    action="Check file paths, environment setup, and logs.",
                )
            )
            return False

    def stop(self) -> None:
        with self.lock:
            job = self.job
        if job and job.process and job.status == "running":
            job.add_log("Stopping current process...")
            job.process.terminate()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            job = self.job
        if not job:
            return {
                "status": "idle",
                "label": "Idle",
                "completed": 0,
                "total": 0,
                "unit": "tasks",
                "percentage": 0,
                "elapsed": 0,
                "eta": 0,
                "speed": 0,
                "skipped": 0,
                "failed": 0,
                "warnings": 0,
                "logs": [],
            }
        return job.snapshot()


MANAGER = JobManager()


def list_audio_files(project_value: str = "") -> list[dict[str, str]]:
    files: list[Path] = []
    for pattern in ("*.m4b", "*.mp3", "*.wav", "*.m4a"):
        files.extend(OUTPUTS_DIR.glob(pattern))

    if project_value:
        try:
            project = resolve_inside_app(project_value)
            files.extend((project / "wav").glob("*.wav"))
            files.extend((project / "wav_translations").glob("*/*.wav"))
        except Exception:
            pass

    items = []
    for path in sorted(set(files)):
        if not path.is_file():
            continue
        items.append(
            {
                "label": relpath(path),
                "path": relpath(path),
                "url": "/media?path=" + urllib.parse.quote(relpath(path)),
            }
        )
    return items


def list_state(project_value: str = "", input_value: str = "") -> dict[str, Any]:
    INPUTS_DIR.mkdir(exist_ok=True)
    PROJECTS_DIR.mkdir(exist_ok=True)
    SPEAKERS_DIR.mkdir(exist_ok=True)
    OUTPUTS_DIR.mkdir(exist_ok=True)

    inputs = sorted(relpath(path) for path in INPUTS_DIR.glob("*.txt"))
    speakers = sorted(relpath(path) for path in SPEAKERS_DIR.glob("*.wav"))
    projects = sorted(relpath(path) for path in PROJECTS_DIR.iterdir() if path.is_dir())
    translations: list[str] = []
    if project_value:
        translations_dir = resolve_inside_app(project_value) / "translations"
        if translations_dir.exists():
            for child in sorted(translations_dir.iterdir()):
                if child.is_dir():
                    manifest = child / "manifest.json"
                    try:
                        data = json.loads(manifest.read_text(encoding="utf-8"))
                        translations.append(str(data.get("language") or child.name.title()))
                    except Exception:
                        translations.append(child.name.replace("_", " ").title())

    default_input = input_value or (inputs[0] if inputs else "")
    guessed_source, guessed_parser = guess_source_language(default_input)

    return {
        "inputs": inputs,
        "speakers": speakers,
        "projects": projects,
        "translations": translations,
        "audio_files": list_audio_files(project_value),
        "languages": [{"code": language.code, "name": language.name} for language in LANGUAGES],
        "defaults": {
            "input": default_input,
            "speaker": speakers[0] if speakers else "",
            "project": project_name_from_input(default_input) if default_input else "projects/book",
            "source_language": guessed_source,
            "parser_language": guessed_parser,
            "model": "qwen3:14b",
            "format": "m4b",
            "bitrate": "96k",
            "speed": "1.0",
        },
        "backend_python": backend_python(),
    }


def values_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    values = dict(payload.get("values") or {})
    values["input"] = safe_str(values.get("input"))
    values["project"] = safe_str(values.get("project")) or project_name_from_input(values["input"])
    values["source_language"] = safe_str(values.get("source_language"), "English")
    values["parser_language"] = safe_str(values.get("parser_language"), "en")
    values["model"] = safe_str(values.get("model"), "qwen3:14b")
    values["speaker"] = safe_str(values.get("speaker"))
    values["ref_text"] = safe_str(values.get("ref_text"))
    values["languages"] = [safe_str(item) for item in values.get("languages", []) if safe_str(item)]
    values["audio_language"] = safe_str(values.get("audio_language"), "Original")
    values["speed"] = safe_str(values.get("speed"), "1.0")
    values["format"] = safe_str(values.get("format"), "m4b")
    values["bitrate"] = safe_str(values.get("bitrate"), "96k")
    return values


def plan_step(values: dict[str, Any]) -> Step:
    if not values["input"]:
        raise ValueError("Choose an input book first.")
    return Step(
        "Plan chunks",
        cli_command(["plan", "--input", values["input"], "--project", values["project"], "--language", values["parser_language"]]),
    )


def translate_step(values: dict[str, Any], languages: list[str]) -> Step:
    if not languages:
        raise ValueError("Select at least one output language.")
    return Step(
        "Translate selected languages",
        cli_command(
            [
                "translate",
                "--project",
                values["project"],
                "--source-language",
                values["source_language"],
                "--target-languages",
                *languages,
                "--model",
                values["model"],
            ]
        ),
        continue_on_failure=True,
    )


def synth_step(values: dict[str, Any], language: str | None) -> Step:
    if not values["speaker"]:
        raise ValueError("Choose a reference voice WAV.")
    if not values["ref_text"]:
        raise ValueError("Paste the exact transcript of the reference voice sample.")
    command = [
        "synth",
        "--project",
        values["project"],
        "--ref-audio",
        values["speaker"],
        "--ref-text",
        values["ref_text"],
        "--speed",
        values["speed"],
    ]
    label = "Synthesize original audio"
    if language:
        command.extend(["--translation", language])
        label = f"Synthesize {language_display(language)} audio"
    return Step(label, cli_command(command), continue_on_failure=True)


def package_step(values: dict[str, Any], language: str | None) -> Step:
    command = ["package", "--project", values["project"], "--format", values["format"], "--bitrate", values["bitrate"]]
    label = "Package original audiobook"
    if language:
        command.extend(["--translation", language])
        label = f"Package {language_display(language)} audiobook"
    return Step(label, cli_command(command), continue_on_failure=True)


def selected_targets(values: dict[str, Any]) -> list[str | None]:
    if values["languages"]:
        targets: list[str | None] = []
        for code in values["languages"]:
            targets.append(None if language_matches(values["source_language"], code) else code)
        return targets
    audio_language = values["audio_language"]
    return [None if audio_language == "Original" else audio_language]


def build_full_followup_steps(values: dict[str, Any]) -> tuple[list[Step], int]:
    segments = count_segments(values["project"])
    targets = selected_targets(values)
    translatable = [target for target in targets if target is not None]
    steps: list[Step] = []
    total = 0

    if translatable:
        steps.append(translate_step(values, [str(target) for target in translatable]))
        total += segments * len(translatable)

    for target in targets:
        steps.append(synth_step(values, target))
        total += segments
        steps.append(package_step(values, target))
        total += segments

    return steps, total


def build_action(payload: dict[str, Any]) -> JobSpec:
    action = safe_str(payload.get("action"))
    values = values_from_payload(payload)

    if action == "plan":
        return JobSpec("Plan chunks", [plan_step(values)], 1, "tasks")

    if action == "translate":
        translatable = [language for language in values["languages"] if not language_matches(values["source_language"], language)]
        total = count_segments(values["project"]) * len(translatable)
        if total <= 0:
            raise ValueError("No translation is needed, or no planned segments were found. Run “Plan chunks” first and select at least one target language different from the source language.")
        return JobSpec("Translate selected languages", [translate_step(values, translatable)], total, "segments")

    if action == "synth_all":
        targets = selected_targets(values)
        steps = [synth_step(values, target) for target in targets]
        total = sum(count_segments(values["project"], target) for target in targets)
        if total <= 0:
            raise ValueError("No text segments found for synthesis. Run planning/translation first.")
        return JobSpec("Synthesize selected outputs", steps, total, "files")

    if action == "package_all":
        targets = selected_targets(values)
        steps = [package_step(values, target) for target in targets]
        total = sum(count_wavs(values["project"], target) for target in targets)
        if total <= 0:
            raise ValueError("No synthesized WAV files found. Run synthesis first.")
        return JobSpec("Package selected outputs", steps, total, "files")

    if action == "full":
        return JobSpec("Full multi-language pipeline", [plan_step(values)], 1, "tasks", dynamic_full=True, values=values)

    raise ValueError(f"Unknown action: {action}")


HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AI Audiobooks F5-TTS</title>
  <style>
    :root{--bg:#07111f;--panel:rgba(15,23,42,.94);--line:rgba(148,163,184,.22);--text:#e5e7eb;--muted:#94a3b8;--field:#020617;--blue:#38bdf8;--green:#22c55e;--red:#ef4444;--amber:#f59e0b}
    *{box-sizing:border-box} body{margin:0;background:radial-gradient(circle at top left,rgba(56,189,248,.18),transparent 34rem),radial-gradient(circle at bottom right,rgba(34,197,94,.12),transparent 30rem),var(--bg);color:var(--text);font-family:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
    header{display:flex;justify-content:space-between;gap:22px;padding:28px 32px 10px} h1{margin:0;font-size:34px;letter-spacing:-.04em}.sub{color:var(--muted);margin-top:8px}.pill{align-self:flex-start;border:1px solid var(--line);background:rgba(8,47,73,.75);color:#bae6fd;padding:10px 14px;border-radius:999px;font-weight:800;white-space:nowrap}
    main{display:grid;grid-template-columns:minmax(340px,430px) minmax(540px,1fr);gap:18px;padding:18px 32px 32px}.card{background:var(--panel);border:1px solid var(--line);border-radius:22px;padding:20px;box-shadow:0 24px 80px rgba(0,0,0,.28);backdrop-filter:blur(16px)}.card h2{margin:0 0 4px;font-size:18px}.hint{color:var(--muted);font-size:13px;line-height:1.45;margin:0 0 14px}
    label{display:block;font-size:13px;color:#cbd5e1;margin:12px 0 7px;font-weight:800} input,select,textarea{width:100%;border:1px solid var(--line);background:var(--field);color:var(--text);border-radius:13px;padding:11px 12px;outline:none;font:inherit} textarea{min-height:92px;resize:vertical}.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
    .language-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}.check{display:flex;align-items:center;gap:8px;border:1px solid var(--line);background:rgba(2,6,23,.5);border-radius:12px;padding:9px 10px;color:#dbeafe;font-size:13px}.check input{width:auto}.actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:16px}
    button{border:0;border-radius:14px;padding:12px 14px;background:rgba(30,41,59,.9);color:var(--text);cursor:pointer;font-weight:900}button:hover{filter:brightness(1.12)}.primary{background:linear-gradient(135deg,#38bdf8,#0ea5e9);color:#082f49}.success{background:linear-gradient(135deg,#22c55e,#86efac);color:#052e16}.danger{background:linear-gradient(135deg,#ef4444,#fb7185);color:#fff7ed}.wide{grid-column:1/-1}
    .progress-wrap{height:26px;background:rgba(2,6,23,.72);border:1px solid var(--line);border-radius:999px;overflow:hidden;margin:16px 0 14px;position:relative}.progress-fill{height:100%;width:0;background:linear-gradient(90deg,#38bdf8,#22c55e);transition:width .25s}.progress-label{position:absolute;inset:0;display:grid;place-items:center;font-size:12px;font-weight:1000;text-shadow:0 1px 2px #000}
    .current{color:#bae6fd;background:rgba(8,47,73,.42);border:1px solid rgba(56,189,248,.25);border-radius:14px;padding:10px 12px;min-height:42px}.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:12px}.stat{border:1px solid var(--line);border-radius:16px;padding:12px;background:rgba(2,6,23,.45)}.stat span{color:var(--muted);font-size:12px}.stat b{display:block;font-size:17px;margin-top:3px}
    .log{height:330px;overflow:auto;background:#020617;border:1px solid var(--line);color:#dbeafe;border-radius:18px;padding:14px;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;white-space:pre-wrap}.player-list{max-height:250px;overflow:auto;border:1px solid var(--line);border-radius:16px;background:rgba(2,6,23,.45);padding:10px}.audio-item{display:flex;justify-content:space-between;gap:12px;align-items:center;border-bottom:1px solid rgba(148,163,184,.12);padding:8px 0}.audio-item:last-child{border-bottom:0}.audio-item button{padding:8px 10px}.warn{color:#fbbf24}.err{color:#fca5a5}
    @media(max-width:980px){main{grid-template-columns:1fr;padding:16px}header{display:block;padding:22px 16px 4px}.pill{display:inline-block;margin-top:14px}.language-grid,.stats{grid-template-columns:repeat(2,minmax(0,1fr))}}
  </style>
</head>
<body>
<header><div><h1>AI Audiobooks F5‑TTS</h1><div class="sub">Reliable multi-language generation, integrated audio playback, ETA, recovery logs and resumable processing.</div></div><div class="pill" id="statusPill">Idle</div></header>
<main>
  <section class="card">
    <h2>Project setup</h2><p class="hint">For Italian input, set Source language to Italian and Parser language to it. If a target language equals the source, translation is skipped and original text is synthesized.</p>
    <label>Book text file</label><select id="input"></select>
    <label>Project folder</label><input id="project" placeholder="projects/FuryTest">
    <label>Reference voice WAV</label><select id="speaker"></select>
    <div class="row"><div><label>Source language</label><select id="sourceLanguage"></select></div><div><label>Parser language code</label><input id="parserLanguage" value="en"></div></div>
    <label>Ollama model</label><input id="model" value="qwen3:14b">
    <label>Reference transcript</label><textarea id="refText" placeholder="Paste the exact words spoken in the reference WAV. Bad or mismatched transcript = unclear audio."></textarea>
    <button onclick="refreshState()">Refresh files</button>
  </section>
  <section class="card">
    <h2>Pipeline</h2><p class="hint">Select every target language you want. “Full multi-language pipeline” produces audio/package outputs for all selected languages.</p>
    <div id="languages" class="language-grid"></div>
    <div class="row"><div><label>Single preview language</label><select id="audioLanguage"></select></div><div><label>Voice speed</label><input id="speed" value="1.0"></div></div>
    <div class="row"><div><label>Output format</label><select id="format"><option>m4b</option><option>mp3</option><option>wav</option></select></div><div><label>Bitrate</label><input id="bitrate" value="96k"></div></div>
    <div class="actions">
      <button class="primary" onclick="startAction('plan')">Plan chunks</button>
      <button class="primary" onclick="startAction('translate')">Translate selected</button>
      <button class="success" onclick="startAction('synth_all')">Synthesize selected</button>
      <button class="success" onclick="startAction('package_all')">Package selected</button>
      <button class="success wide" onclick="startAction('full')">Full multi-language pipeline</button>
      <button class="danger wide" onclick="stopJob()">Stop running command</button>
    </div>
    <div class="progress-wrap"><div class="progress-fill" id="progressFill"></div><div class="progress-label" id="progressLabel">0%</div></div>
    <div class="current" id="currentItem">Current task: —</div>
    <div class="stats">
      <div class="stat"><span>Completed</span><b id="completed">0 / 0</b></div><div class="stat"><span>Elapsed</span><b id="elapsed">00:00</b></div>
      <div class="stat"><span>ETA</span><b id="eta">—</b></div><div class="stat"><span>Speed</span><b id="speedStat">0/s</b></div>
      <div class="stat"><span>Skipped</span><b id="skipped">0</b></div><div class="stat"><span>Warnings</span><b id="warnings">0</b></div>
      <div class="stat"><span>Failed</span><b id="failed">0</b></div><div class="stat"><span>Status</span><b id="statusText">Idle</b></div>
    </div>
  </section>
  <section class="card" style="grid-column:1/-1">
    <h2>Integrated audio player</h2><p class="hint">Play generated package files or individual WAV chunks directly here.</p>
    <audio id="audioPlayer" controls style="width:100%;margin-bottom:12px"></audio>
    <div id="audioList" class="player-list"></div>
  </section>
  <section class="card" style="grid-column:1/-1">
    <h2>Detailed real-time log</h2><p class="hint">Shows completed, skipped, warnings and recoverable errors. Failed chunks do not stop independent languages.</p>
    <div class="log" id="log"></div>
  </section>
</main>
<script>
let state=null,lastLog="",polling=null,sourceTouched=false;
function qs(id){return document.getElementById(id)}
function fmtSeconds(seconds){if(!seconds||seconds<0)return"—";seconds=Math.round(seconds);const h=Math.floor(seconds/3600),m=Math.floor((seconds%3600)/60),s=seconds%60;return h?`${h}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`:`${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`}
function selectedLanguageCodes(){return Array.from(document.querySelectorAll("[data-lang]:checked")).map(el=>el.dataset.lang)}
function selectedLanguageNames(){const codes=new Set(selectedLanguageCodes());return(state?.languages||[]).filter(l=>codes.has(l.code)).map(l=>l.name)}
function formValues(){return{input:qs("input").value,project:qs("project").value,speaker:qs("speaker").value,source_language:qs("sourceLanguage").value,parser_language:qs("parserLanguage").value,model:qs("model").value,ref_text:qs("refText").value.trim(),languages:selectedLanguageCodes(),audio_language:qs("audioLanguage").value,speed:qs("speed").value,format:qs("format").value,bitrate:qs("bitrate").value}}
function fillSelect(select,values,fallback=""){const cur=select.value||fallback;select.innerHTML="";for(const value of values){const opt=document.createElement("option");opt.value=value;opt.textContent=value;select.appendChild(opt)}if(values.includes(cur))select.value=cur;else if(values.length)select.value=values[0]}
function renderLanguages(){const box=qs("languages");box.innerHTML="";const defaults=new Set(["en","es","fr"]);for(const lang of state.languages){const label=document.createElement("label");label.className="check";label.innerHTML=`<input type="checkbox" data-lang="${lang.code}" ${defaults.has(lang.code)?"checked":""}> ${lang.name} (${lang.code})`;label.querySelector("input").addEventListener("change",updateAudioLanguageOptions);box.appendChild(label)}}
function renderSourceLanguages(){fillSelect(qs("sourceLanguage"),state.languages.map(l=>l.name),state.defaults.source_language)}
function updateAudioLanguageOptions(){const cur=qs("audioLanguage").value;const values=["Original",...selectedLanguageNames(),...(state?.translations||[])];fillSelect(qs("audioLanguage"),[...new Set(values)],cur||"Original")}
function renderAudioFiles(){const box=qs("audioList");box.innerHTML="";const files=state?.audio_files||[];if(!files.length){box.innerHTML="<div class='hint'>No audio files yet. Run synthesis/package first.</div>";return}for(const file of files){const row=document.createElement("div");row.className="audio-item";row.innerHTML=`<span>${file.label}</span><button onclick="playAudio('${file.url.replaceAll("'","%27")}')">Play</button>`;box.appendChild(row)}}
function playAudio(url){const player=qs("audioPlayer");player.src=url;player.play().catch(()=>{})}
async function refreshState(){const project=encodeURIComponent(qs("project")?.value||"");const input=encodeURIComponent(qs("input")?.value||"");const res=await fetch(`/api/state?project=${project}&input=${input}`);state=await res.json();fillSelect(qs("input"),state.inputs,state.defaults.input);fillSelect(qs("speaker"),state.speakers,state.defaults.speaker);if(!qs("project").value)qs("project").value=state.defaults.project;if(!qs("model").value)qs("model").value=state.defaults.model;if(!sourceTouched){qs("parserLanguage").value=state.defaults.parser_language}if(!qs("speed").value)qs("speed").value=state.defaults.speed;if(!qs("bitrate").value)qs("bitrate").value=state.defaults.bitrate;if(!document.querySelector("[data-lang]"))renderLanguages();renderSourceLanguages();if(!sourceTouched){qs("sourceLanguage").value=state.defaults.source_language}updateAudioLanguageOptions();renderAudioFiles()}
qs("sourceLanguage").addEventListener("change",()=>{sourceTouched=true});
qs("input").addEventListener("change",()=>{sourceTouched=false;const name=qs("input").value.split("/").pop().replace(/\.[^.]+$/,"");qs("project").value=`projects/${name||"book"}`;refreshState()});qs("project").addEventListener("change",refreshState);
async function startAction(action){const res=await fetch("/api/start",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,values:formValues()})});const data=await res.json();if(!res.ok){alert(data.error||"Could not start job.");return false}pollJob();return true}
async function stopJob(){await fetch("/api/stop",{method:"POST"})}
async function loadJob(){const res=await fetch("/api/job");const job=await res.json();renderJob(job);return job}
function renderJob(job){qs("statusPill").textContent=`${job.label||"Idle"} · ${job.status}`;qs("statusText").textContent=job.status||"idle";const pct=job.percentage||0;qs("progressFill").style.width=`${pct}%`;qs("progressLabel").textContent=`${pct.toFixed?pct.toFixed(1):pct}%`;qs("currentItem").textContent=`Current task: ${job.current_item||"—"}`;qs("completed").textContent=`${job.completed||0} / ${job.total||0} ${job.unit||"tasks"}`;qs("elapsed").textContent=fmtSeconds(job.elapsed);qs("eta").textContent=job.status==="running"?fmtSeconds(job.eta):"—";qs("speedStat").textContent=`${(job.speed||0).toFixed(2)}/s`;qs("skipped").textContent=job.skipped||0;qs("warnings").textContent=job.warnings||0;qs("failed").textContent=job.failed||0;const text=(job.logs||[]).join("\n");if(text!==lastLog){qs("log").textContent=text;qs("log").scrollTop=qs("log").scrollHeight;lastLog=text}if(job.status==="done"||job.status==="failed")refreshState()}
function pollJob(){if(polling)clearInterval(polling);loadJob();polling=setInterval(loadJob,1000)}
refreshState().then(pollJob);
</script>
</body></html>
"""


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "F5AudiobookGUI/3.0"

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            self.write_html(HTML)
            return
        if parsed.path == "/api/state":
            query = urllib.parse.parse_qs(parsed.query)
            project = (query.get("project") or [""])[0]
            input_value = (query.get("input") or [""])[0]
            self.write_json(list_state(project, input_value))
            return
        if parsed.path == "/api/job":
            self.write_json(MANAGER.snapshot())
            return
        if parsed.path == "/media":
            media_path = (urllib.parse.parse_qs(parsed.query).get("path") or [""])[0]
            self.serve_media(media_path)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if self.path == "/api/start":
            try:
                spec = build_action(self.read_json())
                MANAGER.start(spec)
                self.write_json({"ok": True})
            except Exception as exc:
                self.write_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if self.path == "/api/stop":
            MANAGER.stop()
            self.write_json({"ok": True})
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

    def write_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def write_html(self, html: str) -> None:
        data = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_media(self, value: str) -> None:
        path = resolve_inside_app(value)
        if not path.exists() or not path.is_file() or not any(path == root or root in path.parents for root in MEDIA_ROOTS):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        size = path.stat().st_size
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = HTTPStatus.OK
        if range_header and range_header.startswith("bytes="):
            status = HTTPStatus.PARTIAL_CONTENT
            raw = range_header.split("=", 1)[1].split("-", 1)
            start = int(raw[0] or "0")
            end = int(raw[1] or str(size - 1))
            end = min(end, size - 1)
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining:
                chunk = handle.read(min(1024 * 256, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def log_message(self, format: str, *args: Any) -> None:
        return


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    try:
        return ThreadingHTTPServer((host, port), RequestHandler)
    except OSError:
        if port == 0:
            raise
        return ThreadingHTTPServer((host, 0), RequestHandler)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Launch the AI Audiobooks F5-TTS browser GUI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        print("Browser GUI imports OK")
        return
    server = make_server(args.host, args.port)
    host, port = server.server_address
    url = f"http://{host}:{port}/"
    print(f"AI Audiobooks F5-TTS GUI running at {url}", flush=True)
    print(f"Backend Python: {backend_python()}", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping GUI server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
