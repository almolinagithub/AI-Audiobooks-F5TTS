import io
import unittest
from contextlib import redirect_stdout

from f5_audiobooks.progress import emit_progress, parse_progress_line


class ProgressEventTests(unittest.TestCase):
    def test_progress_event_round_trip(self):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            emit_progress(
                phase="translate",
                status="completed",
                current=2,
                total=10,
                item="000002.txt",
                language="Italian",
            )

        event = parse_progress_line(buffer.getvalue().strip())
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event["phase"], "translate")
        self.assertEqual(event["status"], "completed")
        self.assertEqual(event["current"], 2)
        self.assertEqual(event["total"], 10)
        self.assertEqual(event["item"], "000002.txt")
        self.assertEqual(event["language"], "Italian")


if __name__ == "__main__":
    unittest.main()

