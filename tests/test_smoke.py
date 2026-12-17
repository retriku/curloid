import subprocess
import sys
import unittest


class CLISmokeTest(unittest.TestCase):
    def test_help_lists_commands(self):
        result = subprocess.run(
            [sys.executable, "-m", "curloid", "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ("run", "save", "list", "delete"):
            with self.subTest(command=command):
                self.assertIn(command, result.stdout.split())
