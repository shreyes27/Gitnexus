# FastMCP server (Layer 10)

GitNexus exposes the six existing provider-neutral analysis services through a local FastMCP stdio server. MCP handlers build the existing request contracts, create one shared `GitHubClient` per call, pass it to the corresponding GitHub adapter, invoke the existing core service, and serialize its `to_dict()` result. No analysis is implemented in this layer. Firebase is optional and is not imported or initialized by the MCP server.

## Registered tools and inputs

All tools require `owner` and `repository`. Existing request contracts enforce repository formats and bounds; MCP wrappers map validation failures to the safe `invalid_input` tool error.

| Tool | Additional parameters (defaults; contract maximums) |
|---|---|
| `repo_health_check` | `activity_window_days=365` (1–3650) |
| `duplicate_issue_detector` | `similarity_threshold=0.65` (0–1), `max_issues=200` (max 200), `max_comparisons=10000` (max 20000) |
| `commit_impact_analyzer` | `commit_sha` (required), `max_files=200` (max 300), `max_patch_chars_per_file=4000` (max 10000), `max_total_patch_chars=40000` (max 100000) |
| `ci_failure_diagnoser` | `max_runs=10` (max 50), `max_jobs_per_run=20` (max 50), `max_job_logs=10` (max 20), `max_log_bytes_per_job=16000` (max 64000), `max_total_log_bytes=64000` (max 256000), `max_excerpt_chars=1200` (max 4000), `processing_timeout_seconds=30` (max 120) |
| `pr_review_analyzer` | `pull_number` (required), `max_files=100` (max 100), `max_patch_chars_per_file=3000` (max 10000), `max_total_patch_chars=30000` (max 100000), `max_findings=100` (max 200), `processing_timeout_seconds=30` (max 120) |
| `contribution_analyzer` | `since`, `until` (required timezone-aware ISO 8601), `bucket="week"` (`day` or `week`), `max_commits=500` (max 1000), `max_pages=5` (max 10), `top_contributors=10` (max 25), `max_unlinked_author_groups=50` (max 200), `processing_timeout_seconds=30` (max 120); date window at most 365 days |

The six tools return their corresponding core report as structured JSON. Partial data, heuristic limitations, evidence, and source fields follow the core contracts. CI logs and PR diff evidence are redacted in the core; the MCP serialization boundary also redacts recognizable credential patterns from returned strings. Redaction is pattern-based, not a guarantee for arbitrary custom secrets.

## GitHub configuration and permissions

At invocation, the server loads the standard environment and requires `GITHUB_TOKEN`. Configure a fine-grained personal access token for only the repositories to analyze, with **Metadata, Contents, Issues, Pull requests, and Actions: Read-only** as needed by the selected tools. No write permissions are used. Endpoint-specific details are in [github-api.md](github-api.md). Public repository access without a token is intentionally not enabled through these tools; a missing token returns `authentication_required` before any request.

Put `GITHUB_TOKEN=<your local token>` in the ignored `backend/.env` or set it in the process environment. Do not put the token in the MCP tool arguments, source, Claude configuration, `.env.example`, or chat. MCP errors expose safe categories only; provider response bodies and stack traces are not returned. The MCP server is intended for a trusted local client process: anyone who can invoke the configured local server can use the GitHub permissions attached to its token. Repository authorization is enforced by GitHub for that token; this is not per-client user authentication.

## Local startup and smoke check

From the `backend` directory after the documented editable install:

```powershell
Set-Location 'E:\GitNexus\backend'
.\.venv\Scripts\python.exe -m gitnexus.mcp.server
```

The server runs over **stdio** and waits for an MCP client. It does not start an HTTP endpoint. Use the local FastMCP client smoke test from `backend`:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_mcp.py -q
```

The smoke test connects to the server entry point and checks registration. To make a live tool call, first configure `GITHUB_TOKEN` locally; automated tests use mocked services/clients and make no GitHub requests.

## Claude Desktop example

In Claude Desktop, open **Settings → Developer → Edit Config**. Merge the following entry into the existing `mcpServers` object in `claude_desktop_config.json`, replacing the path placeholder with the absolute path to the backend virtual-environment Python executable. Keep the token in `backend/.env`; do not add it to this JSON file.

```json
{
  "mcpServers": {
    "gitnexus": {
      "command": "C:\\path\\to\\GitNexus\\backend\\.venv\\Scripts\\python.exe",
      "args": ["-m", "gitnexus.mcp.server"]
    }
  }
}
```

On Windows the Claude Desktop configuration file is typically `%APPDATA%\Claude\claude_desktop_config.json`; use the app's **Edit Config** action to open the correct file. Save the JSON and restart Claude Desktop. Confirm that the six GitNexus tools appear, then try a read-only analysis on a repository visible to the configured token. Do not treat configuration or a listed tool as proof of connection; a successful tool call is the actual verification. This layer does not edit client configuration or claim that a client is connected.

See [Anthropic's local MCP server guidance](https://support.anthropic.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop) and [FastMCP running guidance](https://gofastmcp.com/deployment/running-server) for client and stdio details. Other MCP hosts should launch the same executable with the same `-m gitnexus.mcp.server` arguments using their local stdio configuration format.

## Limitations and safety

- The server is a local stdio adapter only; no remote transport, auth gateway, deployment, or frontend connection is included.
- The token is a process-level credential shared by the local MCP server. The MCP client does not receive the token as a tool result, but a client with server access can request all read-only operations permitted by that token.
- The six existing analyzers' bounds, pagination, timeouts, rate-limit handling, incomplete-result signals, and heuristic limitations remain authoritative.
- MCP-level response redaction covers recognizable patterns. It cannot guarantee detection of unknown credential formats, so avoid placing credentials in repository metadata or issue/commit text.
- No tools for issue creation, PR comments, approvals, merges, workflow dispatch/reruns, or other writes are registered.
- Firebase is not required. Layer 9 credentials, services, and setup are not accessed by MCP.
