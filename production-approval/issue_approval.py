#!/usr/bin/env python3
"""One-time Production approval through a GitHub issue. Standard library only.

verify   runs in the Production job: it consumes a valid approval, or opens the request and fails.
respond  runs on an issue comment: it explains refusals and re-runs the waiting run. It grants nothing;
         verify checks everything again.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

LABEL = 'production-approval'
BOT = 'github-actions[bot]'
MARKER = re.compile(r'^<!-- production-approval:v1:([1-9]\d*):([1-9]\d*):(\d+):([0-9a-f]{64}) -->$', re.M)
COMMANDS = ('/approve', '/reject', '/break-glass')


class Refused(Exception):
    """The operation or command is not authorized."""


class GitHub:
    def __init__(self, repository, token):
        self.api = os.environ.get('GITHUB_API_URL', 'https://api.github.com')
        self.repo, self.token = f'/repos/{repository}', token

    def call(self, method, path, data=None):
        request = urllib.request.Request(self.api + path, method=method,
                                         data=None if data is None else json.dumps(data).encode())
        request.add_header('Authorization', f'Bearer {self.token}')
        request.add_header('Accept', 'application/vnd.github+json')
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                content = response.read()
        except urllib.error.HTTPError as error:
            raise Refused(f'GitHub API {method} {path.split("?")[0]} returned HTTP {error.code}.') from error
        except urllib.error.URLError as error:
            raise Refused(f'GitHub API {method} {path.split("?")[0]} is unreachable.') from error
        return json.loads(content) if content else None

    def pages(self, path):
        items, page = [], 1
        while True:
            batch = self.call('GET', f'{path}{"&" if "?" in path else "?"}per_page=100&page={page}')
            items += batch
            if len(batch) < 100:
                return items
            page += 1

    def open_requests(self):
        return self.pages(f'{self.repo}/issues?state=open&labels={LABEL}')

    def issue(self, number):
        return self.call('GET', f'{self.repo}/issues/{number}')

    def comments(self, number):
        return self.pages(f'{self.repo}/issues/{number}/comments')

    def edited(self, number):
        owner, name = self.repo.split('/')[2:]
        query = 'query($o:String!,$n:String!,$i:Int!){repository(owner:$o,name:$n){issue(number:$i){lastEditedAt}}}'
        result = self.call('POST', '/graphql', {'query': query, 'variables': {'o': owner, 'n': name, 'i': number}})
        return result['data']['repository']['issue']['lastEditedAt'] is not None

    def create(self, title, body):
        return self.call('POST', f'{self.repo}/issues', {'title': title, 'body': body, 'labels': [LABEL]})

    def comment(self, number, body):
        self.call('POST', f'{self.repo}/issues/{number}/comments', {'body': body})

    def close(self, number, reason='completed'):
        closed = self.call('PATCH', f'{self.repo}/issues/{number}', {'state': 'closed', 'state_reason': reason})
        if closed.get('state') != 'closed':
            raise Refused(f'Approval request #{number} could not be closed.')

    def role(self, login):
        return self.call('GET', f'{self.repo}/collaborators/{urllib.parse.quote(login)}/permission')['role_name']

    def attempt(self, run_id, number):
        return self.call('GET', f'{self.repo}/actions/runs/{run_id}/attempts/{number}')

    def run(self, run_id):
        return self.call('GET', f'{self.repo}/actions/runs/{run_id}')

    def rerun(self, run_id):
        self.call('POST', f'{self.repo}/actions/runs/{run_id}/rerun-failed-jobs')


def roster(value):
    return {name.lower() for name in re.split(r'[\s,]+', value or '') if name}


def digest(operation, environment, artifact):
    return hashlib.sha256('\n'.join((operation, environment, artifact)).encode()).hexdigest()


def when(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def marker(issue):
    """(run ID, attempt, validity hours, operation digest) of a request opened by a workflow, else None."""
    if issue['user']['login'] != BOT or 'pull_request' in issue:
        return None
    found = MARKER.findall(issue['body'] or '')
    return (int(found[0][0]), int(found[0][1]), int(found[0][2]), found[0][3]) if len(found) == 1 else None


def expired(issue, hours, now):
    return now > when(issue['created_at']) + timedelta(hours=hours)


def requesters(github, run_id, attempt):
    """Everyone who started the run, up to the attempt that opened the request."""
    people = set()
    for number in range(1, attempt + 1):
        run = github.attempt(run_id, number)
        people |= {run['actor']['login'].lower(), run['triggering_actor']['login'].lower()}
    return people


def command(comment):
    words = (comment['body'] or '').split(maxsplit=1)
    return (words[0].lower(), words[1].strip() if len(words) > 1 else '') if words else ('', '')


def judge(github, comment, started_by, approvers, break_glass):
    """approve, bypass or reject for an authorized command, None for ordinary text; Refused explains the rest."""
    name, text = command(comment)
    if name not in COMMANDS:
        return None
    user = comment['user']
    login = user['login'].lower()
    if user['type'] != 'User' or comment.get('performed_via_github_app'):
        raise Refused('Only a person can use this command.')
    if comment['created_at'] != comment['updated_at']:
        raise Refused('This comment was edited. Post a new comment instead.')
    if name == '/reject' and login in started_by:
        return 'reject'
    allowed = break_glass if name == '/break-glass' else approvers | (break_glass if name == '/reject' else set())
    if login not in allowed:
        raise Refused('You are not allowed to use this command on Production requests.')
    if github.role(user['login']) not in ('maintain', 'admin'):
        raise Refused('You need the maintain or admin role on this repository.')
    if name == '/reject':
        return 'reject'
    if name == '/break-glass':
        if not text:
            raise Refused('Give a reason: `/break-glass <reason>`.')
        return 'bypass'
    if login in started_by:
        raise Refused('You started this operation, so another approver must approve it.')
    return 'approve'


def decide(github, issue, started_by, approvers, break_glass):
    """First authorized approval or break-glass; an authorized rejection always wins."""
    decision = None
    for comment in github.comments(issue['number']):
        try:
            verdict = judge(github, comment, started_by, approvers, break_glass)
        except Refused:
            continue
        if verdict == 'reject':
            return verdict, comment
        if verdict and not decision:
            decision = (verdict, comment)
    return decision or (None, None)


def request_body(args, env, run_url):
    return (f'<!-- production-approval:v1:{env["GITHUB_RUN_ID"]}:{env["GITHUB_RUN_ATTEMPT"]}:{args.max_age_hours}:'
            f'{digest(args.operation, args.environment, args.artifact)} -->\n'
            f'**{args.operation}** on **{args.environment}** needs one independent approval.\n\n'
            f'| | |\n| --- | --- |\n| Artifact | `{args.artifact}` |\n| Commit | `{env["GITHUB_SHA"]}` |\n'
            f'| Requested by | @{env["GITHUB_TRIGGERING_ACTOR"]} |\n| Run | {run_url} |\n\n'
            'Review the run, then comment:\n\n'
            '- `/approve` to run it once\n- `/reject` to cancel it\n'
            '- `/break-glass <reason>` in an emergency, without independent approval\n\n'
            f'This request expires after {args.max_age_hours} hours. Do not edit it: an edited request is refused.\n')


def verify(github, args, env, approvers, break_glass, now):
    for value in (args.operation, args.environment, args.artifact):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,499}', value):
            raise Refused('Operation, environment and artifact must be plain identifiers.')
    if not approvers:
        raise Refused('No Production approvers are configured (PRODUCTION_APPROVERS).')
    if env['GITHUB_ACTOR'].endswith('[bot]'):
        # Without a known requester, nobody can prove that the approver is independent.
        raise Refused('A person must start a Production operation.')
    run_id = int(env['GITHUB_RUN_ID'])
    run_url = f'{env["GITHUB_SERVER_URL"]}/{env["GITHUB_REPOSITORY"]}/actions/runs/{run_id}'
    wanted = digest(args.operation, args.environment, args.artifact)
    current = None
    for issue in github.open_requests():
        found = marker(issue)
        if not found:
            continue
        if expired(issue, found[2], now):
            github.close(issue['number'], 'not_planned')
            github.comment(issue['number'], 'This request has expired. Start a new run to ask again.')
        elif found[0] == run_id and found[3] == wanted:
            if github.edited(issue['number']):
                github.close(issue['number'], 'not_planned')
                github.comment(issue['number'], 'This request was edited, so it is no longer valid.')
            else:
                current = issue
    if current:
        number = current['number']
        verdict, comment = decide(github, current, requesters(github, run_id, marker(current)[1]),
                                  approvers, break_glass)
        if verdict == 'reject':
            github.close(number, 'not_planned')
            raise Refused(f'{args.operation} on {args.environment} was rejected: {current["html_url"]}')
        if verdict:
            person = comment['user']['login']
            # Closing the request consumes the approval, so it must succeed before the operation starts.
            github.close(number)
            how = 'Break-glass by' if verdict == 'bypass' else 'Approved by'
            github.comment(number, f'{how} @{person}. Running once: {run_url}/attempts/{env["GITHUB_RUN_ATTEMPT"]}')
            evidence = {'user': person, 'comment': comment['html_url'], 'at': comment['created_at']}
            return {'operation': args.operation, 'environment': args.environment, 'artifact': args.artifact,
                    'issue': number, 'url': current['html_url'],
                    'authorization': 'bypass' if verdict == 'bypass' else 'independent-approval',
                    'bypass_actor': person if verdict == 'bypass' else None,
                    'approvals': [] if verdict == 'bypass' else [evidence]}
    else:
        current = github.create(f'[Production approval] {args.operation} {args.environment}',
                                request_body(args, env, run_url))
    raise Refused(f'Waiting for approval: {current["html_url"]} '
                  '(nothing was changed; this run restarts by itself after the approval).')


def respond(github, number, comment_id, approvers, break_glass, now, sleep=time.sleep):
    issue = github.issue(number)
    found = marker(issue)
    comment = next((c for c in github.comments(number) if c['id'] == comment_id), None)
    if not found or not comment or command(comment)[0] not in COMMANDS:
        return
    run_id, attempt, hours, _ = found
    try:
        if issue['state'] != 'open':
            raise Refused('This request is closed. Start a new run to ask again.')
        if github.edited(number):
            github.close(number, 'not_planned')
            raise Refused('This request was edited, so it is no longer valid. Start a new run.')
        if expired(issue, hours, now):
            github.close(number, 'not_planned')
            raise Refused('This request has expired. Start a new run to ask again.')
        verdict = judge(github, comment, requesters(github, run_id, attempt), approvers, break_glass)
        if verdict == 'reject':
            github.close(number, 'not_planned')
            github.comment(number, f'Rejected by @{comment["user"]["login"]}. Nothing was changed.')
            return
    except Refused as refusal:
        github.comment(number, f'Not accepted: {refusal}')
        return
    for _ in range(60):
        run = github.run(run_id)
        if run['status'] == 'completed':
            try:
                github.rerun(run_id)
                return
            except Refused:
                again = github.run(run_id)
                if again['status'] != 'completed' or again['run_attempt'] != run['run_attempt']:
                    return  # Another accepted comment has just restarted it.
                break
        sleep(10)
    github.comment(number, 'Accepted, but the run could not restart by itself. Use "Re-run failed jobs" on the run.')


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='mode', required=True)
    check = commands.add_parser('verify')
    check.add_argument('--operation', required=True, choices=('promote', 'rollback', 'apply'))
    check.add_argument('--environment', required=True)
    check.add_argument('--artifact', required=True)
    check.add_argument('--max-age-hours', type=int, default=72, choices=range(1, 169), metavar='1..168')
    reply = commands.add_parser('respond')
    reply.add_argument('--issue', type=int, required=True)
    reply.add_argument('--comment', type=int, required=True)
    args = parser.parse_args()
    env = os.environ
    github = GitHub(env['GITHUB_REPOSITORY'], env['GH_TOKEN'])
    people = roster(env.get('PRODUCTION_APPROVERS')), roster(env.get('PRODUCTION_BREAK_GLASS'))
    now = datetime.now(timezone.utc)
    try:
        if args.mode == 'respond':
            respond(github, args.issue, args.comment, *people, now)
            return 0
        record = verify(github, args, env, *people, now)
    except Refused as refusal:
        print(f'::error title=Production approval::{refusal}')
        if env.get('GITHUB_STEP_SUMMARY'):
            with open(env['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
                stream.write(f'### Production approval\n\n{refusal}\n')
        return 1
    with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
        stream.write(f'record={json.dumps(record, separators=(",", ":"))}\nattempt={env["GITHUB_RUN_ATTEMPT"]}\n')
    who = record['bypass_actor'] or record['approvals'][0]['user']
    if record['authorization'] == 'bypass':
        print(f'::warning title=Break-glass::{who} started this operation without independent approval.')
    with open(env['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
        stream.write(f'### Production approval\n\n{record["authorization"]} by {who}: {record["url"]}\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
