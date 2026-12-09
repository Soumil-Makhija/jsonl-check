"""Command-line entry point. Data goes to stdout; argument errors to stderr."""

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .core import DEFAULT_MAX_LINE_BYTES, MAX_ERRORS, MAX_LINE_BYTES, Report, io_issue, scan_stream


def _bounded_int(minimum: int, maximum: int):
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("must be an integer") from None
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"must be between {minimum} and {maximum}")
        return number
    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check UTF-8 JSON Lines without modifying inputs.")
    parser.add_argument("paths", nargs="*", help="input files; '-' reads stdin (default)")
    parser.add_argument("--require", action="append", default=[], metavar="KEY",
                        help="require a literal top-level field; repeat for more fields")
    parser.add_argument("--json", action="store_true", help="print a versioned JSON report")
    parser.add_argument("--max-line-bytes", type=_bounded_int(1, MAX_LINE_BYTES), default=DEFAULT_MAX_LINE_BYTES,
                        help="maximum record bytes excluding LF/CRLF (default: 1048576, max: 67108864)")
    parser.add_argument("--max-errors", type=_bounded_int(0, MAX_ERRORS), default=20,
                        help="maximum retained diagnostics; all records are checked (default: 20)")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def _text(report: Report) -> str:
    lines = []
    for issue in report.issues:
        location = json.dumps(issue.source, ensure_ascii=True)
        if issue.line is not None:
            location += f":{issue.line}"
        if issue.column is not None:
            location += f":{issue.column}"
        field = "" if issue.field is None else " Field: " + json.dumps(issue.field, ensure_ascii=True)
        lines.append(f"{location}: {issue.code}: {issue.message}{field}")
    omitted = report.data_errors + report.io_errors - len(report.issues)
    if omitted:
        lines.append(f"{omitted} additional diagnostic(s) omitted.")
    lines.append(f"{report.records} record(s): {report.valid_records} valid, "
                 f"{report.invalid_records} invalid; {report.data_errors} data issue(s), "
                 f"{report.io_errors} I/O error(s).")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    paths = args.paths or ["-"]
    if paths.count("-") > 1:
        parser.error("stdin ('-') may only be listed once")
    report = Report(max_errors=args.max_errors)
    for source in paths:
        options = {"required": args.require, "max_line_bytes": args.max_line_bytes}
        if source == "-":
            scan_stream(sys.stdin.buffer, "<stdin>", report, **options)
        else:
            try:
                stream = Path(source).open("rb")
            except OSError as error:
                report.inputs_started += 1
                io_issue(report, source, error)
                continue
            try:
                with stream:
                    scan_stream(stream, source, report, **options)
            except OSError as error:
                # A close failure must not count the input as opened twice.
                io_issue(report, source, error)
    output = json.dumps(report.to_dict(), ensure_ascii=True, indent=2) if args.json else _text(report)
    try:
        print(output, flush=True)
    except (BrokenPipeError, OSError):
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 2
    return report.exit_code
