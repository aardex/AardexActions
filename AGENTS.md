# AardexActions agent guidance

Start with [the action inventory](README.md) and [the local validation guide](docs/development.md). Shared workflows under `.github/workflows/` and each action's `action.yml` define the consumer interface. Check downstream input, output and permission compatibility before changing an interface or pin.

Use the [isolated release fixtures](release-management/README.md#maintainer-validation) for publisher changes. Hosted publication, deployment and Terraform apply are separate operations requiring authorization. Preserve current consumer pins until a replacement lands and its compatibility is verified.

Use the shared [documentation-impact and release-readiness stewards](stewards/README.md) to review documentation and release evidence.

## Simplicity and maintainability

AardexActions is a thin orchestration and convention layer over standard engineering tools.

- Prefer native GitHub Actions, Azure CLI, Terraform, Docker, BuildKit and security scanner capabilities.
- Do not reimplement existing tool capabilities.
- Centralize shared policy through sensible defaults.
- Keep consumer workflow contracts minimal.
- Introduce custom scripts only for concrete requirements that native tooling cannot satisfy adequately.
- Prefer small, readable and testable helpers over complex shell orchestration.
- Do not introduce additional runtime languages without a demonstrated benefit.
- Preserve backward compatibility during migration and remove obsolete compatibility inputs once consumers have migrated.
- Do not add complexity for speculative security scenarios, race conditions or future requirements without explaining the failure mode, likelihood, impact and maintenance cost, and obtaining explicit owner approval.

Every substantial change must be reviewed for proportionality and maintainability, not only correctness and security.

The objective is the smallest understandable implementation that meets approved requirements.
