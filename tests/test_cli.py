import contextlib
import io
import unittest

from agentcontent.__main__ import main


class CliTests(unittest.TestCase):
    def test_all_modules_import_and_help_works(self):
        import agentcontent.cli  # noqa: F401  (catches syntax errors in command code)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), self.assertRaises(SystemExit) as raised:
            main(["run", "--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--from", buffer.getvalue())

    def test_replay_missing_run(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["replay", "khong-ton-tai"]), 1)


if __name__ == "__main__":
    unittest.main()
