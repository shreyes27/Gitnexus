# Local development

This guide runs each component separately. It requires Python 3.11 or later and Node.js 20.19 or later. Backend health checks and mocked tests do not require credentials; MCP analysis calls require a locally configured read-only GitHub token.

## Backend and tests

From the `backend` directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m uvicorn gitnexus.api.app:app --reload --host 127.0.0.1 --port 8000
```

The health endpoint is `http://127.0.0.1:8000/health`; it should return `{"status":"ok","service":"gitnexus-api"}`. Stop the server with Ctrl+C.

## MCP server

From the `backend` directory after installing the project dependencies:

```powershell
python -m gitnexus.mcp.server
```

This starts the local stdio MCP server, which exposes the six existing analysis services. It requires `GITHUB_TOKEN` in the process environment or ignored `backend/.env` when a tool is invoked; Firebase configuration is not required. MCP tool names, parameters, Claude Desktop configuration, and security limitations are documented in [mcp-server.md](mcp-server.md). The mocked smoke test launches the server entry point and checks tool registration without making GitHub requests.

## Frontend

From the `frontend` directory:

```powershell
npm install
npm run dev
```

Copy `frontend/.env.example` to `frontend/.env`, fill the Firebase web app values only after the manual setup checkpoint in [dashboard-authentication.md](dashboard-authentication.md), and set `VITE_GITNEXUS_API_URL=http://127.0.0.1:8000`. Start the backend separately and set its `GITNEXUS_CORS_ORIGINS` to the frontend origin if using a different local URL. Open `http://127.0.0.1:5173`. Without Firebase values, the app presents a setup-required state and does not make authenticated requests.

From `frontend`, run `npm test` for the mocked UI/API tests and `npm run build` for the production bundle. The GitHub OAuth access token is held in memory; a page refresh requires reconnecting GitHub. This local setup uses loopback HTTP for the backend URL. Use HTTPS for any non-local environment before sending OAuth credentials.

## Shared configuration

The backend loads an optional local `.env` file without overriding values already present in the process environment. Runtime settings use the `GITNEXUS_` prefix:

- `GITNEXUS_ENV` accepts `development`, `test`, or `production`; default: `development`.
- `GITNEXUS_LOG_LEVEL` accepts standard Python log levels; default: `INFO`.

These settings are non-secret. Put local overrides in an ignored `.env` file or environment variables. Put `GITHUB_TOKEN` only in a local backend environment or approved secret manager; never put it in frontend environment variables.
