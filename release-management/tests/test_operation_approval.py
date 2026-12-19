import base64
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import operation_approval as oa  # noqa: E402

REPO = 'aardex/Example'
DIGEST = 'acr.example.io/app@sha256:' + 'a' * 64
HEAD, MERGE = 'b' * 40, 'c' * 40


def rv(login, commit=HEAD, state='APPROVED', kind='User', teams=('developers',), at='2026-12-16T10:00:00Z'):
    """A GraphQL review node, with the code-owner teams GitHub recorded it as approving on behalf of."""
    return {'state': state, 'submittedAt': at, 'author': {'login': login, '__typename': kind}, 'commit': {'oid': commit},
            'onBehalfOf': {'nodes': [{'slug': t} for t in teams]}}


def fixture(**changes):
    record = {'operation': 'promote', 'environment': 'prod', 'artifact': DIGEST, 'reason': 'release 1.2.0'}
    record.update(changes.pop('record', {}))
    codeowners = changes.pop('codeowners', '* @aardex/admin\n/.github/production/ @aardex/developers\n')
    data = {
        'codeowners': {'content': base64.b64encode(codeowners.encode()).decode()},
        'rules': [{'type': 'pull_request', 'parameters': {'require_code_owner_review': True, 'require_last_push_approval': True,
                                                           'dismiss_stale_reviews_on_push': True, 'required_approving_review_count': 1}}],
        'run': {'created_at': '2026-12-16T12:00:00Z'},
        'current': None,
        'repo': {'default_branch': 'main'},
        'pr': {'merged': True, 'merged_at': '2026-12-16T10:30:00Z', 'base': {'ref': 'main'}, 'merged_by': {'type': 'User', 'login': 'merger'},
               'user': {'login': 'author'}, 'head': {'sha': HEAD}, 'merge_commit_sha': MERGE},
        'files': [{'filename': '.github/production/mma-api.json', 'status': 'modified'}],
        'content': {'sha': 'r1', 'content': base64.b64encode(json.dumps(record).encode()).decode()},
        'reviews': [rv('reviewer')],
        'decision': 'APPROVED',
    }
    data.update(changes)

    def api(path):
        if path == f'repos/{REPO}':
            return data['repo']
        if 'CODEOWNERS' in path:
            if not path.startswith(f'repos/{REPO}/contents/.github/CODEOWNERS'):
                raise FileNotFoundError(path)
            return data['codeowners']
        if '/rules/branches/' in path:
            return data['rules']
        if '/actions/runs/' in path:
            return data['run']
        if '/contents/' in path and path.endswith('?ref=main'):
            return data['current'] or data['content']
        if path.endswith('/files'):
            return data['files']
        if path.endswith('/reviews'):
            return data['reviews']
        if path == 'decision':
            return data['decision']
        if '/contents/' in path:
            assert path.endswith(f'?ref={MERGE}'), path
            return data['content']
        return data['pr']
    return api


def run(api, operation='promote', artifact=DIGEST, actor='operator', team='aardex/developers'):
    return oa.verify(api, REPO, 7, operation, 'prod', artifact, actor, team, 99, 72,
                     reviews=lambda repo, number: (api('decision'), api('x/reviews')))


class OperationApproval(unittest.TestCase):
    def test_accepts_independent_exact_head_approval(self):
        result = run(fixture())
        self.assertEqual(result['approvals'][0]['user'], 'reviewer')
        self.assertEqual(('independent-approval', None), (result['authorization'], result['bypass_actor']))
        self.assertEqual('APPROVED', result['approvals'][0]['review_decision'])
        # GITHUB_TOKEN sees no team on reviews; GitHub's review decision is then the code-owner evidence.
        self.assertEqual('independent-approval', run(fixture(reviews=[rv('reviewer', teams=())]))['authorization'])

    def test_approval_outside_the_authorized_team_under_bypass_is_not_independent(self):
        # A merge through the admin bypass after an approval that GitHub did not record on behalf of the
        # authorized code-owner team (a non-owner, or an owner of another path) is break-glass, not approval.
        for change in ({'decision': 'REVIEW_REQUIRED', 'reviews': [rv('reviewer', teams=())]},
                       {'decision': 'REVIEW_REQUIRED', 'reviews': [rv('reviewer')]},
                       {'reviews': [rv('reviewer', teams=('admin',))]},
                       {'reviews': [rv('reviewer', teams=('developers-readonly',))]}):
            result = run(fixture(**change))
            self.assertEqual(('bypass', 'merger', []), (result['authorization'], result['bypass_actor'], result['approvals']))

    def test_merge_without_qualifying_approval_is_reported_as_bypass(self):
        for reviews in ([], [rv('reviewer', commit='d' * 40, state='APPROVED', kind='User', at='x')]):
            result = run(fixture(reviews=reviews))
            self.assertEqual(('bypass', 'merger', []), (result['authorization'], result['bypass_actor'], result['approvals']))
        self.assertEqual((result['artifact'], result['merge_sha']), (DIGEST, MERGE))

    def refused(self, api, **kwargs):
        with self.assertRaises(oa.Refused):
            run(api, **kwargs)

    def test_refuses_other_artifact_or_operation(self):
        self.refused(fixture(), artifact=DIGEST[:-1] + 'b')
        self.refused(fixture(), operation='rollback')
        self.refused(fixture(record={'environment': 'beta'}))

    def test_refuses_stale_self_or_operator_approval(self):
        stale = [rv('reviewer', commit='d' * 40, state='APPROVED', kind='User', at='x')]
        self.assertEqual('bypass', run(fixture(reviews=stale))['authorization'])
        self.refused(fixture(), actor='reviewer')
        operator_also = fixture()('x/reviews') + [rv('operator', commit=HEAD, state='APPROVED', kind='User', at='y')]
        self.refused(fixture(reviews=operator_also))
        own = [rv('author', commit=HEAD, state='APPROVED', kind='User', at='x')]
        self.assertEqual('bypass', run(fixture(reviews=own))['authorization'])
        bot = [rv('bot', commit=HEAD, state='APPROVED', kind='Bot', at='x')]
        self.assertEqual('bypass', run(fixture(reviews=bot))['authorization'])

    def test_later_change_request_withdraws_approval(self):
        reviews = fixture()('x/reviews') + [rv('reviewer', commit=HEAD, state='CHANGES_REQUESTED', kind='User', at='y')]
        self.assertEqual('bypass', run(fixture(reviews=reviews))['authorization'])

    def test_refuses_unmerged_or_wide_pr(self):
        api = fixture()
        pr = dict(api('pr'), merged=False)
        self.refused(fixture(pr=pr))
        self.refused(fixture(pr=dict(api('pr'), base={'ref': 'develop'})))
        extra = [{'filename': '.github/production/a.json', 'status': 'added'}, {'filename': 'src/x.cs', 'status': 'modified'}]
        self.refused(fixture(files=extra))
        self.refused(fixture(files=[{'filename': 'deploy/prod.json', 'status': 'added'}]))


    def test_requires_the_authorized_team_and_code_owner_enforcement(self):
        self.refused(fixture(), team='aardex/admin')
        self.refused(fixture(codeowners='/.github/production/ @aardex/developers @someone\n'))
        self.refused(fixture(codeowners='/.github/production/ @aardex/developers\n/.github/ @aardex/admin\n'))
        weak = [{'type': 'pull_request', 'parameters': {'require_code_owner_review': False, 'require_last_push_approval': True,
                                                        'dismiss_stale_reviews_on_push': True, 'required_approving_review_count': 1}}]
        self.refused(fixture(rules=weak))
        self.assertEqual('aardex/developers', run(fixture(codeowners='/.github/production/*.json @aardex/developers\n'))['team'])

    def test_freshness_and_revocation(self):
        self.refused(fixture(run={'created_at': '2026-12-20T10:31:00Z'}))
        self.refused(fixture(run={'created_at': '2026-12-16T10:00:00Z'}))
        self.refused(fixture(current={'sha': 'r2', 'content': ''}))
        self.assertEqual('2026-12-16T12:00:00Z', run(fixture())['run_created_at'])

    def test_published_examples_are_records_the_verifier_accepts_once_completed(self):
        examples = pathlib.Path(__file__).resolve().parents[2] / 'production-approval' / 'examples'
        artifacts = {'apply': 'aardex/Example/prod/123/1/' + '0' * 8 + '-0000-0000-0000-' + '0' * 12,
                     'promote': DIGEST, 'rollback': DIGEST}
        self.assertEqual(set(artifacts), {path.stem for path in examples.glob('*.json')})
        for operation, artifact in artifacts.items():
            with self.subTest(operation=operation):
                record = json.loads((examples / f'{operation}.json').read_text())
                self.assertEqual({'operation', 'environment', 'artifact', 'reason'}, set(record))
                self.assertEqual((operation, 'prod'), (record['operation'], record['environment']))
                record['artifact'] = artifact
                content = {'sha': 'r1', 'content': base64.b64encode(json.dumps(record).encode()).decode()}
                result = run(fixture(content=content), operation=operation, artifact=artifact)
                self.assertEqual('independent-approval', result['authorization'])


if __name__ == '__main__':
    unittest.main()
