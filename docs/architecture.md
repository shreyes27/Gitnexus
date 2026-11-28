# GitNexus architecture and intended project layout

This is the implemented architecture through Layer 11. Firebase Admin remains optional and lazy; Layer 11 adds server-side verification and UID-scoped Firestore access behind protected FastAPI routes. No Firebase project has been configured or contacted. Layer 12 deployment remains planned. Keep each component's responsibilities narrow and preserve the shared-core rule.

```text
GitNexus/
|-- AGENTS.md
|-- README.md
|-- PROJECT_STATUS.md
|-- GitNexus_Codex_Master_Instructions.txt
|-- .gitignore
|-- .env.example
|-- docs/
|   |-- architecture.md
|   `-- contracts-and-security.md
|-- backend/                         # Layer 1: Python application root
|   |-- pyproject.toml
|   |-- src/gitnexus/
|   |   |-- config/                  # validated settings and env loading
|   |   |-- core/
|   |   |   |-- contracts/            # shared input/output schemas
|   |   |   `-- services/             # six reusable analysis services
|   |   |-- integrations/
|   |   |   |-- github/               # read-only GitHub REST client
|   |   |   `-- firebase/             # Admin auth and Firestore adapters
|   |   |-- api/                      # FastAPI routes/dependencies
|   |   `-- mcp/                      # FastMCP tools and server entry point
|   `-- tests/
|       |-- unit/
|       `-- integration/
|-- frontend/                        # Layer 1: React + Vite + Tailwind
|   |-- src/
|   `-- tests/
`-- [later-layer deployment files]  # do not create before Layer 12
```

## Dependency direction

- `core/contracts` defines transport-neutral schemas and service errors.
- `core/services` depends on contracts and provider-neutral interfaces; analysis rules live here.
- `integrations/github` and `integrations/firebase` implement provider access behind narrow interfaces. Core analysis should be testable with fixture or mock data.
- `api` and `mcp` translate validated transport inputs to shared service calls and map outputs/errors. They do not duplicate analysis, persistence policy, or provider clients.
- `frontend` calls the backend contract and renders evidence; it has no direct access to Admin credentials or server-only tokens.
- Tests are organized by unit and integration boundary. Cross-interface checks should demonstrate that API and MCP use the same core behavior.

## Component responsibilities

- **Core analysis engine (`backend/src/gitnexus/core`)** owns transport-neutral contracts and all six reusable analysis implementations. The canonical service names and order are `repo_health_check`, `duplicate_issue_detector`, `commit_impact_analyzer`, `ci_failure_diagnoser`, `pr_review_analyzer`, and `contribution_analyzer`.
- **FastAPI backend (`backend/src/gitnexus/api`)** owns HTTP routing and request/response adaptation. It invokes shared core services and enforces server-side authentication/authorization at protected routes; it does not implement analysis algorithms.
- **FastMCP server (`backend/src/gitnexus/mcp`)** exposes the existing core services as MCP tools. It validates MCP arguments and maps structured results/errors without duplicating analysis logic.
- **React frontend (`frontend`)** presents the authenticated dashboard and calls backend contracts. Firebase Web SDK configuration comes from `VITE_FIREBASE_*`. The GitHub OAuth credential is held only in memory and passed in protected request bodies; it is never persisted or logged. Browser identity state alone does not authorize backend requests.
- **Firebase integration (`backend/src/gitnexus/integrations/firebase`)** contains the optional, lazy server-side Firebase Admin token verifier and Firestore repository. Protected dashboard routes pass only a `VerifiedFirebaseIdentity` issued by token verification. Report and repository ownership derives from that verified UID; the backend ignores client-supplied UIDs.
- **GitHub integration (`backend/src/gitnexus/integrations/github`)** contains the bounded, read-only GitHub REST client used by core services.

The Layer 11 GitHub OAuth flow uses Firebase's GitHub provider with only `read:user`. The backend confirms that the supplied ephemeral GitHub token resolves to the GitHub numeric account ID linked to the verified Firebase identity. Repository listing uses the public user-repository endpoint; private repositories and collaborator/org listings are outside this scope.

## Layer placement

The initial package skeleton was established in Layer 1. The six services were added in Layers 3–8, the GitHub client in Layer 2, the optional Firebase adapter in Layer 9, and the MCP adapter in Layer 10. Layer 11 adds authenticated dashboard API routes and the React workflows using these same services. Deployment resources remain deferred to Layer 12. Do not pull future-layer behavior into an earlier layer.
