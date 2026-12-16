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


def fixture(**changes):
    record = {'operation': 'promote', 'environment': 'prod', 'artifact': DIGEST, 'reason': 'release 1.2.0'}
    record.update(changes.pop('record', {}))
    data = {
        'repo': {'default_branch': 'main'},
        'pr': {'merged': True, 'base': {'ref': 'main'}, 'merged_by': {'type': 'User', 'login': 'merger'},
               'user': {'login': 'author'}, 'head': {'sha': HEAD}, 'merge_commit_sha': MERGE},
        'files': [{'filename': '.github/production/mma-api.json', 'status': 'modified'}],
        'content': {'content': base64.b64encode(json.dumps(record).encode()).decode()},
        'reviews': [{'state': 'APPROVED', 'user': {'login': 'reviewer', 'type': 'User'}, 'commit_id': HEAD,
                     'submitted_at': '2026-12-16T10:00:00Z'}],
    }
    data.update(changes)

    def api(path):
        if path == f'repos/{REPO}':
            return data['repo']
        if path.endswith('/files'):
            return data['files']
        if path.endswith('/reviews'):
            return data['reviews']
        if '/contents/' in path:
            assert path.endswith(f'?ref={MERGE}'), path
            return data['content']
        return data['pr']
    return api


def run(api, operation='promote', artifact=DIGEST, actor='operator'):
    return oa.verify(api, REPO, 7, operation, 'prod', artifact, actor)


class OperationApproval(unittest.TestCase):
    def test_accepts_independent_exact_head_approval(self):
        result = run(fixture())
        self.assertEqual(result['approvals'][0]['user'], 'reviewer')
        self.assertEqual((result['artifact'], result['merge_sha']), (DIGEST, MERGE))

    def refused(self, api, **kwargs):
        with self.assertRaises(oa.Refused):
            run(api, **kwargs)

    def test_refuses_other_artifact_or_operation(self):
        self.refused(fixture(), artifact=DIGEST[:-1] + 'b')
        self.refused(fixture(), operation='rollback')
        self.refused(fixture(record={'environment': 'beta'}))

    def test_refuses_stale_self_or_operator_approval(self):
        stale = [{'state': 'APPROVED', 'user': {'login': 'reviewer', 'type': 'User'}, 'commit_id': 'd' * 40,
                  'submitted_at': 'x'}]
        self.refused(fixture(reviews=stale))
        self.refused(fixture(), actor='reviewer')
        own = [{'state': 'APPROVED', 'user': {'login': 'author', 'type': 'User'}, 'commit_id': HEAD, 'submitted_at': 'x'}]
        self.refused(fixture(reviews=own))
        bot = [{'state': 'APPROVED', 'user': {'login': 'bot', 'type': 'Bot'}, 'commit_id': HEAD, 'submitted_at': 'x'}]
        self.refused(fixture(reviews=bot))

    def test_later_change_request_withdraws_approval(self):
        reviews = fixture()('x/reviews') + [{'state': 'CHANGES_REQUESTED', 'user': {'login': 'reviewer', 'type': 'User'},
                                              'commit_id': HEAD, 'submitted_at': 'y'}]
        self.refused(fixture(reviews=reviews))

    def test_refuses_unmerged_or_wide_pr(self):
        api = fixture()
        pr = dict(api('pr'), merged=False)
        self.refused(fixture(pr=pr))
        self.refused(fixture(pr=dict(api('pr'), base={'ref': 'develop'})))
        extra = [{'filename': '.github/production/a.json', 'status': 'added'}, {'filename': 'src/x.cs', 'status': 'modified'}]
        self.refused(fixture(files=extra))
        self.refused(fixture(files=[{'filename': 'deploy/prod.json', 'status': 'added'}]))


if __name__ == '__main__':
    unittest.main()
