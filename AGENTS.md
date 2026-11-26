# aigate

Aigate is a Docker Compose stack. LiteLLM routes model requests, nginx exposes the gateway, and the MCP service connects tool providers.

- Run the isolated unit suite with `bash tests/unit/run.sh`.
- Use `make docs-build` to build the public documentation.
- See [.agents/rules/docs.md](.agents/rules/docs.md) for documentation layout.
