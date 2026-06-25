import unittest

from f5_audiobooks.text import ChunkOptions, build_chunks, normalize_text


class TextPipelineTests(unittest.TestCase):
    def test_normalizer_repairs_hyphenated_line_breaks_and_acronyms(self):
        text = "This is an AI audio-\nbook test.No space after sentence."
        normalized = normalize_text(text)
        self.assertIn("audiobook", normalized)
        self.assertIn("A.I.", normalized)
        self.assertIn("test. No", normalized)

    def test_normalizer_does_not_break_urls_or_hyphenated_project_names(self):
        text = "Visit https://github.com/SWivid/F5-TTS for AI-Audiobooks notes."
        normalized = normalize_text(text)
        self.assertIn("https://github.com/SWivid/F5-TTS", normalized)
        self.assertIn("AI-Audiobooks", normalized)

    def test_chunker_respects_small_byte_budget(self):
        text = normalize_text(
            "Dr. Ada paused. This is a short sentence. "
            "This sentence is intentionally longer, with commas, pauses, and enough words to need splitting."
        )
        chunks = build_chunks(text, ChunkOptions(max_bytes=90, target_bytes=60, max_speech_tokens=25))
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(chunk.bytes <= 90 for chunk in chunks))
        self.assertTrue(chunks[0].text.startswith("Dr. Ada"))


if __name__ == "__main__":
    unittest.main()
