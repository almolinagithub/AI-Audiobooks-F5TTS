import json
import tempfile
from pathlib import Path
import unittest

from f5_audiobooks.languages import dedupe_languages, resolve_language
from f5_audiobooks.pipeline import load_segments
from f5_audiobooks.translate import write_translated_chunks


class MultiLanguageTranslationTests(unittest.TestCase):
    def test_language_resolution_accepts_numbers_codes_and_names(self):
        self.assertEqual(resolve_language("2").name, "Italian")
        self.assertEqual(resolve_language("it").name, "Italian")
        self.assertEqual(resolve_language("Spanish").code, "es")

    def test_language_dedupe_handles_commas_and_repeated_names(self):
        languages = dedupe_languages(["it, es", "Italian", "French"])
        self.assertEqual([language.name for language in languages], ["Italian", "Spanish", "French"])

    def test_translated_chunks_are_written_per_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            language = resolve_language("it")
            segments = [
                {
                    "id": "000001",
                    "text": "Hello.",
                    "translated_text": "Ciao.",
                    "chars": 5,
                    "bytes": 5,
                    "words": 1,
                    "punctuation": 1,
                    "speech_tokens": 2,
                }
            ]

            output = write_translated_chunks(project, segments, language=language)

            self.assertEqual(output, project / "translations" / "italian" / "segments.jsonl")
            self.assertTrue((project / "translations" / "italian" / "chunks" / "000001.txt").exists())

            loaded = load_segments(project, translation="it")
            self.assertEqual(loaded[0]["translated_text"], "Ciao.")

            manifest = json.loads((project / "translations" / "italian" / "manifest.json").read_text())
            self.assertEqual(manifest["language"], "Italian")


if __name__ == "__main__":
    unittest.main()

