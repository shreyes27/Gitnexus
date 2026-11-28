import { beforeEach, describe, expect, it, vi } from "vitest";
import { dashboardRequest, safeAPIErrorMessage } from "./api.js";

describe("dashboard API error boundary", () => {
  beforeEach(() => vi.restoreAllMocks());

  it("maps provider errors to safe messages without exposing response fields", async () => {
    const secret = "gho_synthetic_secret_value";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false,
      json: async () => ({ detail: { category: "permission_denied", access_token: secret } }),
    }));

    let thrown;
    try {
      await dashboardRequest("/api/dashboard/repositories", "firebase-id", { github_access_token: secret });
    } catch (error) {
      thrown = error;
    }
    expect(thrown.category).toBe("permission_denied");
    expect(safeAPIErrorMessage(thrown)).toMatch(/not authorized/i);
    expect(safeAPIErrorMessage(thrown)).not.toContain(secret);
  });

  it("distinguishes rejected Firebase sessions from expired GitHub authorization", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: false, json: async () => ({ detail: { category: "invalid_token" } }) })
      .mockResolvedValueOnce({ ok: false, json: async () => ({ detail: { category: "github_authorization_failed" } }) }));

    const firebaseError = await dashboardRequest("/api/dashboard/session", "firebase-id", null, "GET").catch((error) => error);
    const githubError = await dashboardRequest("/api/dashboard/github/account", "firebase-id", { github_access_token: "synthetic-token" }).catch((error) => error);

    expect(firebaseError.category).toBe("invalid_token");
    expect(githubError.category).toBe("github_authorization_failed");
    expect(safeAPIErrorMessage(firebaseError)).toMatch(/Firebase session/i);
    expect(safeAPIErrorMessage(githubError)).toMatch(/GitHub authorization/i);
  });

  it("sends the Firebase ID token as the bearer and the GitHub OAuth token only in the request body", async () => {
    const githubToken = "synthetic-github-access-token";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ login: "octocat" }) }));

    await dashboardRequest("/api/dashboard/github/account", "synthetic-firebase-id-token", { github_access_token: githubToken });

    const [url, options] = fetch.mock.calls[0];
    expect(url).toContain("/api/dashboard/github/account");
    expect(options.headers.Authorization).toBe("Bearer synthetic-firebase-id-token");
    expect(JSON.parse(options.body)).toEqual({ github_access_token: githubToken });
    expect(options.headers.Authorization).not.toContain(githubToken);
  });
});
