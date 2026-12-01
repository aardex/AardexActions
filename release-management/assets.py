"""Verify explicitly staged GitHub Release attachments without executing them."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import BinaryIO

NAME = r'[A-Za-z0-9](?:[A-Za-z0-9._-]{0,198}[A-Za-z0-9])?'
MAX_SIZE = 2 * 1024 ** 3


@dataclass(frozen=True)
class Asset:
    name: str
    digest: str
    size: int
    stream: BinaryIO


def unique_mapping(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate release-assets JSON key')
    return result


def stage(stack, sha):
    raw = os.environ.get('RELEASE_ASSETS', '')
    if not raw:
        return []
    if len(raw.encode('utf-8')) > 16384:
        raise ValueError('Release assets specification exceeds 16 KiB')
    try:
        spec = json.loads(raw, object_pairs_hook=unique_mapping)
    except json.JSONDecodeError:
        raise ValueError('Invalid release-assets JSON') from None
    if not isinstance(spec, dict) or set(spec) != {'source_sha', 'files'}:
        raise ValueError('Release assets require source_sha and files')
    if spec['source_sha'] != sha:
        raise ValueError('Release assets must identify the exact approved release SHA')
    files = spec['files']
    if not isinstance(files, dict) or not 1 <= len(files) <= 32:
        raise ValueError('Release assets require 1 to 32 filenames and digests')
    folded = {name.lower() for name in files}
    if len(folded) != len(files) or 'release-manifest.json' in folded:
        raise ValueError('Duplicate or reserved release asset name')
    for name, digest in files.items():
        if not re.fullmatch(NAME, name):
            raise ValueError('Invalid release asset filename')
        if not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise ValueError('Invalid release asset SHA-256 digest')

    try:
        directory = os.open(Path(os.environ['RUNNER_TEMP'], 'release-assets'),
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        result = []
        for name, expected in sorted(files.items()):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            stream = stack.enter_context(os.fdopen(fd, 'rb'))
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size < MAX_SIZE:
                raise ValueError('Release assets must be nonempty regular files smaller than 2 GiB')
            actual = 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest()
            if actual != expected:
                raise ValueError('Release asset digest mismatch')
            stream.seek(0)
            result.append(Asset(name, actual, info.st_size, stream))
    except (OSError, KeyError):
        raise ValueError('Cannot read staged release assets from RUNNER_TEMP/release-assets') from None
    return result
