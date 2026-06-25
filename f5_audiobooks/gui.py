from __future__ import annotations

from dataclasses import dataclass, field
import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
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


def resolve_project_path(value: str) -> Path:
    path = (APP_ROOT / value).resolve()
    root = APP_ROOT.resolve()
    if root not in path.parents and path != root:
        raise ValueError(f"Path escapes project root: {value}")
    return path


def project_name_from_input(input_value: str) -> str:
    if not input_value:
        return "projects/book"
    return f"projects/{Path(input_value).stem}"


def count_jsonl(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8") as handle:
        return sum(1 for line in handle if line.strip())


def count_segments(project_value: str, translation: str | None = None) -> int:
    project = resolve_project_path(project_value)
    if translation and translation != "Original":
        try:
            slug = resolve_language(translation).slug
        except ValueError:
            slug = translation.strip().lower().replace(" ", "_")
        return count_jsonl(project / "translations" / slug / "segments.jsonl")
    return count_jsonl(project / "segments.jsonl")


def count_wavs(project_value: str, translation: str | None = None) -> int:
    project = resolve_project_path(project_value)
    if translation and translation != "Original":
        try:
            slug = resolve_language(translation).slug
        except ValueError:
            slug = translation.strip().lower().replace(" ", "_")
        wav_dir = project / "wav_translations" / slug
    else:
        wav_dir = project / "wav"
    return len(list(wav_dir.glob("*.wav"))) if wav_dir.exists() else 0


def format_command(command: list[str]) -> str:
    return " ".join(shlex.quote(part) for part in command)


def cli_command(args: list[str]) -> list[str]:
    return [backend_python(), "-u", "-m", "f5_audiobooks", *args]


def safe_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


@dataclass
class Job:
    label: str
    command: list[str]
    total: int
    unit: str
    status: str = "running"
    completed: int = 0
    skipped: int = 0
    failed: int = 0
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
            if len(self.logs) > 2000:
                self.logs = self.logs[-2000:]

    def note_progress(self, event: dict[str, Any]) -> None:
        status = safe_str(event.get("status"))
        phase = safe_str(event.get("phase"))
        item = safe_str(event.get("item"))
        language = safe_str(event.get("language"))
        current = event.get("current")
        event_total = event.get("total")

        with self.lock:
            if phase:
                self.phase = phase
            if item:
                self.current_item = f"{language}: {item}" if language else item

            if isinstance(event_total, int) and self.total <= 0:
                self.total = event_total

            if status in {"completed", "skipped", "failed"}:
                if status == "skipped":
                    self.skipped += 1
                elif status == "failed":
                    self.failed += 1

                # Single-language jobs emit absolute current/total. Multi-language
                # jobs have a larger GUI total, so increment one completed item.
                if isinstance(current, int) and isinstance(event_total, int) and event_total == self.total:
                    self.completed = max(self.completed, current)
                else:
                    self.completed += 1

                if self.total > 0:
                    self.completed = min(self.completed, self.total)

    def finish(self, exit_code: int) -> None:
        with self.lock:
            self.exit_code = exit_code
            self.ended_at = time.time()
            self.status = "done" if exit_code == 0 else "failed"
            if exit_code == 0 and self.total and self.completed < self.total:
                self.completed = self.total

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            now = self.ended_at or time.time()
            elapsed = max(0.0, now - self.started_at)
            speed = self.completed / elapsed if elapsed > 0 and self.completed > 0 else 0.0
            remaining = max(0, self.total - self.completed)
            eta = remaining / speed if speed > 0 and self.status == "running" else 0.0
            percent = (self.completed / self.total * 100.0) if self.total else 0.0
            if self.status == "done":
                percent = 100.0

            return {
                "label": self.label,
                "command": format_command(self.command),
                "status": self.status,
                "phase": self.phase,
                "current_item": self.current_item,
                "completed": self.completed,
                "total": self.total,
                "unit": self.unit,
                "percentage": round(min(100.0, percent), 1),
                "elapsed": elapsed,
                "eta": eta,
                "speed": speed,
                "skipped": self.skipped,
                "failed": self.failed,
                "exit_code": self.exit_code,
                "logs": self.logs[-500:],
            }


class JobManager:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.job: Job | None = None

    def start(self, label: str, command: list[str], total: int, unit: str) -> Job:
        with self.lock:
            if self.job and self.job.status == "running":
                raise RuntimeError("A job is already running.")
            job = Job(label=label, command=command, total=max(0, total), unit=unit)
            self.job = job

        thread = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        thread.start()
        return job

    def _run_job(self, job: Job) -> None:
        job.add_log(f"▶ {job.label}")
        job.add_log(f"$ {format_command(job.command)}")
        try:
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            process = subprocess.Popen(
                job.command,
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
                else:
                    job.add_log(line)
            exit_code = process.wait()
            job.finish(exit_code)
            if exit_code == 0:
                job.add_log("✓ Finished successfully.")
            else:
                job.add_log(f"✗ Failed with exit code {exit_code}.")
        except Exception as exc:
            job.add_log(f"ERROR: {exc}")
            job.finish(1)

    def stop(self) -> None:
        with self.lock:
            job = self.job
        if job and job.process and job.status == "running":
            job.add_log("Stopping process...")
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
                "unit": "items",
                "percentage": 0,
                "elapsed": 0,
                "eta": 0,
                "speed": 0,
                "skipped": 0,
                "failed": 0,
                "logs": [],
            }
        return job.snapshot()


MANAGER = JobManager()


def list_state(project_value: str = "") -> dict[str, Any]:
    INPUTS_DIR.mkdir(exist_ok=True)
    PROJECTS_DIR.mkdir(exist_ok=True)
    SPEAKERS_DIR.mkdir(exist_ok=True)
    OUTPUTS_DIR.mkdir(exist_ok=True)

    inputs = sorted(relpath(path) for path in INPUTS_DIR.glob("*.txt"))
    speakers = sorted(relpath(path) for path in SPEAKERS_DIR.glob("*.wav"))
    projects = sorted(relpath(path) for path in PROJECTS_DIR.iterdir() if path.is_dir())

    translations: list[str] = []
    if project_value:
        translations_dir = resolve_project_path(project_value) / "translations"
        if translations_dir.exists():
            for child in sorted(translations_dir.iterdir()):
                if not child.is_dir():
                    continue
                manifest = child / "manifest.json"
                if manifest.exists():
                    try:
                        data = json.loads(manifest.read_text(encoding="utf-8"))
                        translations.append(str(data.get("language") or child.name.title()))
                        continue
                    except Exception:
                        pass
                translations.append(child.name.replace("_", " ").title())

    return {
        "inputs": inputs,
        "speakers": speakers,
        "projects": projects,
        "translations": translations,
        "languages": [{"code": language.code, "name": language.name} for language in LANGUAGES],
        "defaults": {
            "input": inputs[0] if inputs else "",
            "speaker": speakers[0] if speakers else "",
            "project": project_name_from_input(inputs[0]) if inputs else "projects/book",
            "source_language": "English",
            "parser_language": "en",
            "model": "qwen3:14b",
            "format": "m4b",
            "bitrate": "96k",
            "speed": "1.0",
        },
        "backend_python": backend_python(),
    }


def build_action(payload: dict[str, Any]) -> tuple[str, list[str], int, str]:
    action = safe_str(payload.get("action"))
    values = payload.get("values") or {}

    input_file = safe_str(values.get("input"))
    project = safe_str(values.get("project")) or project_name_from_input(input_file)
    source_language = safe_str(values.get("source_language"), "English")
    parser_language = safe_str(values.get("parser_language"), "en")
    model = safe_str(values.get("model"), "qwen3:14b")
    speaker = safe_str(values.get("speaker"))
    ref_text = safe_str(values.get("ref_text"))
    selected_languages = [safe_str(item) for item in values.get("languages", []) if safe_str(item)]
    audio_language = safe_str(values.get("audio_language"), "Original")
    speed = safe_str(values.get("speed"), "1.0")
    output_format = safe_str(values.get("format"), "m4b")
    bitrate = safe_str(values.get("bitrate"), "96k")

    if action == "plan":
        if not input_file:
            raise ValueError("Choose an input book first.")
        return (
            "Plan chunks",
            cli_command(["plan", "--input", input_file, "--project", project, "--language", parser_language]),
            1,
            "steps",
        )

    if action == "translate":
        if not project:
            raise ValueError("Create or choose a project first.")
        if not selected_languages:
            raise ValueError("Select at least one output language.")
        total = count_segments(project) * len(selected_languages)
        if total <= 0:
            raise ValueError("No planned segments found. Run “Plan chunks” first.")
        return (
            "Translate selected languages",
            cli_command(
                [
                    "translate",
                    "--project",
                    project,
                    "--source-language",
                    source_language,
                    "--target-languages",
                    *selected_languages,
                    "--model",
                    model,
                ]
            ),
            total,
            "segments",
        )

    if action == "synth":
        if not project:
            raise ValueError("Create or choose a project first.")
        if not speaker:
            raise ValueError("Choose a reference voice WAV.")
        if not ref_text:
            raise ValueError("Paste the exact transcript of the reference voice sample.")
        command = [
            "synth",
            "--project",
            project,
            "--ref-audio",
            speaker,
            "--ref-text",
            ref_text,
            "--speed",
            speed,
        ]
        translation = audio_language if audio_language != "Original" else None
        if translation:
            command.extend(["--translation", translation])
        total = count_segments(project, translation)
        if total <= 0:
            if translation:
                raise ValueError(f"No translated segments found for {translation}. Run translation first.")
            raise ValueError("No planned segments found. Run “Plan chunks” first.")
        return (
            "Synthesize audio",
            cli_command(command),
            total,
            "files",
        )

    if action == "package":
        if not project:
            raise ValueError("Create or choose a project first.")
        command = ["package", "--project", project, "--format", output_format, "--bitrate", bitrate]
        translation = audio_language if audio_language != "Original" else None
        if translation:
            command.extend(["--translation", translation])
        total = count_wavs(project, translation)
        if total <= 0:
            if translation:
                raise ValueError(f"No synthesized WAV files found for {translation}. Run synthesis first.")
            raise ValueError("No synthesized WAV files found. Run synthesis first.")
        return (
            "Package audiobook",
            cli_command(command),
            total,
            "files",
        )

    raise ValueError(f"Unknown action: {action}")


HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AI Audiobooks F5-TTS</title>
  <style>
    :root {
      --bg: #07111f;
      --panel: rgba(15, 23, 42, .92);
      --panel2: rgba(30, 41, 59, .88);
      --text: #e5e7eb;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --green: #22c55e;
      --red: #ef4444;
      --yellow: #f59e0b;
      --field: #020617;
      --line: rgba(148, 163, 184, .22);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background:
        radial-gradient(circle at top left, rgba(56,189,248,.18), transparent 34rem),
        radial-gradient(circle at bottom right, rgba(34,197,94,.12), transparent 30rem),
        var(--bg);
      color: var(--text);
    }
    header {
      padding: 28px 32px 10px;
      display: flex;
      justify-content: space-between;
      gap: 24px;
      align-items: flex-start;
    }
    h1 { margin: 0; font-size: 34px; letter-spacing: -.04em; }
    .sub { color: var(--muted); margin-top: 8px; }
    .pill {
      border: 1px solid var(--line);
      background: rgba(8,47,73,.72);
      color: #bae6fd;
      padding: 10px 14px;
      border-radius: 999px;
      font-weight: 700;
      white-space: nowrap;
    }
    main {
      display: grid;
      grid-template-columns: minmax(330px, 420px) minmax(520px, 1fr);
      gap: 18px;
      padding: 18px 32px 32px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 22px;
      box-shadow: 0 24px 80px rgba(0,0,0,.28);
      padding: 20px;
      backdrop-filter: blur(16px);
    }
    .card h2 { margin: 0 0 4px; font-size: 18px; letter-spacing: -.02em; }
    .hint { color: var(--muted); font-size: 13px; margin: 0 0 16px; line-height: 1.45; }
    label { display: block; font-size: 13px; color: #cbd5e1; margin: 12px 0 7px; font-weight: 700; }
    input, select, textarea {
      width: 100%;
      border: 1px solid var(--line);
      background: var(--field);
      color: var(--text);
      border-radius: 13px;
      padding: 11px 12px;
      outline: none;
      font: inherit;
    }
    textarea { min-height: 96px; resize: vertical; }
    input:focus, select:focus, textarea:focus { border-color: rgba(56,189,248,.8); box-shadow: 0 0 0 3px rgba(56,189,248,.12); }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .language-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
      margin-top: 12px;
    }
    .check {
      display: flex;
      align-items: center;
      gap: 8px;
      border: 1px solid var(--line);
      background: rgba(2,6,23,.5);
      border-radius: 12px;
      padding: 9px 10px;
      color: #dbeafe;
      font-size: 13px;
    }
    .check input { width: auto; }
    .actions {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 10px;
      margin-top: 16px;
    }
    button {
      border: 0;
      border-radius: 14px;
      padding: 12px 14px;
      background: var(--panel2);
      color: var(--text);
      cursor: pointer;
      font-weight: 800;
      transition: transform .08s ease, filter .15s ease, opacity .15s ease;
    }
    button:hover { filter: brightness(1.12); }
    button:active { transform: translateY(1px); }
    button:disabled { opacity: .45; cursor: not-allowed; }
    .primary { background: linear-gradient(135deg, #38bdf8, #0ea5e9); color: #082f49; }
    .success { background: linear-gradient(135deg, #22c55e, #86efac); color: #052e16; }
    .danger { background: linear-gradient(135deg, #ef4444, #fb7185); color: #fff7ed; }
    .wide { grid-column: 1 / -1; }
    .progress-wrap {
      background: rgba(2,6,23,.72);
      border: 1px solid var(--line);
      height: 24px;
      border-radius: 999px;
      overflow: hidden;
      margin: 16px 0 14px;
      position: relative;
    }
    .progress-fill {
      width: 0%;
      height: 100%;
      background: linear-gradient(90deg, #38bdf8, #22c55e);
      transition: width .25s ease;
    }
    .progress-label {
      position: absolute;
      inset: 0;
      display: grid;
      place-items: center;
      color: #e0f2fe;
      font-size: 12px;
      font-weight: 900;
      text-shadow: 0 1px 2px rgba(0,0,0,.55);
    }
    .stats {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
    }
    .stat {
      border: 1px solid var(--line);
      border-radius: 16px;
      padding: 12px;
      background: rgba(2,6,23,.45);
    }
    .stat b { display: block; font-size: 18px; margin-top: 3px; }
    .stat span { color: var(--muted); font-size: 12px; }
    .log {
      height: 330px;
      overflow: auto;
      background: #020617;
      border: 1px solid var(--line);
      color: #dbeafe;
      border-radius: 18px;
      padding: 14px;
      font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      white-space: pre-wrap;
    }
    .current {
      color: #bae6fd;
      background: rgba(8,47,73,.42);
      border: 1px solid rgba(56,189,248,.25);
      border-radius: 14px;
      padding: 10px 12px;
      min-height: 42px;
    }
    @media (max-width: 960px) {
      main { grid-template-columns: 1fr; padding: 16px; }
      header { padding: 22px 16px 4px; display: block; }
      .pill { display: inline-block; margin-top: 14px; }
      .language-grid, .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>AI Audiobooks F5‑TTS</h1>
      <div class="sub">Modern local GUI with resumable translation, synthesis, packaging, ETA and detailed logs.</div>
    </div>
    <div class="pill" id="statusPill">Idle</div>
  </header>

  <main>
    <section class="card">
      <h2>Project setup</h2>
      <p class="hint">Use files from <code>inputs/</code> and <code>speakers/</code>. The app runs backend commands through your project virtualenv when available.</p>

      <label>Book text file</label>
      <select id="input"></select>

      <label>Project folder</label>
      <input id="project" placeholder="projects/FuryTest" />

      <label>Reference voice WAV</label>
      <select id="speaker"></select>

      <div class="row">
        <div>
          <label>Source language</label>
          <input id="sourceLanguage" value="English" />
        </div>
        <div>
          <label>Parser language</label>
          <input id="parserLanguage" value="en" />
        </div>
      </div>

      <label>Ollama model</label>
      <input id="model" value="qwen3:14b" />

      <label>Reference transcript</label>
      <textarea id="refText" placeholder="Paste the exact words spoken in the reference WAV."></textarea>

      <button onclick="refreshState()">Refresh files</button>
    </section>

    <section class="card">
      <h2>Pipeline</h2>
      <p class="hint">Choose translation languages, then run each step. “Full pipeline” runs Plan → Translate → Synthesize → Package.</p>

      <div id="languages" class="language-grid"></div>

      <div class="row">
        <div>
          <label>Audio language to synth/package</label>
          <select id="audioLanguage"></select>
        </div>
        <div>
          <label>Voice speed</label>
          <input id="speed" value="1.0" />
        </div>
      </div>

      <div class="row">
        <div>
          <label>Output format</label>
          <select id="format"><option>m4b</option><option>mp3</option><option>wav</option></select>
        </div>
        <div>
          <label>Bitrate</label>
          <input id="bitrate" value="96k" />
        </div>
      </div>

      <div class="actions">
        <button class="primary" onclick="startAction('plan')">Plan chunks</button>
        <button class="primary" onclick="startAction('translate')">Translate selected</button>
        <button class="success" onclick="startAction('synth')">Synthesize audio</button>
        <button class="success" onclick="startAction('package')">Package audiobook</button>
        <button class="success wide" onclick="runFullPipeline()">Run full pipeline</button>
        <button class="danger wide" onclick="stopJob()">Stop running command</button>
      </div>

      <div class="progress-wrap">
        <div class="progress-fill" id="progressFill"></div>
        <div class="progress-label" id="progressLabel">0%</div>
      </div>

      <div class="current" id="currentItem">Current item: —</div>

      <div class="stats">
        <div class="stat"><span>Completed</span><b id="completed">0 / 0</b></div>
        <div class="stat"><span>Elapsed</span><b id="elapsed">00:00</b></div>
        <div class="stat"><span>ETA</span><b id="eta">—</b></div>
        <div class="stat"><span>Speed</span><b id="speedStat">0/s</b></div>
        <div class="stat"><span>Skipped</span><b id="skipped">0</b></div>
        <div class="stat"><span>Failed</span><b id="failed">0</b></div>
      </div>
    </section>

    <section class="card" style="grid-column: 1 / -1;">
      <h2>Detailed log</h2>
      <p class="hint">Completed, skipped and failed items are recorded here. Progress events are consumed by the dashboard and hidden from the noisy log.</p>
      <div class="log" id="log"></div>
    </section>
  </main>

<script>
let state = null;
let lastLog = "";
let polling = null;

function qs(id) { return document.getElementById(id); }

function fmtSeconds(seconds) {
  if (!seconds || seconds < 0) return "—";
  seconds = Math.round(seconds);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function selectedLanguageCodes() {
  return Array.from(document.querySelectorAll("[data-lang]:checked")).map(el => el.dataset.lang);
}

function selectedLanguageNames() {
  const codes = new Set(selectedLanguageCodes());
  return (state?.languages || []).filter(l => codes.has(l.code)).map(l => l.name);
}

function formValues() {
  return {
    input: qs("input").value,
    project: qs("project").value,
    speaker: qs("speaker").value,
    source_language: qs("sourceLanguage").value,
    parser_language: qs("parserLanguage").value,
    model: qs("model").value,
    ref_text: qs("refText").value.trim(),
    languages: selectedLanguageCodes(),
    audio_language: qs("audioLanguage").value,
    speed: qs("speed").value,
    format: qs("format").value,
    bitrate: qs("bitrate").value
  };
}

function fillSelect(select, values, fallback="") {
  const current = select.value || fallback;
  select.innerHTML = "";
  for (const value of values) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = value;
    select.appendChild(opt);
  }
  if (values.includes(current)) select.value = current;
  else if (values.length) select.value = values[0];
}

function renderLanguages() {
  const box = qs("languages");
  box.innerHTML = "";
  const defaults = new Set(["it", "es", "fr"]);
  for (const lang of state.languages) {
    const label = document.createElement("label");
    label.className = "check";
    label.innerHTML = `<input type="checkbox" data-lang="${lang.code}" ${defaults.has(lang.code) ? "checked" : ""}> ${lang.name} (${lang.code})`;
    label.querySelector("input").addEventListener("change", updateAudioLanguageOptions);
    box.appendChild(label);
  }
}

function updateAudioLanguageOptions() {
  const current = qs("audioLanguage").value;
  const values = ["Original", ...selectedLanguageNames(), ...(state?.translations || [])];
  const unique = [...new Set(values)];
  fillSelect(qs("audioLanguage"), unique, current || "Italian");
}

async function refreshState() {
  const project = encodeURIComponent(qs("project")?.value || "");
  const res = await fetch(`/api/state?project=${project}`);
  state = await res.json();

  fillSelect(qs("input"), state.inputs, state.defaults.input);
  fillSelect(qs("speaker"), state.speakers, state.defaults.speaker);
  if (!qs("project").value) qs("project").value = state.defaults.project;
  if (!qs("sourceLanguage").value) qs("sourceLanguage").value = state.defaults.source_language;
  if (!qs("parserLanguage").value) qs("parserLanguage").value = state.defaults.parser_language;
  if (!qs("model").value) qs("model").value = state.defaults.model;
  if (!qs("speed").value) qs("speed").value = state.defaults.speed;
  if (!qs("bitrate").value) qs("bitrate").value = state.defaults.bitrate;
  if (!document.querySelector("[data-lang]")) renderLanguages();
  updateAudioLanguageOptions();
}

qs("input").addEventListener("change", () => {
  const name = qs("input").value.split("/").pop().replace(/\.[^.]+$/, "");
  qs("project").value = `projects/${name || "book"}`;
  refreshState();
});
qs("project").addEventListener("change", refreshState);

async function startAction(action) {
  const res = await fetch("/api/start", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action, values: formValues()})
  });
  const data = await res.json();
  if (!res.ok) {
    alert(data.error || "Could not start job.");
    return false;
  }
  pollJob();
  return true;
}

async function waitForJobDone() {
  while (true) {
    const snap = await loadJob();
    if (snap.status === "done") return true;
    if (snap.status === "failed") return false;
    await new Promise(resolve => setTimeout(resolve, 800));
  }
}

async function runFullPipeline() {
  for (const action of ["plan", "translate", "synth", "package"]) {
    if (action === "translate" && selectedLanguageCodes().length === 0) continue;
    const started = await startAction(action);
    if (!started) return;
    const ok = await waitForJobDone();
    await refreshState();
    if (!ok) {
      alert(`Full pipeline stopped at ${action}. Check the log.`);
      return;
    }
  }
}

async function stopJob() {
  await fetch("/api/stop", {method: "POST"});
}

async function loadJob() {
  const res = await fetch("/api/job");
  const job = await res.json();
  renderJob(job);
  return job;
}

function renderJob(job) {
  qs("statusPill").textContent = `${job.label || "Idle"} · ${job.status}`;
  const pct = job.percentage || 0;
  qs("progressFill").style.width = `${pct}%`;
  qs("progressLabel").textContent = `${pct.toFixed ? pct.toFixed(1) : pct}%`;
  qs("currentItem").textContent = `Current item: ${job.current_item || "—"}`;
  qs("completed").textContent = `${job.completed || 0} / ${job.total || 0} ${job.unit || "items"}`;
  qs("elapsed").textContent = fmtSeconds(job.elapsed);
  qs("eta").textContent = job.status === "running" ? fmtSeconds(job.eta) : "—";
  qs("speedStat").textContent = `${(job.speed || 0).toFixed(2)}/s`;
  qs("skipped").textContent = job.skipped || 0;
  qs("failed").textContent = job.failed || 0;
  const text = (job.logs || []).join("\n");
  if (text !== lastLog) {
    qs("log").textContent = text;
    qs("log").scrollTop = qs("log").scrollHeight;
    lastLog = text;
  }
}

function pollJob() {
  if (polling) clearInterval(polling);
  loadJob();
  polling = setInterval(loadJob, 700);
}

refreshState().then(pollJob);
</script>
</body>
</html>
"""


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "F5AudiobookGUI/2.0"

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            self.write_html(HTML)
            return
        if parsed.path == "/api/state":
            query = urllib.parse.parse_qs(parsed.query)
            project = (query.get("project") or [""])[0]
            self.write_json(list_state(project))
            return
        if parsed.path == "/api/job":
            self.write_json(MANAGER.snapshot())
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if self.path == "/api/start":
            try:
                payload = self.read_json()
                label, command, total, unit = build_action(payload)
                MANAGER.start(label, command, total, unit)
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
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw or "{}")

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

    def log_message(self, format: str, *args: Any) -> None:
        # Keep terminal output focused on the URL and backend logs.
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
        try:
            webbrowser.open(url)
        except Exception as exc:
            print(f"Could not open browser automatically: {exc}", flush=True)
            print(f"Open this URL manually: {url}", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping GUI server.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
