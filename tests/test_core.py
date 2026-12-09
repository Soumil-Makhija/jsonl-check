from __future__ import annotations

import errno
from io import BytesIO
import json
import sys
import unittest

from jsonl_check.core import Report, scan_stream


class CoreTests(unittest.TestCase):
    def scan(self, payload, **options):
        report = Report(max_errors=options.pop('max_errors', 20))
        scan_stream(BytesIO(payload), 'sample.jsonl', report, **options)
        return report

    def test_lf_crlf_and_final_record_without_newline(self):
        report = self.scan(b'{"a":1}\n{"a":2}\r\n{"a":3}')
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (3, 3, 0))
        self.assertEqual((report.inputs_started, report.inputs_completed, report.exit_code), (1, 1, 0))

    def test_empty_input_has_zero_records(self):
        report = self.scan(b'')
        self.assertEqual(report.records, 0)
        self.assertEqual(report.exit_code, 0)
        self.assertTrue(report.to_dict()['complete'])

    def test_scalar_arrays_and_objects_are_valid_without_required_fields(self):
        report = self.scan(b'null\ntrue\nfalse\n42\n-1.5e2\n"text"\n[]\n{}\n')
        self.assertEqual((report.records, report.valid_records), (8, 8))
        self.assertEqual(report.issues, [])

    def test_nested_duplicate_keys_rejected_without_exposing_key_or_value(self):
        report = self.scan(b'{"outer":{"private-key":1,"private-key":2}}\n')
        self.assertEqual(report.invalid_records, 1)
        self.assertEqual(report.issues[0].code, 'duplicate_key')
        rendered = json.dumps(report.to_dict())
        self.assertNotIn('private-key', rendered)
        self.assertNotIn('outer', rendered)

    def test_escaped_equivalent_object_keys_are_duplicates(self):
        report = self.scan(b'{"a":1,"\\u0061":2}\n')
        self.assertEqual((report.records, report.invalid_records, report.data_errors), (1, 1, 1))
        self.assertEqual(report.issues[0].code, 'duplicate_key')

    def test_excessive_nesting_has_categorized_diagnostic(self):
        depth = sys.getrecursionlimit() + 50
        if depth > 10000:
            self.skipTest('Runtime recursion limit too high for a small bounded fixture')
        payload = b'[' * depth + b'0' + b']' * depth + b'\n'
        try:
            json.loads(payload)
        except RecursionError:
            pass
        else:
            self.skipTest('Runtime parser accepts this bounded nesting fixture')
        report = self.scan(payload)
        self.assertEqual((report.records, report.invalid_records), (1, 1))
        self.assertEqual(report.issues[0].code, 'nesting_limit')
        self.assertTrue(report.to_dict()['complete'])

    def test_runtime_integer_digit_limit_has_categorized_diagnostic(self):
        getter = getattr(sys, 'get_int_max_str_digits', None)
        limit = getter() if getter else 0
        if not limit or limit > 10000:
            self.skipTest('Runtime integer digit limit disabled or too high for bounded fixture')
        report = self.scan(b'9' * (limit + 1) + b'\n')
        self.assertEqual((report.records, report.invalid_records), (1, 1))
        self.assertEqual(report.issues[0].code, 'number_limit')
        self.assertNotIn('999999', json.dumps(report.to_dict()))

    def test_nonfinite_literals_and_float_overflow_are_rejected(self):
        report = self.scan(b'NaN\nInfinity\n-Infinity\n{"value":1e999}\n1.5e2\n')
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (5, 1, 4))
        self.assertEqual([i.code for i in report.issues], ['nonfinite_number'] * 4)

    def test_utf8_bom_blank_and_non_json_whitespace(self):
        report = self.scan(b'\xff\n\xef\xbb\xbf{}\n\n \t\r\n\xc2\xa0\n{}\n')
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (6, 1, 5))
        self.assertEqual([i.code for i in report.issues],
                         ['invalid_utf8', 'utf8_bom', 'blank_record', 'blank_record', 'invalid_json'])
        self.assertEqual([i.line for i in report.issues], [1, 2, 3, 4, 5])

    def test_malformed_record_has_correct_line_column_and_source(self):
        report = self.scan(b'{}\n{"private-value": }\n[]\n')
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (3, 2, 1))
        issue = report.issues[0]
        self.assertEqual((issue.source, issue.line, issue.column, issue.code),
                         ('sample.jsonl', 2, 19, 'invalid_json'))
        self.assertNotIn('private-value', json.dumps(report.to_dict()))

    def test_missing_required_fields_are_deduplicated_and_counted_per_issue(self):
        report = self.scan(b'{"id":null}\n{}\n', required=['id', 'name', 'name'])
        self.assertEqual((report.records, report.invalid_records, report.data_errors), (2, 2, 3))
        self.assertEqual([(i.line, i.field) for i in report.issues], [(1, 'name'), (2, 'id'), (2, 'name')])
        self.assertTrue(all(i.code == 'missing_field' for i in report.issues))

    def test_required_fields_use_literal_top_level_keys_and_reject_nonobjects(self):
        report = self.scan(b'{"a.b":0}\n{"a":{"b":0}}\n[]\nnull\n', required=['a.b'])
        self.assertEqual((report.valid_records, report.invalid_records), (1, 3))
        self.assertEqual([i.code for i in report.issues], ['missing_field', 'expected_object', 'expected_object'])

    def test_maximum_bytes_excludes_lf_crlf_and_accepts_eof(self):
        report = self.scan(b'{}\n{}\r\n{}', max_line_bytes=2)
        self.assertEqual((report.records, report.valid_records, report.exit_code), (3, 3, 0))
        larger = self.scan(b'{} \r\n{}\n', max_line_bytes=2)
        self.assertEqual((larger.records, larger.valid_records, larger.invalid_records), (2, 1, 1))
        self.assertEqual((larger.issues[0].code, larger.issues[0].line), ('line_too_large', 1))

    def test_byte_limit_counts_encoded_bytes_rather_than_characters(self):
        payload = '"é"\n"x"\n'.encode('utf-8')
        report = self.scan(payload, max_line_bytes=3)
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (2, 1, 1))
        self.assertEqual(report.issues[0].code, 'line_too_large')

    def test_oversize_line_drains_and_recovers_at_next_physical_record(self):
        class GuardedStream(BytesIO):
            calls = []

            def readline(self, size=-1):
                self.calls.append(size)
                if size <= 0 or size > 64 * 1024:
                    raise AssertionError(f'unbounded read: {size}')
                return super().readline(size)

        stream = GuardedStream(b'x' * (200 * 1024) + b'\r\n{}\n' + b'z' * 20)
        report = Report()
        scan_stream(stream, 'large.jsonl', report, max_line_bytes=8)
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (3, 1, 2))
        self.assertEqual([(i.line, i.code) for i in report.issues],
                         [(1, 'line_too_large'), (3, 'line_too_large')])
        self.assertIn(64 * 1024, stream.calls)
        self.assertFalse(stream.closed)

    def test_capped_diagnostics_continue_all_record_and_issue_counts(self):
        report = self.scan(b'{}\n{}\n{}\n', required=['a', 'b'], max_errors=1)
        self.assertEqual((report.records, report.invalid_records, report.data_errors), (3, 3, 6))
        self.assertEqual(len(report.issues), 1)
        self.assertEqual(report.to_dict()['omitted_issues'], 5)
        self.assertEqual(report.exit_code, 1)
        self.assertTrue(report.to_dict()['complete'])

    def test_zero_diagnostic_limit_still_returns_invalid_result(self):
        report = self.scan(b'bad\n{}\n', max_errors=0)
        self.assertEqual(report.issues, [])
        self.assertEqual((report.data_errors, report.invalid_records, report.exit_code), (1, 1, 1))
        self.assertEqual(report.to_dict()['omitted_issues'], 1)

    def test_midstream_io_failure_retains_prior_records_and_marks_incomplete(self):
        class FailingStream(BytesIO):
            calls = 0

            def readline(self, size=-1):
                self.calls += 1
                if self.calls == 3:
                    raise OSError(errno.EIO, 'private underlying error')
                return super().readline(size)

        stream = FailingStream(b'{}\nbad\n{}\n')
        report = Report()
        scan_stream(stream, 'failed.jsonl', report)
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (2, 1, 1))
        self.assertEqual((report.io_errors, report.inputs_started, report.inputs_completed), (1, 1, 0))
        self.assertEqual((report.issues[-1].code, report.issues[-1].line), ('io_error', 3))
        self.assertEqual(report.exit_code, 2)
        self.assertFalse(report.to_dict()['complete'])
        self.assertNotIn('private underlying error', json.dumps(report.to_dict()))
        self.assertFalse(stream.closed)

    def test_failure_while_draining_oversize_line_points_at_unfinished_line(self):
        class FailingDrain(BytesIO):
            calls = 0

            def readline(self, size=-1):
                self.calls += 1
                if self.calls == 3:
                    raise OSError(errno.EIO, 'drain failed')
                return super().readline(size)

        report = Report()
        scan_stream(FailingDrain(b'{}\nxxxxxxxxxxxxxxxxxxxx'), 'drain.jsonl', report, max_line_bytes=2)
        self.assertEqual((report.records, report.valid_records, report.invalid_records), (1, 1, 0))
        self.assertEqual((report.issues[0].code, report.issues[0].line), ('io_error', 2))
        self.assertEqual(report.exit_code, 2)


if __name__ == '__main__':
    unittest.main()
