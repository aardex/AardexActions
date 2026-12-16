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
- an APPROVED review of the exact final head by a human other than the PR author;
- that the operator did not approve the record at all.

Authorized team. GitHub's own enforcement guarantees that a member of the authorized team approved:
- CODEOWNERS at the merge commit must assign the record path to exactly that team;
- the default branch's rules must require code-owner review, last-push approval and dismissal of
  stale reviews.

Since the operator approved nothing, that team approval is independent of the operator too.

Break-glass. The admin-bypass group stays available for exceptional operations. If a record is merged
without a qualifying approval, which the rules only allow through the admin bypass, the result is
authorization "bypass", with the merging actor recorded and no approvals. A normal operation reports
authorization "independent-approval" and lists its approvers. The
default GITHUB_TOKEN cannot read team membership, so the check relies on this enforcement.

Freshness. An approval authorizes runs created within --max-age-hours of the merge, and only while
the record is still the current version on the default branch: a later record revokes it.
Re-run attempts keep their run's creation time, so retries of the same operation stay valid. No
state store is needed.
"""
import argparse
import base64
import fnmatch
from datetime import datetime, timedelta, timezone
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


REVIEWS = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewDecision
      reviews(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { state submittedAt author { login __typename } commit { oid } onBehalfOf(first: 20) { nodes { slug } } }
      }
    }
  }
}
"""


def gql(repo, number):
    """GitHub's review decision (required reviews, including code owners, against the branch rules) and the reviews,
    with the code-owner teams GitHub recorded each one on behalf of when the token may see teams."""
    owner, name = repo.split('/', 1)
    nodes, cursor = [], None
    while True:
        args = ['gh', 'api', 'graphql', '-f', f'query={REVIEWS}', '-F', f'owner={owner}', '-F', f'name={name}',
                '-F', f'number={int(number)}'] + (['-f', f'cursor={cursor}'] if cursor else [])
        page = json.loads(subprocess.run(args, check=True, capture_output=True, text=True).stdout)
        pull = page['data']['repository']['pullRequest']
        reviews = pull['reviews']
        nodes += reviews['nodes']
        if not reviews['pageInfo']['hasNextPage']:
            return pull['reviewDecision'], nodes
        cursor = reviews['pageInfo']['endCursor']


CODEOWNERS = ('.github/CODEOWNERS', 'CODEOWNERS', 'docs/CODEOWNERS')


def when(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00')).astimezone(timezone.utc)


def owners(api, repo, ref, path):
    """Owners of path in the CODEOWNERS file at ref (the last matching rule wins)."""
    for location in CODEOWNERS:
        try:
            content = api(f'repos/{repo}/contents/{location}?ref={ref}')
        except Exception:  # noqa: BLE001 - absent file
            continue
        found = None
        for line in base64.b64decode(content['content']).decode().splitlines():
            parts = line.split('#', 1)[0].split()
            if not parts:
                continue
            pattern, names = parts[0], parts[1:]
            anchored = pattern.lstrip('/')
            if pattern == '*' or (anchored.endswith('/') and path.startswith(anchored)) or \
                    fnmatch.fnmatchcase(path, anchored) or path.startswith(anchored.rstrip('/') + '/'):
                found = names
        return found
    return None


def verify(api, repo, number, operation, environment, artifact, actor, team, run_id, max_age_hours=72, reviews=gql):
    require(operation in OPERATIONS, f'Unknown operation {operation!r}')
    require(re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+', team or ''), 'Name the authorized team as org/team')
    require(actor, 'The operator identity is required')
    require(environment and artifact, 'Operation environment and artifact are required')
    pr = api(f'repos/{repo}/pulls/{int(number)}')
    default = api(f'repos/{repo}')['default_branch']
    require(pr.get('merged') and pr['base']['ref'] == default, 'Approval requires a merged operation PR into the default branch')
    require(pr.get('merged_by') and pr['merged_by']['type'] == 'User', 'The operation PR must be merged by a human')
    files = api(f'repos/{repo}/pulls/{int(number)}/files')
    require(len(files) == 1 and RECORD.match(files[0]['filename']) and files[0]['status'] in {'added', 'modified'},
            'The operation PR must add or modify exactly one .github/production/<name>.json record')
    path, merge = files[0]['filename'], pr['merge_commit_sha']
    require(owners(api, repo, merge, path) == [f'@{team}'],
            f'CODEOWNERS at the merge commit must assign {path} to exactly @{team}')
    rules = [rule.get('parameters', {}) for rule in api(f'repos/{repo}/rules/branches/{quote(default, safe="")}')
             if rule.get('type') == 'pull_request']
    require(any(r.get('require_code_owner_review') and r.get('require_last_push_approval')
                and r.get('dismiss_stale_reviews_on_push') and r.get('required_approving_review_count', 0) >= 1
                for r in rules), 'The default branch must require code-owner, last-push and fresh approval')
    run = api(f'repos/{repo}/actions/runs/{int(run_id)}')
    started, merged = when(run['created_at']), when(pr['merged_at'])
    require(merged <= started <= merged + timedelta(hours=max_age_hours),
            f'Operation PR #{int(number)} authorizes runs started within {max_age_hours}h of its merge')
    content = api(f'repos/{repo}/contents/{quote(path)}?ref={merge}')
    current = api(f'repos/{repo}/contents/{quote(path)}?ref={quote(default, safe="")}')
    require(current['sha'] == content['sha'], 'A later change to the operation record has revoked this approval')
    record = json.loads(base64.b64decode(content['content']))
    require(isinstance(record, dict), 'The operation record must be a JSON object')
    for key, wanted in (('operation', operation), ('environment', environment), ('artifact', artifact)):
        require(record.get(key) == wanted, f'Approved record {key} {record.get(key)!r} differs from requested {wanted!r}')
    author, head = pr['user']['login'], pr['head']['sha']
    team_slug = team.split('/', 1)[1]
    latest = {}
    decision, nodes = reviews(repo, int(number))
    for review in nodes:
        if review['state'] not in ('COMMENTED', 'PENDING') and review.get('author'):
            latest[review['author']['login']] = review
    require(not any(r['state'] == 'APPROVED' for login, r in latest.items() if login == actor),
            'The operator must not approve its own operation record')
    # Independent authorized approval uses GitHub's own evidence. reviewDecision APPROVED means GitHub found the
    # required reviews satisfied, including the code-owner review that the rules above require and that CODEOWNERS
    # assigns only to the authorized team; a non-owner's approval leaves it REVIEW_REQUIRED. The approval itself must
    # cover the exact final head and come from a human who is neither the author nor the operator. Where the token
    # can see teams, GitHub's onBehalfOf record must also name the authorized team (GITHUB_TOKEN sees none).
    visible = any((r.get('onBehalfOf') or {}).get('nodes') for r in latest.values())
    approvals = [{'user': login, 'approved_at': review['submittedAt'], 'pr': int(number), 'record': path,
                  'review_decision': decision}
                 for login, review in sorted(latest.items())
                 if decision == 'APPROVED' and review['state'] == 'APPROVED' and review['author']['__typename'] == 'User'
                 and (review.get('commit') or {}).get('oid') == head and login != author
                 and (not visible or team_slug in [t['slug'] for t in review['onBehalfOf']['nodes']])]
    # Without such an approval the protected default branch only allowed the merge through the intentional admin
    # bypass (break-glass), including when someone outside the team approved. Report it as a bypass with the merging
    # actor and no approver, so it is never presented as an independent approval. GitHub's rule-suite insights keep
    # the bypass event itself.
    authorization = 'independent-approval' if approvals else 'bypass'
    return {'operation': operation, 'environment': environment, 'artifact': artifact, 'pr': int(number),
            'merge_sha': merge, 'record': path, 'reason': record.get('reason', ''), 'team': team,
            'merged_at': pr['merged_at'], 'run_created_at': run['created_at'], 'authorization': authorization,
            'bypass_actor': None if approvals else pr['merged_by']['login'], 'approvals': approvals}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY'))
    p.add_argument('--pr', required=True, type=int)
    p.add_argument('--operation', required=True)
    p.add_argument('--environment', required=True)
    p.add_argument('--artifact', required=True)
    p.add_argument('--actor', default=os.environ.get('GITHUB_TRIGGERING_ACTOR') or os.environ.get('GITHUB_ACTOR', ''))
    p.add_argument('--team', required=True, help='Authorized approver team, org/team')
    p.add_argument('--run-id', default=os.environ.get('GITHUB_RUN_ID'), required=not os.environ.get('GITHUB_RUN_ID'))
    p.add_argument('--max-age-hours', type=int, default=72)
    args = p.parse_args(argv)
    try:
        result = verify(gh, args.repo, args.pr, args.operation, args.environment, args.artifact, args.actor,
                        args.team, args.run_id, args.max_age_hours)
    except Refused as error:
        print(f'::error::{error}', file=sys.stderr)
        return 1
    if result['authorization'] == 'bypass':
        print(f"::warning::Operation PR #{result['pr']} was merged through the admin bypass by {result['bypass_actor']} "
              'without an independent approval (break-glass).', file=sys.stderr)
    print(json.dumps(result, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
