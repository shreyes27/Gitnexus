# GitNexus

**Connect. Analyze. Understand.**

GitNexus is a GitHub repository intelligence platform with a shared Python analysis engine, a FastAPI backend, a React dashboard, and a local FastMCP server. The six deterministic analyzers are reused by both HTTP and MCP adapters. Dashboard authentication uses Firebase Authentication; Firebase Admin verifies identity and scopes saved data to the verified user. No Firebase project or live OAuth integration has been configured by this implementation.

## Project status

Layers 0–10 are VERIFIED. Layer 11 — Web Dashboard and Authentication is IMPLEMENTED — NOT VERIFIED and stops at the manual Firebase/GitHub OAuth setup checkpoint. Layer 12 remains NOT STARTED. See [PROJECT_STATUS.md](PROJECT_STATUS.md) for actual checks and current limitations.

## Product architecture

```text
GitHub REST API ← read-only GitHub adapter ← FastAPI / FastMCP adapters
                                              ↓
                                      Shared Python core
                                      (contracts + services)
                                              ↑
                                   React dashboard client
                                              ↓
                              Firebase Authentication / Admin
                              Firestore (verified UID scoped)
```

The shared core owns analysis contracts and behavior. FastAPI and FastMCP call the same services; neither duplicates analysis. The browser sends a Firebase ID token in the `Authorization: Bearer` header. A GitHub OAuth token from Firebase's GitHub provider is held in memory and sent in protected request bodies only; the backend verifies that the GitHub account matches the provider linked to the verified Firebase user. The current least-privilege `read:user` scope supports public repository analysis only. GitHub credentials and Firebase Admin credentials are never saved to Firestore or exposed to the frontend as server credentials.

## Analysis tools

The six existing core services are:

1. `repo_health_check` — repository metadata, structure, documentation, maintenance, and bounded activity evidence.
2. `duplicate_issue_detector` — deterministic potential duplicate issue candidates.
3. `commit_impact_analyzer` — changed-file evidence and inferred repository areas.
4. `ci_failure_diagnoser` — bounded workflow/job evidence and heuristic debugging suggestions.
5. `pr_review_analyzer` — bounded diff review prompts, not a complete security audit.
6. `contribution_analyzer` — bounded commit and contributor activity counts, not productivity measures.

Reports retain their evidence, caveats, and truncation signals. Saved reports are explicit and scoped to the authenticated Firebase UID. Retention and deletion automation is not implemented.

## Local development

See [docs/development.md](docs/development.md) for backend, frontend, and test commands. The dashboard requires the manual Firebase Web app, Firebase Authentication GitHub provider, Firebase Admin ADC, and IAM setup documented in [docs/dashboard-authentication.md](docs/dashboard-authentication.md). Use [frontend/.env.example](frontend/.env.example) and root [.env.example](.env.example) for variable names; they contain no credential values.

The local MCP server remains independent of Firebase and is documented in [docs/mcp-server.md](docs/mcp-server.md). No deployment configuration is part of Layer 11.

## Security and measurement

GitHub endpoints are read-only in the dashboard and MCP adapters. The dashboard requests only the GitHub `read:user` OAuth scope and supports public repositories; private-repository access is deliberately unsupported by this Firebase GitHub-provider flow because the available private-repository scope is broader than read-only. Provider calls are bounded and errors are mapped to safe categories. Do not treat deterministic heuristics as certainty or commit credentials. Test results and quantitative claims in project status are based on executed commands only.
