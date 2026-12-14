"""Publish only Terraform's structural fields, never value or diagnostic payloads."""
import html
import json
import re

LABEL = r'[A-Za-z_][A-Za-z0-9_-]{0,127}'
INDEX = r'\[(?:[0-9]+|"(?:[^"\\]|\\.)*")\]'
ADDRESS = re.compile(rf'{LABEL}(?:{INDEX})?(?:\.{LABEL}(?:{INDEX})?)+')
FILENAME = re.compile(r'(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.tf(?:vars)?(?:\.json)?')
DIAGNOSTICS = (
    (r'AuthorizationPermissionMismatch|AuthorizationFailed|Forbidden|insufficient privileges', 'Azure authorization denied'),
    (r'AuthenticationFailed|AADSTS[0-9]+|unable to authenticate|invalid client secret', 'Authentication failed'),
    (r'Error acquiring the state lock|LeaseAlreadyPresent|LeaseIdMismatch', 'Terraform state lock unavailable'),
    (r'MissingSubscriptionRegistration|NoRegisteredProviderFound|register to use namespace', 'Azure provider registration missing'),
    (r'no such host|i/o timeout|connection refused|context deadline exceeded|dial tcp', 'Network, DNS or timeout failure'),
    (r'ResourceNotFound|was not found|could not be found', 'Referenced resource unavailable'),
    (r'Invalid value for input variable|No value for required variable|Invalid function argument', 'Invalid or missing Terraform input'),
    (r'Unsupported attribute|Invalid index|Reference to undeclared', 'Invalid Terraform reference'),
    (r'Resource precondition failed|Resource postcondition failed|Check block assertion failed', 'Terraform condition failed'),
    (r'local-exec provisioner error|remote-exec provisioner error', 'Terraform provisioner failed'),
    (r'could not download module|failed to download module', 'Terraform module download failed'),
    (r'Provider produced inconsistent|Plugin did not respond|plugin crashed', 'Terraform provider failed'),
    (r'already exists|must be imported', 'Existing resource requires reconciliation'),
    (r'Error in function call|Invalid expression|Unsupported argument|Missing required argument', 'Terraform configuration error'),
)


def address(value):
    if not isinstance(value, str) or len(value) > 1024 or not ADDRESS.fullmatch(value):
        return ''
    # String instance keys can contain tenant names, credential values or URLs.
    return re.sub(INDEX, '[…]', value)


def object_events(path):
    if not path.is_file():
        return
    with path.open(encoding='utf-8', errors='replace') as stream:
        first = stream.readline(131073)
        if len(first) <= 131072:
            try:
                content = json.loads(first)
            except ValueError:
                # terraform validate -json returns one pretty-printed object.
                if first.strip() == '{':
                    try:
                        content = json.loads(first + stream.read(1024 * 1024))
                    except ValueError:
                        return
                else:
                    content = None
            if isinstance(content, dict):
                if isinstance(content.get('diagnostics'), list):
                    for diagnostic in content['diagnostics']:
                        yield {'type': 'diagnostic', 'diagnostic': diagnostic}
                else:
                    yield content
        for line in stream:
            if len(line) > 131072:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event


def section(label, lines):
    return (f'\n<details>\n<summary>{label}</summary>\n\n<pre><code>\n'
            + html.escape('\n'.join(lines), quote=False) + '\n</code></pre>\n</details>\n')
