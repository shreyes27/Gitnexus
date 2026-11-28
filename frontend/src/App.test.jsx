import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const authMocks = vi.hoisted(() => ({
  configured: true,
  observer: null,
  observerError: null,
  connect: vi.fn(),
  disconnect: vi.fn(),
  api: vi.fn(),
  safeAuthErrorCode: vi.fn(() => "authentication_failed"),
}));

vi.mock("./firebase.js", () => ({
  get firebaseConfigured() { return authMocks.configured; },
  connectGitHub: authMocks.connect,
  disconnect: authMocks.disconnect,
  observeAuth: (listener, onError) => { authMocks.observer = listener; authMocks.observerError = onError; return () => {}; },
  safeAuthErrorCode: authMocks.safeAuthErrorCode,
}));

vi.mock("./api.js", () => ({
  dashboardRequest: authMocks.api,
  safeAPIErrorMessage: (error) => error?.message || "safe error",
}));

import App from "./App.jsx";

async function completeGitHubLogin(user, token = "gho_test-session-token") {
  const existingApi = authMocks.api.getMockImplementation();
  authMocks.connect.mockResolvedValue({ user, accessToken: token });
  authMocks.api.mockImplementation(async (path, ...args) => {
    if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
    if (path.endsWith("/repositories")) {
      return { repositories: [{ owner: "octocat", repository: "sample", full_name: "octocat/sample" }], truncated: false };
    }
    return existingApi ? existingApi(path, ...args) : { repositories: [], reports: [] };
  });
  fireEvent.click(await screen.findByRole("button", { name: /continue with github|reconnect github/i }));
  return screen.findByRole("heading", { name: /good to see you/i });
}

async function chooseRepository(fullName) {
  fireEvent.click(screen.getByRole("button", { name: /choose repository/i }));
  fireEvent.click(screen.getByRole("option", { name: fullName }));
}

function openSavedReportsNavigation() {
  fireEvent.click(within(screen.getByLabelText("Repository and report counts")).getByRole("button", { name: /saved reports/i }));
}

describe("dashboard authentication and route protection", () => {
  beforeEach(() => {
    cleanup();
    authMocks.configured = true;
    authMocks.observer = null;
    authMocks.observerError = null;
    authMocks.connect.mockReset();
    authMocks.disconnect.mockReset();
    authMocks.api.mockReset();
    authMocks.safeAuthErrorCode.mockReset().mockReturnValue("authentication_failed");
    window.history.replaceState({}, "", "/#/overview");
  });

  it("shows setup instructions without pretending Firebase is connected", () => {
    authMocks.configured = false;
    render(<App />);
    expect(screen.getByRole("status").textContent).toContain("Firebase setup required");
    expect(screen.queryByRole("button", { name: /continue with github/i })).toBeNull();
    expect(screen.queryByRole("heading", { name: /good to see you/i })).toBeNull();
    expect(document.querySelector(".nexus-cat")).toBeNull();
    expect(screen.queryByText("Zzz")).toBeNull();
  });

  it("completes authenticated sign-in without rendering the removed mascot", async () => {
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    authMocks.observer(user);
    await completeGitHubLogin(user);
    expect(await screen.findByRole("heading", { name: /good to see you/i })).toBeTruthy();
    expect(document.querySelector(".nexus-cat")).toBeNull();
  });

  it("requires the in-memory GitHub credential before showing the dashboard", async () => {
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const signedInUser = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(signedInUser);
    expect(await screen.findByRole("button", { name: /reconnect github/i })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /good to see you/i })).toBeNull();
  });

  it("shows the saved-history loading state while its requests are pending", async () => {
    const pending = [];
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path.endsWith("/repositories")) return { repositories: [], truncated: false };
      return new Promise((resolve) => pending.push(resolve));
    });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await waitFor(() => expect(authMocks.api).toHaveBeenCalledTimes(2));
    await completeGitHubLogin(user);
    openSavedReportsNavigation();
    expect(screen.getByText("Loading saved reports")).toBeTruthy();
    for (const resolve of pending) resolve({ repositories: [], reports: [] });
  });

  it("shows an honest empty state when the signed-in user's report history is empty", async () => {
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [], truncated: false }
        : { repositories: [], reports: [] });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    openSavedReportsNavigation();
    expect(await screen.findByRole("heading", { name: /no saved reports yet/i })).toBeTruthy();
  });

  it("shows the live accessible repository count as plain navbar information", async () => {
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [{ owner: "octocat", repository: "sample", full_name: "octocat/sample" }], truncated: false }
        : { repositories: [{ owner: "octocat", repository: "sample" }], reports: [] });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);

    expect(document.querySelector(".repository-count-info")?.textContent).toBe("1 Accessible Repositories");
    expect(document.querySelector(".repository-count-info")?.parentElement?.className).toBe("topbar-right");
    expect(screen.queryByRole("button", { name: /accessible repositories/i })).toBeNull();
    expect(screen.queryByText(/private workspace/i)).toBeNull();
    expect(screen.getByLabelText("Repository and report counts").textContent).toContain("Saved repositories");
    expect(screen.getByLabelText("Repository and report counts").textContent).toContain("Saved reports");
    expect(document.querySelector(".stat-grid")).toBeNull();
    expect(screen.getAllByRole("button", { name: /account settings/i })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /analysis tools/i }));
    expect(screen.getAllByRole("button", { name: /account settings/i })).toHaveLength(1);
    expect(within(screen.getByRole("navigation", { name: "Main navigation" })).queryByRole("button", { name: /saved reports/i })).toBeNull();
  });

  it("places the MCP setup action immediately after the GitNexus heading in Account Settings", async () => {
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    fireEvent.click(screen.getByRole("button", { name: /account settings/i }));

    const breadcrumbs = document.querySelector(".title-action-topbar .breadcrumbs");
    const setupButton = document.querySelector(".title-action-topbar .title-action-mcp-button");
    expect(breadcrumbs?.textContent).toContain("GitNexus");
    expect(breadcrumbs?.nextElementSibling).toBe(setupButton);
    expect(setupButton?.textContent).toBe("Connect This MCP Locally");
  });

  it("shows the sign-in success notice as a five-second overlay and cleans up its timer", async () => {
    const setTimeoutSpy = vi.spyOn(window, "setTimeout");
    const clearTimeoutSpy = vi.spyOn(window, "clearTimeout");
    try {
      render(<App />);
      await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
      const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
      authMocks.observer(user);
      await completeGitHubLogin(user);

      const successNotice = screen.getByRole("status");
      expect(successNotice.className).toContain("success-overlay");
      const timeoutIndex = setTimeoutSpy.mock.calls.findIndex(([, delay]) => delay === 5000);
      expect(timeoutIndex).toBeGreaterThanOrEqual(0);
      const timeoutId = setTimeoutSpy.mock.results[timeoutIndex].value;
      const expire = setTimeoutSpy.mock.calls[timeoutIndex][0];
      act(() => expire());
      await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
      expect(clearTimeoutSpy).toHaveBeenCalledWith(timeoutId);
    } finally {
      setTimeoutSpy.mockRestore();
      clearTimeoutSpy.mockRestore();
    }
  });

  it("navigates from the saved repository and report statistics to their dashboard data", async () => {
    const saved = { report_id: "report-one", tool: "repo_health_check", repository: "octocat/sample", created_at: null };
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path === "/api/dashboard/repositories") return { repositories: [{ owner: "octocat", repository: "sample", full_name: "octocat/sample" }], truncated: false };
      if (path.endsWith("/repositories/saved")) return { repositories: [{ owner: "octocat", repository: "sample" }] };
      if (path.endsWith("/reports?limit=50")) return { reports: [saved] };
      return { repositories: [], reports: [] };
    });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    await waitFor(() => expect(screen.getByLabelText("Repository and report counts").textContent).toContain("Saved reports"));
    const stats = screen.getByLabelText("Repository and report counts").querySelectorAll("button");
    expect(stats).toHaveLength(2);

    fireEvent.click(stats[0]);
    await waitFor(() => expect(document.activeElement?.id).toBe("saved-repositories"));
    expect(screen.getByRole("heading", { name: /settings/i })).toBeTruthy();
    expect(within(document.getElementById("saved-repositories")).getByText("octocat/sample")).toBeTruthy();

    fireEvent.click(stats[1]);
    await waitFor(() => expect(document.activeElement?.id).toBe("saved-reports"));
    expect(screen.getByRole("heading", { name: /saved reports/i })).toBeTruthy();
    expect(screen.getByText("octocat/sample · Saved report")).toBeTruthy();
    const reportBreadcrumbs = document.querySelector(".title-action-topbar .breadcrumbs");
    const reportSetupButton = document.querySelector(".title-action-topbar .title-action-mcp-button");
    expect(reportBreadcrumbs?.textContent).toContain("GitNexus");
    expect(reportBreadcrumbs?.nextElementSibling).toBe(reportSetupButton);
    fireEvent.click(screen.getByRole("button", { name: "Connect This MCP Locally" }));
    fireEvent.click(screen.getByRole("button", { name: /back to dashboard/i }));
    expect(screen.getByRole("heading", { name: /saved reports/i })).toBeTruthy();
  });

  it("keeps all accessible repositories available in a five-row scrollable selector", async () => {
    const repositories = Array.from({ length: 8 }, (_, index) => ({
      owner: "octocat",
      repository: `sample-${index + 1}`,
      full_name: `octocat/sample-${index + 1}`,
    }));
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path === "/api/dashboard/repositories") return { repositories, truncated: false };
      return { repositories: [], reports: [] };
    });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    authMocks.connect.mockResolvedValue({ user, accessToken: "gho_test-session-token" });
    fireEvent.click(await screen.findByRole("button", { name: /continue with github|reconnect github/i }));
    await screen.findByRole("heading", { name: /good to see you/i });

    fireEvent.click(screen.getByRole("button", { name: /choose repository/i }));
    const listbox = screen.getByRole("listbox", { name: /available repositories/i });
    expect(within(listbox).getAllByRole("option")).toHaveLength(8);
    expect(listbox.className).toContain("repo-picker-options");
    expect(screen.queryByText(/connected · octocat/i)).toBeNull();
    expect(screen.queryByRole("heading", { name: /repository overview/i })).toBeNull();
  });

  it("shows verified MCP setup for Codex, Claude Desktop, and Cursor", async () => {
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);

    expect(screen.queryByRole("heading", { name: /connect gitnexus mcp to your ai coding assistant/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Connect This MCP Locally" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /good to see you/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect This MCP Locally" }));
    expect(screen.getByRole("heading", { name: /connect gitnexus mcp to your ai coding assistant/i })).toBeTruthy();
    expect(window.location.hash).toBe("#/mcp");
    expect(screen.getByText(/stdio transport only/i)).toBeTruthy();
    expect(screen.getByText(/Firebase is not used by this local MCP process/i)).toBeTruthy();
    expect(screen.getByText(/mcp_servers\.gitnexus/)).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: /claude desktop/i }));
    expect(screen.getByText(/claude_desktop_config\.json/)).toBeTruthy();
    expect(screen.queryByText(/mcp_servers\.gitnexus/)).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: /cursor/i }));
    expect(screen.getByText(/\.cursor\/mcp\.json/, { selector: "p" })).toBeTruthy();

    const toolReference = screen.getByText(/registered tools and input parameters/i);
    fireEvent.click(toolReference);
    for (const toolName of ["repo_health_check", "duplicate_issue_detector", "commit_impact_analyzer", "ci_failure_diagnoser", "pr_review_analyzer", "contribution_analyzer"]) {
      expect(screen.getByText(toolName)).toBeTruthy();
    }
  });

  it("keeps repository selection out of the analysis navbar and places MCP beside the breadcrumb", async () => {
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    expect(screen.queryByRole("listbox", { name: /available repositories/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /analysis tools/i }));

    const breadcrumb = document.querySelector(".breadcrumbs");
    const mcpButton = screen.getByRole("button", { name: "Connect This MCP Locally" });
    const title = document.querySelector(".page-title");
    const repositoryPicker = document.querySelector(".analysis-page-repo-picker");
    expect(title?.nextElementSibling).toBe(repositoryPicker);
    for (const toolName of ["Repository health", "Duplicate issues", "Commit impact", "CI failure diagnosis", "Pull request review", "Contribution activity"]) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(toolName, "i") }));
      expect(document.querySelector(".page-title")?.nextElementSibling).toBe(repositoryPicker);
      expect(repositoryPicker?.querySelector("button")?.getAttribute("aria-label")).toBe("Choose repository");
      expect(document.querySelector(".form-actions button")?.textContent).toContain("Run analysis");
      expect(screen.queryByRole("listbox", { name: /available repositories/i })).toBeNull();
      expect(breadcrumb?.parentElement?.children[1]).toBe(mcpButton);
    }
    expect(document.querySelector(".topbar")?.querySelector("#accessible-repository-picker")).toBeNull();
    const repositoryButton = screen.getByRole("button", { name: /choose repository/i });
    fireEvent.keyDown(repositoryButton, { key: "ArrowDown" });
    expect(screen.queryByRole("listbox", { name: /available repositories/i })).toBeNull();
    fireEvent.click(repositoryButton);
    expect(screen.getByRole("listbox", { name: /available repositories/i })).toBeTruthy();
    fireEvent.click(mcpButton);
    expect(screen.getByRole("heading", { name: /connect gitnexus mcp to your ai coding assistant/i })).toBeTruthy();
  });

  it("copies an MCP setup command and reports successful clipboard feedback", async () => {
    const originalClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    try {
      render(<App />);
      await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
      const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
      authMocks.observer(user);
      await completeGitHubLogin(user);

      fireEvent.click(screen.getByRole("button", { name: "Connect This MCP Locally" }));
      fireEvent.click(screen.getByRole("button", { name: /copy install backend dependencies/i }));
      await waitFor(() => expect(screen.getByText("Copied to clipboard.")).toBeTruthy());
      expect(writeText).toHaveBeenCalledWith(expect.stringContaining("pip install -e \".[dev]\""));
    } finally {
      if (originalClipboard) Object.defineProperty(navigator, "clipboard", originalClipboard);
      else delete navigator.clipboard;
    }
  });

  it("returns from the MCP guide to the previous dashboard view and resolves direct MCP links", async () => {
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);

    fireEvent.click(screen.getByRole("button", { name: /analysis tools/i }));
    fireEvent.click(screen.getByRole("button", { name: "Connect This MCP Locally" }));
    expect(screen.getByRole("heading", { name: /connect gitnexus mcp to your ai coding assistant/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /back to dashboard/i }));
    expect(screen.getByRole("heading", { name: /run an analysis/i })).toBeTruthy();

    window.location.hash = "/mcp";
    fireEvent(window, new Event("hashchange"));
    expect(screen.getByRole("heading", { name: /connect gitnexus mcp to your ai coding assistant/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /back to dashboard/i })).toBeTruthy();
  });

  it("confirms saved report deletion and removes it only after the API succeeds", async () => {
    const saved = { report_id: "report-one", tool: "repo_health_check", repository: "octocat/sample", created_at: null };
    authMocks.api.mockImplementation(async (path, _token, _body, method) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path === "/api/dashboard/repositories") return { repositories: [], truncated: false };
      if (path.endsWith("/reports?limit=50")) return { reports: [saved] };
      if (method === "DELETE") return { deleted: true };
      return { repositories: [], reports: [] };
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    openSavedReportsNavigation();
    const deleteButton = await screen.findByRole("button", { name: /delete repo health check report for octocat\/sample/i });
    fireEvent.click(deleteButton);

    expect(confirm).toHaveBeenCalledOnce();
    await waitFor(() => expect(screen.getByRole("heading", { name: /no saved reports yet/i })).toBeTruthy());
    expect(authMocks.api).toHaveBeenCalledWith("/api/dashboard/reports/report-one", "firebase-id-token", null, "DELETE");
    confirm.mockRestore();
  });

  it("keeps a saved report and shows an error when deletion fails", async () => {
    const saved = { report_id: "report-one", tool: "repo_health_check", repository: "octocat/sample", created_at: null };
    authMocks.api.mockImplementation(async (path, _token, _body, method) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path === "/api/dashboard/repositories") return { repositories: [], truncated: false };
      if (path.endsWith("/reports?limit=50")) return { reports: [saved] };
      if (method === "DELETE") throw new Error("safe deletion failure");
      return { repositories: [], reports: [] };
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    openSavedReportsNavigation();
    fireEvent.click(await screen.findByRole("button", { name: /delete repo health check report for octocat\/sample/i }));

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toMatch(/could not confirm deletion/i);
    expect(screen.getByRole("button", { name: /delete repo health check report for octocat\/sample/i })).toBeTruthy();
  });

  it("reports persistence-layer duplicate detection without adding another history entry", async () => {
    authMocks.api.mockImplementation(async (path, _token, body) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path === "/api/dashboard/repositories") return { repositories: [{ full_name: "octocat/sample", owner: "octocat", repository: "sample" }], truncated: false };
      if (path.includes("/analyze/repo_health_check")) return { tool: "repo_health_check", repository: "octocat/sample", findings: [], limitations: [] };
      if (path === "/api/dashboard/reports" && body?.report) return { report_id: "stable-report", tool: "repo_health_check", repository: "octocat/sample", already_saved: true };
      return { repositories: [], reports: [] };
    });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(null);
    authMocks.connect.mockResolvedValue({ user, accessToken: "gho_test-session-token" });
    fireEvent.click(await screen.findByRole("button", { name: /continue with github/i }));
    await screen.findByRole("heading", { name: /good to see you/i });
    await chooseRepository("octocat/sample");
    fireEvent.click(screen.getByRole("button", { name: /analysis tools/i }));
    fireEvent.click(screen.getByRole("button", { name: /repository health/i }));
    fireEvent.click(screen.getByRole("button", { name: /run analysis/i }));
    await screen.findByRole("region", { name: "Analysis result" });
    await within(document.querySelector(".report-panel")).findByRole("heading", { name: /repository health/i });
    fireEvent.click(screen.getByRole("button", { name: /save report/i }));

    expect(await screen.findByText("This report is already saved.")).toBeTruthy();
    expect(authMocks.api).toHaveBeenCalledWith("/api/dashboard/reports", "firebase-id-token", { report: expect.any(Object) });
    openSavedReportsNavigation();
    expect(await screen.findByRole("heading", { name: /no saved reports yet/i })).toBeTruthy();
  });

  it("shows a safe error state when saved history cannot be loaded", async () => {
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path.endsWith("/repositories")) return { repositories: [], truncated: false };
      throw new Error("safe backend message");
    });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    fireEvent.click(screen.getAllByRole("button", { name: /account settings/i })[0]);
    fireEvent.click(screen.getByRole("button", { name: /refresh data/i }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("safe backend message");
  });

  it.each([
    ["account matching", "/github/account", "permission_denied"],
    ["repository listing", "/repositories", "rate_limited"],
  ])("does not retain a GitHub connection when %s fails", async (_caseName, failingPath, category) => {
    const githubSecret = "gho_attempted-connection-token";
    const signedInUser = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.connect.mockResolvedValue({ user: signedInUser, accessToken: githubSecret });
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith(failingPath)) throw Object.assign(new Error("safe failure"), { category });
      if (path.endsWith("/github/account")) return { login: "octocat" };
      if (path.endsWith("/repositories")) return { repositories: [{ full_name: "octocat/sample" }] };
      return { repositories: [], reports: [] };
    });

    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    authMocks.observer(signedInUser);
    fireEvent.click(await screen.findByRole("button", { name: /reconnect github/i }));

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /sign in/i })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /good to see you/i })).toBeNull();
    expect(document.body.textContent).not.toContain(githubSecret);
    expect(document.querySelector(".nexus-cat")).toBeNull();
  });

  it("shows Firebase sign-in separately and verifies the backend only after protected success", async () => {
    const finishRequests = [];
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path.endsWith("/repositories")) return { repositories: [], truncated: false };
      return new Promise((resolve) => finishRequests.push(() => resolve({ repositories: [], reports: [] })));
    });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    fireEvent.click(screen.getAllByRole("button", { name: /account settings/i })[0]);

    expect(screen.getByText("FIREBASE ACCOUNT SIGNED IN")).toBeTruthy();
    expect(screen.getByText("BACKEND SESSION VERIFIED")).toBeTruthy();
    await waitFor(() => expect(finishRequests).toHaveLength(2));
    finishRequests.forEach((finish) => finish());
    await waitFor(() => expect(screen.getByText("BACKEND SESSION VERIFIED")).toBeTruthy());

    authMocks.api.mockRejectedValue(Object.assign(new Error("expired"), { category: "invalid_token" }));
    fireEvent.click(screen.getByRole("button", { name: /refresh data/i }));
    await waitFor(() => expect(screen.queryByText("BACKEND SESSION VERIFIED")).toBeNull());
    expect(screen.getByRole("button", { name: /reconnect github/i })).toBeTruthy();
  });

  it("force-refreshes the Firebase token and allows a fresh retry after an expired session and cancelled popup", async () => {
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [{ full_name: "octocat/sample", owner: "octocat", repository: "sample" }], truncated: false }
        : { repositories: [], reports: [] });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("fresh-firebase-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    expect(user.getIdToken).toHaveBeenCalledWith(true);

    authMocks.api.mockRejectedValue(Object.assign(new Error("expired Firebase token"), { category: "invalid_token" }));
    fireEvent.click(screen.getAllByRole("button", { name: /account settings/i })[0]);
    fireEvent.click(screen.getByRole("button", { name: /refresh data/i }));
    expect(await screen.findByRole("button", { name: /reconnect github/i })).toBeTruthy();
    expect(screen.getByText(/Firebase session could not be verified/i)).toBeTruthy();

    authMocks.connect.mockReset().mockRejectedValueOnce(Object.assign(new Error("popup closed"), { code: "auth/popup-closed-by-user" }));
    authMocks.safeAuthErrorCode.mockReturnValue("sign_in_cancelled");
    fireEvent.click(screen.getByRole("button", { name: /reconnect github/i }));
    expect(await screen.findByText(/sign-in was cancelled/i)).toBeTruthy();
    expect(authMocks.connect).toHaveBeenCalledTimes(1);
    expect(authMocks.connect.mock.calls[0][0]).toBe(user);

    authMocks.connect.mockResolvedValueOnce({ user, accessToken: "gho_fresh-oauth-token" });
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [{ full_name: "octocat/sample", owner: "octocat", repository: "sample" }], truncated: false }
        : { repositories: [], reports: [] });
    fireEvent.click(screen.getByRole("button", { name: /reconnect github/i }));

    expect(await screen.findByRole("heading", { name: /good to see you/i })).toBeTruthy();
    expect(authMocks.connect).toHaveBeenCalledTimes(2);
    expect(user.getIdToken).toHaveBeenLastCalledWith(true);
    expect(authMocks.api).toHaveBeenCalledWith("/api/dashboard/github/account", "fresh-firebase-token", { github_access_token: "gho_fresh-oauth-token" });
    expect(authMocks.api).toHaveBeenCalledWith("/api/dashboard/repositories", "fresh-firebase-token", { github_access_token: "gho_fresh-oauth-token" });
  });

  it("clears backend verification on Firebase sign-out", async () => {
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [], truncated: false }
        : { repositories: [], reports: [] });
    authMocks.disconnect.mockImplementation(async () => authMocks.observer(null));
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    fireEvent.click(screen.getAllByRole("button", { name: /account settings/i })[0]);
    await waitFor(() => expect(screen.getByText("BACKEND SESSION VERIFIED")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: /logout/i }));
    expect(authMocks.disconnect).toHaveBeenCalled();
    expect(await screen.findByRole("heading", { name: /sign in/i })).toBeTruthy();
  });

  it("transitions between login and dashboard branding and returns to login on logout", async () => {
    const originalDescriptor = Object.getOwnPropertyDescriptor(document, "startViewTransition");
    const startViewTransition = vi.fn((update) => {
      update();
      return { finished: Promise.resolve() };
    });
    Object.defineProperty(document, "startViewTransition", {
      configurable: true,
      value: startViewTransition,
    });
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [], truncated: false }
        : { repositories: [], reports: [] });
    authMocks.disconnect.mockImplementation(async () => authMocks.observer(null));

    try {
      render(<App />);
      await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
      authMocks.observer(null);
      const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
      authMocks.observer(user);
      authMocks.connect.mockImplementation(async () => ({ user, accessToken: "gho_transition_token" }));
      await completeGitHubLogin(user, "gho_transition_token");
      expect(await screen.findByRole("heading", { name: /good to see you/i })).toBeTruthy();
      expect(screen.getByRole("button", { name: /logout/i })).toBeTruthy();
      expect(startViewTransition).toHaveBeenCalledTimes(3);

      fireEvent.click(screen.getByRole("button", { name: /logout/i }));
      expect(authMocks.disconnect).toHaveBeenCalled();
      expect(await screen.findByRole("heading", { name: /sign in/i })).toBeTruthy();
      expect(startViewTransition).toHaveBeenCalledTimes(4);
    } finally {
      if (originalDescriptor) {
        Object.defineProperty(document, "startViewTransition", originalDescriptor);
      } else {
        delete document.startViewTransition;
      }
    }
  });

  it("clears backend verification when Firebase cannot refresh the ID token", async () => {
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [], truncated: false }
        : { repositories: [], reports: [] });
    const signedInUser = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    authMocks.observer(signedInUser);
    await completeGitHubLogin(signedInUser);
    fireEvent.click(screen.getAllByRole("button", { name: /account settings/i })[0]);
    await waitFor(() => expect(screen.getByText("BACKEND SESSION VERIFIED")).toBeTruthy());

    signedInUser.getIdToken.mockRejectedValue(new Error("private SDK details"));
    fireEvent.click(screen.getByRole("button", { name: /refresh data/i }));
    await waitFor(() => expect(screen.queryByText("BACKEND SESSION VERIFIED")).toBeNull());
    expect(screen.getByText("FIREBASE ACCOUNT SIGNED IN")).toBeTruthy();
    expect(document.body.textContent).not.toContain("private SDK details");
  });

  it("clears backend verification and shows a safe message when the auth observer fails", async () => {
    authMocks.api.mockImplementation(async (path) => path.endsWith("/github/account")
      ? { login: "octocat", avatar_url: null }
      : path.endsWith("/repositories")
        ? { repositories: [], truncated: false }
        : { repositories: [], reports: [] });
    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    const user = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.observer(user);
    await completeGitHubLogin(user);
    fireEvent.click(screen.getAllByRole("button", { name: /account settings/i })[0]);
    await waitFor(() => expect(screen.getByText("BACKEND SESSION VERIFIED")).toBeTruthy());

    authMocks.observerError(new Error("private Firebase observer details"));
    await waitFor(() => expect(screen.queryByText("BACKEND SESSION VERIFIED")).toBeNull());
    expect(screen.getByRole("alert").textContent).toContain("Authentication state could not be loaded");
    expect(document.body.textContent).not.toContain("private Firebase observer details");
    expect(screen.getByText("FIREBASE ACCOUNT SIGNED IN")).toBeTruthy();
  });

  it("enters the dashboard after Firebase GitHub sign-in and never renders the OAuth token", async () => {
    const githubSecret = "gho_test-token-must-stay-in-memory";
    const signedInUser = { displayName: "Octo Cat", email: "octo@example.test", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.connect.mockResolvedValue({ user: signedInUser, accessToken: githubSecret });
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path.endsWith("/repositories")) return { repositories: [{ owner: "octocat", repository: "sample", full_name: "octocat/sample" }], truncated: false };
      return { repositories: [], reports: [] };
    });

    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    authMocks.observer(null);
    fireEvent.click(await screen.findByRole("button", { name: /continue with github/i }));

    expect(await screen.findByRole("heading", { name: /good to see you/i })).toBeTruthy();
    expect(screen.queryByText(/connected · octocat/i)).toBeNull();
    expect(document.querySelector(".repository-count-info")?.textContent).toContain("1 Accessible Repositories");
    expect(document.querySelector(".welcome-row .date-chip")).toBeNull();
    expect(document.body.textContent).not.toContain(githubSecret);
    expect(authMocks.api).toHaveBeenCalledWith("/api/dashboard/github/account", "firebase-id-token", { github_access_token: githubSecret });
  });

  it.each([
    ["Repository health", "repo_health_check", {}],
    ["Duplicate issues", "duplicate_issue_detector", {}],
    ["Commit impact", "commit_impact_analyzer", { "Commit SHA": "a".repeat(40) }],
    ["CI failure diagnosis", "ci_failure_diagnoser", {}],
    ["Pull request review", "pr_review_analyzer", { "Pull request number": "17" }],
    ["Contribution activity", "contribution_analyzer", { From: "2025-01-01T00:00", Until: "2025-01-31T00:00" }],
  ])("runs the %s workflow through its existing API contract", async (title, toolName, requiredInputs) => {
    const githubSecret = "gho_workflow-token-must-not-render";
    const signedInUser = { displayName: "Octo Cat", email: "octo@example.test", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.connect.mockResolvedValue({ user: signedInUser, accessToken: githubSecret });
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path.endsWith("/repositories")) return { repositories: [{ owner: "octocat", repository: "sample", full_name: "octocat/sample" }], truncated: false };
      if (path.includes("/analyze/")) return { tool: toolName, repository: "octocat/sample", findings: [], limitations: [] };
      return { repositories: [], reports: [] };
    });

    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    authMocks.observer(null);
    fireEvent.click(await screen.findByRole("button", { name: /continue with github/i }));
    await screen.findByRole("heading", { name: /good to see you/i });
    await chooseRepository("octocat/sample");
    fireEvent.click(screen.getByRole("button", { name: /analysis tools/i }));
    fireEvent.click(screen.getByRole("button", { name: new RegExp(title, "i") }));
    for (const [label, value] of Object.entries(requiredInputs)) {
      fireEvent.change(screen.getByLabelText(new RegExp(label, "i")), { target: { value } });
    }
    fireEvent.click(screen.getByRole("button", { name: /run analysis/i }));

    await waitFor(() => expect(authMocks.api).toHaveBeenCalledWith(
      `/api/dashboard/analyze/${toolName}`,
      "firebase-id-token",
      expect.objectContaining({ owner: "octocat", repository: "sample", github_access_token: githubSecret, parameters: expect.any(Object) }),
    ));
    const reportTitles = { repo_health_check: "Repository health", duplicate_issue_detector: "Duplicate issues", commit_impact_analyzer: "Commit impact", ci_failure_diagnoser: "CI failure diagnosis", pr_review_analyzer: "Pull request review", contribution_analyzer: "Contribution activity" };
    expect(await within(document.querySelector(".report-panel")).findByRole("heading", { name: reportTitles[toolName] })).toBeTruthy();
    expect(document.body.textContent).not.toContain(githubSecret);
  });

  it.each([
    ["Repository health", "repo_health_check", {}, { tool: "repo_health_check", repository: "octocat/sample", activity_window_days: 30, findings: [{ key: "readme_presence", status: "missing", summary: "No README-like file was found.", evidence: [{ source: "/repos/{owner}/{repo}/git/trees/{branch}", field: "readme", value: false }] }], sources: [], limitations: [] }, "Documentation Status", "No README-like file was found."],
    ["Duplicate issues", "duplicate_issue_detector", {}, { tool: "duplicate_issue_detector", repository: "octocat/sample", issues_considered: 2, comparisons_performed: 1, candidates: [{ issue_number: 2, issue_url: "https://github.com/octocat/sample/issues/2", compared_issue_number: 1, compared_issue_url: "https://github.com/octocat/sample/issues/1", similarity_score: 0.8, title_similarity: 0.8, description_similarity: null, evidence: [{ field: "title", similarity: 0.8, shared_terms: ["login"], explanation: "Both titles share a key term." }], explanation: "The title text is similar." }], truncated: false, limitations: [] }, "Potentially similar issues", "Review candidate"],
    ["Commit impact", "commit_impact_analyzer", { "Commit SHA": "a".repeat(40) }, { tool: "commit_impact_analyzer", repository: "octocat/sample", commit_sha: "a".repeat(40), commit_url: "https://github.com/octocat/sample/commit/aaaaaaa", message: "Update login handler", parent_shas: ["parent"], is_merge_commit: false, directly_changed_files: [{ path: "src/login.py", previous_path: null, status: "modified", additions: 2, deletions: 1, changes: 3, extension: ".py", directory: "src", patch_status: "available" }], potentially_impacted_areas: [{ kind: "directory", name: "src", file_count: 1, explanation: "One changed file is in this directory." }], files_truncated: false, limitations: [] }, "Files changed directly", "src/login.py"],
    ["CI failure diagnosis", "ci_failure_diagnoser", {}, { tool: "ci_failure_diagnoser", repository: "octocat/sample", runs_analyzed: 1, findings: [{ run_id: 8, run_status: "completed", run_number: 4, job_id: 12, step_number: 2, workflow_name: "Tests", job_name: "unit", step_name: "Run tests", conclusion: "failure", status: null, run_url: "https://github.com/octocat/sample/actions/runs/8", source_endpoint: "/actions/runs", facts: ["The test command exited with code 1."], excerpts: ["AssertionError: expected true"], possible_explanations: ["A test assertion may no longer match the implementation."], suggestions: ["Inspect the failing assertion and related change."], log_status: "available" }], runs_truncated: false, jobs_truncated: false, logs_truncated: false, requests_limited: false, limitations: [] }, "Workflow results", "Possible explanations (not confirmed)"],
    ["Pull request review", "pr_review_analyzer", { "Pull request number": "17" }, { tool: "pr_review_analyzer", repository: "octocat/sample", pull_number: 17, pull_url: "https://github.com/octocat/sample/pull/17", title: "Handle login errors", state: "open", draft: false, merged: false, changed_files_reported: 1, files: [{ path: "src/login.py", previous_path: null, status: "modified", additions: 1, deletions: 0, changes: 1, patch_status: "available", patch_chars_processed: 10 }], findings: [{ pull_number: 17, pull_url: "https://github.com/octocat/sample/pull/17", finding_type: "error_handling", path: "src/login.py", previous_path: null, file_status: "modified", line_number: 22, diff_reference: "src/login.py#L22", severity: "medium", confidence: "medium", classification: "heuristic", evidence: [{ side: "new", line_number: 22, excerpt: "raise RuntimeError()" }], explanation: "Review whether this error path preserves useful context.", suggested_action: "Check the caller's handling of this exception." }], files_truncated: false, findings_truncated: false, limitations: [] }, "Review prompts", "heuristic prompt"],
    ["Contribution activity", "contribution_analyzer", { From: "2025-01-01T00:00", Until: "2025-01-31T00:00" }, { tool: "contribution_analyzer", repository: "octocat/sample", window_start_utc: "2025-01-01T00:00:00Z", window_end_utc: "2025-02-01T00:00:00Z", bucket: "week", total_observed_commits: 2, commit_count_is_complete: true, distinct_contributors_observed: 1, contributors: [{ identity_type: "github_login", github_login: "octocat", is_bot: false, author_names: ["Octo"], author_emails: [], commit_count: 2, percent_of_observed_commits: 100, evidence_commit_shas: ["abc"], evidence_truncated: false }], top_contributors: [{ identity_type: "github_login", github_login: "octocat", is_bot: false, author_names: ["Octo"], author_emails: [], commit_count: 2, percent_of_observed_commits: 100, evidence_commit_shas: ["abc"], evidence_truncated: false }], unlinked_author_groups: [], unattributed_commit_count: 0, unattributed_percent: 0, activity_periods: [{ start_utc: "2025-01-06T00:00:00Z", end_utc: "2025-01-13T00:00:00Z", commit_count: 2 }], highest_activity_periods: ["2025-01-06T00:00:00Z"], highest_period_commit_count: 2, lowest_nonzero_activity_periods: [], merge_commits_observed: 0, duplicate_commit_records_ignored: 0, limitations: [] }, "Contributor distribution", "octocat"],
  ])("presents the %s result in a readable view with technical evidence collapsed", async (title, toolName, requiredInputs, fixture, sectionTitle, expectedText) => {
    const signedInUser = { displayName: "Octo Cat", getIdToken: vi.fn().mockResolvedValue("firebase-id-token") };
    authMocks.connect.mockResolvedValue({ user: signedInUser, accessToken: "gho_report-view-test" });
    authMocks.api.mockImplementation(async (path) => {
      if (path.endsWith("/github/account")) return { login: "octocat", avatar_url: null };
      if (path.endsWith("/repositories")) return { repositories: [{ owner: "octocat", repository: "sample", full_name: "octocat/sample" }], truncated: false };
      if (path.includes(`/analyze/${toolName}`)) return fixture;
      return { repositories: [], reports: [] };
    });

    render(<App />);
    await waitFor(() => expect(authMocks.observer).toBeTypeOf("function"));
    authMocks.observer(null);
    fireEvent.click(await screen.findByRole("button", { name: /continue with github/i }));
    await screen.findByRole("heading", { name: /good to see you/i });
    await chooseRepository("octocat/sample");
    fireEvent.click(screen.getByRole("button", { name: /analysis tools/i }));
    fireEvent.click(screen.getByRole("button", { name: new RegExp(title, "i") }));
    for (const [label, value] of Object.entries(requiredInputs)) fireEvent.change(screen.getByLabelText(new RegExp(label, "i")), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: /run analysis/i }));

    expect(await screen.findByRole("heading", { name: sectionTitle })).toBeTruthy();
    expect(document.body.textContent).toContain(expectedText);
    const technical = document.querySelector(".technical-evidence");
    expect(technical?.open).toBe(false);
    expect(technical?.querySelector(".json-object")).toBeTruthy();
  });
});
