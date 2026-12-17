import subprocess
import sys
import unittest

from curloid.models import ValidationError
from curloid.templates import resolve, validate


class TemplateTest(unittest.TestCase):
    def test_plain_urls_are_unchanged(self):
        for url in ("HTTP://localhost:8000", "https://[::1]/a%2Fb?q=1&q=2#ok"):
            with self.subTest(url=url):
                self.assertEqual(resolve(url, {}), url)

    def test_repeated_values_unicode_and_existing_escapes(self):
        self.assertEqual(
            resolve("https://example.org/a%20b/{x}/{x}?q={x}&n=%2B", {"x": "雪+%/"}),
            "https://example.org/a%20b/%E9%9B%AA%2B%25%2F/%E9%9B%AA%2B%25%2F"
            "?q=%E9%9B%AA%2B%25%2F&n=%2B",
        )

    def test_invalid_templates(self):
        for url in (
            "/relative", "ftp://example.org", "https:///path", "https://x:65536",
            "https://user:pass@x", "https://@x", "https://[broken", "https://x/%zz",
            "https://x y", "https://x/\nt", "{scheme}://x", "https://{host}/",
            "https://x/{id", "https://x/id}", "https://x/{}", "https://x/{{id}}",
            "https://x?{key}=ok", "https://x?q=1&{flag}", "https://x/#{fragment}",
        ):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                validate(url)

    def test_reports_both_mismatches(self):
        with self.assertRaisesRegex(ValidationError, "Missing variables: id.*Unexpected variables: x"):
            resolve("https://example.org/{id}", {"x": "42"})


class PreviewTest(unittest.TestCase):
    def preview(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "curloid", "run", "--dry-run", *args],
            text=True, capture_output=True,
        )

    def test_path_and_query(self):
        result = self.preview(
            "https://example.org/users/{id}?q={term}", "--var", "id=a/b",
            "--var", "term=tea & cake",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "https://example.org/users/a%2Fb?q=tea%20%26%20cake\n")
        self.assertEqual(result.stderr, "")

    def test_equals_in_value(self):
        result = self.preview("https://x/?q={term}", "--var", "term=a=b")
        self.assertEqual(result.stdout, "https://x/?q=a%3Db\n")

    def test_bad_arguments(self):
        for args, message in (
            ([], "Missing variables"),
            (["--var", "id"], "NAME=VALUE"),
            (["--var", "id=1", "--var", "id=2"], "Duplicate variable"),
        ):
            with self.subTest(args=args):
                result = self.preview("https://x/{id}", *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, "")
