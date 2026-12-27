"""Async job runner with progress events (scope 4.4).

Behind the API, and so the web UI. The CLI and the MCP server wait for their plan and need no
job: they call the same `planning.run_plan`, and its lines of progress are printed by the one and
sent as MCP progress by the other (ADR 0151). A job ends complete or failed; it never waits on the
runner (ADR 0067).
"""
