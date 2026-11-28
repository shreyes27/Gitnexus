# Firebase and Firestore integration (Layer 9)

Layer 9 adds an optional, server-only Firebase Admin adapter. It does not start the Admin SDK during ordinary API imports, tests, or analysis calls. Firebase Admin is loaded only when `FirebaseAdminGateway.initialize()` or `verify_id_token()` is explicitly called. No Firebase resource has been created, configured, or contacted by this implementation.

## Architecture and boundaries

- Provider-neutral analysis contracts and services remain in `backend/src/gitnexus/core`; they do not import Firebase packages or persist data.
- `backend/src/gitnexus/integrations/firebase` owns Firebase Admin initialization, Firebase ID-token verification, Firestore access, and safe error translation.
- `FirebaseAdminGateway.verify_id_token()` calls the official Admin SDK with revocation checking enabled and returns a `VerifiedFirebaseIdentity`. Shape validation is only an input bound; the official SDK verifies signature, issuer, audience, expiry and subject. No JWT payload is decoded locally for authorization. Invalid, expired, revoked, disabled-user, and malformed tokens fail with safe categorized errors. The UID is taken only from SDK-verified claims. Token contents are never logged or echoed.
- Verification failures are logged only as the Firebase SDK exception class, nested cause class when present, and a fixed sanitized reason label (for example, `expired`, `issued_at_or_clock_skew`, `audience_mismatch`, or `certificate_fetch_or_network_failure`). Raw exception text, tokens, authorization headers, and credential contents are never logged. Expired/revoked/invalid tokens remain authentication failures; project mismatch and Admin/ADC/certificate service failures return configuration/service errors rather than an expired-session response.
- `VerifiedFirebaseIdentity` cannot be normally constructed by callers; its internal issuer capability is held by the Firebase verifier. `FirestoreRepository` accepts only that identity type and derives every user document path from its UID and Firebase project. It never accepts a standalone client-supplied UID as authorization evidence. Layer 11's protected dashboard routes verify bearer tokens through this adapter and pass the resulting identity into repository operations.
- Admin SDK credentials stay on the backend. Firebase Admin is an optional dependency extra, so GitHub analysis remains usable without it.

## Minimal data model

All records are nested under the Firebase UID returned from verified ID-token claims:

```text
users/{uid}
  schema_version: 1
  created_at: server timestamp

users/{uid}/repositories/{lowercase_owner__repository}
  owner: string
  repository: string
  updated_at: server timestamp

users/{uid}/analysis_reports/{report_id}
  report_id: string
  tool: one of the six core service names
  repository: "owner/name"
  created_at: server timestamp
  report: structured core report
```

The root user document contains no email, display name, or copied Firebase claims. Repository metadata contains no GitHub token, credential, or private-repository secret. Preferences are not written because no preference fields are defined by the existing contracts. Report snapshots are saved only by an explicit repository call, are limited to 512 KiB and bounded nesting/entry counts, must have the exact top-level fields of the selected core report contract, and are rejected when they contain credential-like field names or recognized GitHub/Firebase/AWS token, JWT, bearer, PEM, or credential-assignment patterns. Sensitive-key checks recurse through mappings and arrays and normalize camelCase and punctuation. A report can include repository evidence and, for `contribution_analyzer`, author names/emails returned by GitHub. Save only reports the user is authorized to retain. Secret detection is pattern-based and cannot guarantee discovery of every secret.

### Retention and deletion

Users can delete an individual saved analysis report through the authenticated dashboard. The backend derives the Firestore path from the verified Firebase UID and validates the stored record before deleting it. This does not delete saved repository metadata or the user's root document. The previously proposed 90-day retention is not enforced: there is no TTL, scheduled cleanup, automatic expiry, or account-wide deletion mechanism. Stored data otherwise persists until an authorized user deletes a report or an operator removes it.

New report IDs are deterministic SHA-256 identities of the normalized report content, excluding the generated `analyzed_at` timestamp. Re-saving the same analysis result returns the existing record with `already_saved: true`; a changed result has a different identity and can be retained separately. Existing reports are preserved.

## Configuration

The Firebase extra is declared separately from normal backend dependencies:

```powershell
python -m pip install -e ".[dev,firebase]"
```

Environment variables (also listed blank in root `.env.example`):

| Variable | Required | Purpose |
|---|---|---|
| `FIREBASE_PROJECT_ID` | When Firebase is explicitly initialized | The real Firebase/Google Cloud project ID. It is validated and never invented by the application. |
| `GOOGLE_APPLICATION_CREDENTIALS` | Optional | Standard ADC credential-configuration path. Prefer leaving this blank locally and using `gcloud` ADC; if set, it must point to a file outside the checkout. |

The backend follows the shared configuration convention and loads `.env` without overriding process environment values. Missing/invalid project configuration, missing optional SDK, credential failures, or app/project mismatches produce safe categorized errors. The project ID is not a secret; credential file contents and path details are never logged or returned. Configured credential files are resolved and rejected if they are inside the project checkout. Firestore uses the SDK's default database selection; no database ID is invented or configured in code.

## Firestore permissions and security

The app needs Firestore Native mode, which is the Firebase-compatible Firestore API. Configure **Production mode** so untrusted mobile/web clients have no read/write access. The backend uses server credentials; Firestore Security Rules do not authorize Admin/server-library calls. Grant IAM to the specific developer identity for local testing or the attached workload service account in a hosted environment. `roles/datastore.user` includes the `datastore.entities.delete` permission now used by per-report deletion, and also includes broader access than the application needs. Prefer a custom role containing only the required database/project metadata reads, entity get/list/create/update, and entity delete permissions. Because revocation checking calls Firebase Authentication to check a user's state, the identity needs read-only `firebaseauth.users.get`; **Firebase Authentication Viewer (`roles/firebaseauth.viewer`) also grants config and client metadata reads**, so a custom role containing `firebaseauth.users.get` and required `resourcemanager.projects.get` is narrower where supported. Do not grant Owner, Editor, Firebase Admin, service-agent roles, or service-account key creation for routine runtime access. The Admin SDK bypasses Firestore rules, so IAM and verified UID-derived paths are the security boundary.

Never commit service-account JSON, private keys, local `.env`, or ADC files. The existing root `.gitignore` excludes `.env` files, PEM/key files, service-account filenames, and Firebase Admin SDK credential filenames. Keep any credential configuration outside `E:\GitNexus`; prefer ADC or workload identity over long-lived service-account keys.

## Local setup checkpoint (manual; not performed by this layer)

1. Open the [Firebase Console](https://console.firebase.google.com/) and create or select the Firebase project you own. Record its real project ID from Project settings; do not send credentials to chat.
2. In **Build → Firestore Database**, create the default database using **Standard edition / Native mode** and **Production mode**. Choose a region or multi-region close to both your expected users and backend, subject to your data-residency needs. Firestore database location cannot be changed after creation; check the project's default-resource location before choosing.
3. Layer 9 did not enable GitHub sign-in or register a dashboard web app. Layer 11 adds the frontend flow; follow [dashboard-authentication.md](dashboard-authentication.md) for setup details and the user-reported manual verification evidence. The successful flow is not independently reproduced, and no live request logs are retained in this repository.
4. For local credentials, install/initialize the Google Cloud CLI if needed and run `gcloud auth application-default login`. Prefer the narrower custom IAM roles described above. If project policy requires predefined roles, `roles/datastore.user` includes the entity-delete permission used by per-report deletion, while `roles/firebaseauth.viewer` allows additional Auth/config/client metadata reads. ADC is stored in the user's Google Cloud configuration outside this checkout. In production, attach a dedicated service account or workload identity to the runtime and grant the same minimum IAM permissions; do not download a key unless organizational policy requires it.
5. Set `FIREBASE_PROJECT_ID` to the actual project ID in the ignored `backend/.env` or process environment. Leave `GOOGLE_APPLICATION_CREDENTIALS` blank when using local ADC. If your organization requires a service-account or federation credential file, store it outside the checkout and set `GOOGLE_APPLICATION_CREDENTIALS` to that local path.
6. Confirm the ignore rules with `git check-ignore -v backend/.env backend/firebase-service-account.json`. The service-account path is only a check; do not create or commit such a file. The ADC file should remain in the user's external Google Cloud configuration directory.
7. Install the optional dependency only when you are ready to run the backend Firebase checkpoint: `python -m pip install -e ".[dev,firebase]"`. Do not paste tokens, credential JSON, or private keys into chat.

The next manual verification, after the user confirms setup, is a read-only initialization check followed by a scoped temporary Firestore write/read/delete under a test UID and a Firebase ID-token verification check. That real-provider check has not been run. No Firebase resources are created automatically by GitNexus.

## Tests and limitations

Unit tests inject fake Firebase Admin/Auth/Firestore modules and fake document/query references. They cover missing/invalid configuration, lazy and idempotent initialization, project mismatches, invalid/expired/revoked token failures and revocation checks, identity issuance, per-UID/project isolation, repository/report reads, writes and report deletion, duplicate report identity, missing and malformed documents, nested credential checks, report size and contract validation, permission/network failures, and secret-safe errors. They make no live Firebase request and do not require the optional SDK.

The Layer 9 integration has no deployed Firestore rules, migration, report expiration, scheduled cleanup, saved-repository deletion, or account-wide deletion operation. Per-report deletion is available through the Layer 11 dashboard route and remains scoped to the verified identity. The user reports successful dashboard authentication and report persistence/history in a configured environment; local ADC discovery was also confirmed without displaying credential values. These observations do not independently verify IAM configuration or revoked-token rejection.

## Official references

- [Firebase Admin SDK setup](https://firebase.google.com/docs/admin/setup)
- [Firebase Admin ID-token verification](https://firebase.google.com/docs/auth/admin/verify-id-tokens)
- [Cloud Firestore Standard quickstart and production mode](https://firebase.google.com/docs/firestore/quickstart)
- [Firestore Native mode locations](https://firebase.google.com/docs/firestore/pipelines/locations)
- [Firestore IAM roles](https://cloud.google.com/iam/docs/roles-permissions/firestore)
- [Firebase Authentication IAM roles](https://cloud.google.com/iam/docs/roles-permissions/firebaseauth)
- [Application Default Credentials](https://cloud.google.com/docs/authentication/application-default-credentials)
