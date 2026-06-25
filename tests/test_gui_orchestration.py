import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from f5_audiobooks import gui


class GuiOrchestrationTests(unittest.TestCase):
    def test_source_language_target_is_not_translated_but_is_synthesized(self):
        values = {
            "project": "projects/book",
            "source_language": "Italian",
            "languages": ["it", "en", "fr"],
            "speaker": "speakers/ref.wav",
            "ref_text": "Ciao mondo.",
            "speed": "1.0",
            "format": "m4b",
            "bitrate": "96k",
            "model": "qwen3:14b",
        }

        with patch.object(gui, "count_segments", return_value=3):
            steps, total = gui.build_full_followup_steps(values)

        labels = [step.label for step in steps]
        commands = [" ".join(step.command) for step in steps]

        self.assertEqual(total, 24)
        self.assertIn("Synthesize original audio", labels)
        self.assertTrue(any("--target-languages en fr" in command for command in commands))
        self.assertTrue(any("--translation en" in command for command in commands))
        self.assertTrue(any("--translation fr" in command for command in commands))
        self.assertFalse(any("--translation it" in command for command in commands))

    def test_audio_listing_includes_outputs_and_project_wavs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outputs = root / "outputs"
            project = root / "projects" / "book"
            wavs = project / "wav_translations" / "english"
            outputs.mkdir(parents=True)
            wavs.mkdir(parents=True)
            (outputs / "book_english.m4b").write_bytes(b"demo")
            (wavs / "000001.wav").write_bytes(b"demo")

            with (
                patch.object(gui, "APP_ROOT", root),
                patch.object(gui, "OUTPUTS_DIR", outputs),
                patch.object(gui, "PROJECTS_DIR", root / "projects"),
                patch.object(gui, "MEDIA_ROOTS", (outputs.resolve(), (root / "projects").resolve())),
            ):
                files = gui.list_audio_files("projects/book")

        labels = [item["label"] for item in files]
        self.assertTrue(any(label.endswith("outputs/book_english.m4b") for label in labels))
        self.assertTrue(any(label.endswith("projects/book/wav_translations/english/000001.wav") for label in labels))


if __name__ == "__main__":
    unittest.main()
