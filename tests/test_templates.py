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

    def test_literal_hosts_preserve_spelling_and_ports(self):
        for host in ("[::1]", "[2001:db8::1]:8080", "127.0.0.1:8000", "Bücher.example.",
                     "xn--bcher-kva.example:443", "example.org.:8443", "localhost"):
            with self.subTest(host=host):
                self.assertEqual(resolve(f"https://{host}/{{id}}", {"id": "42"}),
                                 f"https://{host}/42")
        self.assertEqual(resolve("https://{region}.bücher.example.:8443", {"region": "eu"}),
                         "https://eu.bücher.example.:8443")

    def test_malformed_literal_hosts_are_rejected(self):
        for host in ("bad..name", "-bad.example", "bad-.example:80", ".example",
                     "example..", "bad_name", "a" * 64 + ".com", "999.0.0.1"):
            with self.subTest(host=host):
                with self.assertRaises(ValidationError):
                    validate(f"https://{host}/")
                with self.assertRaises(ValidationError):
                    _ = resolve(f"https://{host}/users/{{id}}", {"id": "42"})

    def test_repeated_values_unicode_and_existing_escapes(self):
        self.assertEqual(
            resolve("https://example.org/a%20b/{x}/{x}?q={x}&n=%2B", {"x": "雪+%/"}),
            "https://example.org/a%20b/%E9%9B%AA%2B%25%2F/%E9%9B%AA%2B%25%2F"
            + "?q=%E9%9B%AA%2B%25%2F&n=%2B",
        )

    def test_invalid_templates(self):
        for url in (
            "/relative", "ftp://example.org", "https:///path", "https://x:65536",
            "https://user:pass@x", "https://@x", "https://[broken", "https://x/%zz",
            "https://x y", "https://x/\nt", "http{scheme}://x", "https://x:8{port}/",
            "https://x/{id", "https://x/id}", "https://x/{}", "https://x/{{id}}",
            "https://x?{key}=ok", "https://x?q=1&{flag}", "https://x/#{fragment}",
        ):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                validate(url)

    def test_scheme_and_port_placeholders(self):
        template = "{scheme}://{host}:{port}"
        validate(template)
        self.assertEqual(resolve(template, {"scheme": "http", "host": "localhost", "port": "8080"}),
                         "http://localhost:8080")
        self.assertEqual(resolve(template, {"scheme": "https", "host": "api.example.com", "port": ""}),
                         "https://api.example.com")
        with self.assertRaisesRegex(ValidationError, "Missing variables: port"):
            _ = resolve(template, {"scheme": "https", "host": "api.example.com"})
        self.assertEqual(resolve("{Scheme}://[::1]:8000", {"Scheme": "HTTP"}), "HTTP://[::1]:8000")
        for port in ("", "1", "65535"):
            expected = ":" + port if port else ""
            self.assertEqual(resolve("https://[::1]:{Port}/", {"Port": port}),
                             f"https://[::1]{expected}/")

    def test_mixed_components_are_case_sensitive(self):
        template = "{Scheme}://{Host}:{Port}/{scheme}?addr={Host}&p={Port}&term={q}"
        values = {"Scheme": "https", "Host": "[::1]", "Port": "", "scheme": "a/b", "q": "a&b"}
        self.assertEqual(resolve(template, values),
                         "https://[::1]/a%2Fb?addr=%5B%3A%3A1%5D&p=&term=a%26b")

    def test_invalid_schemes_and_ports(self):
        for scheme in ("", "ftp", "file", "http:", "http://x", "https ", "http+s"):
            with self.subTest(scheme=scheme), self.assertRaises(ValidationError):
                _ = resolve("{s}://x/", {"s": scheme})
        for port in ("0", "65536", "+1", "-1", "８", " 80", "8/0", "9" * 5000, "80#"):
            with self.subTest(port=port[:12]), self.assertRaises(ValidationError):
                _ = resolve("http://x:{p}", {"p": port})
        for url in ("http://x:0", "http://x:", "http://x:８", "http://[::1]:0"):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                validate(url)

    def test_host_types_and_fixed_ports(self):
        for host in ("api.example.org", "localhost", "127.0.0.1", "[::1]", "[2001:db8::1]"):
            with self.subTest(host=host):
                self.assertEqual(resolve("HTTP://{Host}:8080/?", {"Host": host}),
                                 f"HTTP://{host}:8080/?")

    def test_host_names_are_case_sensitive(self):
        self.assertEqual(
            resolve("https://{Region}.example.com:8443/{region}?q={Region}",
                    {"Region": "us-east", "region": "a/b"}),
            "https://us-east.example.com:8443/a%2Fb?q=us-east",
        )
        with self.assertRaisesRegex(ValidationError, "Missing variables: Host"):
            _ = resolve("https://{Host}/", {"host": "example.org"})

    def test_same_value_in_host_path_and_query(self):
        self.assertEqual(
            resolve("https://{ip}/{ip}?q={ip}", {"ip": "[::1]"}),
            "https://[::1]/%5B%3A%3A1%5D?q=%5B%3A%3A1%5D",
        )

    def test_invalid_host_values(self):
        for host in (
            "", " ", "https://example.org", "user@x", "x:80", "x/y", "x?q", "x#f",
            r"x\y", "x%2Fy", "bad\nname", ".x", "x..y", "x.", "-x", "x-", "a_b",
            "a" * 64, ".".join(["x" * 63] * 4), "256.0.0.1", "127.1", "::1",
            "[::1]:80", "[bad]", "[::1%25zone]", "[127.0.0.1]", "{other}",
        ):
            with self.subTest(host=host), self.assertRaises(ValidationError):
                _ = resolve("http://{host}:8080/", {"host": host})
        for label in ("", "a.b", "[::1]", "name:80"):
            with self.subTest(label=label), self.assertRaises(ValidationError):
                _ = resolve("https://{region}.example.org", {"region": label})

    def test_invalid_host_templates(self):
        for url in ("http://{host}:{port}0", "http://{user}@x", "http://{host}..com",
                    "https://{host}:-1", "https://{bad name}", "https://{host}.bad-"):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                validate(url)

    def test_reports_both_mismatches(self):
        with self.assertRaisesRegex(ValidationError, "Missing variables: id.*Unexpected variables: x"):
            _ = resolve("https://example.org/{id}", {"x": "42"})


class PreviewTest(unittest.TestCase):
    def preview(self, *args: str):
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


class BaseURLTest(unittest.TestCase):
    def test_base_alone_and_query_only(self):
        base = "https://[::1]:8443/v1/"
        self.assertEqual(resolve("{API-root}", {"API-root": base}), base)
        self.assertEqual(
            resolve("{API-root}?q={q}", {"API-root": base, "q": "a&b"}),
            base + "?q=a%26b",
        )

    def test_path_prefix_and_escaping(self):
        template = "{Base}/users/{id}?q={term}&page=%2F"
        for trailing in ("", "/", "///"):
            with self.subTest(trailing=trailing):
                values = {"Base": "http://localhost:8080/a//b%20c" + trailing,
                          "id": "a/b", "term": "tea & cake"}
                self.assertEqual(resolve(template, values),
                                 "http://localhost:8080/a//b%20c/users/a%2Fb?q=tea%20%26%20cake&page=%2F")
        self.assertEqual(resolve("{base}//other.example", {"base": "https://x/v1/"}),
                         "https://x/v1/other.example")

    def test_repeated_base_is_escaped_in_query(self):
        self.assertEqual(resolve("{b}/?next={b}", {"b": "https://x/v1"}),
                         "https://x/v1/?next=https%3A%2F%2Fx%2Fv1")

    def test_invalid_bases_and_suffixes(self):
        for base in ("", "/", "localhost", "https://", "ftp://x", "https://u:p@x",
                     "http://bad..name", "http://x:0", "http://x?", "http://x?a=1",
                     "http://x#", "http://x/#frag", "http://x/{id}", "{scheme}://x",
                     "https://{host}", "https://x/a b", "https://x/%zz"):
            with self.subTest(base=base), self.assertRaises(ValidationError):
                _ = resolve("{base}/users", {"base": base})
        for template in ("{base}users", "{base}:8080/", "{base}?{key}=1", "{base}/#{x}",
                         "{base}/bad%xx", "{base}/{{id}}"):
            with self.subTest(template=template), self.assertRaises(ValidationError):
                validate(template)
        with self.assertRaisesRegex(ValidationError, "Missing variables: Base"):
            _ = resolve("{Base}/users", {"base": "http://localhost"})
