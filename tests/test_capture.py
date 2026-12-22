import json
import unittest

from curloid.capture import CaptureError, extract, validate_captures
from curloid.models import Response, ValidationError


class HeaderCaptureTest(unittest.TestCase):
    def test_first_case_insensitive_match_even_when_empty(self):
        response = Response(200, b"not json", (
            ("X-Request-ID", "first"), ("x-request-id", "second"),
            ("X-Empty", ""), ("x-empty", "later"),
        ))
        self.assertEqual(
            extract(response, ["requestId=X-REQUEST-ID", "empty=x-Empty"], []),
            {"requestId": "first", "empty": ""},
        )
        self.assertEqual(response.body_bytes, b"not json")

    def test_missing_header_discards_partial_output(self):
        response = Response(200, b"secret", (("X-User", "secret"),))
        with self.assertRaises(CaptureError) as error:
            _ = extract(response, ["user=X-User", "missing=X-Missing"], [])
        self.assertNotIn("secret", str(error.exception))

    def test_invalid_assignments_and_duplicates(self):
        for headers, paths in (
            (["x"], []), (["x="], []), (["1bad=X"], []), (["=X"], []),
            (["a=Bad Name"], []), (["x=Auth:token"], []), (["x=X\n"], []),
            (["x=X", "x=Y"], []), (["x=X"], ["x=$"]), ([], ["x=$", "x=$.user"]),
        ):
            with self.subTest(headers=headers, paths=paths), self.assertRaises(ValidationError):
                validate_captures(headers, paths)


class JsonCaptureTest(unittest.TestCase):
    def test_mixed_capture(self):
        body = b'{"users":[{"id":123,"name.first":"Ada","meta":{"x=y":true}}]}'
        response = Response(200, body, (("X-ID", "abc"),))
        paths = ["userId=$.users[0].id", 'name=$.users[0]["name.first"]',
                 "flag=$['users'][0].meta['x=y']"]
        self.assertEqual(extract(response, ["id=x-id"], paths),
                         {"id": "abc", "userId": "123", "name": "Ada", "flag": "true"})
        self.assertEqual(response.body_bytes, body)

    def test_escaped_keys(self):
        body = json.dumps({"it's": {"a\"b": {"": "ok"}}}).encode()
        path = r"""x=$['it\'s']["a\"b"]['']"""
        self.assertEqual(extract(Response(200, body), [], [path]), {"x": "ok"})

    def test_root_scalars_keep_exact_text(self):
        for literal, expected in (
            (b'""', ""), (b'"false"', "false"), (b"false", "false"), (b"true", "true"),
            (b"1.2300e+10", "1.2300e+10"), (b"-0", "-0"), (b"1" * 5000, "1" * 5000),
            (json.dumps("a\n雪").encode(), "a\n雪"),
        ):
            with self.subTest(literal=literal[:20]):
                self.assertEqual(extract(Response(200, literal), [], ["v=$"]), {"v": expected})

    def test_runtime_failures_do_not_expose_values(self):
        for body, selector in (
            (b'{"secret":', "$"), (b'"secret"', "$.missing"),
            (b'{"x":"secret"}', "$[0]"), (b'["secret"]', "$[1]"),
            (b'{"x":"secret"}', "$"), (b"null", "$"), (b"[]", "$"),
            (b"NaN", "$"), (b"Infinity", "$"), (b"-Infinity", "$"),
            (b"\xff", "$"), (br'"\ud800"', "$"), (b"[" * 2000, "$"),
        ):
            with self.subTest(body=body[:20], selector=selector):
                with self.assertRaises(CaptureError) as error:
                    _ = extract(Response(200, body), [], ["v=" + selector])
                self.assertNotIn("secret", str(error.exception))

    def test_invalid_selectors(self):
        for path in ("", "user", "$.", "$..a", "$[*]", "$[-1]", "$[01]", "$[",
                     "$[0:2]", "$[name]", "$.a?", '$["key"', r'$["bad\q"]', "$.a x"):
            with self.subTest(path=path), self.assertRaises(ValidationError):
                validate_captures([], ["x=" + path])

    def test_quoted_keys_require_valid_unicode(self):
        for spec in (r'id=$["\ud800"]', r"id=$['\udfff']"):
            with self.subTest(spec=spec), self.assertRaises(ValidationError):
                validate_captures([], [spec])

        pair = r'id=$["\ud83d\ude00"]'
        validate_captures([], [pair])
        response = Response(200, '{"😀":42}'.encode("utf-8"))
        self.assertEqual(extract(response, [], [pair]), {"id": "42"})
