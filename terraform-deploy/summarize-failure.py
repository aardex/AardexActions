#!/usr/bin/env python3
"""Report stderr size or render a bounded, explicitly opted-in excerpt."""
import html
import os
from pathlib import Path
import re
import sys

MAX_BYTES = 32000

path = Path(sys.argv[1])
with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
    if os.environ.get('TERRAFORM_DIAGNOSTICS_MODE') != 'human-readable':
        summary.write(f'\nCaptured Terraform stderr ({path.stat().st_size:d} bytes) stays on the runner.\n')
    else:
        with path.open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - MAX_BYTES))
            excerpt = stream.read(MAX_BYTES).decode('utf-8', errors='replace')
        excerpt = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', excerpt)
        if size > MAX_BYTES:
            summary.write(f'\nDiagnostic truncated to the last {MAX_BYTES} bytes.\n')
        summary.write('\n<details>\n<summary>Terraform error (may contain sensitive data)</summary>\n\n'
                      '<pre><code>\n' + html.escape(excerpt, quote=False) + '\n</code></pre>\n</details>\n')
