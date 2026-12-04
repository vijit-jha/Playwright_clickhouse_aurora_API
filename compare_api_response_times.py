#!/usr/bin/env python3
"""Compare Aurora vs ClickHouse API response time CSV exports.

Usage:
    python3 compare_api_response_times.py
    python3 compare_api_response_times.py --aurora /path/to/aurora.csv --clickhouse /path/to/clickhouse.csv --output /path/to/report.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import re
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

DEFAULT_AURORA = Path('/Users/vijit/Documents/Playwright/output/aurora/api_response_times.csv')
DEFAULT_CLICKHOUSE = Path('/Users/vijit/Documents/Playwright/output/clickhouse/api_response_times.csv')
DEFAULT_OUTPUT = Path('/Users/vijit/Documents/Playwright/output/api_response_time_comparison_report.csv')

HEADER = [
    'Record Type', 'Tab', 'Payload IDs', 'API Endpoint (Aurora)', 'API Endpoint (Clickhouse)',
    'Method', 'Aurora Status Code', 'Clickhouse Status Code', 'Status Match',
    'Aurora Response Time (ms)', 'Clickhouse Response Time (ms)',
    'Response Time Delta (ms)', 'Response Time Change (%)', 'Faster Environment', 'Date Range', 'Notes'
]


def normalize_date_range(raw_value: str) -> str:
    value = (raw_value or '').strip()
    if not value:
        return ''

    match = re.search(r"start':\s*'([^']+)'\s*,\s*'end':\s*'([^']+)'", value)
    if match:
        start = match.group(1)
        end = match.group(2)
        try:
            start_date = start[:10]
            end_date = end[:10]
            return f'{start_date} to {end_date}'
        except (TypeError, ValueError):
            return value

    if ' to ' in value:
        return value

    return value


def infer_date_range(aurora_rows: Iterable[Dict[str, str]], clickhouse_rows: Iterable[Dict[str, str]]) -> str:
    ranges = []
    for rows in (aurora_rows, clickhouse_rows):
        for row in rows:
            value = normalize_date_range((row.get('Date Range') or '').strip())
            if value:
                ranges.append(value)

    if not ranges:
        return ''

    unique = list(dict.fromkeys(ranges))
    if len(unique) == 1:
        return unique[0]
    return '; '.join(unique)


def clean_row(raw_row: Dict[str, str]) -> Dict[str, str]:
    return {k: (v.strip() if isinstance(v, str) else '') for k, v in raw_row.items()}


def read_csv_rows(path: Path) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    with path.open('r', newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        for raw_row in reader:
            if raw_row is None:
                continue
            row = clean_row(raw_row)
            if not any((value or '').strip() for value in row.values()):
                continue
            rows.append(row)
    return rows


def row_key(row: Dict[str, str]) -> Tuple[str, str, str]:
    return (
        (row.get('Tab') or '').strip(),
        (row.get('Method') or '').strip(),
        (row.get('Payload IDs') or '').strip(),
    )


def as_int(value: str, default: str = '') -> str:
    try:
        return str(int(float(value))) if value not in ('', None) else default
    except (TypeError, ValueError):
        return default


def as_float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float('nan')


def build_report(
    aurora_rows: Iterable[Dict[str, str]], clickhouse_rows: Iterable[Dict[str, str]], date_range: str = ''
) -> List[Dict[str, str]]:
    aurora_rows_list = list(aurora_rows)
    clickhouse_rows_list = list(clickhouse_rows)
    aurora_map = {row_key(r): r for r in aurora_rows_list}
    clickhouse_map = {row_key(r): r for r in clickhouse_rows_list}
    matched_keys = sorted(set(aurora_map) & set(clickhouse_map))
    aurora_only_keys = sorted(set(aurora_map) - set(clickhouse_map))
    effective_date_range = date_range or infer_date_range(aurora_rows_list, clickhouse_rows_list)

    report_rows: List[Dict[str, str]] = []

    for key in matched_keys:
        ra = aurora_map[key]
        rc = clickhouse_map[key]

        aur_status = as_int(ra.get('Status Code', ''))
        chi_status = as_int(rc.get('Status Code', ''))
        aur_time = as_float(ra.get('Response Time (ms)', ''))
        chi_time = as_float(rc.get('Response Time (ms)', ''))

        delta = chi_time - aur_time
        pct_change = (delta / aur_time * 100.0) if aur_time not in (0.0, float('nan')) and math.isfinite(aur_time) else 0.0
        faster_environment = 'Equal'
        if chi_time < aur_time:
            faster_environment = 'Clickhouse'
        elif chi_time > aur_time:
            faster_environment = 'Aurora'

        status_match = 'YES' if aur_status == chi_status else 'NO'
        notes = []
        if aur_status != chi_status:
            notes.append(f'Status mismatch: Aurora={aur_status}, Clickhouse={chi_status}')
        if math.isfinite(delta):
            notes.append(f'Response delta {delta:.2f} ms ({pct_change:.2f}%)')
        if not notes:
            notes.append('Same status and comparable response time')

        report_rows.append({
            'Record Type': 'MATCHED',
            'Tab': ra.get('Tab', ''),
            'Payload IDs': ra.get('Payload IDs', ''),
            'API Endpoint (Aurora)': ra.get('API Endpoint', ''),
            'API Endpoint (Clickhouse)': rc.get('API Endpoint', ''),
            'Method': ra.get('Method', ''),
            'Aurora Status Code': aur_status,
            'Clickhouse Status Code': chi_status,
            'Status Match': status_match,
            'Aurora Response Time (ms)': f'{aur_time:.2f}' if math.isfinite(aur_time) else '',
            'Clickhouse Response Time (ms)': f'{chi_time:.2f}' if math.isfinite(chi_time) else '',
            'Response Time Delta (ms)': f'{delta:.2f}' if math.isfinite(delta) else '',
            'Response Time Change (%)': f'{pct_change:.2f}' if math.isfinite(pct_change) else '',
            'Faster Environment': faster_environment,
            'Date Range': normalize_date_range(ra.get('Date Range', '') or rc.get('Date Range', '')) or effective_date_range,
            'Notes': '; '.join(notes),
        })

    for key in aurora_only_keys:
        row = aurora_map[key]
        aur_status = as_int(row.get('Status Code', ''))
        aur_time = as_float(row.get('Response Time (ms)', ''))
        report_rows.append({
            'Record Type': 'AURORA_ONLY',
            'Tab': row.get('Tab', ''),
            'Payload IDs': row.get('Payload IDs', ''),
            'API Endpoint (Aurora)': row.get('API Endpoint', ''),
            'API Endpoint (Clickhouse)': '',
            'Method': row.get('Method', ''),
            'Aurora Status Code': aur_status,
            'Clickhouse Status Code': '',
            'Status Match': 'N/A',
            'Aurora Response Time (ms)': f'{aur_time:.2f}' if math.isfinite(aur_time) else '',
            'Clickhouse Response Time (ms)': '',
            'Response Time Delta (ms)': '',
            'Response Time Change (%)': '',
            'Faster Environment': 'Aurora Only',
            'Date Range': normalize_date_range(row.get('Date Range', '')) or effective_date_range,
            'Notes': 'Present in Aurora data, not found in Clickhouse CSV',
        })

    aurora_total = sum(as_float(r.get('Response Time (ms)', '')) for r in aurora_rows if as_float(r.get('Response Time (ms)', '')) == as_float(r.get('Response Time (ms)', '')))
    clickhouse_total = sum(as_float(r.get('Response Time (ms)', '')) for r in clickhouse_rows if as_float(r.get('Response Time (ms)', '')) == as_float(r.get('Response Time (ms)', '')))

    aurora_avg = aurora_total / max(len([r for r in aurora_rows if as_float(r.get('Response Time (ms)', '')) == as_float(r.get('Response Time (ms)', ''))]), 1)
    clickhouse_avg = clickhouse_total / max(len([r for r in clickhouse_rows if as_float(r.get('Response Time (ms)', '')) == as_float(r.get('Response Time (ms)', ''))]), 1)

    status_mismatch_count = sum(1 for key in matched_keys if as_int(aurora_map[key].get('Status Code', '')) != as_int(clickhouse_map[key].get('Status Code', '')))
    clickhouse_faster_count = sum(
        1 for key in matched_keys
        if as_float(clickhouse_map[key].get('Response Time (ms)', '')) < as_float(aurora_map[key].get('Response Time (ms)', ''))
    )
    aurora_faster_count = sum(
        1 for key in matched_keys
        if as_float(clickhouse_map[key].get('Response Time (ms)', '')) > as_float(aurora_map[key].get('Response Time (ms)', ''))
    )

    report_rows.append({
        'Record Type': 'SUMMARY',
        'Tab': 'OVERALL',
        'Payload IDs': '',
        'API Endpoint (Aurora)': '',
        'API Endpoint (Clickhouse)': '',
        'Method': '',
        'Aurora Status Code': '',
        'Clickhouse Status Code': '',
        'Status Match': '',
        'Aurora Response Time (ms)': '',
        'Clickhouse Response Time (ms)': '',
        'Response Time Delta (ms)': '',
        'Response Time Change (%)': '',
        'Faster Environment': '',
        'Date Range': effective_date_range,
        'Notes': (
            f'Comparison date range: {effective_date_range or "N/A"}; '
            f'Matched APIs: {len(matched_keys)}; Status mismatches: {status_mismatch_count}; '
            f'Aurora avg response: {aurora_avg:.2f} ms; Clickhouse avg response: {clickhouse_avg:.2f} ms; '
            f'Clickhouse faster: {clickhouse_faster_count}; Aurora faster: {aurora_faster_count}; '
            f'Aurora-only unmatched rows: {len(aurora_only_keys)}'
        ),
    })
    return report_rows


def write_report(output_path: Path, rows: List[Dict[str, str]]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=HEADER)
        writer.writeheader()
        writer.writerows(rows)


def print_detailed_summary(rows: List[Dict[str, str]]) -> None:
    print('\nDetailed comparison result')
    print('=' * 90)
    for row in rows:
        if row['Record Type'] == 'SUMMARY':
            continue
        print(f"{row['Record Type']}: Tab={row['Tab']} | Payload={row['Payload IDs']} | Method={row['Method']}")
        print(f"  Aurora: status={row['Aurora Status Code']} time={row['Aurora Response Time (ms)']} ms | "
              f"ClickHouse: status={row['Clickhouse Status Code']} time={row['Clickhouse Response Time (ms)']} ms")
        print(f"  Delta: {row['Response Time Delta (ms)']} ms ({row['Response Time Change (%)']}%) | "
              f"Faster: {row['Faster Environment']} | Status match: {row['Status Match']}")
        print(f"  Notes: {row['Notes']}")
        print('-' * 90)

    summary_row = next((r for r in rows if r['Record Type'] == 'SUMMARY'), None)
    if summary_row:
        print('Summary:')
        print(f"  {summary_row['Notes']}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Compare Aurora and ClickHouse API response time exports.')
    parser.add_argument('--aurora', type=Path, default=DEFAULT_AURORA, help='Aurora CSV path')
    parser.add_argument('--clickhouse', type=Path, default=DEFAULT_CLICKHOUSE, help='ClickHouse CSV path')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT, help='Output comparison CSV path')
    parser.add_argument('--date-range', type=str, default='', help='Optional manual date range to include in the report (for example: 2025-09-01 to 2026-09-01)')
    parser.add_argument('--quiet', action='store_true', help='Write the report without printing detailed lines')
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    aurora_rows = read_csv_rows(args.aurora)
    clickhouse_rows = read_csv_rows(args.clickhouse)

    if not aurora_rows:
        raise FileNotFoundError(f'No rows found in Aurora file: {args.aurora}')
    if not clickhouse_rows:
        raise FileNotFoundError(f'No rows found in ClickHouse file: {args.clickhouse}')

    report_rows = build_report(aurora_rows, clickhouse_rows, args.date_range)
    write_report(args.output, report_rows)

    if not args.quiet:
        print_detailed_summary(report_rows)
        print(f'\nReport saved to: {args.output}')
    else:
        print(f'Report saved to: {args.output}')


if __name__ == '__main__':
    main()
