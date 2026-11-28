# Initial interface contracts and security boundaries

These notes establish the initial transport-neutral conventions. Implemented transport routes refine them against verified provider capabilities; Layer 11's protected dashboard API and manual setup are described in [dashboard-authentication.md](dashboard-authentication.md).

## Shared analysis service contract

The six core service identifiers are, in layer order: `repo_health_check`, `duplicate_issue_detector`, `commit_impact_analyzer`, `ci_failure_diagnoser`, `pr_review_analyzer`, and `contribution_analyzer`. Layer 10 is exposing these existing services through FastMCP using their current contracts; it does not add analyzer behavior.

Each core analysis service accepts a typed, validated request and returns a typed structured result or a predictable domain error. Requests identify the repository using an owner/name pair and include only the options needed by that service. Repository access is checked through the configured GitHub credential; a repository name supplied by a caller does not itself grant access.

Results should include the analysis/tool identity, repository reference, applicable time/window or comparison parameters, structured findings, evidence/source references where practical, and limitations. Findings must distinguish observed facts from heuristic interpretation. Candidate duplicate issues remain candidates; risk patterns in a PR are not a complete security audit. No universal repository health score is defined at this stage.

Errors should have stable categories suitable for transport mapping (invalid input, unavailable/not found, permission denied, provider rate limit, timeout, and internal service failure). Public responses must not expose credentials, raw provider secrets, stack traces, or unnecessary private repository content. Exact schemas and status mappings are set when the relevant layer is implemented.

## Interface adapter rules

- FastAPI routes validate HTTP input, apply authentication/authorization dependencies where required, invoke a shared core service, and serialize its result/error contract.
- FastMCP tools validate MCP arguments, invoke the same shared core service, and return structured results/errors. Tool handlers contain no analysis algorithms.
- Equivalent API and MCP calls must converge on the same service contract and behavior.
- Frontend types follow the documented backend contract; frontend state and user identity claims do not replace server-side authorization.
- Provider access is behind integration interfaces. Tests should substitute fixtures/mocks at those boundaries; real integration checks happen only after their manual setup checkpoint.

## Data ownership and security boundary

| Data | Owner / source of truth | Boundary |
|---|---|---|
| Repository and issue/commit/PR/workflow data | GitHub | Read through the authorized user's GitHub access. Ask for explicit authorization for private repositories. Avoid unnecessary retention or logging. |
| User identity | Firebase Authentication | The Layer 9 Admin verifier validates ID tokens server-side and returns a project-bound identity. Layer 11 protected dashboard routes depend on this verified identity; never trust a client-supplied user ID as proof of identity. |
| User profile, repository connection metadata, analysis reports | Cloud Firestore | The optional Layer 9 Admin repository scopes every document below the verified UID. It stores no profile PII or GitHub credential. Report persistence is explicit and size-bounded; a proposed 90-day retention/deletion policy is documented but not implemented. |
| User preferences | No preference contract exists | Layer 11 collects no additional preference fields. Do not persist unspecified preference data. |
| Analysis output | Shared core result; persistence only on explicit request | Return evidence and limitations. Persist only under the owning verified identity. Contribution reports can contain GitHub author names/emails, so users should retain only reports they need. |
| Secrets and credentials | Local environment or approved secret manager | Never commit, log, return to clients, or request in chat. Keep `.env` ignored and `.env.example` free of secret values. |

## Network and provider safety

The GitHub client uses bounded pagination, request timeouts, rate-limit handling, and sanitized predictable errors. Permission scopes and endpoint needs are documented from official GitHub documentation. Layer 9 defines Firebase collections and UID ownership in `docs/firebase-integration.md`; no Firebase resource is provisioned until the user's manual setup confirmation. Layer 11 uses Firebase's GitHub provider with `read:user`, verifies the linked account, and limits the picker to public repositories. OAuth callbacks remain Firebase-managed; no deployment endpoint is defined here.
