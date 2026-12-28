"""Run the real `run:` blocks of the OCI workflows with fake gh/docker; no network, Azure or registry."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOLS = str(ROOT / 'oci-release')
sys.path.insert(0, str(ROOT / 'release-management'))
sys.path.insert(0, str(ROOT / 'release-management' / 'tests'))

SHA = 'a' * 40
DIGEST = 'sha256:' + 'b' * 64
REGISTRY = 'acradxinframgmeun.azurecr.io'
REF = f'{REGISTRY}/mma-backend-api@{DIGEST}'
REPO_URL = 'https://github.com/aardex/MemsMobile.Backend'


def step(workflow, name):
    jobs = yaml.safe_load((ROOT / '.github' / 'workflows' / workflow).read_text())['jobs']
    return next(s for job in jobs.values() for s in job['steps'] if s.get('name') == name)['run']


class Step(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.output = self.dir / 'output'
        self.output.touch()

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, name, stdout):
        (self.dir / name).write_text(f"#!/usr/bin/env bash\ncat <<'JSON'\n{stdout}\nJSON\n")
        (self.dir / name).chmod(0o755)

    def run_step(self, workflow, name, **env):
        environ = {'PATH': f'{self.dir}:{os.environ["PATH"]}', 'GITHUB_OUTPUT': str(self.output), **env}
        return subprocess.run(['bash', '-e', '-c', step(workflow, name)], env=environ,
                              capture_output=True, text=True, timeout=30, cwd=self.dir)

    def outputs(self):
        return dict(line.split('=', 1) for line in self.output.read_text().splitlines())


class Promote(Step):
    WF = 'oci-promote-containerapp.yml'

    def validate(self, ref, sha='', **overrides):
        defaults = {
            'POLICY': 'legacy', 'GITHUB_REF': 'refs/heads/main', 'DEFAULT_BRANCH': 'main',
            'PROTECTED_REF': 'true', 'EXPECTED_IMAGE': 'mma-backend-api', 'RECEIPT': '',
            'ROLLBACK_REASON': '', 'APPROVED_ROLLBACK_REFS': '',
        }
        return self.run_step(self.WF, 'Validate the image reference', IMAGE_REF=ref,
                             EXPECTED_REGISTRY=REGISTRY, EXPECTED_SHA=sha, **{**defaults, **overrides})

    def test_only_shared_registry_digests_are_promotable(self):
        self.assertEqual(0, self.validate(REF).returncode)
        self.assertEqual(DIGEST, self.outputs()['digest'])
        for ref in [f'{REGISTRY}/mma-backend-api:3.1.0', f'acrenvinfraprdeun.azurecr.io/mma-backend-api@{DIGEST}',
                    f'{REGISTRY}/mma-backend-api@sha256:short', f'{REF}\n{REF}']:
            with self.subTest(ref=ref):
                self.assertNotEqual(0, self.validate(ref).returncode)

    def test_approval_is_required_before_any_azure_access(self):
        workflow = yaml.safe_load((ROOT / '.github' / 'workflows' / self.WF).read_text())
        steps = workflow['jobs']['promote']['steps']
        ids = [s.get('id') for s in steps]
        gate = steps[ids.index('approval')]
        self.assertEqual("inputs.require-approval || inputs.promotion-policy == 'historical-rollback'", gate['if'])
        self.assertNotIn('continue-on-error', gate)
        self.assertLess(ids.index('approval'), ids.index('auth'))
        for later in steps[ids.index('approval') + 1:ids.index('rollout') + 1]:
            self.assertNotIn('always()', str(later.get('if', '')))

    def promotion_record(self, approval):
        self.run_step(self.WF, 'Write the promotion record', ENVIRONMENT='prod', IMAGE_REF=REF, DIGEST=DIGEST,
                      REVISION=SHA, SOURCE=REPO_URL, RUNTIME_DIGEST=DIGEST, POLICY='strict', RECEIPT='', RUN='r',
                      ROLLBACK_REASON='', APPROVAL=approval, APPS='[]', OUTCOME='success', ACTOR='alice',
                      GITHUB_STEP_SUMMARY=str(self.dir / 'summary')).check_returncode()
        return json.loads((self.dir / 'promotion-record.json').read_text())

    def test_promotion_record_keeps_the_authorization(self):
        record = self.promotion_record('null')
        self.assertEqual(('none', None, []), tuple(record[k] for k in ('authorization', 'approval_issue', 'approvals')))
        record = self.promotion_record(json.dumps({'authorization': 'bypass', 'url': 'i/1', 'bypass_actor': 'root',
                                                   'approvals': []}))
        self.assertEqual(('bypass', 'i/1', 'root'),
                         tuple(record[k] for k in ('authorization', 'approval_issue', 'bypass_actor')))
        self.assertIn('**bypass** i/1', (self.dir / 'summary').read_text())

    def test_strict_and_historical_promotion_gate(self):
        self.assertNotEqual(0, self.validate(REF, POLICY='strict').returncode)
        self.assertNotEqual(0, self.validate(REF, POLICY='strict', RECEIPT='8/1/11',
                                             PROTECTED_REF='false').returncode)
        self.assertEqual(0, self.validate(REF, POLICY='strict', RECEIPT='8/1/11').returncode)
        self.assertNotEqual(0, self.validate(REF, SHA, POLICY='historical-rollback').returncode)
        self.assertEqual(0, self.validate(REF, SHA, POLICY='historical-rollback',
                                          ROLLBACK_REASON='Restore approved prior digest',
                                          APPROVED_ROLLBACK_REFS=REF).returncode)

    def test_strict_verification_uses_receipt_then_live_root_lock(self):
        artifact = json.dumps({'source': REPO_URL, 'revision': SHA, 'runtime_digest': DIGEST})
        (self.dir / 'receipt.py').write_text(
            f"import os\nif os.environ['RECEIPT_FAIL'] == 'true': raise SystemExit(4)\nprint({artifact!r})\n")
        (self.dir / 'registry.py').write_text(
            "import os, sys\nfrom pathlib import Path\n"
            "assert sys.argv[1:] == ['verify-lock', os.environ['REGISTRY'], os.environ['IMAGE'], os.environ['DIGEST']]\n"
            "Path('checked-lock').touch()\nraise SystemExit(int(os.environ['LOCK_STATUS']))\n")
        values = dict(TOOLS=str(self.dir), POLICY='strict', REGISTRY=REGISTRY, IMAGE='mma-backend-api', DIGEST=DIGEST)
        verify = 'Verify publication and source'
        bad_receipt = self.run_step(self.WF, verify, **values, RECEIPT_FAIL='true', LOCK_STATUS='0')
        self.assertEqual(4, bad_receipt.returncode)
        self.assertFalse((self.dir / 'checked-lock').exists())
        bad_lock = self.run_step(self.WF, verify, **values, RECEIPT_FAIL='false', LOCK_STATUS='5')
        self.assertEqual(5, bad_lock.returncode)
        self.assertEqual({}, self.outputs())
        valid = self.run_step(self.WF, verify, **values, RECEIPT_FAIL='false', LOCK_STATUS='0')
        self.assertEqual(0, valid.returncode, valid.stderr)
        self.assertEqual({'revision': SHA, 'source': REPO_URL, 'runtime-digest': DIGEST}, self.outputs())
        steps = next(iter(yaml.safe_load((ROOT / '.github' / 'workflows' / self.WF).read_text())['jobs'].values()))['steps']
        i = next(i for i, step in enumerate(steps) if step.get('id') == 'verify')
        self.assertNotIn('continue-on-error', steps[i])
        self.assertEqual('rollout', steps[i + 1]['id'])
        self.assertNotIn('if', steps[i + 1])  # GitHub's default success() condition applies.

    def test_existing_modes_verify_the_configured_source(self):
        artifact = json.dumps({'source': REPO_URL, 'revision': SHA, 'runtime_digest': DIGEST})
        (self.dir / 'registry.py').write_text(
            "import os, sys\n"
            "keys = ('REGISTRY', 'IMAGE', 'DIGEST', 'EXPECTED_SOURCE', 'EXPECTED_SHA', 'POLICY')\n"
            f"assert sys.argv[1:] == ['inspect'] + [os.environ[key] for key in keys]\nprint({artifact!r})\n")
        for policy, expected in [('legacy', ''), ('historical-rollback', SHA)]:
            with self.subTest(policy=policy):
                result = self.run_step(self.WF, 'Verify publication and source', TOOLS=str(self.dir),
                                       POLICY=policy, REGISTRY=REGISTRY, IMAGE='mma-backend-api', DIGEST=DIGEST,
                                       EXPECTED_SOURCE=REPO_URL, EXPECTED_SHA=expected)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(SHA, self.outputs()['revision'])

    def rollout(self, health_sequence, fail_app='', wait='true', mode='Single', traffic=None, **extra):
        # All Azure commands are replaced by a stateful local executable.
        fake = self.dir / 'az'
        fake.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
state_file = Path(os.environ['FAKE_STATE'])
state = json.loads(state_file.read_text()) if state_file.exists() else {
    'updated': [], 'copied': [], 'deactivated': [], 'traffic': [], 'health_calls': 0}
save = lambda: state_file.write_text(json.dumps(state))
app = args[args.index('-n') + 1]
query = args[args.index('--query') + 1] if '--query' in args else ''
revision = args[args.index('--revision') + 1] if '--revision' in args else ''
latest = app + ('-restored' if app in state['copied'] else '-new' if app in state['updated'] else '-old')
previous_image = app + '-old-image'
if args[:2] == ['containerapp', 'update']:
    state['updated'].append(app); save()
    if os.environ.get('FAIL_AFTER_UPDATE') == app:
        state['break_show'] = True; save()
    if app == os.environ['FAIL_APP']:
        sys.exit(1)
elif args[:3] == ['containerapp', 'revision', 'copy']:
    assert args[args.index('--from-revision') + 1] == app + '-old'
    state['copied'].append(app); save()
elif args[:3] == ['containerapp', 'revision', 'deactivate']:
    state['deactivated'].append(revision); save()
elif args[:4] == ['containerapp', 'ingress', 'traffic', 'set']:
    state['traffic'].append(args[args.index('--revision-weight') + 1]); save()
elif args[:3] == ['containerapp', 'revision', 'show']:
    restored = revision.endswith('-restored')
    if query == 'properties.healthState':
        if restored:
            print(os.environ.get('RESTORED_HEALTH', 'Healthy'))
        else:
            states = json.loads(os.environ['HEALTH_SEQUENCE'])
            print(states[min(state['health_calls'], len(states) - 1)])
            state['health_calls'] += 1; save()
    elif query == 'properties.provisioningState': print('Provisioned')
    elif query == 'properties.runningState': print('Running')
    elif 'containers[0].image' in query: print(os.environ['IMAGE_REF'] if revision.endswith('-new') else previous_image)
elif args[:3] == ['containerapp', 'replica', 'count']: print('1')
elif args[:2] == ['containerapp', 'show'] and '-o' in args and args[args.index('-o') + 1] == 'json':
    print(json.dumps({'properties': {
        'configuration': {'activeRevisionsMode': os.environ['MODE'],
                          'ingress': {'traffic': json.loads(os.environ['TRAFFIC'])}},
        'latestReadyRevisionName': app + '-old',
        # The current template may already differ from the ready revision; the promoter must not use it.
        'template': {'containers': [{'image': 'template-not-ready-image', 'probes': [{'type': 'Readiness'}]}]}}}))
elif 'registries' in query: print(os.environ['REGISTRY'])
elif query == 'properties.latestRevisionName':
    if state.pop('break_show', False):
        save(); sys.exit(1)
    print(latest)
elif 'containers[0].image' in query:
    print(os.environ['IMAGE_REF'] if latest.endswith('-new') else previous_image)
""")
        fake.chmod(0o755)
        self.fake('sleep', '')
        return self.run_step(self.WF, 'Roll out the digest, qualify it and restore on failure', IMAGE_REF=REF,
                             REGISTRY=REGISTRY, APPS_INPUT='app-a\napp-b', RESOURCE_GROUP='fixture', AZ_ENV='test',
                             WAIT_FOR_REPLICAS=wait, TOOLS=str(ROOT / 'oci-release'), MODE=mode,
                             FAKE_STATE=str(self.dir / 'state'), FAIL_APP=fail_app, RUNNER_TEMP=str(self.dir), HEALTH_TIMEOUT='60', POLL='10',
                             HEALTH_SEQUENCE=json.dumps(health_sequence),
                             TRAFFIC=json.dumps(traffic or [{'latestRevision': True, 'weight': 100}]), **extra)

    def state(self):
        return json.loads((self.dir / 'state').read_text())

    def test_partial_failure_restores_every_touched_app_and_stays_failed(self):
        result = self.rollout(['Healthy'], fail_app='app-b')
        self.assertNotEqual(0, result.returncode)
        apps = json.loads(self.outputs()['apps'])
        self.assertEqual(['app-a', 'app-b'], [app['app'] for app in apps])
        self.assertEqual(('app-a-old-image', 'app-a-old', 'app-a-new'),
                         (apps[0]['previous_image'], apps[0]['previous_revision'], apps[0]['revision']))
        self.assertEqual('failed', apps[1]['status'])
        self.assertEqual(['app-b', 'app-a'], self.state()['copied'])
        for app in apps:
            self.assertEqual('restored', app['restoration']['outcome'])
            self.assertEqual(app['app'] + '-restored', app['restoration']['revision'])
        record = self.run_step(self.WF, 'Write the promotion record', ENVIRONMENT='test', IMAGE_REF=REF,
                               DIGEST=DIGEST, REVISION=SHA, SOURCE=REPO_URL, APPROVAL='null',
                               APPS=json.dumps(apps), OUTCOME='failure', RUN='https://example.test/run',
                               ACTOR='tester', POLICY='legacy', RECEIPT='', ROLLBACK_REASON='',
                               RUNTIME_DIGEST=DIGEST, GITHUB_STEP_SUMMARY=str(self.dir / 'summary'))
        self.assertEqual(0, record.returncode, record.stderr)
        self.assertEqual(apps, json.loads((self.dir / 'promotion-record.json').read_text())['apps'])
        self.assertIn('restored', (self.dir / 'summary').read_text())

    def test_unhealthy_candidate_is_restored_and_deactivated(self):
        result = self.rollout(['Unhealthy'])
        self.assertNotEqual(0, result.returncode)
        apps = json.loads(self.outputs()['apps'])
        self.assertEqual(('failed', 'Unhealthy'), (apps[0]['status'], apps[0]['health']))
        self.assertEqual({'outcome': 'restored', 'scope': 'application', 'revision': 'app-a-restored',
                          'image': 'app-a-old-image', 'failed_revision': 'app-a-new'}, apps[0]['restoration'])
        self.assertIsNone(apps[1]['restoration'])
        self.assertEqual(['app-a-new'], self.state()['deactivated'])

    def test_previous_image_comes_from_the_ready_revision(self):
        self.assertEqual(0, self.rollout(['Healthy']).returncode)
        self.assertEqual('app-a-old-image', json.loads(self.outputs()['apps'])[0]['previous_image'])

    def test_unsupported_traffic_is_rejected_before_any_change(self):
        split = [{'revisionName': 'app-a-old', 'weight': 80}, {'latestRevision': True, 'weight': 20}]
        for traffic in [split, [{'latestRevision': True, 'weight': 100, 'label': 'blue'}]]:
            with self.subTest(traffic=traffic):
                (self.dir / 'state').unlink(missing_ok=True)
                self.assertNotEqual(0, self.rollout(['Healthy'], mode='Multiple', traffic=traffic).returncode)
                self.assertFalse((self.dir / 'state').exists() and self.state()['updated'])

    def test_command_failure_after_mutation_enters_restoration(self):
        result = self.rollout(['Healthy'], FAIL_AFTER_UPDATE='app-a')
        self.assertNotEqual(0, result.returncode)
        apps = json.loads(self.outputs()['apps'])
        self.assertEqual(('failed', 'restored'), (apps[0]['status'], apps[0]['restoration']['outcome']))
        self.assertEqual(['app-a'], self.state()['copied'])

    def test_incompatible_previous_release_is_not_reported_as_restored(self):
        result = self.rollout(['Unhealthy'], RESTORED_HEALTH='Unhealthy')
        self.assertNotEqual(0, result.returncode)
        apps = json.loads(self.outputs()['apps'])
        self.assertEqual(('failed', 'application', 'app-a-restored'),
                         (apps[0]['restoration']['outcome'], apps[0]['restoration']['scope'], apps[0]['restoration']['revision']))
        self.assertEqual(('Unhealthy', 'Unhealthy'), (apps[0]['health'], apps[0]['restored_health']))
        self.assertEqual([], self.state()['deactivated'])

    def test_multiple_mode_pins_traffic_until_the_candidate_qualifies(self):
        result = self.rollout(['Healthy'], mode='Multiple')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(['app-a-old=100', 'latest=100', 'app-b-old=100', 'latest=100'], self.state()['traffic'])

    def test_unknown_health_waits_for_healthy_in_both_modes(self):
        for wait in ['true', 'false']:
            with self.subTest(wait=wait):
                (self.dir / 'state').unlink(missing_ok=True)
                result = self.rollout(['None', 'Unknown', 'Healthy'], wait=wait)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertGreaterEqual(self.state()['health_calls'], 4)
                self.assertEqual([], self.state()['copied'])

    def test_unknown_health_does_not_pass_in_scale_to_zero_mode(self):
        result = self.rollout(['None'], wait='false')
        self.assertNotEqual(0, result.returncode)
        apps = json.loads(self.outputs()['apps'])
        self.assertEqual('None', apps[0]['health'])
        self.assertEqual('restored', apps[0]['restoration']['outcome'])


class Publish(Step):
    WF = 'oci-publish.yml'

    def test_nuget_token_cannot_be_a_build_argument(self):
        base = dict(IMAGE='mma-backend-api', SOURCE_REF='', VERSION='', REGISTRY=REGISTRY, GATE='report', POLICY='legacy')
        self.assertEqual(0, self.run_step(self.WF, 'Validate inputs', BUILD_ARGS='A=1', **base).returncode)
        self.assertNotEqual(0, self.run_step(self.WF, 'Validate inputs', BUILD_ARGS='A=1\n NUGET_PAT=x', **base).returncode)

    def test_strict_checkout_rejects_outside_dockerfiles_and_exceptions(self):
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.dir), 'GIT_CONFIG_NOSYSTEM': '1'}
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=self.dir, env=env, text=True).strip()

        git('init', '-q')
        (self.dir / 'Dockerfile').write_text('FROM scratch')
        (self.dir / 'ignore.yaml').write_text('vulnerabilities: []\n')
        git('add', 'Dockerfile', 'ignore.yaml', 'output')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test', 'commit', '-qm', 'Fixture')
        sha = git('rev-parse', 'HEAD')
        env = {'VERSION': '', 'EXPECTED': sha, 'POLICY': 'strict', 'IMAGE': 'fixture',
               'CONTEXT': '.', 'GITHUB_RUN_ATTEMPT': '1', 'TRIVY_IGNORE': ''}
        outside = self.run_step(self.WF, 'Resolve exact source and unique tag', DOCKERFILE='../Dockerfile', **env)
        self.assertNotEqual(0, outside.returncode)
        self.assertEqual({}, self.outputs())
        outside_exception = self.run_step(
            self.WF, 'Resolve exact source and unique tag', DOCKERFILE='Dockerfile',
            **{**env, 'TRIVY_IGNORE': '../ignore.yaml'})
        self.assertNotEqual(0, outside_exception.returncode)
        self.assertEqual({}, self.outputs())
        local = self.run_step(self.WF, 'Resolve exact source and unique tag', DOCKERFILE='Dockerfile',
                              **{**env, 'TRIVY_IGNORE': 'ignore.yaml'})
        self.assertEqual(0, local.returncode, local.stderr)
        self.assertEqual(env['EXPECTED'], self.outputs()['sha'])

    def test_hosted_build_holds_no_registry_or_azure_credential(self):
        jobs = yaml.safe_load((ROOT / '.github' / 'workflows' / self.WF).read_text())['jobs']
        build = jobs['build']
        self.assertEqual('ubuntu-latest', build['runs-on'])
        self.assertNotIn('environment', build)
        text = yaml.safe_dump(build)
        for forbidden in ['OP_CONNECT_TOKEN', '1password', 'az login', 'az acr', 'AZ_CRED', 'push: true']:
            self.assertNotIn(forbidden, text)
        for job in ['resolve', 'publish']:
            self.assertIn('{"group":"aardex"}', jobs[job]['runs-on'])

    def test_blocking_scan_precedes_the_hand_off_and_is_not_repeated(self):
        jobs = yaml.safe_load((ROOT / '.github' / 'workflows' / self.WF).read_text())['jobs']
        names = [item.get('name') for item in jobs['build']['steps']]
        scan = names.index('Scan the exported runtime manifest before publication')
        self.assertLess(names.index('Inspect the exported OCI image'), scan)
        self.assertLess(scan, names.index('Hand the qualified OCI image to the publication job'))
        step = jobs['build']['steps'][scan]
        self.assertEqual('./.en45-actions/trivy-scan', step['uses'])
        self.assertEqual('${{ runner.temp }}/oci-layout', step['with']['image-layout'])
        self.assertIn('tags', next(item for item in jobs['build']['steps'] if item.get('id') == 'build')['with'])
        scans = [item for item in jobs['publish']['steps'] if 'trivy-scan' in str(item.get('uses', ''))]
        self.assertEqual(1, len(scans))
        self.assertIn("needs.build.result == 'skipped'", scans[0]['if'])

    def push(self, lookups, archive_root=DIGEST, runtime=DIGEST, scanned=DIGEST, scan_required='true'):
        archive = self.dir / 'oci-image.tar'
        (self.dir / 'index.json').write_text(json.dumps({'manifests': [{'digest': archive_root}]}))
        subprocess.run(['tar', '-cf', str(archive), '-C', str(self.dir), 'index.json'], check=True)
        state = self.dir / 'lookups'
        state.write_text('\n'.join(lookups))
        (self.dir / 'registry.py').write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "if sys.argv[1] == 'inspect-layout':\n"
            "    root = json.loads((Path(sys.argv[8]) / 'index.json').read_text())['manifests'][0]['digest']\n"
            "    assert root == sys.argv[4], 'root'\n"
            f"    print(json.dumps({{'runtime_digest': {runtime!r}}}))\n"
            "    sys.exit(0)\n"
            f"state = Path({str(state)!r})\n"
            "lines = state.read_text().split('\\n')\n"
            "print(lines[0])\n"
            "state.write_text('\\n'.join(lines[1:]))\n")
        calls = self.dir / 'calls'
        calls.write_text('')
        (self.dir / 'oras').write_text(f"#!/usr/bin/env bash\necho \"$*\" >> {calls}\n")
        (self.dir / 'oras').chmod(0o755)
        result = self.run_step(self.WF, 'Publish the built OCI image once', REGISTRY=REGISTRY,
                               IMAGE='mma-backend-api', TAG='fixture', DIGEST=DIGEST, ARCHIVE=str(archive),
                               TOOLS=str(self.dir), RUNTIME=DIGEST, LAYOUT=str(self.dir / 'layout'),
                               SCAN_POLICY=json.dumps({'image_ref': f'{REGISTRY}/mma-backend-api@{scanned}'}),
                               SCAN_REQUIRED=scan_required, SHA=SHA, EXPECTED_SOURCE=REPO_URL, POLICY='strict')
        return result, calls.read_text().splitlines()

    def test_publication_copies_only_the_built_root_once(self):
        result, calls = self.push(['', DIGEST])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([f'cp --from-oci-layout {self.dir}/oci-image.tar@{DIGEST} {REGISTRY}/mma-backend-api:fixture'],
                         calls)
        self.assertEqual(DIGEST, self.outputs()['digest'])

    def test_publication_requires_scan_evidence_for_the_contained_manifest(self):
        other = 'sha256:' + 'c' * 64
        for kwargs in [{'scanned': other}, {'runtime': other}]:
            with self.subTest(**kwargs):
                self.output.write_text('')
                result, calls = self.push(['', DIGEST], **kwargs)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual([], calls)
                self.assertEqual({}, self.outputs())

    def test_publication_reuses_a_concurrent_root_and_rejects_another_archive(self):
        other = 'sha256:' + 'c' * 64
        result, calls = self.push([other])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], calls)
        self.assertEqual(other, self.outputs()['digest'])
        self.output.write_text('')
        result, calls = self.push(['', DIGEST], archive_root=other)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual([], calls)
        self.assertEqual({}, self.outputs())
        result, calls = self.push(['', other])
        self.assertNotEqual(0, result.returncode)
        self.assertEqual({}, self.outputs())

    def finalize(self, inspection, **overrides):
        values = {
            'TOOLS': TOOLS, 'IMAGE_REF': REF, 'INSPECTION': json.dumps(inspection),
            'POLICY': 'legacy', 'LOCK_REQUIRED': 'false', 'LOCK_VERIFIED': '',
            'GATE': 'report', 'SCAN_RESULT': 'findings', 'ARTIFACT_ID': '', 'ARTIFACT_DIGEST': '',
        }
        return self.run_step(self.WF, 'Finalize qualified publication', **{**values, **overrides})

    def test_blocking_failure_withholds_outputs_independently_of_the_lock_flag(self):
        artifact = {'digest': DIGEST, 'runtime_digest': DIGEST, 'revision': SHA, 'attestations': {}}
        for lock in ['true', 'false']:
            for scan in ['error', 'findings', '']:
                with self.subTest(lock=lock, scan=scan):
                    result = self.finalize(artifact, LOCK_REQUIRED=lock, LOCK_VERIFIED='true',
                                           GATE='block', SCAN_RESULT=scan)
                    self.assertNotEqual(0, result.returncode)
                    self.assertEqual({}, self.outputs())
        self.assertNotEqual(0, self.finalize(artifact, POLICY='strict', LOCK_VERIFIED='true',
                                            SCAN_RESULT='passed').returncode)
        self.assertEqual({}, self.outputs())
        self.assertEqual(0, self.finalize(artifact, GATE='block', SCAN_RESULT='passed').returncode)
        self.assertEqual(REF, self.outputs()['image-ref'])

    def test_existing_tag_lookup_error_cannot_fall_through_to_build(self):
        tool = self.dir / 'registry.py'
        tool.write_text("raise SystemExit(4)\n")
        result = self.run_step(self.WF, 'Reuse an image already published for this source',
                               REGISTRY=REGISTRY, IMAGE='mma-backend-api', TAG='fixture', TOOLS=str(self.dir))
        self.assertNotEqual(0, result.returncode)
        self.assertEqual({}, self.outputs())
        tool.write_text(f"print({DIGEST!r})\n")
        result = self.run_step(self.WF, 'Reuse an image already published for this source',
                               REGISTRY=REGISTRY, IMAGE='mma-backend-api', TAG='fixture', TOOLS=str(self.dir))
        self.assertEqual(0, result.returncode)
        self.assertEqual(DIGEST, self.outputs()['digest'])

    def test_strict_resolves_the_pushed_root_without_a_second_tag_lookup(self):
        tool = self.dir / 'registry.py'
        tool.write_text(
            "import sys\n"
            f"assert sys.argv[1:] == ['inspect', {REGISTRY!r}, 'mma-backend-api', {DIGEST!r}, {REPO_URL!r}, {SHA!r}, 'strict']\n"
            f"print({json.dumps({'runtime_digest': DIGEST})!r})\n")
        result = self.run_step(self.WF, 'Resolve content-addressed reference', TOOLS=str(self.dir),
                               POLICY='strict', REGISTRY=REGISTRY, IMAGE='mma-backend-api', TAG='fixture',
                               DIGEST=DIGEST, EXPECTED_SOURCE=REPO_URL, SHA=SHA)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(REF, self.outputs()['image-ref'])

    def lock(self, response='', *, required='true', update_status=0, show_status=0, policy='legacy'):
        fake = self.dir / 'az'
        fake.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ['FAKE_CALLS']).open('a') as calls:
    calls.write(json.dumps(args) + '\\n')
if args[:3] == ['acr', 'repository', 'update']:
    sys.exit(int(os.environ['FAKE_UPDATE_STATUS']))
if args[:3] == ['acr', 'repository', 'show']:
    print(os.environ['FAKE_RESPONSE'])
    sys.exit(int(os.environ['FAKE_SHOW_STATUS']))
sys.exit(97)
""")
        fake.chmod(0o755)
        calls = self.dir / 'calls'
        calls.write_text('')
        self.output.write_text('')
        result = self.run_step(self.WF, 'Protect the published digest from deletion and overwrite',
                               REGISTRY=REGISTRY, IMAGE='mma-backend-api', DIGEST=DIGEST,
                               REQUIRE_IMMUTABLE_LOCK=required, TOOLS=TOOLS, POLICY=policy, TAG='fixture', FAKE_CALLS=str(calls),
                               FAKE_RESPONSE=response, FAKE_UPDATE_STATUS=str(update_status),
                               FAKE_SHOW_STATUS=str(show_status))
        return result, [json.loads(line) for line in calls.read_text().splitlines()]

    def test_strict_acr_lock_verifies_the_same_digest_with_exact_attributes(self):
        response = json.dumps({'digest': DIGEST, 'changeableAttributes': {
            'readEnabled': True, 'writeEnabled': False, 'deleteEnabled': False}})
        result, calls = self.lock(response)
        self.assertEqual(0, result.returncode, result.stderr)
        target = ['--name', 'acradxinframgmeun', '--image', f'mma-backend-api@{DIGEST}']
        self.assertEqual([
            ['acr', 'repository', 'update', *target,
             '--delete-enabled', 'false', '--write-enabled', 'false', '--only-show-errors', '--output', 'none'],
            ['acr', 'repository', 'show', *target, '--only-show-errors', '--output', 'json'],
        ], calls)
        self.assertEqual({'verified': 'true'}, self.outputs())

    def test_strict_acr_lock_fails_closed_for_failed_or_unverified_operations(self):
        locked = {'readEnabled': True, 'writeEnabled': False, 'deleteEnabled': False}
        good = {'digest': DIGEST, 'changeableAttributes': locked}
        failures = [
            ('update failure', json.dumps(good), 1, 0),
            ('show failure', json.dumps(good), 0, 1),
            ('wrong digest', json.dumps({**good, 'digest': 'sha256:' + 'c' * 64}), 0, 0),
            ('unreadable', json.dumps({**good, 'changeableAttributes': {**locked, 'readEnabled': False}}), 0, 0),
            ('writeable', json.dumps({**good, 'changeableAttributes': {**locked, 'writeEnabled': True}}), 0, 0),
            ('deleteable', json.dumps({**good, 'changeableAttributes': {**locked, 'deleteEnabled': True}}), 0, 0),
            ('no attributes', json.dumps({'digest': DIGEST}), 0, 0),
            ('malformed JSON', '{', 0, 0),
            ('extra JSON document', json.dumps(good) + '\n' + json.dumps(good), 0, 0),
        ]
        for name, response, update, show in failures:
            with self.subTest(name=name):
                result, calls = self.lock(response, update_status=update, show_status=show)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual(['update'] if update else ['update', 'show'], [call[2] for call in calls])
                self.assertEqual({}, self.outputs())

    def test_default_acr_lock_only_attempts_the_existing_update(self):
        result, calls = self.lock(required='false')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(['update'], [call[2] for call in calls])
        self.assertEqual({}, self.outputs())
        document = yaml.load((ROOT / '.github' / 'workflows' / self.WF).read_text(), Loader=yaml.BaseLoader)
        workflow_call = document['on']['workflow_call']
        self.assertEqual('false', workflow_call['inputs']['require-immutable-lock']['default'])
        self.assertEqual('${{ jobs.publish.outputs.immutable-lock-verified }}',
                         workflow_call['outputs']['immutable-lock-verified']['value'])
        job = document['jobs']['publish']
        lock_step = next(candidate for candidate in job['steps'] if candidate.get('id') == 'lock')
        self.assertIn("!inputs.require-immutable-lock", lock_step['continue-on-error'])
        for output in ('image-ref', 'digest', 'manifest-data', 'publication-receipt'):
            self.assertIn("steps.qualified.outputs", job['outputs'][output])

    def test_strict_policy_verifies_only_native_root_and_retry_tag(self):
        response = json.dumps({'digest': DIGEST, 'changeableAttributes': {
            'readEnabled': True, 'writeEnabled': False, 'deleteEnabled': False}})
        result, calls = self.lock(response, policy='strict')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([f'mma-backend-api@{DIGEST}'] * 2 + ['mma-backend-api:fixture'] * 2,
                         [call[call.index('--image') + 1] for call in calls])

    def test_summary_recommends_promotion_only_after_required_checks(self):
        cases = [
            ('true', 'true', 'block', 'success', True),
            ('true', 'true', 'block', 'failure', False),
            ('true', 'true', 'block', '', False),
            ('false', 'false', 'block', 'failure', False),
            ('true', 'false', 'report', 'skipped', False),
            ('true', 'true', 'report', 'failure', True),
            ('false', 'false', 'off', 'skipped', True),
        ]
        for required, verified, gate, scan, promotable in cases:
            with self.subTest(required=required, verified=verified, gate=gate, scan=scan):
                summary = self.dir / 'summary'
                summary.write_text('')
                result = self.run_step(self.WF, 'Summarize', REF=REF, TAG='fixture-tag', SHA=SHA,
                                       REUSED='false', LOCKED='success', LOCK_VERIFIED=verified,
                                       QUALIFIED='success' if promotable else 'failure',
                                       RECEIPT='', GATE=gate, SCAN=scan,
                                       GITHUB_STEP_SUMMARY=str(summary))
                self.assertEqual(0, result.returncode, result.stderr)
                report = summary.read_text()
                self.assertIn(f'| Immutable lock verified | `{verified}` |', report)
                self.assertIn(f'| Vulnerability scan outcome | `{scan or "missing"}` |', report)
                self.assertEqual(promotable, 'Promote this exact reference' in report)
                self.assertEqual(not promotable, 'The digest is held' in report)


class ManifestCompatibility(Step):
    """The publish output must be accepted unchanged by the EN-44 release-management publisher."""

    def test_publish_manifest_data_is_valid_release_manifest_input(self):
        import manifest as m
        import test_manifest
        case = test_manifest.ManifestPublication('test_valid_artifact_digest_is_declared_and_bound_to_release')
        case.setUp()
        self.addCleanup(case.tearDown)
        wanted, sha, _ = case.prepare()
        import registry
        for evidence in ({}, {registry.SPDX: f'https://{REGISTRY}/v2/image/blobs/{DIGEST}',
                              registry.SLSA: f'https://{REGISTRY}/v2/image/blobs/sha256:' + 'c' * 64}):
            artifact = {'digest': DIGEST, 'runtime_digest': DIGEST, 'revision': sha, 'attestations': evidence}
            result = self.run_step('oci-publish.yml', 'Finalize qualified publication',
                                   TOOLS=TOOLS, IMAGE_REF=REF, INSPECTION=json.dumps(artifact),
                                   POLICY='legacy', LOCK_REQUIRED='false', LOCK_VERIFIED='',
                                   GATE='off', SCAN_RESULT='', ARTIFACT_ID='', ARTIFACT_DIGEST='')
            self.assertEqual(0, result.returncode, result.stderr)
            data = self.outputs()['manifest-data']
            with patch.dict(os.environ, RELEASE_MANIFEST_DATA=data):
                document = m.generate(case.api, wanted, sha)
            self.assertEqual(json.loads(data)['artifacts'], document['artifacts'])
            for section in ('sbom', 'provenance'):
                self.assertEqual('available' if evidence else 'missing', document[section]['state'])


if __name__ == '__main__':
    unittest.main()
