#!/usr/bin/env python3
"""Describe Terraform errors without publishing provider strings or source snippets."""
from itertools import islice
import os
from pathlib import Path
import re
import sys

from summary_fields import DIAGNOSTICS, FILENAME, address, object_events, section


def categories(text):
    return [label for pattern, label in DIAGNOSTICS if re.search(pattern, text, re.I)]


def diagnostic_lines(path):
    for event in object_events(path):
        diagnostic = event.get('diagnostic')
        if event.get('type') != 'diagnostic' or not isinstance(diagnostic, dict):
            continue
        severity = diagnostic.get('severity')
        if severity not in ('error', 'warning'):
            continue
        details = ' '.join(text for field in ('summary', 'detail')
                           if isinstance(text := diagnostic.get(field), str))
        findings = categories(details)
        if not findings:
            findings = ['Terraform diagnostic; provider text withheld']
        line = f'{severity.capitalize()}: ' + '; '.join(findings)
        resource = address(diagnostic.get('address'))
        if resource:
            line += f' | resource: {resource}'
        span = diagnostic.get('range')
        if isinstance(span, dict):
            filename = span.get('filename')
            start = span.get('start')
            if isinstance(filename, str) and FILENAME.fullmatch(filename) and isinstance(start, dict):
                row, column = start.get('line'), start.get('column')
                if type(row) is int and type(column) is int and 0 < row <= 10000000 and 0 < column <= 10000000:
                    line += f' | source: {filename}:{row}:{column}'
        status = re.search(r'(?i)\b(?:HTTP status|StatusCode|status code)[=: ]+([45][0-9]{2})\b', details)
        if status:
            line += f' | HTTP {status[1]}'
        yield line


def main():
    stdout, stderr = map(Path, sys.argv[1:3])
    mode = os.environ.get('TERRAFORM_DIAGNOSTICS_MODE', 'human-readable')
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
        if mode != 'human-readable':
            summary.write(f'\nCaptured Terraform output ({stdout.stat().st_size + stderr.stat().st_size:d} bytes) stays on the runner.\n')
            return
        lines = list(islice(dict_order(diagnostic_lines(stdout)), 100))
        if not lines:
            with stderr.open('rb') as stream:
                text = stream.read(32000).decode('utf-8', errors='replace')
            lines = categories(text) or ['Terraform did not emit a recognized diagnostic. Inspect the restricted execution context.']
        summary.write(section('Terraform diagnostics (obfuscated)', lines))
        for line in lines:
            print('Terraform diagnostic | ' + line)


def dict_order(lines):
    seen = set()
    for line in lines:
        if line not in seen:
            seen.add(line)
            yield line


if __name__ == '__main__':
    main()
