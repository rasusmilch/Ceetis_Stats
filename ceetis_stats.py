#!/usr/bin/env python3
"""
Compute test yield from Ceetis-style text reports.

- Walks a directory tree for .txt files (or processes a single file).
- Parses header fields:
    Unit under test: ...
    Date/Time: ...
    Serial number: ...
- Detects overall result from the final line with "P A S S E D" or "F A I L E D".
- Deduplicates by (unit_under_test, serial_number), using the most recent Date/Time.
- Outputs:
    * Yield by Unit Under Test
    * Overall yield
    * List of failed units (latest result)
    * List of units with multiple results (rework/retest history)
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import sys
from typing import Dict, Iterable, List, Optional, Tuple


# Regular expressions for parsing fields
UNIT_RE = re.compile(r"^Unit\s+under\s+test:\s*(.+)$", re.IGNORECASE)
SERIAL_RE = re.compile(r"^Serial\s+number:\s*(.+)$", re.IGNORECASE)
DATETIME_RE = re.compile(r"^Date/Time:\s*(.+)$", re.IGNORECASE)

# Final overall result. These look for spaced letters anywhere in the line.
PASS_RE = re.compile(r"P\s*A\s*S\s*S\s*E\s*D", re.IGNORECASE)
FAIL_RE = re.compile(r"F\s*A\s*I\s*L\s*E\s*D", re.IGNORECASE)


@dataclass
class TestRecord:
    """Single test result parsed from a text report file."""

    unit_under_test: str
    serial_number: str
    date_time: datetime
    result: str  # "PASS" or "FAIL"
    file_path: Path


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Compute yield statistics from Weetech text report files. "
            "If given a directory, walks it recursively and groups yield by unit under test."
        )
    )
    parser.add_argument(
        "path",
        type=Path,
        help="Path to a directory of .txt reports (or a single .txt file).",
    )
    parser.add_argument(
        "-p",
        "--prefix",
        help=(
            "Optional filename prefix. Only files whose NAME starts with this prefix "
            "will be parsed."
        ),
    )
    parser.add_argument(
        "--ext",
        default=".txt",
        help="File extension to consider (default: .txt, case-insensitive).",
    )
    return parser.parse_args()


def parse_datetime_string(value: str) -> Optional[datetime]:
    """Parse Weetech-style Date/Time field into a datetime object.

    Example input: '3/26/2025 3:02:43 PM'
    """
    value = value.strip()
    formats = [
        "%m/%d/%Y %I:%M:%S %p",  # 12-hour with AM/PM
        "%m/%d/%Y %H:%M:%S",     # 24-hour variant, just in case
    ]
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def parse_report_file(file_path: Path) -> Optional[TestRecord]:
    """Parse a single .txt report file into a TestRecord.

    Returns None and logs a warning if required fields are missing or unreadable.
    """
    unit_under_test = None
    serial_number = None
    date_time: Optional[datetime] = None
    result: Optional[str] = None

    try:
        with file_path.open(encoding="utf-8", errors="ignore") as infile:
            for line in infile:
                stripped = line.strip()

                if unit_under_test is None:
                    match = UNIT_RE.match(stripped)
                    if match:
                        unit_under_test = match.group(1).strip()
                        continue

                if date_time is None:
                    match = DATETIME_RE.match(stripped)
                    if match:
                        date_time = parse_datetime_string(match.group(1))
                        continue

                if serial_number is None:
                    match = SERIAL_RE.match(stripped)
                    if match:
                        serial_number = match.group(1).strip()
                        continue

                if result is None:
                    if PASS_RE.search(line):
                        result = "PASS"
                    elif FAIL_RE.search(line):
                        result = "FAIL"
        # done reading file

    except OSError as exc:
        print(f"Warning: Could not read file {file_path}: {exc}", file=sys.stderr)
        return None

    if not unit_under_test or not serial_number or not date_time or not result:
        print(
            "Warning: Missing required fields in "
            f"{file_path} "
            f"(unit={unit_under_test!r}, serial={serial_number!r}, "
            f"date_time={date_time!r}, result={result!r})",
            file=sys.stderr,
        )
        return None

    return TestRecord(
        unit_under_test=unit_under_test,
        serial_number=serial_number,
        date_time=date_time,
        result=result,
        file_path=file_path,
    )


def iter_report_files(root: Path, ext: str, prefix: Optional[str]) -> Iterable[Path]:
    """Yield matching report files under root.

    - If root is a file, yields it if it matches extension and prefix.
    - If root is a directory, walks it recursively and yields matching files.
    """
    ext = ext.lower()
    if not ext.startswith("."):
        ext = "." + ext

    if root.is_file():
        if root.suffix.lower() == ext and (prefix is None or root.name.startswith(prefix)):
            yield root
        return

    if not root.is_dir():
        print(f"Error: {root} is neither a file nor a directory.", file=sys.stderr)
        return

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() != ext:
            continue
        if prefix is not None and not path.name.startswith(prefix):
            continue
        yield path


def compute_yield(
    records: List[TestRecord],
) -> Tuple[Dict[str, Dict[str, int]], int, int, Dict[Tuple[str, str], List[TestRecord]], Dict[Tuple[str, str], TestRecord]]:
    """Compute yield statistics and detect duplicates.

    Returns:
        stats_by_uut: dict[uut][result] -> count
        overall_pass: total passes (latest results only)
        overall_fail: total fails  (latest results only)
        duplicates: dict[(uut, serial)] -> list of all records (len>1 only)
        latest_by_key: dict[(uut, serial)] -> latest TestRecord
    """
    records_by_key: Dict[Tuple[str, str], List[TestRecord]] = defaultdict(list)
    for record in records:
        key = (record.unit_under_test, record.serial_number)
        records_by_key[key].append(record)

    latest_by_key: Dict[Tuple[str, str], TestRecord] = {}
    duplicates: Dict[Tuple[str, str], List[TestRecord]] = {}

    for key, key_records in records_by_key.items():
        # Sort by date-time ascending; last entry is most recent
        key_records.sort(key=lambda r: r.date_time)
        latest_by_key[key] = key_records[-1]
        if len(key_records) > 1:
            duplicates[key] = key_records

    stats_by_uut: Dict[str, Dict[str, int]] = defaultdict(lambda: {"PASS": 0, "FAIL": 0})
    overall_pass = 0
    overall_fail = 0

    for (uut, _serial), record in latest_by_key.items():
        if record.result not in ("PASS", "FAIL"):
            continue  # ignore anything unexpected
        stats_by_uut[uut][record.result] += 1
        if record.result == "PASS":
            overall_pass += 1
        else:
            overall_fail += 1

    return stats_by_uut, overall_pass, overall_fail, duplicates, latest_by_key


def print_summary(
    stats_by_uut: Dict[str, Dict[str, int]],
    overall_pass: int,
    overall_fail: int,
) -> None:
    """Print yield summary by Unit Under Test and overall."""
    print("Yield summary by Unit Under Test")
    print("================================\n")

    for uut in sorted(stats_by_uut.keys()):
        counts = stats_by_uut[uut]
        passed = counts["PASS"]
        failed = counts["FAIL"]
        total = passed + failed
        yield_pct = (passed / total * 100.0) if total else 0.0

        print(f"{uut}")
        print(f"  Total unique serials (latest results): {total}")
        print(f"  Passed: {passed}")
        print(f"  Failed: {failed}")
        print(f"  Yield:  {yield_pct:.2f}%\n")

    print("Overall summary")
    print("===============")
    total_overall = overall_pass + overall_fail
    print(f"Total unique serials (latest results): {total_overall}")
    print(f"Passed: {overall_pass}")
    print(f"Failed: {overall_fail}")
    if total_overall:
        overall_yield = overall_pass / total_overall * 100.0
        print(f"Overall yield: {overall_yield:.2f}%")
    print()


def print_failed_units(latest_by_key: Dict[Tuple[str, str], TestRecord]) -> None:
    """Print list of failed units based on their latest result."""
    failed_records = [
        record for record in latest_by_key.values() if record.result == "FAIL"
    ]
    print("Failed units (based on latest result per unit+serial)")
    print("=====================================================")
    if not failed_records:
        print("No failed units found.\n")
        return

    # Sort in a stable order: by UUT, then serial, then time
    failed_records.sort(
        key=lambda r: (r.unit_under_test, r.serial_number, r.date_time)
    )
    for record in failed_records:
        dt_str = record.date_time.isoformat(sep=" ")
        print(
            f"{record.unit_under_test}  "
            f"SN={record.serial_number}  "
            f"{dt_str}  "
            f"RESULT={record.result}  "
            f"FILE={record.file_path}"
        )
    print()


def print_duplicates(
    duplicates: Dict[Tuple[str, str], List[TestRecord]]
) -> None:
    """Print units that have more than one test result (rework/retest)."""
    if not duplicates:
        print("No units with multiple results (no rework/retest detected).")
        return

    print("Units with multiple results (rework/retest history)")
    print("===================================================")

    for (uut, serial) in sorted(duplicates.keys()):
        records = duplicates[(uut, serial)]
        # Ensure sorted by time ascending
        records.sort(key=lambda r: r.date_time)

        print(f"{uut}  SN={serial}")
        for idx, record in enumerate(records):
            dt_str = record.date_time.isoformat(sep=" ")
            is_latest = (idx == len(records) - 1)
            latest_flag = "  <-- LATEST (used for yield)" if is_latest else ""
            print(
                f"  {dt_str}  RESULT={record.result:4}  FILE={record.file_path}{latest_flag}"
            )
        print()


def main() -> None:
    args = parse_args()

    files = list(iter_report_files(args.path, args.ext, args.prefix))
    if not files:
        print("No matching report files found.", file=sys.stderr)
        sys.exit(1)

    records: List[TestRecord] = []
    for file_path in files:
        record = parse_report_file(file_path)
        if record is not None:
            records.append(record)

    if not records:
        print("No valid test records parsed from input files.", file=sys.stderr)
        sys.exit(1)

    (
        stats_by_uut,
        overall_pass,
        overall_fail,
        duplicates,
        latest_by_key,
    ) = compute_yield(records)

    print_summary(stats_by_uut, overall_pass, overall_fail)
    print_failed_units(latest_by_key)
    print_duplicates(duplicates)


if __name__ == "__main__":
    main()
