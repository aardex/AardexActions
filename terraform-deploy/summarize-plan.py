#!/usr/bin/env python3
"""Human-readable Terraform change shape, with all attribute values omitted."""
from collections import Counter
import json
import os
import re
import sys

from summary_fields import LABEL, address, section

ACTIONS = {
    ('create',): 'create', ('update',): 'update', ('delete',): 'delete',
    ('delete', 'create'): 'replace', ('create', 'delete'): 'replace',
    ('forget',): 'forget', ('no-op',): 'no-op', ('read',): 'read',
}
MAX_EXCERPT = 180000


def main():
    plan = json.load(sys.stdin)
    if not isinstance(plan, dict) or not isinstance(plan.get('format_version'), str):
        raise ValueError('invalid plan format')
    mode = os.environ.get('PLAN_SUMMARY_MODE', 'human-readable')
    counts = Counter()
    lines = []
    size = 0
    truncated = False
    changes = plan.get('resource_changes') or []
    if not isinstance(changes, list):
        raise ValueError('invalid resource changes')
    for resource in changes:
        change = resource['change']
        action = ACTIONS[tuple(change['actions'])]
        counts[action] += 1
        origin = address(resource.get('previous_address'))
        importing = isinstance(change.get('importing'), dict)
        if mode != 'human-readable' or (action == 'no-op' and not origin and not importing):
            continue
        before = change.get('before')
        after = change.get('after')
        unknown = change.get('after_unknown')
        before, after, unknown = (item if isinstance(item, dict) else {}
                                  for item in (before, after, unknown))
        fields = sorted(key for key in before.keys() | after.keys() | unknown.keys()
                        if re.fullmatch(LABEL, key) and (before.get(key) != after.get(key)
                                                       or bool(unknown.get(key))))
        detail = f"{action}: {address(resource.get('address')) or '(address omitted)'}"
        if origin:
            detail += f' | moved from {origin}'
        if importing:
            detail += ' | import (ID obfuscated)'
        if fields:
            detail += ' | attributes: ' + ', '.join(fields) + ' (values obfuscated)'
        length = len(detail.encode('utf-8')) + 1
        if truncated or size + length > MAX_EXCERPT:
            truncated = True
        else:
            lines.append(detail)
            size += length
    heading = ('### Terraform plan\n\n| Resource action | Count |\n| --- | ---: |\n'
               + ''.join(f'| {key} | {counts[key]} |\n' for key in ('create', 'update', 'delete', 'replace', 'forget'))
               + '\nReplacement is counted once, separately from create and delete. '
                 'Counts exclude addresses, values, outputs, and variables.\n')
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
        summary.write(heading)
        if mode == 'human-readable':
            summary.write(section('Human-readable Terraform plan (values obfuscated)',
                                  lines or ['No resource changes to display.']))
            if truncated:
                summary.write('\nTerraform plan excerpt truncated; counts and the saved plan remain complete.\n')
        elif mode != 'counts-only':
            summary.write('\nUnsupported plan summary mode; only aggregate counts are shown.\n')
    if target := os.environ.get('GITHUB_OUTPUT'):
        with open(target, 'a', encoding='utf-8') as outputs:
            outputs.write('counts-ready=true\n')
            if mode == 'human-readable':
                outputs.write('human-ready=true\n')


if __name__ == '__main__':
    main()
