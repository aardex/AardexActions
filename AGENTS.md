# AardexActions agent guidance

Start with [the action inventory](README.md) and [the local validation guide](docs/development.md). Shared workflows under `.github/workflows/` and each action's `action.yml` define the consumer interface. Check downstream input, output and permission compatibility before changing an interface or pin.

Use the [isolated release fixtures](release-management/README.md#maintainer-validation) for publisher changes. Hosted publication, deployment and Terraform apply are separate operations requiring authorization. Preserve current consumer pins until a replacement lands and its compatibility is verified.

Use the shared [documentation-impact and release-readiness stewards](stewards/README.md) to review documentation and release evidence.

## Simplicity and maintainability

AardexActions is a thin orchestration layer. Prefer native capabilities and keep consumer inputs and outputs minimal through shared defaults.

Justify each custom mechanism with the concrete failure it prevents and why native tooling falls short. Obtain explicit owner approval for speculative robustness after explaining the failure, likelihood, impact and maintenance cost. Review substantial changes for proportionality and maintainability.
