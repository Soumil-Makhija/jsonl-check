from __future__ import annotations

from contextlib import redirect_stdout
import errno
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from jsonl_check.cli import main


PROJECT = Path(__file__).resolve().parents[1]


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def invoke(self, *args, payload=b''):
        environment = os.environ.copy()
        environment['PYTHONPATH'] = str(PROJECT / 'src')
        return subprocess.run(
            [sys.executable, '-m', 'jsonl_check', *map(str, args)], input=payload,
            cwd=self.root, env=environment, capture_output=True, timeout=10,
        )

    def test_default_stdin_and_json_schema(self):
        result = self.invoke('--json', payload=b'{}\n42\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report['schema_version'], report['records'], report['valid_records']), (1, 2, 2))
        self.assertTrue(report['ok'])
        self.assertTrue(report['complete'])
        self.assertEqual(result.stderr, b'')

    def test_explicit_stdin_text_and_invalid_exit_one(self):
        result = self.invoke('-', payload=b'{}\nnot-json\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn(b'"<stdin>":2:1: invalid_json', result.stdout)
        self.assertIn(b'2 record(s): 1 valid, 1 invalid', result.stdout)
        self.assertEqual(result.stderr, b'')

    def test_multiple_file_paths_aggregate_counts_and_preserve_inputs(self):
        first = self.root / 'first.jsonl'
        second = self.root / 'second.jsonl'
        first.write_bytes(b'{}\n[]\n')
        second.write_bytes(b'bad\n{}\n')
        result = self.invoke(first, second, '--json')
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report['records'], report['valid_records'], report['invalid_records']), (4, 3, 1))
        self.assertEqual((report['inputs_started'], report['inputs_completed']), (2, 2))
        self.assertEqual(report['issues'][0]['source'], str(second))
        self.assertEqual(first.read_bytes(), b'{}\n[]\n')
        self.assertEqual(second.read_bytes(), b'bad\n{}\n')

    def test_missing_file_sets_exit_two_but_other_inputs_continue(self):
        result = self.invoke(self.root / 'absent.jsonl', '-', '--json', payload=b'{}\n')
        self.assertEqual(result.returncode, 2)
        report = json.loads(result.stdout)
        self.assertEqual((report['records'], report['valid_records']), (1, 1))
        self.assertEqual((report['inputs_started'], report['inputs_completed']), (2, 1))
        self.assertEqual(report['io_errors'], 1)
        self.assertFalse(report['complete'])
        self.assertEqual(report['issues'][0]['code'], 'io_error')

    def test_require_repeat_and_error_cap_count_all_missing_fields(self):
        result = self.invoke('--json', '--require', 'id', '--require', 'id', '--require', 'name',
                             '--max-errors', '1', payload=b'{}\n{}\n')
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual((report['data_errors'], report['invalid_records'], report['omitted_issues']), (4, 2, 3))
        self.assertEqual(len(report['issues']), 1)

    def test_invalid_limits_and_repeated_stdin_are_argument_errors(self):
        for args in [('--max-errors', '-1'), ('--max-errors', '100001'),
                     ('--max-line-bytes', '0'), ('--max-line-bytes', '67108865'),
                     ('--max-line-bytes', 'nonsense'), ('-', '-')]:
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b'')
                self.assertIn(b'error:', result.stderr)

    def test_byte_limit_cli_recovers_and_zero_error_limit_keeps_status(self):
        result = self.invoke('--json', '--max-line-bytes', '2', '--max-errors', '0',
                             payload=b'123456\r\n{}\n')
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual((report['records'], report['valid_records'], report['invalid_records']), (2, 1, 1))
        self.assertEqual(report['issues'], [])
        self.assertEqual(report['omitted_issues'], 1)

    def test_midstream_stdin_failure_produces_partial_json_and_exit_two(self):
        class FailingStream(BytesIO):
            calls = 0

            def readline(self, size=-1):
                self.calls += 1
                if self.calls == 2:
                    raise OSError(errno.EIO, 'private failure')
                return super().readline(size)

        output = StringIO()
        with mock.patch('jsonl_check.cli.sys.stdin', SimpleNamespace(buffer=FailingStream(b'{}\n{}\n'))):
            with redirect_stdout(output):
                code = main(['--json'])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual((report['records'], report['valid_records'], report['io_errors']), (1, 1, 1))
        self.assertEqual(report['issues'][0]['line'], 2)
        self.assertFalse(report['complete'])
        self.assertNotIn('private failure', output.getvalue())

    def test_file_close_failure_does_not_double_count_started_input(self):
        class FailingClose(BytesIO):
            def __exit__(self, *args):
                super().__exit__(*args)
                raise OSError(errno.EIO, 'private close failure')

        output = StringIO()
        with mock.patch('jsonl_check.cli.Path.open', return_value=FailingClose(b'{}\n')):
            with redirect_stdout(output):
                code = main(['synthetic.jsonl', '--json'])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual((report['inputs_started'], report['inputs_completed']), (1, 1))
        self.assertEqual((report['records'], report['valid_records'], report['io_errors']), (1, 1, 1))
        self.assertFalse(report['complete'])
        self.assertEqual(report['issues'][0]['code'], 'io_error')
        self.assertNotIn('private close failure', output.getvalue())

    def test_version_requires_no_input(self):
        result = self.invoke('--version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip())


if __name__ == '__main__':
    unittest.main()
