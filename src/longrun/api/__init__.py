"""FastAPI over the job runner, backing the web UI (scope 10.3).

Its jobs run what the CLI and MCP server run (ADR 0151); the plan schema in core.models is the
API contract. A client, never the only way to do something.
"""
