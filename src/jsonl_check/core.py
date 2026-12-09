"""One-record-at-a-time validation. Reports never contain input record values."""

from dataclasses import asdict, dataclass, field
import errno
import json
import math
from typing import BinaryIO, Iterable


DEFAULT_MAX_LINE_BYTES = 1024 * 1024
MAX_LINE_BYTES = 64 * 1024 * 1024
MAX_ERRORS = 100_000


@dataclass(frozen=True)
class Issue:
    source: str
    line: int | None
    column: int | None
    code: str
    message: str
    field: str | None = None


@dataclass
class Report:
    max_errors: int = 20
    records: int = 0
    valid_records: int = 0
    invalid_records: int = 0
    data_errors: int = 0
    io_errors: int = 0
    inputs_started: int = 0
    inputs_completed: int = 0
    issues: list[Issue] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not 0 <= self.max_errors <= MAX_ERRORS:
            raise ValueError(f"max_errors must be between 0 and {MAX_ERRORS}")

    def add(self, issue: Issue, *, io: bool = False) -> None:
        if io:
            self.io_errors += 1
        else:
            self.data_errors += 1
        if len(self.issues) < self.max_errors:
            self.issues.append(issue)

    @property
    def exit_code(self) -> int:
        return 2 if self.io_errors else 1 if self.invalid_records else 0

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "ok": self.exit_code == 0,
            "complete": self.io_errors == 0,
            "exit_code": self.exit_code,
            "inputs_started": self.inputs_started,
            "inputs_completed": self.inputs_completed,
            "records": self.records,
            "valid_records": self.valid_records,
            "invalid_records": self.invalid_records,
            "data_errors": self.data_errors,
            "io_errors": self.io_errors,
            "issues": [asdict(issue) for issue in self.issues],
            "omitted_issues": self.data_errors + self.io_errors - len(self.issues),
        }


class _InvalidValue(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message


def _object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidValue("duplicate_key", "Object contains a duplicate key.")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise _InvalidValue("nonfinite_number", "Non-finite numbers are not accepted.")


def _float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise _InvalidValue("nonfinite_number", "Number exceeds the finite float range.")
    return parsed


def _records(stream: BinaryIO, limit: int) -> Iterable[bytes | None]:
    """Yield records, or None for oversize records; drain without retaining them.

    The limit excludes LF or CRLF terminators. Framing reads request at most
    limit + 3 bytes; draining reads request at most 64 KiB. Storage stays bounded
    independently of the physical line length.
    """
    while True:
        chunk = stream.readline(limit + 3)
        if not chunk:
            return
        if not chunk.endswith(b"\n") and len(chunk) > limit:
            while chunk and not chunk.endswith(b"\n"):
                chunk = stream.readline(64 * 1024)
            yield None
            continue
        payload = chunk[:-1] if chunk.endswith(b"\n") else chunk
        if chunk.endswith(b"\r\n"):
            payload = payload[:-1]
        yield payload if len(payload) <= limit else None


def _validate(payload: bytes | None, source: str, line: int, required: tuple[str, ...]) -> list[Issue]:
    def issue(code: str, message: str, column: int | None = None, key: str | None = None) -> Issue:
        return Issue(source, line, column, code, message, key)

    if payload is None:
        return [issue("line_too_large", "Record exceeds the configured byte limit.")]
    if payload.startswith(b"\xef\xbb\xbf"):
        return [issue("utf8_bom", "A UTF-8 byte order mark is not accepted.")]
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return [issue("invalid_utf8", "Record is not valid UTF-8.")]
    # JSON whitespace is limited to space, tab, CR and LF.
    if not text.strip(" \t\r\n"):
        return [issue("blank_record", "Blank records are not accepted.")]
    try:
        value = json.loads(text, object_pairs_hook=_object, parse_constant=_constant, parse_float=_float)
    except _InvalidValue as error:
        return [issue(error.code, error.message)]
    except json.JSONDecodeError as error:
        return [issue("invalid_json", "Record is not valid JSON.", error.colno)]
    except RecursionError:
        return [issue("nesting_limit", "Record exceeds the parser nesting limit.")]
    except ValueError:
        # Includes Python's integer digit limit; never include the input in a message.
        return [issue("number_limit", "Record exceeds the parser number limit.")]
    if required and not isinstance(value, dict):
        return [issue("expected_object", "Required fields need a top-level object.")]
    if required:
        return [issue("missing_field", "Required top-level field is absent.", key=key)
                for key in required if key not in value]
    return []


def io_issue(report: Report, source: str, error: OSError, line: int | None = None) -> None:
    reason = errno.errorcode.get(error.errno, "IO_ERROR")
    report.add(Issue(source, line, None, "io_error", f"Cannot open or read input ({reason})."), io=True)


def scan_stream(
    stream: BinaryIO,
    source: str,
    report: Report,
    *,
    required: Iterable[str] = (),
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
) -> None:
    """Append a stream's results; leave stream ownership to the caller.

    Counts refer to complete physical records. An I/O failure records the next
    uncompleted line and preserves all preceding results.
    """
    if not 1 <= max_line_bytes <= MAX_LINE_BYTES:
        raise ValueError(f"max_line_bytes must be between 1 and {MAX_LINE_BYTES}")
    fields = tuple(dict.fromkeys(required))
    line = 0
    report.inputs_started += 1
    try:
        for line, payload in enumerate(_records(stream, max_line_bytes), start=1):
            report.records += 1
            issues = _validate(payload, source, line, fields)
            if issues:
                report.invalid_records += 1
                for issue in issues:
                    report.add(issue)
            else:
                report.valid_records += 1
    except OSError as error:
        io_issue(report, source, error, line + 1)
    else:
        report.inputs_completed += 1
