"""Production issue approval: every authorization rule against an in-memory GitHub."""
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'production-approval'))
import issue_approval as approval  # noqa: E402

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
PEOPLE = approval.roster('Alice, Bob'), approval.roster('Root')
ARGS = {'operation': 'apply', 'environment': 'prod', 'artifact': 'plan-1', 'max_age_hours': 72}


def stamp(moment):
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


class FakeGitHub:
    def __init__(self):
        self.issues, self.posts, self.edits, self.reruns = {}, {}, set(), []
        self.roles = {'alice': 'maintain', 'bob': 'maintain', 'root': 'admin'}
        self.attempts = {1: ('Alice', 'Alice')}
        self.status, self.rerun_fails, self.close_fails = ['completed'], False, False

    def open_requests(self):
        return [i for i in self.issues.values() if i['state'] == 'open']

    def issue(self, number):
        return self.issues[number]

    def comments(self, number):
        return self.posts[number]

    def edited(self, number):
        return number in self.edits

    def create(self, title, body, author=approval.BOT):
        number = len(self.issues) + 1
        self.posts[number] = []
        self.issues[number] = {'number': number, 'title': title, 'body': body, 'state': 'open',
                               'html_url': f'i/{number}', 'user': {'login': author}, 'created_at': stamp(NOW)}
        return self.issues[number]

    def comment(self, number, body, login=approval.BOT, kind='Bot', **extra):
        post = {'id': len(self.posts[number]) + 1, 'body': body, 'user': {'login': login, 'type': kind},
                'created_at': stamp(NOW), 'updated_at': stamp(NOW), 'html_url': 'c', **extra}
        self.posts[number].append(post)
        return post['id']

    def close(self, number, reason='completed'):
        if self.close_fails:
            raise approval.Refused('close failed')
        self.issues[number]['state'] = 'closed'

    def role(self, login):
        return self.roles.get(login.lower(), 'none')

    def attempt(self, run_id, number):
        actor, trigger = self.attempts[number]
        return {'actor': {'login': actor}, 'triggering_actor': {'login': trigger}}

    def run(self, run_id):
        return {'status': self.status.pop(0) if len(self.status) > 1 else self.status[0], 'run_attempt': 1}

    def rerun(self, run_id):
        if self.rerun_fails:
            raise approval.Refused('HTTP 403')
        self.reruns.append(run_id)


class IssueApproval(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.waiting()

    def verify(self, attempt=2, now=NOW, run='7', people=PEOPLE, actor='Alice', **args):
        env = {'GITHUB_RUN_ID': run, 'GITHUB_RUN_ATTEMPT': str(attempt), 'GITHUB_SHA': 'a' * 40,
               'GITHUB_ACTOR': actor, 'GITHUB_TRIGGERING_ACTOR': 'Alice', 'GITHUB_SERVER_URL': 'https://github.com',
               'GITHUB_REPOSITORY': 'o/r'}
        return approval.verify(self.github, Namespace(**{**ARGS, **args}), env, *people, now)

    def waiting(self, **kwargs):
        with self.assertRaisesRegex(approval.Refused, 'Waiting for approval'):
            self.verify(**{'attempt': 1, **kwargs})

    def say(self, login, body, number=1, **extra):
        comment = self.github.comment(number, body, login, 'User', **extra)
        approval.respond(self.github, number, comment, *PEOPLE, NOW, sleep=lambda _: None)
        return self.github.posts[number][-1]['body']

    def test_independent_approval_runs_once(self):
        self.say('Bob', '/approve')
        self.assertEqual([7], self.github.reruns)
        record = self.verify()
        self.assertEqual(('independent-approval', 'Bob', None),
                         (record['authorization'], record['approvals'][0]['user'], record['bypass_actor']))
        self.assertEqual('closed', self.github.issues[1]['state'])
        self.waiting(attempt=3)  # A later attempt needs a new approval.
        self.assertEqual(2, len(self.github.issues))

    def test_waiting_run_does_not_open_a_second_request(self):
        self.waiting(attempt=2)
        self.assertEqual(1, len(self.github.issues))

    def test_refusals_are_explained_and_grant_nothing(self):
        cases = [('Alice', '/approve', {}, 'another approver'), ('Mallory', '/approve', {}, 'not allowed'),
                 ('Root', '/approve', {}, 'not allowed'), ('Bob', '/break-glass urgent', {}, 'not allowed'),
                 ('Root', '/break-glass', {}, 'Give a reason'), ('Mallory', '/reject', {}, 'not allowed'),
                 ('Bob', '/approve', {'updated_at': stamp(NOW + timedelta(seconds=5))}, 'edited'),
                 ('Bob', '/approve', {'performed_via_github_app': {'id': 1}}, 'Only a person')]
        for login, body, extra, reason in cases:
            with self.subTest(login=login, body=body):
                self.assertIn(reason, self.say(login, body, **extra))
        self.assertEqual([], self.github.reruns)
        self.waiting(attempt=2)

    def test_lost_role_is_refused(self):
        self.github.roles['bob'] = 'write'
        self.assertIn('maintain or admin', self.say('Bob', '/approve'))
        self.waiting(attempt=2)

    def test_ordinary_text_is_ignored(self):
        for body in ('Looks fine, /approve', '/approved', '', '/help'):
            self.say('Bob', body)
        self.assertEqual(4, len(self.github.posts[1]))
        self.waiting(attempt=2)

    def test_break_glass_is_recorded_without_an_approver(self):
        self.say('Root', '/break-glass outage')
        record = self.verify()
        self.assertEqual(('bypass', 'Root', []),
                         (record['authorization'], record['bypass_actor'], record['approvals']))

    def test_rejection_wins_over_approval_even_without_the_responder(self):
        self.github.comment(1, '/approve', 'Bob', 'User')
        self.github.comment(1, '/reject', 'Alice', 'User')
        with self.assertRaisesRegex(approval.Refused, 'rejected'):
            self.verify()
        self.assertEqual('closed', self.github.issues[1]['state'])

    def test_rejection_closes_the_request(self):
        self.assertIn('Rejected by @Bob', self.say('Bob', '/reject'))
        self.assertIn('closed', self.say('Bob', '/approve'))
        self.assertEqual([], self.github.reruns)

    def test_approval_covers_only_its_run_and_artifact(self):
        self.say('Bob', '/approve')
        self.waiting(artifact='plan-2')
        self.waiting(environment='prod-dr')
        self.waiting(operation='rollback')
        self.waiting(run='8')
        self.assertEqual('open', self.github.issues[1]['state'])

    def test_every_person_who_started_the_run_is_a_requester(self):
        self.github = FakeGitHub()
        self.github.attempts = {1: ('Alice', 'Alice'), 2: ('Alice', 'Bob'), 3: ('Alice', 'Bob')}
        self.waiting(attempt=2)
        self.assertIn('another approver', self.say('Bob', '/approve'))
        self.waiting(attempt=3)

    def test_approver_may_restart_the_run_after_approving(self):
        self.github.attempts[2] = ('Alice', 'Bob')
        self.github.comment(1, '/approve', 'Bob', 'User')
        self.assertEqual('independent-approval', self.verify()['authorization'])

    def test_expired_and_edited_requests_are_closed(self):
        self.github.comment(1, '/approve', 'Bob', 'User')
        self.waiting(attempt=2, now=NOW + timedelta(hours=73))
        self.assertEqual('closed', self.github.issues[1]['state'])
        self.github.edits.add(2)
        self.github.issues[2]['created_at'] = stamp(NOW)
        self.assertIn('edited', self.say('Bob', '/approve', number=2))
        self.assertEqual('closed', self.github.issues[2]['state'])

    def test_request_written_by_a_person_is_ignored(self):
        self.github = FakeGitHub()
        args = Namespace(**ARGS)
        env = {'GITHUB_RUN_ID': '7', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': 'a', 'GITHUB_TRIGGERING_ACTOR': 'x'}
        self.github.create('forged', approval.request_body(args, env, 'url'), author='Mallory')
        self.github.comment(1, '/approve', 'Bob', 'User')
        self.waiting()
        self.assertEqual(2, len(self.github.issues))

    def test_nothing_runs_if_the_approval_cannot_be_consumed_or_no_approver_is_configured(self):
        self.github.comment(1, '/approve', 'Bob', 'User')
        self.github.close_fails = True
        with self.assertRaisesRegex(approval.Refused, 'close failed'):
            self.verify()
        with self.assertRaisesRegex(approval.Refused, 'No Production approvers'):
            self.verify(people=(set(), {'root'}))

    def test_run_started_by_a_bot_is_refused(self):
        with self.assertRaisesRegex(approval.Refused, 'A person must start'):
            self.verify(actor='github-actions[bot]')

    def test_markup_in_identifiers_is_refused(self):
        for artifact in ('a` | @all', 'a b', 'a\nb', ''):
            with self.assertRaisesRegex(approval.Refused, 'plain identifiers'):
                self.verify(artifact=artifact)

    def test_responder_waits_for_the_run_and_reports_a_failed_restart(self):
        self.github.status = ['in_progress', 'in_progress', 'completed']
        self.say('Bob', '/approve')
        self.assertEqual([7], self.github.reruns)
        self.github.rerun_fails = True
        self.assertIn('Re-run failed jobs', self.say('Bob', '/approve'))

    def test_duplicate_approval_stays_quiet_while_the_run_restarts(self):
        self.github.rerun_fails, self.github.status = True, ['completed', 'queued']
        self.assertEqual('/approve', self.say('Bob', '/approve'))


if __name__ == '__main__':
    unittest.main()
