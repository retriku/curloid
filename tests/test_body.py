import json
import unittest

from curloid.body import body_keys, resolve_body
from curloid.models import ValidationError


class BodyTest(unittest.TestCase):
    def test_raw_utf8_and_nonrecursive_values(self):
        template = '雪 / {item} + {item} = {empty}\n{"literal":1}'
        self.assertEqual(body_keys(template, is_json=False), {"item", "empty"})
        values = {"item": "{other}&b", "other": "ignored", "empty": ""}
        self.assertEqual(resolve_body(template, values, is_json=False),
                         '雪 / {other}&b + {other}&b = \n{"literal":1}'.encode())
        self.assertEqual(resolve_body("", {}, is_json=False), b"")

    def test_json_substitution_only_in_values(self):
        template = r'{"{key}" : ["prefix {v}",{"a\":{k}":"\u007bv\u007d"}], "keep":"\u0061"}'
        self.assertEqual(body_keys(template, is_json=True), {"v"})
        value = '雪\n"quoted"\\{next}\x00'
        result = resolve_body(template, {"v": value, "next": "ignored"}, is_json=True)
        self.assertEqual(json.loads(result), {
            "{key}": ["prefix " + value, {'a":{k}': value}], "keep": "a",
        })
        self.assertIn(br'"keep":"\u0061"', result)

    def test_preserve_number_tokens_duplicate_keys_and_whitespace(self):
        template = ' { "id": ' + "9" * 5000 + ', "id":1.2300e+999, "a": -0, "x":"{X}" }\n'
        result = resolve_body(template, {"X": "12"}, is_json=True)
        self.assertEqual(result, template.replace("{X}", "12").encode())

    def test_root_json_values(self):
        for literal in ("null", "false", "10.0", "[]", "{}", '"雪"'):
            self.assertEqual(resolve_body(literal, {}, is_json=True), literal.encode())
        self.assertEqual(resolve_body('"{x}"', {"x": "false"}, is_json=True), b'"false"')

    def test_invalid_json_diagnostics_do_not_echo_data(self):
        for template in ('{"secret":{x}}', '{"secret":', '["secret", NaN]', 'Infinity',
                         '["secret", -Infinity]', '["secret"] extra', "", "[" * 2000,
                         r'{"secret":"\ud800"}', r'{"\udfff":"secret"}'):
            with self.subTest(template=template[:20]), self.assertRaises(ValidationError) as error:
                _ = body_keys(template, is_json=True)
            self.assertNotIn("secret", str(error.exception))

    def test_missing_values_and_invalid_unicode(self):
        for template, mode in (("{x}", False), ('["{x}"]', True)):
            with self.assertRaisesRegex(ValidationError, "Missing variables: x"):
                _ = resolve_body(template, {"X": "ignored"}, is_json=mode)
            with self.assertRaises(ValidationError):
                _ = resolve_body(template, {"x": "\ud800"}, is_json=mode)
