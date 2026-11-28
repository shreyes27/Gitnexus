import React, { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import "./styles.css";
import { connectGitHub, disconnect, firebaseConfigured, observeAuth, safeAuthErrorCode } from "./firebase";
import { dashboardRequest, safeAPIErrorMessage } from "./api";
import logo from "./assets/G1.webp";

const PREVIEW_LOGIN_SCREEN = false;

const TOOL_DEFINITIONS = [
  { name: "repo_health_check", title: "Repository health", category: "Repository", description: "Review repository settings, structure, documentation signals, and bounded activity evidence.", fields: [{ name: "activity_window_days", label: "Activity window (days)", type: "number", min: 1, max: 3650, default: 365 }] },
  { name: "duplicate_issue_detector", title: "Duplicate issues", category: "Issues", description: "Find possible issue matches using deterministic title and description similarity.", fields: [{ name: "similarity_threshold", label: "Similarity threshold", type: "number", min: 0, max: 1, step: 0.01, default: 0.65 }, { name: "max_issues", label: "Maximum issues", type: "number", max: 200, default: 200 }, { name: "max_comparisons", label: "Maximum comparisons", type: "number", max: 20000, default: 10000 }] },
  { name: "commit_impact_analyzer", title: "Commit impact", category: "Changes", description: "Group directly changed files and evidence-backed potentially affected areas.", fields: [{ name: "commit_sha", label: "Commit SHA", type: "text", required: true, placeholder: "7–64 character SHA" }, { name: "max_files", label: "Maximum files", type: "number", max: 300, default: 200 }, { name: "max_patch_chars_per_file", label: "Patch characters per file", type: "number", max: 10000, default: 4000 }, { name: "max_total_patch_chars", label: "Total patch characters", type: "number", max: 100000, default: 40000 }] },
  { name: "ci_failure_diagnoser", title: "CI failure diagnosis", category: "Actions", description: "Review bounded workflow and job evidence. Explanations remain hypotheses.", fields: [{ name: "max_runs", label: "Maximum runs", type: "number", max: 50, default: 10 }, { name: "max_jobs_per_run", label: "Maximum jobs per run", type: "number", max: 50, default: 20 }, { name: "max_job_logs", label: "Maximum job logs", type: "number", max: 20, default: 10 }, { name: "max_log_bytes_per_job", label: "Log bytes per job", type: "number", max: 64000, default: 16000 }, { name: "max_total_log_bytes", label: "Total log bytes", type: "number", max: 256000, default: 64000 }, { name: "max_excerpt_chars", label: "Excerpt characters", type: "number", max: 4000, default: 1200 }, { name: "processing_timeout_seconds", label: "Processing timeout (seconds)", type: "number", max: 120, default: 30 }] },
  { name: "pr_review_analyzer", title: "Pull request review", category: "Reviews", description: "Inspect a bounded pull request diff for deterministic review prompts.", fields: [{ name: "pull_number", label: "Pull request number", type: "number", min: 1, required: true }, { name: "max_files", label: "Maximum files", type: "number", max: 100, default: 100 }, { name: "max_patch_chars_per_file", label: "Patch characters per file", type: "number", max: 10000, default: 3000 }, { name: "max_total_patch_chars", label: "Total patch characters", type: "number", max: 100000, default: 30000 }, { name: "max_findings", label: "Maximum findings", type: "number", max: 200, default: 100 }, { name: "processing_timeout_seconds", label: "Processing timeout (seconds)", type: "number", max: 120, default: 30 }] },
  { name: "contribution_analyzer", title: "Contribution activity", category: "Activity", description: "Summarize bounded commit counts and UTC activity trends, not effort or productivity.", fields: [{ name: "since", label: "From (local time)", type: "datetime-local", required: true }, { name: "until", label: "Until (local time)", type: "datetime-local", required: true }, { name: "bucket", label: "Time bucket", type: "select", default: "week", options: ["week", "day"] }, { name: "max_commits", label: "Maximum commits", type: "number", max: 1000, default: 500 }, { name: "max_pages", label: "Maximum pages", type: "number", max: 10, default: 5 }, { name: "top_contributors", label: "Top contributors", type: "number", max: 25, default: 10 }, { name: "max_unlinked_author_groups", label: "Unlinked author groups", type: "number", max: 200, default: 50 }, { name: "processing_timeout_seconds", label: "Processing timeout (seconds)", type: "number", max: 120, default: 30 }] },
];

const NAV_ITEMS = [
  ["overview", "Overview", "⌂"],
  ["analyze", "Analysis tools", "⌘"],
  ["settings", "Account settings", "⚙"],
];

const AUTH_MESSAGES = {
  sign_in_cancelled: "Sign-in was cancelled.",
  github_provider_not_enabled: "Enable the GitHub provider in Firebase Authentication to continue.",
  authorized_domain_required: "Add this local web origin to Firebase Authentication authorized domains.",
  account_link_required: "This GitHub account is already linked to another Firebase account.",
  authentication_failed: "Authentication could not be completed. Check provider setup and try again.",
};

function routeFromHash() {
  const route = window.location.hash.replace(/^#\/?/, "");
  return route === "mcp" || route === "reports" || NAV_ITEMS.some(([key]) => key === route) ? route : "overview";
}

function safeString(value) {
  if (typeof value !== "string") return "";
  return value.replace(/[\u0000-\u001f\u007f]/g, "").slice(0, 600);
}

function transitionAuthRender(update) {
  const startTransition = document.startViewTransition;
  const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  if (typeof startTransition !== "function" || reduceMotion) {
    update();
    return;
  }
  startTransition.call(document, () => flushSync(update));
}

function JsonValue({ value }) {
  if (value === null || value === undefined) return <span className="muted">Not available</span>;
  if (typeof value === "boolean") return <span className="value-bool">{String(value)}</span>;
  if (typeof value !== "object") return <span>{String(value)}</span>;
  if (Array.isArray(value)) {
    if (!value.length) return <span className="muted">No entries</span>;
    return <div className="json-list">{value.map((item, index) => <article className="json-item" key={index}><JsonValue value={item} /></article>)}</div>;
  }
  return <dl className="json-object">{Object.entries(value).map(([key, child]) => <div className="json-row" key={key}><dt>{key.replaceAll("_", " ")}</dt><dd><JsonValue value={child} /></dd></div>)}</dl>;
}

function reportWarnings(report) {
  const warnings = [];
  if (report?.truncated) warnings.push("This result is truncated; review its completeness fields.");
  if (report?.runs_truncated || report?.jobs_truncated || report?.logs_truncated || report?.files_truncated || report?.issues_truncated) {
    warnings.push("The analysis reached one or more data limits. See the report limitations.");
  }
  if (report?.provider_error) warnings.push(`Provider status: ${safeString(report.provider_error)}`);
  if (Array.isArray(report?.limitations)) warnings.push(...report.limitations.map(safeString).filter(Boolean));
  return [...new Set(warnings)];
}




// Kept for reference/other use; intentionally not rendered on the login card.
// eslint-disable-next-line no-unused-vars
const LOGIN_TOOLS = [
  "Repository health",
  "Duplicate issues",
  "Commit impact",
  "CI diagnosis",
  "Pull request review",
  "Contribution activity",
];

function AuthBackdrop() {
  return <div className="auth-backdrop" aria-hidden="true" />;
}

function RepositoryPicker({ repositories, selectedRepository, githubToken, onSelect, pickerRef }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const optionRefs = useRef([]);

  useEffect(() => {
    if (!open) return undefined;
    const closeOnOutsideClick = (event) => {
      if (!rootRef.current?.contains(event.target)) setOpen(false);
    };
    const closeOnEscape = (event) => {
      if (event.key === "Escape") {
        setOpen(false);
        pickerRef.current?.focus();
      }
    };
    document.addEventListener("pointerdown", closeOnOutsideClick);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutsideClick);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [open, pickerRef]);

  const focusOption = (index) => optionRefs.current[index]?.focus();
  const handleOptionKeyDown = (event, index) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusOption(Math.min(index + 1, repositories.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      focusOption(Math.max(index - 1, 0));
    } else if (event.key === "Home") {
      event.preventDefault();
      focusOption(0);
    } else if (event.key === "End") {
      event.preventDefault();
      focusOption(repositories.length - 1);
    }
  };

  const label = selectedRepository || (!githubToken ? "Connect GitHub first" : "Choose Repo");
  return <div className="repo-picker-wrap" ref={rootRef}>
    <span className="repo-picker-label">Choose Repo</span>
    <button
      ref={pickerRef}
      id="accessible-repository-picker"
      type="button"
      className="repo-picker-trigger"
      aria-label="Choose repository"
      aria-haspopup="listbox"
      aria-expanded={open}
      aria-controls="repository-picker-options"
      disabled={!githubToken || !repositories.length}
      onClick={() => setOpen((current) => !current)}
    >
      <span>{label}</span><span className="repo-picker-chevron" aria-hidden="true" />
    </button>
    {open && <div id="repository-picker-options" className="repo-picker-options" role="listbox" aria-label="Available repositories">
      {repositories.map((repo, index) => <button
        key={repo.full_name}
        ref={(element) => { optionRefs.current[index] = element; }}
        type="button"
        role="option"
        aria-selected={selectedRepository === repo.full_name}
        className="repo-picker-option"
        onClick={() => { onSelect(repo.full_name); setOpen(false); pickerRef.current?.focus(); }}
        onKeyDown={(event) => handleOptionKeyDown(event, index)}
      >{repo.full_name}{repo.private ? " · private" : ""}</button>)}
    </div>}
  </div>;
}

const MCP_PLATFORMS = [
  { id: "codex", label: "OpenAI Codex", mark: "C" },
  { id: "claude", label: "Claude Desktop", mark: "✳" },
  { id: "cursor", label: "Cursor", mark: "↗" },
];

const MCP_INSTALL_COMMAND = `Set-Location '<absolute-path-to-GitNexus>\\backend'
python -m venv .venv
.\\.venv\\Scripts\\python.exe -m pip install --upgrade pip
.\\.venv\\Scripts\\python.exe -m pip install -e ".[dev]"`;

const MCP_TOKEN_SETUP = `# Put this in the ignored backend/.env file. Replace the placeholder locally.
GITHUB_TOKEN=<your-fine-grained-read-only-token>`;

const MCP_CLIENT_CONFIGS = {
  codex: {
    title: "Codex configuration · TOML",
    language: "toml",
    location: "Merge this table into %USERPROFILE%\\.codex\\config.toml. Keep your existing settings and replace both path placeholders.",
    code: `[mcp_servers.gitnexus]
command = "C:\\\\path\\\\to\\\\GitNexus\\\\backend\\\\.venv\\\\Scripts\\\\python.exe"
args = ["-m", "gitnexus.mcp.server"]
cwd = "C:\\\\path\\\\to\\\\GitNexus\\\\backend"`,
    reload: "Save config.toml, restart the Codex CLI/app, then open the Codex TUI and run /mcp.",
    verify: `codex mcp list
# In the Codex TUI, run:
/mcp`,
    troubleshoot: [
      "Server missing from codex mcp list: check the TOML table name and restart Codex.",
      "Server listed but disconnected: verify command and cwd point to the installed backend/.venv and backend directory.",
      "authentication_required: verify GITHUB_TOKEN is present in the local backend/.env; never put the token in config.toml.",
    ],
  },
  claude: {
    title: "Claude Desktop configuration · JSON",
    language: "json",
    location: "In Claude Desktop open Settings → Developer → Edit Config. On Windows the file is typically %APPDATA%\\Claude\\claude_desktop_config.json. Merge this entry into the existing top-level mcpServers object.",
    code: `{
  "mcpServers": {
    "gitnexus": {
      "command": "C:\\\\path\\\\to\\\\GitNexus\\\\backend\\\\.venv\\\\Scripts\\\\python.exe",
      "args": ["-m", "gitnexus.mcp.server"]
    }
  }
}`,
    reload: "Save the JSON, fully quit Claude Desktop (including its tray process), then reopen it. Do not add GITHUB_TOKEN to this JSON.",
    verify: `# No command is run inside Claude for verification.
# Open Settings → Developer and check the GitNexus server status.
# In a chat, open the tools menu and confirm all 6 GitNexus tools are listed.`,
    troubleshoot: [
      "No tools shown: validate JSON, use the absolute Python executable path, then fully restart Claude Desktop.",
      "Server starts but tool calls fail: confirm backend/.env contains GITHUB_TOKEN and the token has the required read permissions.",
      "For startup details on Windows, inspect %APPDATA%\\Claude\\logs.",
    ],
  },
  cursor: {
    title: "Cursor configuration · JSON",
    language: "json",
    location: "Project-level: create or edit <GitNexus>/.cursor/mcp.json. Global/personal: use ~/.cursor/mcp.json. Both are supported; replace the path placeholders, and keep any machine-specific config uncommitted if you do not want to share local paths.",
    code: `{
  "mcpServers": {
    "gitnexus": {
      "type": "stdio",
      "command": "C:\\\\path\\\\to\\\\GitNexus\\\\backend\\\\.venv\\\\Scripts\\\\python.exe",
      "args": ["-m", "gitnexus.mcp.server"],
      "envFile": "C:\\\\path\\\\to\\\\GitNexus\\\\backend\\\\.env"
    }
  }
}`,
    reload: "Save mcp.json and restart Cursor. Project config is shared when committed; backend/.env is ignored and must stay local. Do not commit a token or credential file.",
    verify: `# In Cursor, open Customize → MCPs.
# Confirm GitNexus is enabled and its six tools appear in the chat tools list.`,
    troubleshoot: [
      "Server absent: check JSON syntax, exact .cursor/mcp.json location, and restart Cursor.",
      "Token not loaded: confirm envFile is the absolute path to this checkout's ignored backend/.env file.",
      "Open the Output panel and select MCP Logs for startup diagnostics.",
    ],
  },
};

const MCP_TOOL_PARAMETERS = [
  ["repo_health_check", "owner, repository; activity_window_days=365 (1–3650)"],
  ["duplicate_issue_detector", "owner, repository; similarity_threshold=0.65 (0–1), max_issues=200 (max 200), max_comparisons=10000 (max 20000)"],
  ["commit_impact_analyzer", "owner, repository, commit_sha (required); max_files=200 (max 300), max_patch_chars_per_file=4000 (max 10000), max_total_patch_chars=40000 (max 100000)"],
  ["ci_failure_diagnoser", "owner, repository; max_runs=10 (max 50), max_jobs_per_run=20 (max 50), max_job_logs=10 (max 20), max_log_bytes_per_job=16000 (max 64000), max_total_log_bytes=64000 (max 256000), max_excerpt_chars=1200 (max 4000), processing_timeout_seconds=30 (max 120)"],
  ["pr_review_analyzer", "owner, repository, pull_number (required); max_files=100, max_patch_chars_per_file=3000 (max 10000), max_total_patch_chars=30000 (max 100000), max_findings=100 (max 200), processing_timeout_seconds=30 (max 120)"],
  ["contribution_analyzer", "owner, repository, since and until (timezone-aware ISO 8601 required; max 365 days); bucket=week, max_commits=500 (max 1000), max_pages=5 (max 10), top_contributors=10 (max 25), max_unlinked_author_groups=50 (max 200), processing_timeout_seconds=30 (max 120)"],
];

function MCPCodeBlock({ title, language, code }) {
  const [copyStatus, setCopyStatus] = useState("");
  const copy = async () => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
      await navigator.clipboard.writeText(code);
      setCopyStatus("Copied");
    } catch {
      setCopyStatus("Copy unavailable");
    }
  };

  return <div className="mcp-code-card">
    <div className="mcp-code-header"><span><i>{language}</i>{title}</span><button type="button" className="mcp-copy-button" onClick={() => void copy()} aria-label={`Copy ${title}`}>{copyStatus || "Copy"}</button></div>
    <pre><code>{code}</code></pre>
    {copyStatus && <span className="mcp-copy-status" role="status">{copyStatus === "Copied" ? "Copied to clipboard." : "Clipboard access is unavailable in this browser context."}</span>}
  </div>;
}

function MCPSetupGuide() {
  const [activePlatform, setActivePlatform] = useState("codex");
  const tabRefs = useRef([]);
  const selected = MCP_CLIENT_CONFIGS[activePlatform];
  const selectTabByKeyboard = (event, index) => {
    let nextIndex = index;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % MCP_PLATFORMS.length;
    else if (event.key === "ArrowLeft") nextIndex = (index - 1 + MCP_PLATFORMS.length) % MCP_PLATFORMS.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = MCP_PLATFORMS.length - 1;
    else return;
    event.preventDefault();
    setActivePlatform(MCP_PLATFORMS[nextIndex].id);
    tabRefs.current[nextIndex]?.focus();
  };

  return <section className="mcp-guide" aria-labelledby="mcp-guide-title">
    <div className="mcp-guide-heading">
      <p className="eyebrow">LOCAL MCP · READ-ONLY GITHUB ACCESS</p>
      <h2 id="mcp-guide-title">Connect GitNexus MCP to Your AI Coding Assistant</h2>
      <p>Give your AI coding assistant read-only access to GitHub repository insights using GitNexus MCP.</p>
      <div className="mcp-facts"><span>STDIO transport only</span><span>GitHub PAT required for analysis</span><span>Firebase not required</span></div>
    </div>

    <div className="mcp-prerequisites">
      <div><span className="mcp-step-number">01</span><div><h3>Prepare the local backend</h3><p>Use Python 3.11+, a GitNexus checkout, and the backend virtual environment. From PowerShell, replace the path placeholder with your checkout location.</p></div></div>
      <MCPCodeBlock title="Install backend dependencies · PowerShell" language="powershell" code={MCP_INSTALL_COMMAND} />
      <div><span className="mcp-step-number">02</span><div><h3>Configure GitHub access locally</h3><p>Create <code>backend/.env</code> from this placeholder and replace the value locally. Use a fine-grained PAT with Metadata, Contents, Issues, Pull requests, and Actions read-only permissions as needed. The server has no separate client authentication; the configured process token is used for calls.</p></div></div>
      <MCPCodeBlock title="Local environment variable · placeholder only" language="dotenv" code={MCP_TOKEN_SETUP} />
      <p className="mcp-secret-note">Never paste the PAT into an AI client config, source file, frontend setting, or chat. Keep <code>backend/.env</code> uncommitted. The server loads <code>GITHUB_TOKEN</code> when a tool is invoked. Firebase is not used by this local MCP process.</p>
    </div>

    <div className="mcp-client-tabs" role="tablist" aria-label="AI coding assistant setup">
      {MCP_PLATFORMS.map((platform, index) => <button key={platform.id} ref={(element) => { tabRefs.current[index] = element; }} id={`mcp-tab-${platform.id}`} type="button" role="tab" tabIndex={activePlatform === platform.id ? 0 : -1} aria-selected={activePlatform === platform.id} aria-controls="mcp-platform-panel" className={activePlatform === platform.id ? "mcp-client-tab active" : "mcp-client-tab"} onClick={() => setActivePlatform(platform.id)} onKeyDown={(event) => selectTabByKeyboard(event, index)}><span aria-hidden="true">{platform.mark}</span>{platform.label}</button>)}
    </div>

    <div id="mcp-platform-panel" role="tabpanel" aria-labelledby={`mcp-tab-${activePlatform}`} className="mcp-platform-panel">
      <div className="mcp-platform-title"><span className="mcp-platform-mark">{MCP_PLATFORMS.find((item) => item.id === activePlatform)?.mark}</span><div><p className="eyebrow">SETUP · {MCP_PLATFORMS.find((item) => item.id === activePlatform)?.label.toUpperCase()}</p><h3>Connect a local GitNexus server</h3></div></div>
      <ol className="mcp-steps">
        <li><div><h4>Register GitNexus MCP</h4><p>{selected.location}</p></div><MCPCodeBlock title={selected.title} language={selected.language} code={selected.code} /></li>
        <li><div><h4>Restart or reload the client</h4><p>{selected.reload}</p></div></li>
        <li><div><h4>Verify the connection</h4><p>{activePlatform === "codex" ? "Check that GitNexus appears in Codex's MCP list, then confirm the tools in the TUI." : "Check the server status in the client UI and confirm its tools are available."}</p></div><MCPCodeBlock title={`Verify ${MCP_PLATFORMS.find((item) => item.id === activePlatform)?.label}`} language={activePlatform === "codex" ? "shell" : "instructions"} code={selected.verify} /></li>
      </ol>
      <div className="mcp-troubleshooting"><h4>Common connection errors</h4><ul>{selected.troubleshoot.map((item) => <li key={item}>{item}</li>)}</ul></div>
    </div>

    <details className="mcp-tool-reference"><summary>Registered tools and input parameters · 6 tools</summary><p>Every tool requires <code>owner</code> and <code>repository</code>; limits and validation are enforced by the existing server contracts.</p><div className="mcp-tool-table-wrap"><table><thead><tr><th>Registered tool</th><th>Additional parameters</th></tr></thead><tbody>{MCP_TOOL_PARAMETERS.map(([name, parameters]) => <tr key={name}><td><code>{name}</code></td><td>{parameters}</td></tr>)}</tbody></table></div></details>

    <div className="mcp-guide-footer"><strong>Transport and safety</strong><span>GitNexus exposes local stdio, not a hosted HTTP endpoint. All six tools reuse bounded, read-only analyzers. A successful tool call—not a saved config or visible server entry—is the real integration check.</span></div>
  </section>;
}

export function SignInScreen({ configured, loading, error, onConnect, reconnectRequired = false }) {
  return (
    <main className="auth-layout">
      <AuthBackdrop />

      <header className="auth-header">
        <img className="auth-logo" src={logo} alt="GitNexus Logo" />
        <h1>Welcome to GitNexus</h1>
        <p>Read-only insight into your GitHub repositories</p>
      </header>

      <section className="auth-card" aria-labelledby="signin-title">
        <div className="auth-body">
          <h2 id="signin-title">Sign in</h2>
          <p className="auth-copy">{reconnectRequired ? "Reconnect GitHub to continue. Your access token stays in memory only." : "Connect GitHub to choose a repository and start analyzing."}</p>

          {!configured ? (
            <div className="notice" role="status">
              <strong>Firebase setup required</strong>
              <p>Add Firebase configuration values in frontend/.env.</p>
            </div>
          ) : (
            <button className="primary-button auth-button" onClick={onConnect} disabled={loading}>
              {loading ? "Connecting…" : <><GitHubIcon /> {reconnectRequired ? "Reconnect GitHub" : "Continue with GitHub"}</>}
            </button>
          )}

          {error && <p className="error-text" role="alert">{error}</p>}

          <p className="auth-fine">Access is read-only. Your GitHub token stays in memory and is never stored.</p>
        </div>
      </section>
    </main>
  );
}






function GitHubIcon() {
  return <svg aria-hidden="true" viewBox="0 0 24 24" className="github-icon"><path fill="currentColor" d="M12 .9a11.1 11.1 0 0 0-3.51 21.63c.56.1.76-.24.76-.54v-2.1c-3.1.68-3.76-1.31-3.76-1.31-.5-1.28-1.23-1.62-1.23-1.62-1.01-.69.08-.68.08-.68 1.12.08 1.7 1.15 1.7 1.15.99 1.69 2.6 1.2 3.23.92.1-.72.39-1.2.71-1.48-2.48-.28-5.09-1.24-5.09-5.52 0-1.22.44-2.22 1.15-3.01-.12-.28-.5-1.42.11-2.96 0 0 .94-.3 3.06 1.15a10.64 10.64 0 0 1 5.57 0c2.12-1.44 3.06-1.15 3.06-1.15.61 1.54.23 2.68.11 2.96.72.79 1.15 1.79 1.15 3.01 0 4.29-2.62 5.24-5.11 5.52.4.35.76 1.03.76 2.08v3.09c0 .3.2.65.77.54A11.1 11.1 0 0 0 12 .9Z" /></svg>;
}

function AnalysisForm({ selected, repository, busy, onRun }) {
  const tool = TOOL_DEFINITIONS.find((item) => item.name === selected);
  const [values, setValues] = useState(() => Object.fromEntries(tool.fields.map((field) => [field.name, field.default ?? ""])));
  if (!tool) return null;
  const update = (field, value) => setValues((current) => ({ ...current, [field]: value }));
  const submit = (event) => {
    event.preventDefault();
    const parameters = {};
    for (const field of tool.fields) {
      let value = values[field.name];
      if (value === "" || value === undefined) continue;
      if (field.type === "number") value = Number(value);
      if (field.type === "datetime-local") value = new Date(value).toISOString();
      parameters[field.name] = value;
    }
    onRun(tool, repository, parameters);
  };
  return <form onSubmit={submit} className="analysis-form">
    <div className="form-heading"><div><span className="eyebrow">{tool.category}</span><h2>{tool.title}</h2></div><p>{tool.description}</p></div>
    <div className="field-grid">{tool.fields.map((field) => <label className="field" key={field.name}>
      <span>{field.label}{field.required && <i aria-hidden="true"> *</i>}</span>
      {field.type === "select" ? <select value={values[field.name]} onChange={(event) => update(field.name, event.target.value)}>{field.options.map((option) => <option key={option}>{option}</option>)}</select> : <input type={field.type} step={field.step} min={field.min ?? (field.type === "number" ? 1 : undefined)} max={field.max} required={field.required} placeholder={field.placeholder} value={values[field.name]} onChange={(event) => update(field.name, event.target.value)} />}
    </label>)}</div>
    <div className="form-actions"><p>Requests are validated against the shared analysis contract.</p><button className="primary-button" disabled={busy || !repository}>{busy ? "Analyzing…" : "Run analysis"}<span aria-hidden="true">→</span></button></div>
  </form>;
}

function App() {
  const [user, setUser] = useState(null);
  const [authLoading, setAuthLoading] = useState(firebaseConfigured);
  const [githubToken, setGithubToken] = useState("");
  const [githubAccount, setGithubAccount] = useState(null);
  const [backendVerified, setBackendVerified] = useState(false);
  const [authError, setAuthError] = useState("");
  const [route, setRoute] = useState(routeFromHash);
  const [mcpReturnRoute, setMcpReturnRoute] = useState("overview");
  const [repositories, setRepositories] = useState([]);
  const [savedRepositories, setSavedRepositories] = useState([]);
  const [selectedRepository, setSelectedRepository] = useState("");
  const [repositoryTruncated, setRepositoryTruncated] = useState(false);
  const [reports, setReports] = useState([]);
  const [deletingReportId, setDeletingReportId] = useState("");
  const [selectedTool, setSelectedTool] = useState(TOOL_DEFINITIONS[0].name);
  const [analysis, setAnalysis] = useState(null);
  const [analysisBusy, setAnalysisBusy] = useState(false);
  const [pageBusy, setPageBusy] = useState(false);
  const [githubConnectBusy, setGithubConnectBusy] = useState(false);
  const [pageError, setPageError] = useState("");
  const [notice, setNotice] = useState("");
  const verificationEpoch = useRef(0);
  const repositoryPickerRef = useRef(null);
  const githubConnectInFlight = useRef(false);
  const [pendingSidebarTarget, setPendingSidebarTarget] = useState(null);

  useEffect(() => {
    if (!notice) return undefined;
    const timeoutId = window.setTimeout(() => setNotice(""), 5000);
    return () => window.clearTimeout(timeoutId);
  }, [notice]);

  const requestDashboard = useCallback(async (...args) => {
    const requestEpoch = verificationEpoch.current;
    try {
      const result = await dashboardRequest(...args);
      if (requestEpoch === verificationEpoch.current) setBackendVerified(true);
      return result;
    } catch (error) {
      if (["unauthenticated", "invalid_token", "auth_service_unavailable", "invalid_configuration"].includes(error?.category)) {
        verificationEpoch.current += 1;
        setBackendVerified(false);
      }
      if (["invalid_token", "github_authorization_failed"].includes(error?.category)) {
        setGithubToken("");
        setGithubAccount(null);
        setRepositories([]);
        setSelectedRepository("");
        setRepositoryTruncated(false);
        setAnalysis(null);
        setAuthError(error.category === "github_authorization_failed"
          ? "Your GitHub authorization expired or was revoked. Reconnect GitHub to continue."
          : "Your Firebase session could not be verified. Reconnect with GitHub to refresh your sign-in.");
      }
      throw error;
    }
  }, []);

  useEffect(() => {
    if (!firebaseConfigured) return undefined;
    return observeAuth((nextUser) => {
      transitionAuthRender(() => {
        verificationEpoch.current += 1;
        setBackendVerified(false);
        setUser(nextUser);
        setAuthLoading(false);
        if (nextUser) setRoute(routeFromHash());
        else {
          setGithubToken("");
          setGithubAccount(null);
          setRepositories([]);
          setSavedRepositories([]);
          setReports([]);
          setSelectedRepository("");
          setAnalysis(null);
          setNotice("");
        }
      });
    }, () => {
      setBackendVerified(false);
      setAuthError("Authentication state could not be loaded. Reload after checking Firebase setup.");
      setPageError("Authentication state could not be loaded. Reload after checking Firebase setup.");
      setAuthLoading(false);
    });
  }, []);

  useEffect(() => {
    const onHashChange = () => setRoute(routeFromHash());
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (!pendingSidebarTarget || pendingSidebarTarget.route !== route) return;
    const target = document.getElementById(pendingSidebarTarget.id);
    if (target) {
      target.focus({ preventScroll: true });
      target.scrollIntoView?.({ block: "nearest" });
    }
    setPendingSidebarTarget(null);
  }, [route, pendingSidebarTarget]);

  const navigate = (nextRoute) => {
    window.location.hash = `/${nextRoute}`;
    setRoute(nextRoute);
    setPageError("");
  };

  const navigateFromSidebarStat = (nextRoute, targetId) => {
    setPendingSidebarTarget({ route: nextRoute, id: targetId });
    navigate(nextRoute);
  };

  const openMcpSetup = () => {
    setMcpReturnRoute(route === "mcp" ? "overview" : route);
    navigate("mcp");
  };

  const idToken = useCallback(async (targetUser = user, forceRefresh = false) => {
    if (!targetUser) throw new Error("unauthenticated");
    try {
      return await targetUser.getIdToken(forceRefresh);
    } catch (error) {
      verificationEpoch.current += 1;
      setBackendVerified(false);
      throw new Error("authentication_verification_unavailable");
    }
  }, [user]);

  const refreshSavedData = useCallback(async () => {
    if (!user) return;
    setPageBusy(true);
    try {
      const token = await idToken(user);
      const [savedRepoResponse, reportResponse] = await Promise.all([
        requestDashboard("/api/dashboard/repositories/saved", token, null, "GET"),
        requestDashboard("/api/dashboard/reports?limit=50", token, null, "GET"),
      ]);
      setSavedRepositories(savedRepoResponse.repositories || []);
      setReports(reportResponse.reports || []);
    } catch (error) {
      setPageError(safeAPIErrorMessage(error));
    } finally {
      setPageBusy(false);
    }
  }, [user, idToken, requestDashboard]);

  useEffect(() => {
    if (user) void refreshSavedData();
  }, [user, refreshSavedData]);

  const connect = async () => {
    if (githubConnectInFlight.current) return;
    githubConnectInFlight.current = true;
    setAuthError("");
    setPageError("");
    setGithubConnectBusy(true);
    setGithubToken("");
    setGithubAccount(null);
    setRepositories([]);
    setSelectedRepository("");
    setRepositoryTruncated(false);
    setAnalysis(null);
    setNotice("");
    try {
      const connected = await connectGitHub(user);
      // Reconnection must not reuse a Firebase ID token that the backend rejected.
      const token = await idToken(connected.user, true);
      const account = await requestDashboard("/api/dashboard/github/account", token, { github_access_token: connected.accessToken });
      const repoResult = await requestDashboard("/api/dashboard/repositories", token, { github_access_token: connected.accessToken });
      transitionAuthRender(() => {
        setUser(connected.user);
        setGithubToken(connected.accessToken);
        setGithubAccount(account);
        setRepositories(repoResult.repositories || []);
        setRepositoryTruncated(Boolean(repoResult.truncated));
        setNotice(`Connected GitHub account ${safeString(account.login)}. Public repositories are available for analysis.`);
        window.location.hash = "/overview";
        setRoute("overview");
        setPageError("");
      });
    } catch (error) {
      const message = error?.category
        ? safeAPIErrorMessage(error)
        : AUTH_MESSAGES[safeAuthErrorCode(error)] || "Authentication could not be completed.";
      setAuthError(message);
      setPageError(message);
      setGithubToken("");
      setGithubAccount(null);
      setRepositories([]);
      setSelectedRepository("");
      setRepositoryTruncated(false);
      setAnalysis(null);
      setNotice("");
    } finally {
      githubConnectInFlight.current = false;
      setGithubConnectBusy(false);
    }
  };

  const selectRepository = async (fullName) => {
    setSelectedRepository(fullName);
    setAnalysis(null);
    setPageError("");
    if (!fullName || !githubToken || !user) return;
    const [owner, repository] = fullName.split("/", 2);
    try {
      await requestDashboard("/api/dashboard/repositories/saved", await idToken(), {
        github_access_token: githubToken, owner, repository,
      });
      setSavedRepositories((current) => current.some((item) => `${item.owner}/${item.repository}` === fullName) ? current : [...current, { owner, repository }]);
      setNotice(`${fullName} added to your saved repository list.`);
    } catch (error) {
      setPageError(safeAPIErrorMessage(error));
    }
  };

  const runAnalysis = async (tool, repository, parameters) => {
    if (!user || !githubToken || !repository) return;
    const [owner, name] = repository.split("/", 2);
    setAnalysisBusy(true);
    setAnalysis(null);
    setPageError("");
    setNotice("");
    try {
      const result = await requestDashboard(`/api/dashboard/analyze/${tool.name}`, await idToken(), {
        github_access_token: githubToken, owner, repository: name, parameters,
      });
      setAnalysis(result);
      navigate("analyze");
    } catch (error) {
      setPageError(safeAPIErrorMessage(error));
    } finally {
      setAnalysisBusy(false);
    }
  };

  const saveCurrentReport = async () => {
    if (!analysis || !user) return;
    try {
      const result = await requestDashboard("/api/dashboard/reports", await idToken(), { report: analysis });
      if (result.already_saved) {
        setNotice("This report is already saved.");
      } else {
        setReports((current) => [result, ...current.filter((item) => item.report_id !== result.report_id)]);
        setNotice("Report saved to your account.");
      }
    } catch (error) {
      setPageError(safeAPIErrorMessage(error));
    }
  };

  const deleteSavedReport = async (reportId) => {
    if (!window.confirm("Delete this saved report? This cannot be undone.")) return;
    setPageError("");
    setNotice("");
    setDeletingReportId(reportId);
    try {
      await requestDashboard(`/api/dashboard/reports/${encodeURIComponent(reportId)}`, await idToken(), null, "DELETE");
      setReports((current) => current.filter((item) => item.report_id !== reportId));
      setNotice("Saved report deleted.");
    } catch (error) {
      const message = error?.category === "permission_denied"
        ? "You are not allowed to delete this report. It remains in your saved reports."
        : error?.category === "not_found"
          ? "This report is no longer available to delete. Refresh saved reports to check its status."
          : error?.category
            ? safeAPIErrorMessage(error)
            : "GitNexus could not confirm deletion. The report remains in your saved reports; check the connection and try again.";
      setPageError(message);
    } finally {
      setDeletingReportId("");
    }
  };

  const openSavedReport = async (reportId) => {
    try {
      const item = await requestDashboard(`/api/dashboard/reports/${encodeURIComponent(reportId)}`, await idToken(), null, "GET");
      setAnalysis(item.report);
      navigate("analyze");
      setNotice("Viewing a saved report.");
    } catch (error) {
      setPageError(safeAPIErrorMessage(error));
    }
  };

  const signOut = async () => {
    verificationEpoch.current += 1;
    setBackendVerified(false);
    setGithubToken("");
    setGithubAccount(null);
    await disconnect();
    window.location.hash = "/";
  };

  if (PREVIEW_LOGIN_SCREEN) {
  return (
    <SignInScreen
      configured={firebaseConfigured}
      loading={authLoading}
      error={authError}
      onConnect={connect}
    />
  );
}

  if (!firebaseConfigured) return <SignInScreen configured={false} loading={false} error="" onConnect={connect} />;
  if (authLoading) return <div className="full-loader" role="status"><span className="loader-mark">N</span><p>Restoring secure session…</p></div>;
  if (!user || !githubToken) return <SignInScreen configured onConnect={connect} loading={githubConnectBusy} error={authError} reconnectRequired={Boolean(user)} />;

  const repositoryPicker = <RepositoryPicker repositories={repositories} selectedRepository={selectedRepository} githubToken={githubToken} onSelect={selectRepository} pickerRef={repositoryPickerRef} />;
  const repositoryControls = <div className="repository-controls">{repositoryPicker}<button className="secondary-button mcp-navigation-button" type="button" onClick={openMcpSetup}>Connect This MCP Locally</button></div>;
  return <div className="workspace">
    <AuthBackdrop />
    <aside className="sidebar">
      <a className="brand" href="#/overview" onClick={() => navigate("overview")}><img className="brand-mark small brand-logo" src={logo} alt="" /><span><span className="brand-name">GitNexus</span><small>MCP Server</small></span></a>
      <div className="workspace-label">WORKSPACE</div>
      <nav aria-label="Main navigation" className="side-nav">{NAV_ITEMS.map(([key, label, icon]) => <button key={key} className={route === key ? "nav-item active" : "nav-item"} onClick={() => navigate(key)}><span aria-hidden="true">{icon}</span>{label}</button>)}</nav>
      <div className="sidebar-stats" aria-label="Repository and report counts"><button type="button" className={route === "settings" ? "sidebar-stat active" : "sidebar-stat"} aria-current={route === "settings" ? "page" : undefined} onClick={() => navigateFromSidebarStat("settings", "saved-repositories")}><span>Saved repositories</span><strong>{savedRepositories.length}</strong></button><button type="button" className={route === "reports" ? "sidebar-stat active" : "sidebar-stat"} aria-current={route === "reports" ? "page" : undefined} onClick={() => navigateFromSidebarStat("reports", "saved-reports")}><span>Saved reports</span><strong>{reports.length}</strong></button></div>
      <div className="sidebar-bottom"><div className="connection-indicator"><span className={githubToken ? "dot online" : "dot"} />{githubToken ? `GitHub · ${safeString(githubAccount?.login || "connected")}` : "GitHub needs reconnect"}</div><div className="profile-row"><span className="avatar">{(user.displayName || user.email || "G").slice(0, 1).toUpperCase()}</span><span className="profile-copy">{safeString(user.displayName || user.email || "Signed-in user")}<small>Firebase account</small></span></div></div>
    </aside>

    <div className="main-column">
      <header className={route === "settings" || route === "reports" ? "topbar title-action-topbar" : "topbar"}><div className="topbar-left">{route !== "overview" && route !== "mcp" && route !== "analyze" && route !== "settings" && route !== "reports" && <button className="secondary-button mcp-navigation-button" type="button" onClick={openMcpSetup}>Connect This MCP Locally</button>}<div className="breadcrumbs"><span>GitNexus</span><i>/</i><strong>{route === "mcp" ? "Connect This MCP Locally" : route === "reports" ? "Saved reports" : NAV_ITEMS.find(([key]) => key === route)?.[1] || "Overview"}</strong></div>{(route === "analyze" || route === "settings" || route === "reports") && <button className="secondary-button mcp-navigation-button title-action-mcp-button" type="button" onClick={openMcpSetup}>Connect This MCP Locally</button>}</div><div className="topbar-right"><span className="repository-count-info"><strong>{repositories.length}</strong>{" "}<span>Accessible Repositories</span></span><button className="secondary-button dashboard-logout" onClick={() => void signOut()} aria-label="Logout">Logout</button></div></header>
      <main className="page-content">
        {(pageError || notice) && <div className={pageError ? "banner error-banner" : "banner success-banner success-overlay"} role={pageError ? "alert" : "status"}>{pageError || notice}<button aria-label="Dismiss message" onClick={() => { setPageError(""); setNotice(""); }}>×</button></div>}
        {repositoryTruncated && <div className="banner warning-banner">The repository list reached its pagination limit; some repositories may be omitted.</div>}
        {route === "overview" && <Overview user={user} githubToken={githubToken} repositories={repositories} repositoryControls={repositoryControls} onNavigate={navigate} />}
        {route === "mcp" && <section className="page-section mcp-page"><button className="text-button mcp-back-button" type="button" onClick={() => navigate(mcpReturnRoute === "reports" || NAV_ITEMS.some(([key]) => key === mcpReturnRoute) ? mcpReturnRoute : "overview")}>← Back to dashboard</button><MCPSetupGuide /></section>}
        {route === "analyze" && <section className="page-section"><PageTitle kicker="ANALYSIS WORKSPACE" title="Run an analysis" subtitle={selectedRepository ? `Repository · ${selectedRepository}` : "Choose an accessible repository to begin."} /><div className="analysis-page-repo-picker">{repositoryPicker}</div><div className="tool-layout"><div className="tool-list" aria-label="Analysis tools">{TOOL_DEFINITIONS.map((tool) => <button key={tool.name} onClick={() => setSelectedTool(tool.name)} className={selectedTool === tool.name ? "tool-choice selected" : "tool-choice"}><span className="tool-symbol">{tool.title.slice(0, 1)}</span><span>{tool.title}<small>{tool.category}</small></span></button>)}</div><div className="tool-workspace"><AnalysisForm key={selectedTool} selected={selectedTool} repository={selectedRepository} busy={analysisBusy} onRun={runAnalysis} />{analysis && <ReportView report={analysis} onSave={saveCurrentReport} />}</div></div></section>}
        {route === "reports" && <section id="saved-reports" className="page-section" tabIndex={-1}><PageTitle kicker="PERSONAL HISTORY" title="Saved reports" subtitle="Reports stored under your verified Firebase account." />{pageBusy && <LoadingState label="Loading saved reports" />}{!pageBusy && reports.length === 0 && <EmptyState title="No saved reports yet" body="Run an analysis and choose Save report. New results are not saved automatically." />}{reports.length > 0 && <div className="report-history">{reports.map((item) => <div className="history-row" key={item.report_id}><button className="history-open" onClick={() => void openSavedReport(item.report_id)}><span className="history-icon">▤</span><span><strong>{item.tool?.replaceAll("_", " ")}</strong><small>{item.repository} · {item.created_at ? new Date(item.created_at).toLocaleString() : "Saved report"}</small></span><span aria-hidden="true">→</span></button><button className="report-delete-button" aria-label={`Delete ${item.tool?.replaceAll("_", " ")} report for ${item.repository}`} onClick={() => void deleteSavedReport(item.report_id)} disabled={deletingReportId === item.report_id}>{deletingReportId === item.report_id ? "Deleting…" : "Delete"}</button></div>)}</div>}</section>}
        {route === "settings" && <section className="page-section"><PageTitle kicker="ACCOUNT" title="Settings" subtitle="Authentication and data access for this workspace." /><div className="settings-grid"><section className="settings-card"><div className="settings-icon">◉</div><div><h3>Firebase Authentication</h3><p>Signed in as {safeString(user.email || user.displayName || "your Firebase account")}.</p><span className="status-pill">FIREBASE ACCOUNT SIGNED IN</span>{backendVerified && <span className="status-pill">BACKEND SESSION VERIFIED</span>}</div></section><section className="settings-card"><div className="settings-icon">⌘</div><div><h3>GitHub connection</h3><p>Connected as {safeString(githubAccount?.login)}. Authorized public repositories are loaded for this session. The OAuth token remains in memory only.</p></div></section><section className="settings-card"><div className="settings-icon">▤</div><div><h3>Saved data</h3><p>{reports.length} saved report{reports.length === 1 ? "" : "s"}; {savedRepositories.length} saved repositor{savedRepositories.length === 1 ? "y" : "ies"}. Data is scoped to your verified Firebase UID. No expiry or automatic deletion is implemented.</p><div id="saved-repositories" className="saved-repository-section" tabIndex={-1}><h4>Saved repositories</h4>{savedRepositories.length ? <ul>{savedRepositories.map((item) => <li key={`${item.owner}/${item.repository}`}>{item.owner}/{item.repository}</li>)}</ul> : <p>No saved repositories yet.</p>}</div><button className="text-button" onClick={() => void refreshSavedData()} disabled={pageBusy}>Refresh data</button></div></section><section className="settings-card signout-card"><div><h3>End this session</h3><p>Sign out of Firebase Authentication and clear the in-memory GitHub credential.</p></div><button className="danger-button" onClick={() => void signOut()}>Sign out</button></section></div></section>}
      </main>
      <footer className="footer"><span>Shreyes/26</span></footer>
    </div>
  </div>;
}

function Overview({ user, githubToken, repositories, repositoryControls, onNavigate }) {
  return <section className="page-section overview-page"><div className="welcome-row"><div><p className="eyebrow">REPOSITORY INTELLIGENCE</p><h1>Good to see you{user.displayName ? `, ${safeString(user.displayName.split(" ")[0])}` : ""}.</h1><p className="page-subtitle">Choose a repository and inspect its evidence with six focused analysis tools.</p></div></div>
    <div className="overview-repo-picker">{repositoryControls}</div>
    <div className="section-heading tools-heading"><div><p className="eyebrow">ANALYSIS SUITE</p><h2>Six focused tools</h2></div><button className="text-button" onClick={() => onNavigate("analyze")}>Open analysis workspace →</button></div>
    <div className="overview-tools">{TOOL_DEFINITIONS.map((tool, index) => <button className="overview-tool" key={tool.name} onClick={() => onNavigate("analyze")}><span className={`tool-tile tile-${index + 1}`}>{tool.title.slice(0, 1)}</span><span><strong>{tool.title}</strong><small>{tool.description}</small></span><span className="tool-arrow">↗</span></button>)}</div>
    {githubToken && repositories.length === 0 && <EmptyState title="No public repositories returned" body="This account may not own public repositories, or GitHub returned an empty result. Private repositories are not requested by this read-only OAuth scope." />}
  </section>;
}

function PageTitle({ kicker, title, subtitle }) {
  return <div className="page-title"><p className="eyebrow">{kicker}</p><h1>{title}</h1><p className="page-subtitle">{subtitle}</p></div>;
}

function ReportView({ report, onSave }) {
  const warnings = reportWarnings(report);
  const title = TOOL_DEFINITIONS.find((tool) => tool.name === report.tool)?.title || "Repository analysis";
  return <section className="report-panel" aria-label="Analysis result">
    <div className="report-header"><div><p className="eyebrow">ANALYSIS RESULT</p><h2>{title}</h2><p>{safeString(report.repository)}</p></div><button className="secondary-button" onClick={onSave}>Save report</button></div>
    <ReportOverview report={report} />
    {warnings.length > 0 && <div className="report-warnings" role="note"><strong>Data limits and notes</strong><ul>{warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></div>}
    <ToolReport report={report} />
    <details className="technical-evidence technical-evidence-highlight"><summary>Technical evidence <span>View the original analysis report and source details</span></summary><div className="technical-evidence-body"><JsonValue value={report} /></div></details>
  </section>;
}

const HEALTH_SECTIONS = [
  ["Repository Overview", ["repository_metadata"]],
  ["Repository Status", ["maintenance_state"]],
  ["Project Structure", ["repository_structure", "language_profile"]],
  ["Documentation Status", ["readme_presence", "documentation_presence"]],
  ["Recent Activity", ["recent_activity"]],
];

function ReportOverview({ report }) {
  const name = safeString(report.repository) || "the selected repository";
  const count = (value) => Number.isFinite(value) ? value.toLocaleString() : null;
  let summary = `This report reviews ${name} using the evidence available to this analysis.`;
  let metrics = [];
  let tone = "neutral";
  switch (report.tool) {
    case "repo_health_check": {
      const findings = Array.isArray(report.findings) ? report.findings : [];
      const attention = findings.filter((item) => item.status === "attention").length;
      const missing = findings.filter((item) => item.status === "missing").length;
      const unavailable = findings.filter((item) => item.status === "unavailable" || item.status === "partial").length;
      summary = findings.length ? `The check reviewed repository settings, structure, documentation and recent activity. ${attention + missing} area${attention + missing === 1 ? "" : "s"} ${attention + missing === 1 ? "is" : "are"} marked for attention; ${unavailable} ${unavailable === 1 ? "has" : "have"} incomplete or unavailable evidence.` : `No repository health findings were returned for ${name}.`;
      metrics = [["Areas reviewed", count(findings.length)], ["For attention", count(attention + missing)], ["Activity window", count(report.activity_window_days) ? `${count(report.activity_window_days)} days` : null]];
      tone = attention + missing ? "warning" : unavailable ? "neutral" : "positive";
      break;
    }
    case "duplicate_issue_detector": {
      const candidates = Array.isArray(report.candidates) ? report.candidates : [];
      summary = candidates.length ? `${candidates.length} possible issue match${candidates.length === 1 ? "" : "es"} met the selected similarity threshold. These are review candidates, not confirmed duplicates.` : "No possible issue matches met the selected similarity threshold in the issues examined.";
      metrics = [["Issues examined", count(report.issues_considered)], ["Comparisons", count(report.comparisons_performed)], ["Possible matches", count(candidates.length)]];
      tone = candidates.length ? "warning" : "positive";
      break;
    }
    case "commit_impact_analyzer": {
      const files = Array.isArray(report.directly_changed_files) ? report.directly_changed_files : [];
      const areas = Array.isArray(report.potentially_impacted_areas) ? report.potentially_impacted_areas : [];
      summary = `Commit ${safeString(report.commit_sha).slice(0, 12) || "(identifier unavailable)"} changed ${files.length} file${files.length === 1 ? "" : "s"}. ${areas.length} path-based area${areas.length === 1 ? "" : "s"} are suggested for review; these groupings do not establish runtime impact.`;
      metrics = [["Changed files", count(files.length)], ["Review areas", count(areas.length)], ["Commit type", report.is_merge_commit === true ? "Merge commit" : report.is_merge_commit === false ? "Single-parent commit" : null]];
      tone = files.length ? "neutral" : "warning";
      break;
    }
    case "ci_failure_diagnoser": {
      const findings = Array.isArray(report.findings) ? report.findings : [];
      summary = findings.length ? `The analysis found ${findings.length} workflow or job result${findings.length === 1 ? "" : "s"} to inspect across ${count(report.runs_analyzed) ?? "an unknown number of"} analyzed runs. Explanations are hypotheses based on available logs.` : `No relevant workflow or job findings were returned for ${name}.`;
      metrics = [["Runs analyzed", count(report.runs_analyzed)], ["Findings", count(findings.length)], ["Logs limited", report.logs_truncated || report.requests_limited ? "Yes" : report.logs_truncated === false && report.requests_limited === false ? "No" : null]];
      tone = findings.some((finding) => ["failure", "failed", "timed_out", "action_required"].includes(finding.conclusion)) ? "problem" : findings.some((finding) => ["cancelled", "neutralized"].includes(finding.conclusion)) ? "warning" : findings.length ? "neutral" : "positive";
      break;
    }
    case "pr_review_analyzer": {
      const findings = Array.isArray(report.findings) ? report.findings : [];
      const files = Array.isArray(report.files) ? report.files : [];
      summary = `Pull request #${count(report.pull_number) ?? "?"} changed ${count(report.changed_files_reported) ?? count(files.length) ?? "an unknown number of"} file${(report.changed_files_reported ?? files.length) === 1 ? "" : "s"}. The analyzer produced ${findings.length} heuristic review prompt${findings.length === 1 ? "" : "s"}; these are not confirmed defects.`;
      metrics = [["Files reviewed", count(files.length)], ["Review prompts", count(findings.length)], ["PR status", safeString(report.state) || null]];
      tone = findings.some((item) => item.severity === "high") ? "warning" : "neutral";
      break;
    }
    case "contribution_analyzer": {
      summary = report.history_status === "empty_or_unavailable" ? `Commit history for ${name} was empty or unavailable, so contributor activity cannot be determined from this result.` : `${count(report.total_observed_commits) ?? 0} unique commits were observed in the selected window from ${count(report.distinct_contributors_observed) ?? 0} attributed contributor group${report.distinct_contributors_observed === 1 ? "" : "s"}. Commit counts describe recorded activity, not effort or productivity.`;
      metrics = [["Observed commits", count(report.total_observed_commits)], ["Contributor groups", count(report.distinct_contributors_observed)], ["Window", report.window_start_utc && report.window_end_utc ? `${safeString(report.window_start_utc).slice(0, 10)} to ${safeString(report.window_end_utc).slice(0, 10)} UTC` : null]];
      tone = report.commit_count_is_complete === false || report.history_status === "empty_or_unavailable" ? "warning" : "neutral";
      break;
    }
    default: break;
  }
  return <section className={`report-overview tone-${tone}`} aria-labelledby="report-overview-title"><div><p className="report-section-kicker">OVERVIEW</p><h3 id="report-overview-title">What this report found</h3><p>{summary}</p></div>{metrics.filter(([, value]) => value !== null && value !== undefined && value !== "").length > 0 && <div className="report-metrics">{metrics.filter(([, value]) => value !== null && value !== undefined && value !== "").map(([label, value]) => <div className="report-metric" key={label}><strong>{value}</strong><span>{label}</span></div>)}</div>}</section>;
}

function ReportSection({ title, description, children, className = "" }) {
  return <section className={`report-section ${className}`}><div className="report-section-heading"><h3>{title}</h3>{description && <p>{description}</p>}</div>{children}</section>;
}

function ReportStatus({ value, children }) {
  const status = String(value || "neutral").toLowerCase();
  const tone = ["positive", "observed", "available", "low", "info", "open", "success"].includes(status) ? "positive" : ["attention", "missing", "partial", "warning", "medium", "cancelled", "timed_out", "in_progress", "draft"].includes(status) ? "warning" : ["high", "failure", "failed", "error", "unavailable", "closed"].includes(status) ? "problem" : "neutral";
  return <span className={`report-status report-status-${tone}`}>{children || status.replaceAll("_", " ")}</span>;
}

function ReportList({ items, empty = "No findings were returned." }) {
  if (!Array.isArray(items) || !items.length) return <p className="report-empty-note">{empty}</p>;
  return <ul className="report-bullet-list">{items.map((item, index) => <li key={index}>{safeString(item)}</li>)}</ul>;
}

function formatStat(value) { return Number.isFinite(value) ? value.toLocaleString() : "Not provided"; }
function ReportLink({ href, children }) { return typeof href === "string" && /^https:\/\//.test(href) ? <a className="report-link" href={href} target="_blank" rel="noreferrer">{children}</a> : <span>{children}</span>; }

function ToolReport({ report }) {
  switch (report.tool) {
    case "repo_health_check": return <HealthReport report={report} />;
    case "duplicate_issue_detector": return <DuplicateReport report={report} />;
    case "commit_impact_analyzer": return <CommitReport report={report} />;
    case "ci_failure_diagnoser": return <CIReport report={report} />;
    case "pr_review_analyzer": return <PRReport report={report} />;
    case "contribution_analyzer": return <ContributionReportView report={report} />;
    default: return <ReportSection title="Analysis details"><p className="report-empty-note">This report type does not have a dedicated presentation yet. Open Technical evidence to inspect the returned data.</p></ReportSection>;
  }
}

function HealthReport({ report }) {
  const findings = Array.isArray(report.findings) ? report.findings : [];
  const byKey = new Map(findings.map((finding) => [finding.key, finding]));
  const recommendations = findings.filter((finding) => ["attention", "missing"].includes(finding.status));
  return <>
    {HEALTH_SECTIONS.map(([title, keys]) => <ReportSection title={title} key={title}><div className="report-finding-grid">{keys.map((key) => byKey.get(key)).filter(Boolean).map((finding) => <article className="report-finding" key={finding.key}><div className="report-finding-title"><h4>{({ repository_metadata: "Repository details", maintenance_state: "Maintenance signals", readme_presence: "README", repository_structure: "File and folder structure", documentation_presence: "Documentation files", language_profile: "Languages", recent_activity: "Recent commit activity" })[finding.key] || "Finding"}</h4><ReportStatus value={finding.status} /></div><p>{safeString(finding.summary) || "No summary was provided."}</p></article>)}</div>{!keys.some((key) => byKey.has(key)) && <p className="report-empty-note">No finding was returned for this section.</p>}</ReportSection>)}
    <ReportSection title="Recommendations" description="Practical review prompts based only on findings marked for attention or missing.">{recommendations.length ? <ul className="report-recommendations">{recommendations.map((finding) => <li key={finding.key}><strong>{({ maintenance_state: "Review repository status", readme_presence: "Consider adding a README", documentation_presence: "Review project documentation", recent_activity: "Review the activity window", repository_structure: "Review the available structure", language_profile: "Review the available language data" })[finding.key] || "Review this finding"}</strong><span>{safeString(finding.summary)}</span></li>)}</ul> : <p className="report-empty-note">No specific improvements were flagged by the available evidence.</p>}<p className="report-note">This report does not calculate an overall repository health score.</p></ReportSection>
  </>;
}

function DuplicateReport({ report }) {
  const candidates = Array.isArray(report.candidates) ? report.candidates : [];
  return <>
    <ReportSection title="Potentially similar issues" description="Similarity helps prioritize manual review; it does not confirm that issues are duplicates.">
      {candidates.length ? <div className="report-card-list">{candidates.map((candidate, index) => <article className="report-candidate" key={`${candidate.issue_number}-${candidate.compared_issue_number}-${index}`}><div className="report-finding-title"><h4><ReportLink href={candidate.issue_url}>Issue #{candidate.issue_number}</ReportLink> <span>may match</span> <ReportLink href={candidate.compared_issue_url}>#{candidate.compared_issue_number}</ReportLink></h4><ReportStatus value="warning">Review candidate</ReportStatus></div><div className="report-inline-metrics"><span><strong>{Number.isFinite(candidate.similarity_score) ? `${(candidate.similarity_score * 100).toFixed(1)}%` : "Not provided"}</strong> overall similarity</span><span>Title: {Number.isFinite(candidate.title_similarity) ? `${(candidate.title_similarity * 100).toFixed(1)}%` : "Not provided"}</span><span>Description: {Number.isFinite(candidate.description_similarity) ? `${(candidate.description_similarity * 100).toFixed(1)}%` : "Not available"}</span></div><p>{safeString(candidate.explanation)}</p>{Array.isArray(candidate.evidence) && candidate.evidence.length > 0 && <ul className="report-evidence-list">{candidate.evidence.map((evidence, evidenceIndex) => <li key={evidenceIndex}><strong>{evidence.field === "title" ? "Title match" : evidence.field === "description" ? "Description match" : "Text match"}:</strong> {safeString(evidence.explanation)}{Array.isArray(evidence.shared_terms) && evidence.shared_terms.length > 0 && <span className="report-shared-terms">Shared terms: {evidence.shared_terms.map(safeString).join(", ")}</span>}</li>)}</ul>}</article>)}</div> : <p className="report-empty-note">No potential matches were returned for the issues examined.</p>}
    </ReportSection>
    <ReportSection title="Suggested review" description="Check both issue contexts and decide whether they describe the same underlying request."><p>Compare the linked issues, their current status, and any distinct details before deciding whether to link or consolidate them. The analyzer does not label any issue as a confirmed duplicate.</p></ReportSection>
  </>;
}

function CommitReport({ report }) {
  const files = Array.isArray(report.directly_changed_files) ? report.directly_changed_files : [];
  const areas = Array.isArray(report.potentially_impacted_areas) ? report.potentially_impacted_areas : [];
  return <>
    <ReportSection title="Commit details"><p className="report-commit-message">{safeString(report.message) || "Commit message not provided."}</p><p><ReportLink href={report.commit_url}>{safeString(report.commit_sha) || "Commit identifier unavailable"}</ReportLink></p><div className="report-inline-metrics"><span>Authored: {safeString(report.author_date) || "Not provided"}</span><span>Committed: {safeString(report.committer_date) || "Not provided"}</span><span>Parents: {Array.isArray(report.parent_shas) ? report.parent_shas.length : "Not provided"}</span></div><p>Commit totals — additions: {formatStat(report.commit_additions)}, deletions: {formatStat(report.commit_deletions)}, total changes: {formatStat(report.commit_changes)}.</p>{report.is_merge_commit && <p className="report-note">This is a merge commit. The report describes returned file evidence and does not infer which parent introduced each change.</p>}</ReportSection>
    <ReportSection title="Files changed directly" description="These paths are reported as changed by the commit. Unavailable statistics are shown as not provided.">{files.length ? <div className="report-table-wrap"><table className="report-table"><thead><tr><th>File</th><th>Change</th><th>Added</th><th>Deleted</th><th>Changes</th></tr></thead><tbody>{files.map((file, index) => <tr key={`${file.path}-${index}`}><td><code>{safeString(file.path)}</code>{file.previous_path && <small>Previously: <code>{safeString(file.previous_path)}</code></small>}</td><td><ReportStatus value={file.status}>{safeString(file.status)}</ReportStatus></td><td>{formatStat(file.additions)}</td><td>{formatStat(file.deletions)}</td><td>{formatStat(file.changes)}</td></tr>)}</tbody></table></div> : <p className="report-empty-note">No changed-file details were available.</p>}</ReportSection>
    <ReportSection title="Areas suggested for review" description="These are deterministic path-based groupings inferred from changed files, not confirmed runtime impact.">{areas.length ? <div className="report-card-list">{areas.map((area, index) => <article className="report-finding" key={`${area.kind}-${area.name}-${index}`}><div className="report-finding-title"><h4>{safeString(area.name) || "Unnamed area"}</h4><ReportStatus value="info">{safeString(area.kind)} grouping</ReportStatus></div><p>{safeString(area.explanation)}</p><p>{formatStat(area.file_count)} directly changed file(s) support this grouping.</p></article>)}</div> : <p className="report-empty-note">No path-based review areas were identified.</p>}</ReportSection>
    <ReportSection title="Recommendations"><p>Review the directly changed paths first, then use the listed directory or file-type groupings as navigation hints. This report does not establish runtime dependency, execution, or breakage effects.</p></ReportSection>
  </>;
}

function CIReport({ report }) {
  const findings = Array.isArray(report.findings) ? report.findings : [];
  return <>
    <ReportSection title="Workflow results" description="Observed workflow and job outcomes are separated from possible explanations.">
      {findings.length ? <div className="report-card-list">{findings.map((finding, index) => <article className="report-finding ci-finding" key={`${finding.run_id}-${finding.job_id}-${index}`}>
        <div className="report-finding-title"><h4><ReportLink href={finding.run_url}>{safeString(finding.workflow_name) || `Workflow run ${finding.run_number ?? finding.run_id}`}</ReportLink></h4><ReportStatus value={finding.conclusion || finding.run_status}>{safeString(finding.conclusion || finding.run_status)}</ReportStatus></div>
        <p>{safeString(finding.job_name) || "Job name unavailable"}{finding.step_name ? ` · ${safeString(finding.step_name)}` : ""}</p>
        <div className="ci-report-block"><strong>Observed facts</strong><ReportList items={finding.facts} empty="No additional facts were extracted." /></div>
        {Array.isArray(finding.excerpts) && finding.excerpts.length > 0 && <div className="ci-report-block"><strong>Relevant log excerpts</strong>{finding.excerpts.map((excerpt, excerptIndex) => <pre className="report-excerpt" key={excerptIndex}>{safeString(excerpt)}</pre>)}</div>}
        {Array.isArray(finding.possible_explanations) && finding.possible_explanations.length > 0 && <div className="ci-report-block hypothesis"><strong>Possible explanations (not confirmed)</strong><ReportList items={finding.possible_explanations} /></div>}
        {Array.isArray(finding.suggestions) && finding.suggestions.length > 0 && <div className="ci-report-block"><strong>Suggested troubleshooting</strong><ReportList items={finding.suggestions} /></div>}
        <p className="report-note">Log availability: {safeString(finding.log_status) || "not reported"}.</p>
      </article>)}</div> : <p className="report-empty-note">No workflow findings were returned.</p>}
    </ReportSection>
    <ReportSection title="Next steps">{findings.length ? <p>Open the linked workflow run and compare its failing step with the redacted log evidence. Treat possible causes as hypotheses until confirmed against the workflow and code.</p> : <p className="report-empty-note">No workflow-specific troubleshooting steps were returned.</p>}</ReportSection>
  </>;
}

function PRReport({ report }) {
  const findings = Array.isArray(report.findings) ? report.findings : [];
  const files = Array.isArray(report.files) ? report.files : [];
  return <>
    <ReportSection title="Pull request overview"><p><ReportLink href={report.pull_url}>#{report.pull_number} · {safeString(report.title)}</ReportLink></p><div className="report-inline-metrics"><span>Status: {safeString(report.state) || "Not provided"}</span><span>{report.draft ? "Draft" : "Not a draft"}</span><span>{report.merged ? "Merged" : "Not merged"}</span><span>Files returned: {files.length}{Number.isFinite(report.changed_files_reported) ? ` of ${report.changed_files_reported} reported` : ""}</span></div></ReportSection>
    <ReportSection title="Review prompts" description="Every item below is a heuristic prompt based on the shown diff evidence, not a confirmed bug or complete security audit.">{findings.length ? <div className="report-card-list">{findings.map((finding, index) => <article className="report-finding pr-finding" key={`${finding.path}-${finding.finding_type}-${index}`}><div className="report-finding-title"><h4>{safeString(finding.finding_type).replaceAll("_", " ") || "Review prompt"}</h4><ReportStatus value={finding.severity}>{safeString(finding.severity)} severity</ReportStatus></div><p><code>{safeString(finding.path)}</code>{finding.previous_path ? ` (previously ${safeString(finding.previous_path)})` : ""}</p><p>Confidence: <strong>{safeString(finding.confidence) || "Not reported"}</strong>{finding.line_number != null ? ` · Line ${finding.line_number}` : finding.diff_reference ? ` · ${safeString(finding.diff_reference)}` : " · No line reference provided"}</p><p>{safeString(finding.explanation)}</p>{Array.isArray(finding.evidence) && finding.evidence.length > 0 && <div className="ci-report-block"><strong>Diff evidence</strong>{finding.evidence.map((evidence, evidenceIndex) => <pre className="report-excerpt" key={evidenceIndex}>{`${safeString(evidence.side)}${evidence.line_number != null ? ` · line ${evidence.line_number}` : ""}: ${safeString(evidence.excerpt)}`}</pre>)}</div>}<p className="report-recommendation"><strong>Suggested review action:</strong> {safeString(finding.suggested_action)}</p></article>)}</div> : <p className="report-empty-note">No review prompts were returned for the available diff.</p>}</ReportSection>
    <ReportSection title="Changed files" description="Patch availability is reported separately; missing patch data does not mean a file is binary.">{files.length ? <div className="report-table-wrap"><table className="report-table"><thead><tr><th>Path</th><th>Change</th><th>Patch details</th><th>Changes</th></tr></thead><tbody>{files.map((file, index) => <tr key={`${file.path}-${index}`}><td><code>{safeString(file.path)}</code>{file.previous_path && <small>Previously: <code>{safeString(file.previous_path)}</code></small>}</td><td>{safeString(file.status)}</td><td>{safeString(file.patch_status)}</td><td>{formatStat(file.changes)}</td></tr>)}</tbody></table></div> : <p className="report-empty-note">No file summaries were available.</p>}</ReportSection>
    <ReportSection title="Suggested review"><p>Use each prompt to guide a manual review of the cited diff lines and file context. A prompt is not proof of a vulnerability, defect, or missing test coverage.</p></ReportSection>
  </>;
}

function ContributionReportView({ report }) {
  const groups = Array.isArray(report.contributors) ? report.contributors : [];
  const unlinked = Array.isArray(report.unlinked_author_groups) ? report.unlinked_author_groups : [];
  const ranked = Array.isArray(report.top_contributors) ? report.top_contributors : [...groups, ...unlinked];
  const periods = Array.isArray(report.activity_periods) ? report.activity_periods : [];
  const maxCount = periods.reduce((max, period) => Math.max(max, Number.isFinite(period.commit_count) ? period.commit_count : 0), 0);
  const contributorName = (contributor) => contributor.identity_type === "github_login" && contributor.github_login ? contributor.github_login : "Unlinked author metadata";
  return <>
    <ReportSection title="Contributor distribution" description="Counts are commits recorded in the selected window. They do not measure effort, quality, ownership, or productivity.">{ranked.length ? <div className="report-table-wrap"><table className="report-table"><thead><tr><th>Contributor identity</th><th>Recorded commits</th><th>Share of observed commits</th></tr></thead><tbody>{ranked.map((person, index) => <tr key={`${person.github_login || "unlinked"}-${index}`}><td><strong>{safeString(contributorName(person))}{person.identity_type === "unlinked_author_metadata" ? ` #${index + 1}` : ""}</strong>{person.is_bot === true && <small>Provider identifies this account as a bot.</small>}{person.identity_type === "unlinked_author_metadata" && <small>Commit metadata only; not a confirmed person{person.author_names?.length ? ` · name: ${person.author_names.map(safeString).join(", ")}` : ""}{person.author_emails?.length ? ` · email: ${person.author_emails.map(safeString).join(", ")}` : ""}</small>}</td><td>{formatStat(person.commit_count)}</td><td>{Number.isFinite(person.percent_of_observed_commits) ? `${person.percent_of_observed_commits.toFixed(1)}%` : "Not provided"}</td></tr>)}</tbody></table></div> : <p className="report-empty-note">No contributor identity groups were returned.</p>}{unlinked.length > 0 && <p className="report-note">Unlinked author-metadata groups are separate from GitHub accounts.</p>}{report.unattributed_commit_count > 0 && <p className="report-note">{report.unattributed_commit_count} observed commit(s) could not be attributed ({Number.isFinite(report.unattributed_percent) ? `${report.unattributed_percent.toFixed(1)}%` : "percentage unavailable"} of observed commits).</p>}{report.other_github_contributors && <p className="report-note">Additional GitHub contributor groups: {report.other_github_contributors.identity_group_count} groups, {report.other_github_contributors.commit_count} commits ({report.other_github_contributors.percent_of_observed_commits.toFixed(1)}%).</p>}{report.other_unlinked_author_groups && <p className="report-note">Additional unlinked metadata groups: {report.other_unlinked_author_groups.identity_group_count} groups, {report.other_unlinked_author_groups.commit_count} commits ({report.other_unlinked_author_groups.percent_of_observed_commits.toFixed(1)}%).</p>}</ReportSection>
    <ReportSection title="Commit activity over time" description={`UTC ${report.bucket === "day" ? "calendar days" : "weeks beginning Monday"}; only periods with observed activity are shown.`}>{periods.length ? <div className="activity-period-list">{periods.map((period, index) => <div className="activity-period" key={`${period.start_utc}-${index}`}><div><strong>{safeString(period.start_utc).slice(0, 10)}</strong><span>{safeString(period.end_utc).slice(0, 10)} UTC · {formatStat(period.commit_count)} commit(s)</span></div><div className="activity-period-track" aria-hidden="true"><span style={{ width: `${maxCount > 0 ? Math.max(4, period.commit_count / maxCount * 100) : 0}%` }} /></div></div>)}</div> : <p className="report-empty-note">No periods with recorded activity were returned.</p>}{Array.isArray(report.highest_activity_periods) && report.highest_activity_periods.length > 0 && <p className="report-note">Highest observed activity: {report.highest_activity_periods.map((item) => safeString(item).slice(0, 10)).join(", ")} ({report.highest_period_commit_count} commits in each listed period).</p>}{Array.isArray(report.lowest_nonzero_activity_periods) && report.lowest_nonzero_activity_periods.length > 0 && <p className="report-note">Lowest non-zero observed activity: {report.lowest_nonzero_activity_periods.map((item) => safeString(item).slice(0, 10)).join(", ")} ({report.lowest_nonzero_period_commit_count} commits in each listed period).</p>}</ReportSection>
    <ReportSection title="Data completeness and interpretation"><p>{report.commit_count_is_complete === true ? "The service marks the observed commit count complete for the selected bounded request." : "The observed commit count may be incomplete because the request reached a data or provider limit."} Contributor identities are based on linked GitHub accounts or explicitly labeled unlinked author metadata. {report.merge_commits_observed} merge commits were observed; {report.duplicate_commit_records_ignored} duplicate records were ignored.</p></ReportSection>
    <ReportSection title="Practical interpretation"><p>Use these counts to understand recorded commit activity in the selected UTC window. They should not be used to rank people's value, skill, performance, or effort.</p></ReportSection>
  </>;
}

function EmptyState({ title, body }) {
  return <div className="empty-state"><span className="empty-icon">⌕</span><h3>{title}</h3><p>{body}</p></div>;
}

function LoadingState({ label }) {
  return <div className="loading-state" role="status"><span className="spinner" />{label}</div>;
}

export default App;
