# GitNexus — project rules for Codex

## Scope and layer discipline
- Work only on the layer explicitly authorized by the user and documented in `PROJECT_STATUS.md`.
- Follow `GitNexus_Codex_Master_Instructions.txt` as the product and security specification. If a local rule conflicts with it, follow the master specification and record the conflict for the user.
- Do not begin a later layer until the current layer meets its acceptance criteria and the user explicitly authorizes continuation.
- Before changing code or project files, inspect the relevant files and current worktree. Keep changes scoped and reviewable; do not overwrite unrelated user work.
- Do not add application features, dependencies, credentials, or deployment resources ahead of their authorized layer.
- Do not claim tests, integrations, measurements, or deliverables succeeded unless verified. Record exact commands and results in `PROJECT_STATUS.md`.

## Architecture boundaries
- Put reusable, deterministic analysis logic in the shared Python core. API and MCP handlers are thin adapters that validate/translate inputs and outputs and call core services.
- The six planned core services are `repo_health_check`, `duplicate_issue_detector`, `commit_impact_analyzer`, `ci_failure_diagnoser`, `pr_review_analyzer`, and `contribution_analyzer`. Implement them only in their assigned layers and in this order.
- Keep GitHub and Firebase access behind dedicated integration adapters; do not duplicate provider logic in API, MCP, or frontend code.
- FastAPI owns HTTP transport and protected endpoint authentication boundaries. Firebase ID-token verification belongs server-side.
- FastMCP exposes existing core services only; it must not contain a second implementation of analysis logic.
- React/Vite is a client. Never put GitHub tokens, Firebase Admin credentials, or other server secrets in the frontend.
- Firestore user data must be scoped to the authenticated identity. Never authorize using a client-supplied user ID alone.
- Prefer read-only GitHub access, bounded pagination, request timeouts, safe errors, and evidence-backed findings. Do not add destructive GitHub actions without separate approval.

## Security and measurement
- Never put secrets, private keys, service-account files, access tokens, or credential values in source, prompts, logs, fixtures, documentation, or Git history.
- Keep local `.env` files ignored. `.env.example` may contain variable names and safe defaults only, never real credential values.
- Do not log repository contents or private data unnecessarily. Do not expose secrets or stack traces in responses.
- Use deterministic and explainable analysis where practical. Label heuristics and limitations; do not imply a heuristic is certainty.
- Do not invent accuracy, coverage, performance, counts, or other metrics. Every quantitative claim must be reproducible and evidenced.

## Project isolation
- This checkout is GitNexus. Keep it separate from Orbit and AI Codebase Onboarder. Do not copy their application code, configuration, credentials, or deployment resources into this project.
