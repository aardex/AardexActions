const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const pilot = require('./issueops-pilot.cjs');

const artifact = `sha256:${'a'.repeat(64)}`;
const now = Date.parse('2026-01-02T00:00:00Z');
const person = (id, login) => ({ id, login, type: 'User' });

async function fixture() {
  const requester = person(1, 'requester');
  const actor = person(2, 'approver');
  const admin = person(3, 'admin');
  const comments = [];
  const outputs = {};
  const core = {
    setOutput: (key, value) => { outputs[key] = value; },
    summary: { addRaw(text) { this.text = text; return this; }, async write() {} },
    warning: message => { core.warned = message; },
  };
  const run = { workflow_id: 7, event: 'workflow_dispatch', head_branch: 'main', actor: requester, conclusion: 'success' };
  const revision = 'd'.repeat(40);
  const context = {
    actor: requester.login, runId: 10, serverUrl: 'https://github.com',
    repo: { owner: 'demo', repo: 'pilot' },
    payload: { sender: requester, repository: { default_branch: 'main' } },
  };
  const live = { number: 31, state: 'open', created_at: new Date(now - 1000).toISOString(),
    user: { login: 'github-actions[bot]', type: 'Bot' }, html_url: 'https://github.com/demo/pilot/issues/31' };
  const artifacts = new Map();
  const github = { rest: {
    issues: {
      async create({ title, body }) { Object.assign(live, { title, body }); return { data: live }; },
      async get() { return { data: live }; },
      async createComment(details) { comments.push(details); },
      async update({ state, state_reason }) { Object.assign(live, { state, state_reason }); },
    },
    actions: {
      async getWorkflowRunAttempt({ run_id, attempt_number }) {
        assert.equal(run_id, 10);
        assert.equal(attempt_number, 1);
        return { data: run };
      },
      async getWorkflowRun() { return { data: { workflow_id: 7 } }; },
      async listWorkflowRunArtifacts({ run_id, name }) {
        return { data: { artifacts: run_id === 10 && artifacts.has(name) ? [artifacts.get(name)] : [] } };
      },
      async deleteArtifact({ artifact_id }) {
        const proof = [...artifacts.values()].find(a => a.id === artifact_id);
        assert.ok(proof, 'only a live request can be consumed');
        artifacts.delete(proof.name);
      },
    },
  } };
  const reason = 'Publish the candidate, not ``` or <script>.';
  await pilot.request({ github, core, context, revision, artifact, reason });
  artifacts.set(outputs.proof, { id: 8, name: outputs.proof });
  assert.equal(JSON.parse(readFileSync(join(process.env.RUNNER_TEMP, 'issueops-request.json'))).reason, reason);
  assert.equal(outputs.number, 31);
  delete outputs.proof;
  delete outputs.number;
  context.runId = 11;
  const issue = { ...live };
  const comment = { user: actor, body: '/approve', html_url: `${live.html_url}#issuecomment-1` };
  Object.assign(context.payload, { issue, comment });
  const decide = options => pilot.decide({ github, core, context, revision,
    approvers: '[1,2]', bypassUsers: '[3]', now, ...options });
  const report = result => pilot.report({ github, context, decision: outputs.decision, result });
  return { live, issue, comment, outputs, requester, admin, run, artifacts, decide, report, comments, core,
    actions: github.rest.actions };
}

test('approved request yields the exact artifact once and records the result', async () => {
  const f = await fixture();
  await f.decide();
  assert.deepEqual(f.outputs, { decision: 'independent-approval', artifact });
  await f.report('success');
  assert.equal(f.live.state, 'closed');
  assert.match(f.comments[1].body, /success.*\/actions\/runs\/11/);
  f.live.state = 'open';
  delete f.outputs.decision;
  await f.decide();
  assert.equal(f.outputs.decision, undefined);
  assert.equal(f.comments.length, 2);
});

test('refuses self-approval, outsiders, bots and unauthorized bypass', async () => {
  const f = await fixture();
  for (const [user, body] of [[f.requester, '/approve'], [f.admin, '/approve'],
    [{ ...f.comment.user, type: 'Bot' }, '/approve'], [f.comment.user, '/break-glass']]) {
    Object.assign(f.comment, { user, body });
    await f.decide();
  }
  assert.equal(f.artifacts.size, 1);
  assert.deepEqual(f.outputs, {});
});

test('rejects altered, copied, closed, expired and untrusted requests', async () => {
  const changes = [
    f => { f.issue.body = f.live.body = f.issue.body.replace('sha256:a', 'sha256:b'); },
    f => { f.issue.number++; },
    f => { f.live.state = 'closed'; },
    f => { f.live.body += '\nchanged after the comment'; },
    f => { f.issue.created_at = '2025-12-01T00:00:00Z'; },
    f => { f.run.workflow_id++; },
    f => { f.run.head_branch = 'other'; },
    f => { f.run.conclusion = 'failure'; },
  ];
  for (const change of changes) {
    const f = await fixture();
    change(f);
    await f.decide();
    assert.deepEqual(f.outputs, {});
    assert.equal(f.artifacts.size, 1);
  }
  const f = await fixture();
  await f.decide({ revision: 'e'.repeat(40) });
  assert.deepEqual(f.outputs, {});
  assert.equal(f.artifacts.size, 1);
});

test('an ambiguous proof deletion leaves the run link but never authorizes execution', async () => {
  const f = await fixture();
  const deleteArtifact = f.actions.deleteArtifact;
  f.actions.deleteArtifact = async args => {
    await deleteArtifact(args);
    throw new Error('lost response');
  };
  await assert.rejects(f.decide, /lost response/);
  assert.deepEqual(f.outputs, {});
  assert.match(f.comments[0].body, /Decision received.*\/actions\/runs\/11/);
  await f.decide();
  assert.deepEqual(f.outputs, {});
  assert.equal(f.comments.length, 1);
});

test('rejection consumes the request without execution; break-glass is distinct and reports failure', async () => {
  const rejection = await fixture();
  rejection.comment.body = '/reject';
  await rejection.decide();
  assert.deepEqual(rejection.outputs, { decision: 'rejected' });
  assert.equal(rejection.artifacts.size, 0);
  await rejection.report('skipped');
  assert.equal(rejection.live.state_reason, 'not_planned');
  assert.match(rejection.comments[1].body, /nothing executed/);

  const bypass = await fixture();
  Object.assign(bypass.comment, { user: bypass.admin, body: '/break-glass' });
  await bypass.decide();
  assert.equal(bypass.outputs.decision, 'bypass');
  assert.equal(bypass.artifacts.size, 0);
  assert.match(bypass.core.warned, /no independent approval/);
  await bypass.report('failure');
  assert.match(bypass.comments[0].body, /bypass.*@admin/);
  assert.match(bypass.comments[1].body, /failure.*\/actions\/runs\/11/);
});
