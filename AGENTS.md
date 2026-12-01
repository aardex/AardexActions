# AardexActions agent guidance

Start with [the action inventory](README.md) and [the local validation guide](docs/development.md). Shared workflows under `.github/workflows/` and each action's `action.yml` define the consumer interface. Check downstream input, output and permission compatibility before changing an interface or pin.

Use the [isolated release fixtures](release-management/README.md#maintainer-validation) for publisher changes. Hosted publication, deployment and Terraform apply are separate operations requiring authorization. Preserve current consumer pins until a replacement lands and its compatibility is verified.

Use the shared [documentation-impact and release-readiness stewards](stewards/README.md) to review documentation and release evidence.
