# Dashboard authentication and manual setup (Layer 11)

Layer 11 implements Firebase Web Auth and protected backend code. The user reports completing a live manual flow: Firebase GitHub sign-in, linked GitHub account validation, public repository discovery, a live `repo_health_check` for `shreyes27/ai-codebase-onboarder`, and explicit report save followed by its appearance in saved reports/history. These results are user-observed evidence and were not independently replayed or retained as request logs in this repository. No Firebase resources are created by GitNexus.

## Flow and security boundary

1. The browser signs in or links a Firebase account using Firebase Authentication's GitHub provider.
2. Firebase Auth persistence uses the Firebase Web SDK's IndexedDB local persistence so the Firebase-managed sign-in survives a page refresh. This is distinct from the GitHub OAuth access token: that token stays in React memory only and is sent in a protected JSON request body to the backend; it is not written to IndexedDB, local/session storage, a URL, browser logs, or Firestore. A page refresh therefore requires reconnecting GitHub. If Firebase persistence initialization fails, auth observation fails with a generic safe status instead of exposing SDK details.
3. Each dashboard API request includes the Firebase ID token in `Authorization: Bearer …`. FastAPI verifies it through Layer 9's Firebase Admin verifier, including revocation checking, and obtains the UID only from verified claims.
4. Before a GitHub operation, the backend checks that GitHub's numeric account ID matches the `github.com` provider UID linked to that verified Firebase user. A caller-supplied UID is never used for ownership.
5. GitHub requests use the existing read-only `GitHubClient`. `read:user` supports public repository access only. Private repositories, organization/collaborator listings, and all write operations are out of scope. The token is request-scoped, never saved, and the client is closed after each operation.
6. Saved repository metadata and explicitly saved reports use Layer 9's `FirestoreRepository`, nested beneath the verified Firebase UID. Firestore Admin calls bypass Firestore Security Rules; IAM and this server-side UID boundary provide authorization.

The OAuth token is necessarily present in browser memory and in the HTTPS request body while in transit to the backend. Local development defaults to loopback HTTP; use HTTPS for any non-local environment. Pattern-based error handling is not a universal detector for arbitrary custom secrets.

## Manual Firebase and GitHub setup

Use an existing Firebase project you control, or create one manually in the [Firebase Console](https://console.firebase.google.com/). Do not create resources through this application.

### Firebase Console

1. In **Project settings → General**, register a Web app and copy its web configuration. The Firebase web API key and app identifiers are public client configuration, not Admin credentials; do not place service-account credentials in Vite variables.
2. Under **Authentication → Sign-in method**, enable **GitHub**. Create a GitHub OAuth App at [GitHub Developer settings](https://github.com/settings/developers) if you do not already have one.
3. In the Firebase GitHub provider configuration, enter the OAuth App's Client ID and Client secret. Firebase displays an OAuth callback URL, normally `https://<your-auth-domain>/__/auth/handler`; copy the exact value shown by Firebase.
4. In the GitHub OAuth App, set its Authorization callback URL to that exact Firebase callback. Set its homepage URL to `http://127.0.0.1:5173` for local use. Do not place the Client secret in frontend configuration.
5. In **Authentication → Settings → Authorized domains**, authorize the hostnames used by the local frontend: `127.0.0.1` and, if you use it, `localhost`. The Firebase `authDomain` must match the registered Firebase configuration.
6. Create the default Firestore database in **Native mode**, **Production mode**. Choose the region deliberately based on expected users/backend location and data residency. Do not add permissive client rules. The Admin SDK bypasses rules regardless.

The Firebase GitHub provider credential is configured only in Firebase Console. The application explicitly requests `read:user`; it does not request the GitHub `repo` scope. The implementation intentionally supports public repositories only.

### Local environment

Copy `frontend/.env.example` to `frontend/.env` and fill these variables from the Firebase Web app settings:

```dotenv
VITE_FIREBASE_API_KEY=
VITE_FIREBASE_AUTH_DOMAIN=
VITE_FIREBASE_PROJECT_ID=
VITE_FIREBASE_APP_ID=
VITE_GITNEXUS_API_URL=http://127.0.0.1:8000
```

In ignored `backend/.env`, configure the real project ID and allowed local origin:

```dotenv
FIREBASE_PROJECT_ID=
GITNEXUS_CORS_ORIGINS=http://127.0.0.1:5173
```

The backend does not need a GitHub PAT for the dashboard OAuth flow. `GITHUB_TOKEN`, if present for the independent MCP server, is not read by the dashboard routes and must never be copied into frontend settings. Restart Vite after changing `frontend/.env` and restart FastAPI after changing backend environment values.

After local configuration, start the backend from `E:\GitNexus\backend`:

```powershell
.\.venv\Scripts\python.exe -m uvicorn gitnexus.api.app:app --host 127.0.0.1 --port 8000
```

Then start Vite from `E:\GitNexus\frontend` with `npm run dev`. Open the displayed local origin, sign in using the Firebase GitHub provider, and verify that the UI shows the linked account and only public repositories. Select a repository, run one analysis, then explicitly save a report and confirm it appears in that account's history. A successful report view and history read are expected; no token value should appear in the UI. Stop before any live verification until the user confirms setup and authorizes it.

### Backend credentials and IAM

For local development, prefer Google Application Default Credentials (ADC): run `gcloud auth application-default login` as the local developer identity. Keep ADC outside this checkout and leave `GOOGLE_APPLICATION_CREDENTIALS` unset. Do not download a service-account JSON key for this local setup. A hosted runtime should use an attached service account or workload identity; hosting/deployment is outside Layer 11.

Grant only the permissions needed by the existing Layer 9 operations. Prefer a custom role with:

- Firestore: `datastore.databases.get`, `datastore.databases.getMetadata`, `datastore.entities.get`, `datastore.entities.list`, `datastore.entities.create`, `datastore.entities.update`, and `resourcemanager.projects.get`.
- Firebase Auth revocation/user lookup: `firebaseauth.users.get` and required `resourcemanager.projects.get`.

The predefined `roles/datastore.user` includes entity deletion, which is now required by per-report deletion and also grants broader access than this application needs. Add `datastore.entities.delete` to the narrower custom Firestore role when enabling that operation. `roles/firebaseauth.viewer` permits additional Auth/config metadata reads; use narrower custom roles when supported. Do not grant Owner, Editor, Firebase Admin, service-agent roles, or service-account-key creation for routine local use. No Firebase security rules can authorize Admin SDK calls.

Verify ignore behavior without creating a credential file:

```powershell
git check-ignore -v frontend/.env backend/.env backend/firebase-service-account.json
```

`.env.example` files contain names and blank safe placeholders only. If organizational policy requires a credential file instead of ADC, store it outside `E:\GitNexus`, protect it with local OS permissions, and set `GOOGLE_APPLICATION_CREDENTIALS` to that external path. Do not paste its content or path into public logs.

## API and data behavior

- Protected paths are under `/api/dashboard`; public `/health` remains unchanged.
- The app checks account linkage for each GitHub-backed request and creates/closes a fresh shared GitHub client per invocation.
- Public repository listing is bounded to five pages of at most 100 entries. Results disclose pagination truncation.
- Analysis requests use existing typed core contracts and GitHub adapters. Responses preserve each analyzer's warnings, evidence, heuristic labels, and truncation fields.
- Firestore report save is explicit, contract-validated, secret-scanned, and bounded by Layer 9 to 512 KiB. History returns bounded metadata; opening or deleting an item uses the verified UID-scoped Firestore repository.
- Repeated equivalent report results use a deterministic persisted identity and return `already_saved` rather than adding a second report. The identity hashes normalized report content, excluding the generated health-analysis `analyzed_at` field.
- Each saved report has a Delete action with confirmation. The backend validates and deletes only beneath the verified user's path. Deletion failure leaves the item in history and reports a safe error.
- Saved reports can contain repository evidence, including author names/emails in contribution results. Automatic expiration, scheduled cleanup, saved-repository deletion, and account-wide deletion are not implemented; the proposed 90-day policy is not enforced. Do not rely on a retention guarantee.
- Request bodies are capped at 1 MiB. Firebase ID-token verification failures return `401 invalid_token`; a GitHub OAuth token rejected by GitHub returns `401 github_authorization_failed`. The frontend presents these separately. Provider, input, permission, and size errors use their own safe categories; response details and secrets are not echoed.

## Verification status and limitations

Automated tests use mocked Firebase/GitHub dependencies and do not make live requests. The user-reported manual flow above demonstrates successful use of the configured Firebase GitHub provider, protected dashboard calls, public GitHub API access, and Firestore report save/history in that session. The flow has not been independently reproduced; no live request logs or response captures are retained in the repository. A separate local configuration check confirmed that `FIREBASE_PROJECT_ID` loads and Google ADC is discoverable without displaying credential values; this does not independently establish IAM scope or credential validity. The live flow does not exercise invalid, expired, or revoked tokens. Do not send secrets in chat.
