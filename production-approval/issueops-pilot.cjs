const { createHash } = require('node:crypto');
const { writeFileSync } = require('node:fs');
const { join } = require('node:path');

const marker = '<!-- aardex-issueops-pilot/v1 run=';
const title = 'IssueOps pilot: promote to issueops-pilot';
const lifetime = 72 * 60 * 60 * 1000;
const digest = /^sha256:[0-9a-f]{64}$/;
const proofName = ({ number, body }, revision) =>
  `issueops-${number}-${createHash('sha256').update(`${revision}\n${body}`).digest('hex')}`;
const runLink = (context, id = context.runId) =>
  `${context.serverUrl}/${context.repo.owner}/${context.repo.repo}/actions/runs/${id}/attempts/1`;
const json = value => JSON.stringify(value, null, 2).replace(/[<>`]/g, c =>
  `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`);
const fenced = value => `\`\`\`json\n${json(value)}\n\`\`\``;

async function request({ github, context, core, revision, artifact, reason }) {
  const { sender } = context.payload;
  if (sender?.type !== 'User' || sender.login !== context.actor || !digest.test(artifact) ||
      !reason.trim() || reason.length > 1000) {
    throw new Error('Pilot needs a human requester, exact sha256 digest and reason (at most 1000 characters).');
  }
  const record = { operation: 'promote', environment: 'issueops-pilot', artifact,
    requester: sender.login, reason: reason.trim() };
  const body = `${marker}${context.runId} -->\nCloud-free pilot. Once **Ready** is posted, comment \`/approve\` or \`/reject\`.\n\n${fenced(record)}`;
  const { data: issue } = await github.rest.issues.create({ ...context.repo, title, body });
  await core.summary.addRaw(`${fenced(record)}\n\n[Approval issue](${issue.html_url})\n`).write();
  writeFileSync(join(process.env.RUNNER_TEMP, 'issueops-request.json'), json(record));
  core.setOutput('number', issue.number);
  core.setOutput('proof', proofName({ number: issue.number, body }, revision));
}

async function ready({ github, context, number }) {
  await github.rest.issues.createComment({ ...context.repo, issue_number: number,
    body: `**Ready.** Wait for the [request run](${runLink(context)}) to succeed and review its request summary before commenting. This request expires after 72 hours.` });
}

async function decide({ github, context, core, revision, approvers, bypassUsers, now = Date.now() }) {
  const { issue, comment } = context.payload;
  const command = comment?.body;
  if (!['/approve', '/reject', '/break-glass'].includes(command) || issue?.pull_request ||
      issue?.user?.login !== 'github-actions[bot]' || issue.state !== 'open' || issue.title !== title ||
      comment.user?.type !== 'User' || !(now - Date.parse(issue.created_at) < lifetime)) return;

  const roster = JSON.parse((command === '/break-glass' ? bypassUsers : approvers) || '[]');
  if (!Array.isArray(roster) || !roster.includes(comment.user.id)) return;

  const body = issue.body || '';
  const match = /^<!-- aardex-issueops-pilot\/v1 run=([1-9][0-9]*) -->\n/.exec(body);
  if (!match) return;
  const run_id = Number(match[1]);
  const actions = github.rest.actions;
  const { data: requestRun } = await actions.getWorkflowRunAttempt({ ...context.repo, run_id, attempt_number: 1 });
  const { data: decisionRun } = await actions.getWorkflowRun({ ...context.repo, run_id: context.runId });
  if (requestRun.conclusion !== 'success' || requestRun.workflow_id !== decisionRun.workflow_id ||
      requestRun.event !== 'workflow_dispatch' ||
      requestRun.head_branch !== context.payload.repository.default_branch || requestRun.actor.type !== 'User' ||
      (command !== '/break-glass' && requestRun.actor.id === comment.user.id)) return;

  // The issue is merely the display and locator. The trusted request run uploaded this
  // immutable, issue-specific proof; edits to the displayed request cannot match it.
  const name = proofName(issue, revision);
  const { data: { artifacts } } = await actions.listWorkflowRunArtifacts({ ...context.repo, run_id, name });
  const [proof] = artifacts;
  if (artifacts.length !== 1 || proof.name !== name || proof.expired) return;
  const { data: live } = await github.rest.issues.get({ ...context.repo, issue_number: issue.number });
  if (live.state !== 'open' || live.title !== title || live.body !== body) return;

  const record = JSON.parse(body.split('\n```json\n')[1].split('\n```')[0]);
  const authorization = { '/approve': 'independent-approval', '/reject': 'rejected', '/break-glass': 'bypass' }[command];
  const evidence = `Decision received: **${authorization}** by @${comment.user.login} ([comment](${comment.html_url})). ` +
    `[Request run](${runLink(context, run_id)}) · [Decision and execution run](${runLink(context)}).`;
  await core.summary.addRaw(`${evidence}\n\n${fenced(record)}\n`).write();
  await github.rest.issues.createComment({ ...context.repo, issue_number: issue.number, body: evidence });
  // Leave the run link before consuming. No execution output is set unless deletion succeeds.
  // The per-issue job lock serializes lookup + deletion.
  await actions.deleteArtifact({ ...context.repo, artifact_id: proof.id });
  if (authorization === 'bypass') core.warning('Pilot break-glass: no independent approval.');
  core.setOutput('decision', authorization);
  if (authorization !== 'rejected') core.setOutput('artifact', record.artifact);
}

async function report({ github, context, decision, result }) {
  const fields = { ...context.repo, issue_number: context.payload.issue.number };
  const outcome = decision === 'rejected' ? 'Rejected; nothing executed' : `Pilot execution: **${result}**`;
  await github.rest.issues.createComment({ ...fields, body: `${outcome}. [Workflow run](${runLink(context)}).` });
  await github.rest.issues.update({ ...fields, state: 'closed',
    state_reason: decision === 'rejected' ? 'not_planned' : 'completed' });
}

module.exports = { request, ready, decide, report };
