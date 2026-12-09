# JSONL Check

Check UTF-8 JSON Lines files before importing a dataset or consuming an event log.
Reports identify the source, physical line, error category and syntax column where
available. Input record values are never included in diagnostics. Files are read
without rewriting them, and no network calls are made.

Python 3.11+; no runtime dependencies.

```sh
python3 -m pip install .
jsonl-check examples/valid.jsonl --require id
jsonl-check examples/invalid.jsonl --require id --json
```

The valid example has two valid records and exits `0`. The invalid example exits
`1`: line 1 repeats a key, line 2 lacks `id`, and line 3 contains `NaN`.

Multiple files share one report and diagnostic cap. With no paths, or an explicit
`-`, the CLI reads binary stdin. A single `-` may appear among file paths.

```sh
cat events.jsonl | jsonl-check --require event_id --json
jsonl-check first.jsonl second.jsonl --max-errors 50
jsonl-check events.jsonl --max-line-bytes 2097152
python3 -m jsonl_check examples/valid.jsonl
```

Use `--` before a path that starts with a dash. To inspect a file literally named
`-`, pass `./-`. JSON and text reports go to stdout; argument errors go to stderr.
If saving a report, use a different output path: shell redirection to an input
file can truncate it before this program starts.

## Validation rules

The [JSON Lines format](https://jsonlines.org/) uses UTF-8, one JSON value per
physical line, and LF or CRLF terminators. A final record without a terminator is
accepted. An empty file has zero records and passes; an empty physical line fails.
Scalars, arrays and `null` are accepted as well as objects.

This validator also applies explicit strictness and parser limits:

- Reject malformed JSON, invalid UTF-8, a UTF-8 BOM at the beginning of any record,
  blank records and duplicate object keys at any depth. Duplicate detection uses
  decoded keys, so `"a"` and `"\u0061"` conflict.
- Reject `NaN`, `Infinity`, `-Infinity` and numbers whose exponent overflows
  Python's finite float range. Very small floats may underflow to zero. This is
  a finite-number policy, not arbitrary-precision numeric validation.
- `--require KEY` checks a literal top-level field. Repeat it for several fields;
  duplicate requirements are counted once. A present field may be `null`.
  Requirements on non-object values produce `expected_object`. Dots in field names
  are literal; there is no JSONPath or nested-path interpretation.
- The record limit defaults to **1 MiB**, excludes the LF or CRLF terminator, and
  can be configured from 1 byte through 64 MiB. An oversized record is drained in
  bounded chunks and produces one `line_too_large` issue; following lines are
  still checked. Limits count UTF-8 bytes rather than Unicode characters.
- Parser nesting and integer-digit limits are reported as data issues. Those
  limits depend on the Python runtime. The tool does not validate JSON Schema,
  field types, Unicode normalization, application rules or escaped lone surrogates.

## Reports and exits

| Exit | Meaning |
| --- | --- |
| `0` | All inputs read successfully; every record passed |
| `1` | All inputs read successfully; at least one record failed validation |
| `2` | Invalid arguments, an input I/O failure, or an output failure |

I/O failures take precedence over data failures and retain prior results. A data
issue does not stop the scan. `--max-errors N` limits stored diagnostics, not the
number of records checked; default 20, allowed range 0 through 100000. With zero,
the report still counts every issue and returns the appropriate failure exit.

JSON reports contain `schema_version: 1`, `ok`, `complete`, `exit_code`, input and
record counts, issue counts, `issues`, and `omitted_issues`. `complete` means no I/O
errors occurred, even when data is invalid. Each retained issue has `source`,
`line`, `column`, `code`, `message`, and `field` (nullable). Physical lines and
syntax columns are one-based; syntax columns count decoded characters.

One invalid record can have several missing-field issues, so `data_errors` can
exceed `invalid_records`. `inputs_completed` counts inputs read through EOF.
On a mid-record I/O failure, only preceding complete physical records are counted,
and the I/O issue identifies the next unfinished line. A line whose record already
has a syntax or encoding failure is not checked for missing fields.

Text reports escape source paths and required field names to keep control
characters out of terminals. Reports still contain supplied source names and
required field names; inspect them before sharing.

## Python API and architecture

```python
from io import BytesIO
from jsonl_check.core import Report, scan_stream

report = Report(max_errors=10)
scan_stream(BytesIO(b'{"id":1}\n{"name":"missing"}\n'), "sample", report,
            required=("id",))
print(report.to_dict())
```

`scan_stream` accepts a blocking binary stream and leaves ownership to its caller.
Reuse a `Report` to aggregate inputs. `core.py` frames physical records with bounded
`readline` calls, uses strict decoding and JSON parser hooks, and retains only the
configured number of diagnostics. `cli.py` owns file opening and report output.

Memory does not grow with the number of records: one bounded record and its parsed
Python representation are processed at a time, plus retained diagnostics and
required keys. Parser objects, decoded text and JSON serialization add overhead;
`--max-line-bytes` is not a process-memory cap. Draining oversized lines uses up to
64 KiB chunks. There is no total file-size, CPU-time or record-count budget. Stdin
waits for EOF, and input paths may refer to blocking streams. Reads can update
filesystem access times. This is a validator, not an execution sandbox or a
consistent filesystem snapshot.

## Development

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

CI installs the package and runs synthetic scanner and CLI tests on Linux and
Windows with Python 3.11 and 3.14. No private datasets or provider credentials are
needed. This milestone handles uncompressed files and stdin; optional future work
is gzip streams and JSON Schema validation. Directories are not traversed.
