# AI-Audiobooks-F5TTS

Local audiobook generation with [F5-TTS](https://github.com/SWivid/F5-TTS), optional multi-language translation through Ollama, robust long-form text chunking, resumable processing, and a modern browser GUI with a real progress dashboard.

The project is designed for people who want to turn long `.txt` books into audiobooks while staying local-first.

## What it does

- Cleans and normalizes exported book text.
- Splits long books into speech-friendly chunks.
- Translates one book into multiple output languages in one run.
- Generates audio with F5-TTS voice cloning.
- Packages WAV chunks into `.m4b`, `.mp3`, or `.wav`.
- Resumes interrupted work by skipping completed chunks.
- Shows live progress:
  - percentage completed;
  - current item / total items;
  - ETA;
  - elapsed time;
  - processing speed;
  - skipped items;
  - failed items;
  - detailed logs.
- Includes an integrated browser audio player for generated package files and WAV chunks.

## Why F5-TTS?

F5-TTS is a flow-matching TTS system with strong zero-shot voice cloning. This project wraps the F5-TTS Python API with a long-form audiobook workflow: planning, translation, synthesis, packaging, progress tracking, and resumability.

Important quality notes:

- Use a clean reference voice sample.
- Keep reference audio short; around 10–12 seconds is ideal.
- Paste the exact transcript of the reference audio.
- Long books must be chunked before synthesis.
- Each translated language should ideally use a reference voice sample in that language.

## Requirements

Recommended:

- macOS Apple Silicon or Linux/Windows with Python support.
- Python 3.10 or 3.11.
- `ffmpeg`.
- Optional: Ollama for local translation.

Install `ffmpeg` on macOS:

```bash
brew install ffmpeg
```

Install Ollama if you want translation:

```bash
ollama pull qwen3:14b
```

Make sure Ollama is running before translation:

```bash
ollama serve
```

## Installation

Clone the repo:

```bash
git clone https://github.com/YOUR_USERNAME/AI-Audiobooks-F5TTS.git
cd AI-Audiobooks-F5TTS
```

Create a virtual environment:

```bash
python3.11 -m venv f5-env
source f5-env/bin/activate
```

Install dependencies:

```bash
pip install --upgrade pip
pip install -r requirements.txt
```

If you are on Apple Silicon and need to reinstall PyTorch manually:

```bash
pip install torch torchaudio
pip install f5-tts
```

## Folder layout

```text
inputs/       Put source .txt books here.
speakers/     Put reference voice WAV files here.
projects/     Generated plans, chunks, translations and WAV files.
outputs/      Final .m4b / .mp3 / .wav audiobooks.
```

These folders are ignored by git except for `.gitkeep` placeholders, so books, voices, generated audio, and model artifacts are not committed by default.

## Quick start with the GUI

Launch the browser GUI:

```bash
source f5-env/bin/activate
python -m f5_audiobooks gui
```

If the browser does not open automatically, open the printed URL manually:

```text
http://127.0.0.1:8765/
```

The GUI runs locally in your browser and executes backend commands through `f5-env/bin/python` when that environment exists.

### GUI workflow

1. Put your book in `inputs/`, for example:

   ```text
   inputs/FuryTest.txt
   ```

2. Put your reference voice sample in `speakers/`, for example:

   ```text
   speakers/MyVoice.wav
   ```

3. Start the GUI:

   ```bash
   python -m f5_audiobooks gui
   ```

4. Select the book and voice WAV.

5. Confirm the source language. For Italian input, set:

   ```text
   Source language: Italian
   Parser language code: it
   ```

   This is important. If an Italian book is accidentally translated “from English,” the translated output and resulting audio can become unintelligible.

6. Press `Plan chunks`.

7. Select every output language you want, for example Italian, English, Spanish, and French.

8. Press `Translate selected`.

9. Paste the exact transcript of the reference voice sample.

10. Press `Synthesize selected`.

11. Press `Package selected`.

Or press `Full multi-language pipeline` to plan, translate, synthesize, and package every selected language.

The progress dashboard shows percentage, current item, total items, ETA, elapsed time, speed, skipped items, failed items, and detailed logs.

The integrated audio player appears below the progress dashboard. After synthesis/package, press `Refresh files` or wait for the GUI refresh, then click `Play` beside any generated file.

## CLI workflow

You can also use everything from the terminal.

### 1. Plan the book

```bash
python -m f5_audiobooks plan \
  --input "inputs/FuryTest.txt" \
  --language en
```

This creates:

```text
projects/FuryTest/
  clean_text.txt
  manifest.json
  segments.jsonl
  chunks/
```

### 2. Translate to multiple languages

```bash
python -m f5_audiobooks translate \
  --project "projects/FuryTest" \
  --source-language English \
  --target-languages it es fr \
  --model "qwen3:14b"
```

Outputs:

```text
projects/FuryTest/translations/italian/
projects/FuryTest/translations/spanish/
projects/FuryTest/translations/french/
```

If you omit `--target-languages`, the program asks how many languages you want and which ones:

```bash
python -m f5_audiobooks translate \
  --project "projects/FuryTest" \
  --source-language English \
  --model "qwen3:14b"
```

### 3. Synthesize audio

Original language:

```bash
python -m f5_audiobooks synth \
  --project "projects/FuryTest" \
  --ref-audio "speakers/MyVoice.wav" \
  --ref-text "Exact words spoken in the reference WAV."
```

Translated language:

```bash
python -m f5_audiobooks synth \
  --project "projects/FuryTest" \
  --translation Italian \
  --ref-audio "speakers/MyItalianVoice.wav" \
  --ref-text "Exact words spoken in the Italian reference WAV."
```

Existing WAV chunks are skipped unless you pass `--force`.

For clearer output, prefer:

- a clean mono WAV reference sample;
- 10–12 seconds of speech;
- no music or background noise;
- an exact reference transcript;
- a reference voice in the same language as the generated audiobook when possible.

### 4. Package the audiobook

Original language:

```bash
python -m f5_audiobooks package \
  --project "projects/FuryTest" \
  --format m4b \
  --bitrate 96k
```

Translated language:

```bash
python -m f5_audiobooks package \
  --project "projects/FuryTest" \
  --translation Italian \
  --format m4b \
  --bitrate 96k
```

Output:

```text
outputs/FuryTest_italian.m4b
```

## Text parsing and tokenization

The parser is designed for long books, not only short demo prompts.

It handles:

- Unicode normalization;
- quote and dash cleanup;
- hyphenated line-break repair;
- paragraph preservation;
- abbreviation-aware sentence splitting;
- fallback phrase splitting for very long sentences;
- UTF-8 byte budgets;
- estimated speech-token budgets;
- per-chunk JSONL metadata.

Default chunking settings:

```toml
target_bytes = 520
max_bytes = 780
target_speech_tokens = 110
max_speech_tokens = 160
```

For dense prose, lower these values. For simpler narration, you can raise them.

## Progress and logging

The GUI reads structured progress events emitted by the backend.

For long runs it tracks:

- completed items;
- skipped items;
- failed items;
- current phase;
- current file/chunk;
- elapsed time;
- estimated time remaining;
- items per second.

This makes translation and synthesis easier to monitor and safer to resume.

The application is designed to recover from individual chunk failures:

- failed translation chunks are recorded and skipped later;
- failed TTS chunks are logged and the next chunk continues;
- completed chunks are reused on retry;
- package steps continue for other languages when possible.

If a language partially fails, review the GUI log. Fix the cause, then rerun the same operation; completed chunks will be skipped.

## Troubleshooting

### The GUI opens but translation fails

Make sure Ollama is running:

```bash
ollama serve
```

Make sure the model exists:

```bash
ollama pull qwen3:14b
```

### “No planned segments found”

Run `Plan chunks` first, or:

```bash
python -m f5_audiobooks plan --input "inputs/FuryTest.txt" --language en
```

### “No translated segments found”

Run translation before synthesizing a translated language.

### “No synthesized WAV files found”

Run synthesis before packaging.

### F5-TTS is not installed

Activate the environment and reinstall:

```bash
source f5-env/bin/activate
pip install -r requirements.txt
```

### The voice sounds wrong

Check the reference WAV:

- clean voice only;
- no music;
- no background noise;
- no strong reverb;
- one speaker;
- ideally 10–12 seconds;
- exact transcript pasted into the GUI/CLI.

## License notes

This project scaffold is released under the MIT License.

F5-TTS itself is MIT licensed, but the official pretrained models are documented by the F5-TTS maintainers as CC-BY-NC due to training data. Check model licensing before commercial use.
