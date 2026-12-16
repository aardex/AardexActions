#!/usr/bin/env python3
"""Verify that one Production operation was approved through a reviewed operation PR.

GitHub Team does not offer Environment required reviewers for private repositories. Production
operations therefore reuse the Managed Release approval model (release.py ``approved``): a human
approves the exact head of a PR, and a human merges it into the protected trunk. Here the PR
carries one operation record:

    .github/production/<name>.json
    {"operation": "promote" | "rollback" | "apply",
     "environment": "prod",
     "artifact": "<registry>/<repository>@sha256:<digest>" or "<saved plan id>",
     "reason": "<free text>"}

The record names the exact operation and artifact being authorized. The verifier requires:
- a merged PR into the default branch, merged by a human;
- exactly one changed file, which is the operation record;
- the record at the merge commit to match the requested operation, environment and artifact;
- an APPROVED review of the exact final head by a human who is neither the PR author nor the
  actor running the operation.

The trunk ruleset (one approval, last-push approval) and CODEOWNERS with code-owner review
restrict who can approve the record.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

RECORD = re.compile(r'^\.github/production/[A-Za-z0-9._-]+\.json$')
OPERATIONS = {'promote', 'rollback', 'apply'}


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def gh(path):
    out = subprocess.run(['gh', 'api', '--paginate', '--slurp', path], check=True, capture_output=True, text=True).stdout
    pages = json.loads(out)
    if len(pages) == 1 or not all(isinstance(page, list) for page in pages):
        return pages[0]
    return [item for page in pages for item in page]


def verify(api, repo, number, operation, environment, artifact, actor):
    require(operation in OPERATIONS, f'Unknown operation {operation!r}')
    require(environment and artifact, 'Operation environment and artifact are required')
    pr = api(f'repos/{repo}/pulls/{int(number)}')
    default = api(f'repos/{repo}')['default_branch']
    require(pr.get('merged') and pr['base']['ref'] == default, 'Approval requires a merged operation PR into the default branch')
    require(pr.get('merged_by') and pr['merged_by']['type'] == 'User', 'The operation PR must be merged by a human')
    files = api(f'repos/{repo}/pulls/{int(number)}/files')
    require(len(files) == 1 and RECORD.match(files[0]['filename']) and files[0]['status'] in {'added', 'modified'},
            'The operation PR must add or modify exactly one .github/production/<name>.json record')
    path, merge = files[0]['filename'], pr['merge_commit_sha']
    content = api(f'repos/{repo}/contents/{quote(path)}?ref={merge}')
    record = json.loads(base64.b64decode(content['content']))
    require(isinstance(record, dict), 'The operation record must be a JSON object')
    for key, wanted in (('operation', operation), ('environment', environment), ('artifact', artifact)):
        require(record.get(key) == wanted, f'Approved record {key} {record.get(key)!r} differs from requested {wanted!r}')
    author, head = pr['user']['login'], pr['head']['sha']
    latest = {}
    for review in api(f'repos/{repo}/pulls/{int(number)}/reviews'):
        if review['state'] not in ('COMMENTED', 'PENDING'):
            latest[review['user']['login']] = review
    approvals = [{'user': login, 'approved_at': review['submitted_at'], 'pr': int(number), 'record': path}
                 for login, review in sorted(latest.items())
                 if review['state'] == 'APPROVED' and review['user']['type'] == 'User'
                 and review['commit_id'] == head and login not in {author, actor}]
    require(approvals, 'The operation record requires an approval of its exact final head by a human '
                       'other than its author and the operator')
    return {'operation': operation, 'environment': environment, 'artifact': artifact, 'pr': int(number),
            'merge_sha': merge, 'record': path, 'reason': record.get('reason', ''), 'approvals': approvals}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY'))
    p.add_argument('--pr', required=True, type=int)
    p.add_argument('--operation', required=True)
    p.add_argument('--environment', required=True)
    p.add_argument('--artifact', required=True)
    p.add_argument('--actor', default=os.environ.get('GITHUB_TRIGGERING_ACTOR') or os.environ.get('GITHUB_ACTOR', ''))
    args = p.parse_args(argv)
    try:
        result = verify(gh, args.repo, args.pr, args.operation, args.environment, args.artifact, args.actor)
    except Refused as error:
        print(f'::error::{error}', file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
