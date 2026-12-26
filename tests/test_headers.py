import unittest
from unittest.mock import MagicMock, patch

from curloid.compression import accept_encoding
from curloid.headers import header_keys, parse_headers, resolve_headers
from curloid.http_client import get
from curloid.models import ValidationError


class HeaderTemplateTest(unittest.TestCase):
    def test_literal_and_dynamic_fields(self):
        headers = parse_headers([
            "Authorization: Bearer {token}", "X-Id: {Id-1}/{Id-1}",
            "X-Note: a:b=c", "X-Empty:", "X-Static: café",
        ])
        self.assertEqual(header_keys(headers), {"token", "Id-1"})
        values = {"token": "a/b+= %23&", "Id-1": "42", "urlOnly": "ignored"}
        self.assertEqual(resolve_headers(headers, values), {
            "Authorization": "Bearer a/b+= %23&", "X-Id": "42/42",
            "X-Note": "a:b=c", "X-Empty": "", "X-Static": "café",
        })
        self.assertEqual(headers["Authorization"], "Bearer {token}")

    def test_empty_and_nonrecursive_values(self):
        headers = parse_headers(["X-First:{first}", "X-Second: {second}"])
        self.assertEqual(resolve_headers(headers, {"first": "{second}", "second": ""}),
                         {"X-First": "{second}", "X-Second": ""})

    def test_invalid_assignments(self):
        for spec in (
            "secret", ":secret", " X:secret", "X :secret", "X/Bad:secret",
            "X-{id}:secret", "hOSt:secret", "content-LENGTH:secret",
            "TRANSFER-encoding:secret", "X:secret{", "X:secret}", "X:secret{}",
            "X:secret{{x}}", "X:secret{bad.name}", "X:secret{0id}",
        ):
            with self.subTest(spec=spec), self.assertRaises(ValidationError) as error:
                _ = parse_headers([spec])
            self.assertNotIn("secret", str(error.exception))

    def test_duplicate_names(self):
        for name in ("X-Key", "x-key"):
            with self.assertRaises(ValidationError):
                _ = parse_headers(["X-Key: abc", name + ": def"])

    def test_missing_case_sensitive_variables(self):
        with self.assertRaisesRegex(ValidationError, "Missing variables: Key"):
            _ = resolve_headers({"X-Test": "{Key}"}, {"key": "other"})

    def test_invalid_raw_and_substituted_values(self):
        for char in ("\r", "\n", "\t", "\x00", "\x1f", "\x7f", "\x85", "雪"):
            value = "secret" + char
            with self.subTest(char=char):
                with self.assertRaises(ValidationError) as error:
                    _ = parse_headers(["X-Token: " + value])
                self.assertNotIn("secret", str(error.exception))
                with self.assertRaises(ValidationError) as error:
                    _ = resolve_headers({"X-Token": "{value}"}, {"value": value})
                self.assertNotIn("secret", str(error.exception))


class HeaderTransportTest(unittest.TestCase):
    @patch("curloid.http_client.HTTPConnection")
    def test_invalid_fields_never_connect(self, connection: MagicMock):
        for fields in ({"Host": "other"}, {"content-length": "2"},
                       {"Transfer-Encoding": "chunked"}, {"X": "line\r\n other"},
                       {"X": "1", "x": "2"}, {"X-X:": "value"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                _ = get("http://example.org/", headers=fields)
        connection.assert_not_called()

    @patch("curloid.http_client.HTTPSConnection")
    def test_outbound_fields_and_no_redirect(self, connection: MagicMock):
        request = MagicMock()
        response = MagicMock(status=302)
        response.configure_mock(**{"getheaders.return_value": [("Location", "https://other.example/")],
                                   "read.return_value": b""})
        connection.configure_mock(**{
            "return_value.getresponse.return_value.__enter__.return_value": response,
            "return_value.request": request,
        })
        fields = {"Authorization": "Bearer test+a/b=", "X-Static": "a:b"}
        result = get("https://example.org/a%2Fb", headers=fields)
        self.assertNotIn("Accept-Encoding", fields)
        request.assert_called_once_with(
            "GET", "/a%2Fb", headers={**fields, "Accept-Encoding": accept_encoding()}
        )
        self.assertEqual(result.status, 302)
