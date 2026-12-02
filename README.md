<div align="center">

# GitNexus

### GitNexus — Connect. Analyze. Understand.

**Evidence-backed GitHub repository insights for developers and AI coding assistants.**

[![GitHub repository](https://img.shields.io/badge/GitHub-shreyes27%2FGitnexus-181717?logo=github)](https://github.com/shreyes27/Gitnexus)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![React](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)](https://react.dev/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![MCP](https://img.shields.io/badge/MCP-local%20stdio-5965E9)](https://modelcontextprotocol.io/)

[Live Dashboard](https://gitnexus-delta.vercel.app/) · [API Health](https://gitnexus-api.onrender.com/health) · [Documentation](docs/architecture.md)

</div>

---

## Contents

[Product Preview](#product-preview) · [What is GitNexus?](#what-is-gitnexus) · [Features](#key-features) · [Architecture](#product-architecture) · [Analysis Tools](#analysis-tools) · [How It Works](#how-it-works) · [Technology](#technology-stack) · [Security](#security-and-privacy) · [Getting Started](#getting-started) · [Configuration](#environment-configuration) · [Run Locally](#running-locally) · [Testing](#testing) · [Deployment](#deployment) · [Limitations](#known-limitations) · [Status](#project-status) · [Roadmap](#future-roadmap) · [Contributing](#contributing) · [License](#license)

## Product Preview

> **Screenshots pending:** The six image slots below are intentionally not populated. Replace each referenced file with a genuine screenshot supplied by the project owner. No mockups or screenshots have been generated.

<!-- SCREENSHOT REQUIRED: GitNexus main dashboard / GitNexus Overview -->
<p align="center"><img src="frontend/src/assets/readme/signin.png" alt="Gitnexus main sign in page" width="100%"></p>
<p align="center"><em>GitNexus Overview dashboard</em></p>

<!-- SCREENSHOT REQUIRED: Accessible repositories and repository selection -->
<p align="center"><img src="frontend/src/assets/readme/dashboard.png" alt="GitNexus main dashboard and repository overview" width="100%"></p>
<p align="center"><em>Browse and select accessible public repositories</em></p>

<!-- SCREENSHOT REQUIRED: Six analysis tools -->
<p align="center"><img src="frontend/src/assets/readme/analysis-tools.png" alt="GitNexus analysis tools available in the dashboard" width="100%"></p>
<p align="center"><em>Choose from six repository analysis workflows</em></p>

<!-- SCREENSHOT REQUIRED: Local MCP setup guide -->
<p align="center"><img src="frontend/src/assets/readme/mcp-server.png" alt="GitNexus local MCP setup guide for AI coding assistants" width="100%"></p>
<p align="center"><em>Configure the local stdio server for compatible MCP clients</em></p>

## What is GitNexus?

GitNexus is a repository intelligence application that turns GitHub metadata, issues, commits, workflow logs, pull request diffs, and commit history into structured reports. Developers can use the web dashboard, or invoke the same six analysis services through a local Model Context Protocol (MCP) server.

The analysis is deterministic and evidence-oriented. Reports disclose sampling, truncation, and uncertainty; heuristic matches and review prompts are not presented as confirmed defects. GitNexus does not calculate a universal repository health score or equate commit counts with productivity.

## Key Features

- **Six reusable analysis services** shared by the FastAPI dashboard API and FastMCP tools.
- **Read-only GitHub access** with bounded requests, pagination, timeouts, and provider error handling.
- **Firebase-backed dashboard identity** with server-side ID-token verification and verified-UID-scoped saved data.
- **Human-readable reports** that preserve evidence, source references, warnings, and incomplete-data notices.
- **Local MCP integration** over stdio; Firebase is not required for the MCP process.
- **Shared Redis rate limiting** for dashboard routes, with per-user request caps and bounded analysis concurrency leases.

## Product Architecture

```mermaid
flowchart LR
    GH[GitHub REST API]
    Adapter[Read-only GitHub client and adapters]
    Core[Shared Python analysis core<br/>contracts and six services]
    API[FastAPI backend]
    MCP[FastMCP server<br/>local stdio]
    Web[React and Vite dashboard]
    Auth[Firebase Authentication<br/>browser sign-in]
    Admin[Firebase Admin<br/>ID-token verification]
    Store[Firestore<br/>verified UID-scoped data]
    Redis[Redis<br/>shared rate limits and leases]
    Client[Codex, Claude Desktop,<br/>Cursor, or another MCP host]

    Adapter -->|read-only REST requests| GH
    GH -->|repository data| Adapter
    Adapter --> Core
    Core --> API
    Core --> MCP
    Web -->|HTTPS API requests| API
    Web --> Auth
    Web -->|Firebase ID token + ephemeral GitHub token| API
    API --> Admin
    API --> Store
    API --> Redis
    MCP -->|stdio| Client
    MCP --> Adapter
```

**Boundary notes:** Analysis rules live in the provider-neutral Python core. FastAPI and FastMCP are adapters that validate inputs and call those existing services. The MCP server uses the GitHub client directly and does not depend on Firebase. Redis is used by the dashboard API for distributed limits; the MCP stdio process does not require Redis.

## Analysis Tools

| Tool | What it reports | Important interpretation boundary |
|---|---|---|
| <code>repo_health_check</code> | Repository metadata, selected structure and documentation signals, maintenance settings, and bounded default-branch activity evidence. | Descriptive indicators only; no universal health score. Activity uses a configurable window and a sample capped at 20 commits. |
| <code>duplicate_issue_detector</code> | Potentially similar issue pairs using normalized title/description text and Jaccard similarity. | Candidates are not confirmed duplicates; threshold and issue/comparison caps affect results. |
| <code>commit_impact_analyzer</code> | Commit metadata, changed files, file status/statistics, and deterministic directory/extension groupings. | Groupings are path-based hints, not runtime dependency or execution analysis. |
| <code>ci_failure_diagnoser</code> | Workflow/job outcomes, bounded redacted log evidence, and evidence-matched explanations and suggestions. | Explanations are hypotheses; no root cause is confirmed. Logs can be unavailable or incomplete. |
| <code>pr_review_analyzer</code> | Bounded diff-based review prompts with file and line evidence, severity, confidence, and suggested review actions. | Heuristic checks only; this is not a complete security audit and does not prove a bug or vulnerability. |
| <code>contribution_analyzer</code> | Bounded default-branch commit counts, contributor attribution, and UTC activity periods. | Commit counts measure recorded commits only—not effort, quality, ownership, or productivity. |

See each contract and limitation in the [analysis documentation](docs/repo-health.md), [duplicate issues](docs/duplicate-issues.md), [commit impact](docs/commit-impact.md), [CI failure diagnosis](docs/ci-failure-diagnoser.md), [PR review](docs/pr-review-analyzer.md), and [contribution analysis](docs/contribution-analyzer.md).

## How It Works

```mermaid
sequenceDiagram
    actor Developer
    participant UI as React dashboard
    participant API as FastAPI
    participant Identity as Firebase Admin
    participant GH as GitHub adapter/client
    participant Core as Shared analysis service
    participant DB as Firestore

    Developer->>UI: Choose repository and analysis
    UI->>API: Request with Firebase ID token and in-memory GitHub token
    API->>Identity: Verify ID token and revocation status
    Identity-->>API: Verified identity (UID)
    API->>GH: Read bounded GitHub data
    GH-->>Core: Provider-neutral records
    Core-->>API: Structured report with evidence and limitations
    API-->>UI: Analysis result
    opt User explicitly saves report
        UI->>API: Save report
        API->>DB: Store below verified UID
    end
```

The local MCP route follows the same core-service path, but communicates with the MCP client over stdio and uses a locally configured GitHub token. It does not pass through dashboard authentication or Firestore.

## Technology Stack

| Area | Technologies |
|---|---|
| Analysis and API | Python 3.11+, FastAPI, Pydantic contracts, HTTPX |
| MCP | FastMCP, Model Context Protocol stdio transport |
| Frontend | React 19, Vite 7, Firebase modular Web SDK |
| Provider integrations | GitHub REST API, Firebase Admin SDK (optional backend extra) |
| Persistence and limits | Cloud Firestore, Redis (redis.asyncio) |
| Tests | Pytest, Vitest, Testing Library |
| Hosting endpoints | Vercel frontend, Render API (deployed URLs are listed above) |

## Security and Privacy

- **Dashboard identity:** Firebase Authentication signs users in. Protected FastAPI routes verify Firebase ID tokens server-side, including revocation checks. The backend derives ownership only from verified claims and scopes Firestore operations under that UID.
- **GitHub dashboard access:** Firebase's GitHub provider requests read:user. The current dashboard connection supports public repositories only; it does not request the broader repo scope. The ephemeral OAuth access token stays in React memory and is sent in protected HTTPS request bodies; it is not written to browser storage or Firestore.
- **Local MCP credentials:** The local MCP server reads GITHUB_TOKEN from its process environment or ignored backend/.env when a tool is invoked. Use a fine-grained token with only required repository read permissions. Never put it in client configuration, frontend variables, source control, or chat. MCP access is limited to what that token can read.
- **Read-only behavior:** Dashboard and MCP GitHub integrations use read-only operations. No issue creation, PR comment/approval/merge, workflow trigger, or repository modification tool is exposed.
- **Rate limiting:** Dashboard limits use Redis-backed shared counters. Current limits include 60 requests/minute per dashboard client IP; per verified UID, analysis is capped at 5/minute and 30/hour with at most 2 concurrent analyses. Analysis leases last 180 seconds and renew every 30 seconds while the request is active. Other account, repository, report-read, and report-write limits are documented in PROJECT_STATUS.md and the API source. If Redis is unavailable, protected dashboard requests fail closed with 503; /health remains independent.
- **HTTP headers:** Vercel configures baseline browser security headers and HSTS for the configured production hostname. FastAPI applies baseline headers and conditional HSTS to HTTPS production requests. The frontend CSP is **Report-Only**, not enforced; see [security header details](docs/security-headers.md).
- **Secret handling:** .env and credential files are ignored. Examples contain variable names and safe blank placeholders. Pattern-based redaction and schema checks reduce accidental disclosure but cannot guarantee detection of every custom secret.
- **Production verification limits:** Automated tests use mocks for provider boundaries. The project records a user-reported live dashboard flow (Firebase GitHub sign-in, public repository listing and analysis, and report save/history); that sequence has not been independently replayed from this README task. No external MCP client connection or live Redis multi-instance integration test is recorded. This is not a claim of a complete independent security audit.

## Getting Started

### Prerequisites

- Python 3.11 or newer.
- Node.js 20.19 or newer and npm.
- Git.
- For dashboard use: a Firebase project configured as described in [dashboard authentication](docs/dashboard-authentication.md), plus the required backend runtime configuration.
- For local MCP analysis: a GitHub fine-grained personal access token with only the read permissions required by the selected tools.

### Clone and install

~~~powershell
git clone https://github.com/shreyes27/Gitnexus.git
cd Gitnexus

# Backend (PowerShell)
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
cd ..

# Frontend
cd frontend
npm install
~~~

Firebase Admin is an optional backend extra. For local Firebase-backed dashboard development, install it with python -m pip install -e ".[dev,firebase]" from backend and configure ADC/IAM; see [Firebase integration](docs/firebase-integration.md). Do not download or commit service-account keys when ADC/workload identity is appropriate.

## Environment Configuration

Copy the safe examples, then set values locally. Never commit .env files.

### Frontend (frontend/.env)

~~~dotenv
VITE_FIREBASE_API_KEY=
VITE_FIREBASE_AUTH_DOMAIN=
VITE_FIREBASE_PROJECT_ID=
VITE_FIREBASE_APP_ID=
VITE_GITNEXUS_API_URL=http://127.0.0.1:8000
~~~

The first four values are Firebase Web app configuration. For production, VITE_GITNEXUS_API_URL must be explicitly configured as an HTTPS URL; the deployed API is https://gitnexus-api.onrender.com.

### Backend local environment (backend/.env or process environment)

~~~dotenv
FIREBASE_PROJECT_ID=
GOOGLE_APPLICATION_CREDENTIALS=
GITNEXUS_CORS_ORIGINS=http://127.0.0.1:5173
GITNEXUS_ENV=development
GITNEXUS_LOG_LEVEL=INFO
REDIS_URL=
GITHUB_TOKEN=
~~~

FIREBASE_PROJECT_ID is needed for Firebase Admin operations. Prefer Google Application Default Credentials for local development; if GOOGLE_APPLICATION_CREDENTIALS is used, keep that file outside the checkout. REDIS_URL is required for protected dashboard routes to pass their fail-closed distributed limiter checks. GITHUB_TOKEN is for local MCP process calls; dashboard GitHub access uses the ephemeral Firebase GitHub OAuth token instead. Keep every secret-bearing value out of Git and all client configuration. See [.env.example](.env.example), [frontend environment example](frontend/.env.example), and [Firebase setup](docs/firebase-integration.md).

## Running Locally

### Start the FastAPI backend

From backend:

~~~powershell
.\.venv\Scripts\python.exe -m uvicorn gitnexus.api.app:app --reload --host 127.0.0.1 --port 8000
~~~

Check http://127.0.0.1:8000/health. The health route reports API process availability and does not check Redis or Firebase readiness.

### Start the React dashboard

From frontend:

~~~powershell
npm run dev
~~~

Open http://127.0.0.1:5173. Dashboard authentication and Firestore-backed reports require the manual Firebase setup and runtime dependencies described above.

### Start the local MCP server

From backend after installing the Python dependencies:

~~~powershell
.\.venv\Scripts\python.exe -m gitnexus.mcp.server
~~~

This is a **local stdio** server; it is not a hosted HTTP MCP endpoint. The configured MCP client starts the process, so a plain terminal run waits for MCP protocol input. Add the command and arguments to the client's local MCP configuration as in the [MCP setup guide](docs/mcp-server.md). The server reads GITHUB_TOKEN from the backend process environment or ignored backend/.env when tools are invoked. Firebase and Redis are not required by this MCP process.

## Testing

Run from backend:

~~~powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pip check
~~~

Run from frontend:

~~~powershell
npm test -- --run
npm run build
npm audit --omit=dev
~~~

The test suites use mocked Firebase/GitHub/Redis boundaries where appropriate and do not, by themselves, verify live provider credentials, a production Redis cluster, hosted headers, or an external MCP client's connection. For recorded counts and dated runs, consult [PROJECT_STATUS.md](PROJECT_STATUS.md); counts are not presented here as a fresh execution result.

## Deployment

- **Frontend:** [https://gitnexus-delta.vercel.app/](https://gitnexus-delta.vercel.app/) — React/Vite application hosted on Vercel. frontend/vercel.json defines response headers and CSP Report-Only. Configure the frontend project root/build settings and environment variables in Vercel; do not place backend secrets in Vite variables.
- **Backend:** [https://gitnexus-api.onrender.com](https://gitnexus-api.onrender.com) — FastAPI API hosted on Render. Health endpoint: [https://gitnexus-api.onrender.com/health](https://gitnexus-api.onrender.com/health). Configure runtime environment variables and a managed Redis-compatible service for the fail-closed rate limiter.
- **Firebase:** Firebase Authentication and Firestore are external services used by the dashboard. Configure the provider, authorized domains, IAM, and ADC/workload identity according to [dashboard authentication](docs/dashboard-authentication.md) and [Firebase integration](docs/firebase-integration.md).
- **MCP:** The MCP server is run by a local client over stdio. This repository does not provide a remotely hosted MCP transport or deployment gateway.

No Render deployment manifest is present in the repository. Verify the live hosting configuration and environment directly in the hosting consoles; this README does not claim a reproducible deployment from checked-in infrastructure-as-code.

## Known Limitations

- Dashboard repository discovery is limited to public repositories through the current read:user Firebase GitHub OAuth flow. Local MCP access is controlled separately by the permissions on its configured GitHub token.
- Analysis is bounded by each service's page, item, diff, log, sampling, and time limits. Incomplete results should be interpreted alongside their truncation and limitation fields.
- Similarity, impact grouping, CI explanations, PR checks, and repository maintenance indicators are deterministic heuristics, not proof of duplication, runtime impact, root cause, security vulnerability, or repository quality.
- Contribution analysis uses returned default-branch commit history and available GitHub identities; it does not measure effort or productivity.
- Firebase report retention is not automatic. Users can delete individual reports; no scheduled expiry, saved-repository deletion, or account-wide deletion is implemented. Reports may contain repository evidence, including contributor names/emails.
- Secret redaction is pattern-based and cannot detect every arbitrary secret format.
- CSP is Report-Only. External MCP client connection and real multi-instance Redis integration are not independently verified in the project evidence cited here.

## Project Status

- Layers 0–10 are recorded as **VERIFIED** in [PROJECT_STATUS.md](PROJECT_STATUS.md).
- Layer 11 (web dashboard and authentication) is recorded as **VERIFIED** following an independent acceptance audit. The Firebase/GitHub OAuth, public repository listing and analysis, and saved-report history flow was reported by the user as completed live; the repository does not retain independent traces of that manual session.
- Layer 12 (end-to-end testing, security, and deployment) is **NOT STARTED**. The deployed URLs above are provided, but a full production-readiness/deployment acceptance is not claimed.
- Recent rate-limit and security-header checkpoints have automated coverage, while live Redis sharing across instances and deployed header/proxy behavior remain unverified. See PROJECT_STATUS.md for dated evidence and exact results.

## Future Roadmap

The next authorized roadmap layer is Layer 12: end-to-end validation, production security review, and deployment verification. It has not started. No later-layer feature is implied by this README.

## Contributing

Issues and pull requests are welcome. Before proposing changes:

1. Read [AGENTS.md](AGENTS.md) and the [architecture](docs/architecture.md) and [security contracts](docs/contracts-and-security.md).
2. Keep analyzer logic in the provider-neutral core and provider calls in integration adapters.
3. Add focused mocked tests and preserve truncation, evidence, and safe error behavior.
4. Run the backend and frontend checks listed in [Testing](#testing), and include actual command results with a pull request.
5. Never include tokens, .env files, Firebase credentials, or private repository content.

## License

No LICENSE file is currently present in the repository. The project does not declare an open-source license; reuse and redistribution permissions have not been granted by a repository license.
