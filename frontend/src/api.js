const API_BASE = (import.meta.env.VITE_GITNEXUS_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

const ERROR_MESSAGES = {
  unauthenticated: "Your session could not be verified. Sign in again.",
  invalid_token: "Your Firebase session could not be verified. Reconnect to refresh your sign-in.",
  github_authorization_failed: "Your GitHub authorization expired or was revoked. Reconnect GitHub to continue.",
  auth_service_unavailable: "Authentication is temporarily unavailable.",
  dependency_unavailable: "Firebase authentication services are unavailable. Try again later.",
  initialization_failed: "Firebase Admin credentials could not be initialized. Contact the administrator.",
  project_mismatch: "The frontend and backend Firebase projects do not match. Check the Firebase configuration.",
  invalid_configuration: "The backend authentication service is not configured.",
  permission_denied: "The connected GitHub account or repository is not authorized.",
  not_found: "The requested repository or saved report was not found.",
  rate_limited: "GitHub rate limit reached. Wait before trying again.",
  timeout: "The provider request timed out. Try again later.",
  invalid_input: "Check the selected repository and analysis options.",
  provider_error: "The requested provider operation could not be completed.",
  service_unavailable: "The data service is temporarily unavailable.",
  size_limit: "The report exceeds the allowed storage limit.",
  sensitive_data: "This report contains data that cannot be saved.",
};

export class DashboardAPIError extends Error {
  constructor(category) {
    super(ERROR_MESSAGES[category] || ERROR_MESSAGES.provider_error);
    this.category = ERROR_MESSAGES[category] ? category : "provider_error";
  }
}

export async function dashboardRequest(path, idToken, body, method = "POST") {
  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${idToken}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new DashboardAPIError("provider_error");
  }
  if (!response.ok) {
    throw new DashboardAPIError(payload?.detail?.category);
  }
  return payload;
}

export function safeAPIErrorMessage(error) {
  return error instanceof DashboardAPIError
    ? error.message
    : "The request could not be completed. Try again.";
}
