#!/usr/bin/env python3
"""Report that Terraform captured stderr without reading or publishing its contents."""
import os
from pathlib import Path
import sys

size = Path(sys.argv[1]).stat().st_size
with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
    summary.write(f'\nCaptured Terraform stderr ({size:d} bytes) stays on the runner.\n')
