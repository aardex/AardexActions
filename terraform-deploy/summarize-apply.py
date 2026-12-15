#!/usr/bin/env python3
"""Summarize apply progress without publishing output values or provider IDs."""
import html
import os
from pathlib import Path
import re

from summary_fields import address, object_events, section


def cell(value):
    value = value[:512].replace('\r', ' ').replace('\n', ' ')
    return html.escape(value, quote=False).replace('|', '&#124;')


def render():
    outcome = os.environ.get('APPLY_OUTCOME', '')
    if outcome not in ('success', 'failure', 'cancelled'):
        outcome = 'unknown'
    exit_code = os.environ.get('APPLY_EXIT_CODE', '')
    if not re.fullmatch(r'[0-9]{1,3}', exit_code) or int(exit_code) > 255:
        exit_code = 'unavailable'
    mode = os.environ.get('APPLY_SUMMARY_MODE', 'human-readable')
    fields = [('Status', outcome), ('Exit code', exit_code)]
    for label, key in [('Environment', 'APPLY_ENVIRONMENT'), ('Commit', 'APPLY_COMMIT'),
                       ('Plan ID', 'APPLY_PLAN_ID')]:
        if os.environ.get(key):
            fields.append((label, os.environ[key]))
    changes = []
    counts = None
    if os.environ.get('APPLY_OUTPUT_READY') == 'true':
        for event in object_events(Path('apply-result.txt')):
            if event.get('type') == 'change_summary':
                candidate = event.get('changes')
                if isinstance(candidate, dict) and candidate.get('operation') == 'apply':
                    items = [candidate.get(key) for key in ('add', 'change', 'remove')]
                    if all(type(item) is int and 0 <= item <= 10000000 for item in items):
                        counts = items
            if (mode == 'human-readable' and event.get('type') in ('apply_complete', 'apply_errored')
                    and len(changes) < 201):
                hook = event.get('hook')
                if not isinstance(hook, dict):
                    continue
                resource = hook.get('resource')
                name = address(resource.get('addr')) if isinstance(resource, dict) else ''
                action = hook.get('action')
                if name and action in ('create', 'update', 'delete', 'read', 'replace', 'import', 'forget'):
                    status = 'completed' if event['type'] == 'apply_complete' else 'failed'
                    changes.append(f'{action} {name}: {status}')
    if counts is not None:
        fields.append(('Resources', f'{counts[0]} added, {counts[1]} changed, {counts[2]} destroyed'))
    summary = '### Terraform apply\n\n| Field | Value |\n| --- | --- |\n'
    summary += ''.join(f'| {label} | <code>{cell(value)}</code> |\n' for label, value in fields)
    if mode == 'human-readable':
        if changes:
            summary += section('Terraform apply result (values obfuscated)', changes[:200])
            if len(changes) > 200:
                summary += '\nResource result excerpt truncated after 200 entries.\n'
        elif outcome == 'failure':
            summary += '\nSee the failed Terraform step for any error details.\n'
        else:
            summary += '\nNo individual resource results available.\n'
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
        stream.write(summary)


if __name__ == '__main__':
    render()
