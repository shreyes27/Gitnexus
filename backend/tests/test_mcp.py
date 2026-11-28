from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile

from fastmcp import Client
from fastmcp.client.transports.stdio import StdioTransport

from gitnexus.mcp import server as mcp_module


EXPECTED_TOOLS = {
    "repo_health_check", "duplicate_issue_detector", "commit_impact_analyzer",
    "ci_failure_diagnoser", "pr_review_analyzer", "contribution_analyzer",
}


class FakeClient:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_mcp_initialization_registers_only_the_six_read_only_analysis_tools():
    async def list_tools():
        async with Client(mcp_module.create_mcp_server(lambda: FakeClient())) as client:
            return await client.list_tools()

    tools = asyncio.run(list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    assert all(tool.description for tool in tools)


def test_stdio_entry_point_registers_the_same_six_tools():
    async def list_tools():
        server_script = Path(__file__).parents[1] / "src" / "gitnexus" / "mcp" / "server.py"
        async with Client(server_script) as client:
            return await client.list_tools()

    tools = asyncio.run(list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS


def test_documented_module_command_registers_six_tools_over_stdio():
    backend_dir = Path(__file__).parents[1]
    diagnostics = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")

    async def list_tools():
        transport = StdioTransport(
            command=sys.executable,
            args=["-m", "gitnexus.mcp.server"],
            cwd=str(backend_dir),
            keep_alive=False,
            log_file=diagnostics,
        )
        client = Client(transport)
        try:
            async with asyncio.timeout(15):
                async with client:
                    return await client.list_tools()
        finally:
            await asyncio.wait_for(transport.close(), timeout=5)

    try:
        tools = asyncio.run(list_tools())
    except Exception as exc:
        diagnostics.seek(0)
        raise AssertionError(
            f"Documented module startup failed ({type(exc).__name__}: {exc}); "
            f"server stderr: {diagnostics.read(2000)}"
        ) from None
    finally:
        diagnostics.close()
    assert {tool.name for tool in tools} == EXPECTED_TOOLS


def test_tool_schemas_include_the_existing_contract_parameters():
    async def list_tools():
        async with Client(mcp_module.create_mcp_server(lambda: FakeClient())) as client:
            return await client.list_tools()

    schemas = {tool.name: tool.input_schema for tool in asyncio.run(list_tools())}
    assert "activity_window_days" in schemas["repo_health_check"]["properties"]
    assert "similarity_threshold" in schemas["duplicate_issue_detector"]["properties"]
    assert "commit_sha" in schemas["commit_impact_analyzer"]["properties"]
    assert "max_log_bytes_per_job" in schemas["ci_failure_diagnoser"]["properties"]
    assert "pull_number" in schemas["pr_review_analyzer"]["properties"]
    assert {"since", "until", "bucket"} <= schemas["contribution_analyzer"]["properties"].keys()
    assert schemas["repo_health_check"]["properties"]["owner"]["type"] == "string"
    assert schemas["ci_failure_diagnoser"]["properties"]["max_runs"]["type"] == "integer"
    assert schemas["contribution_analyzer"]["properties"]["since"]["format"] == "date-time"


TOOL_CASES = [
    (
        "repo_health_check", "repo_health_check", "GitHubRepositoryHealthSource",
        {"owner": "acme", "repository": "repo"},
    ),
    (
        "duplicate_issue_detector", "duplicate_issue_detector", "GitHubDuplicateIssueSource",
        {"owner": "acme", "repository": "repo"},
    ),
    (
        "commit_impact_analyzer", "commit_impact_analyzer", "GitHubCommitImpactSource",
        {"owner": "acme", "repository": "repo", "commit_sha": "a" * 40},
    ),
    (
        "ci_failure_diagnoser", "ci_failure_diagnoser", "GitHubCIFailureSource",
        {"owner": "acme", "repository": "repo"},
    ),
    (
        "pr_review_analyzer", "pr_review_analyzer", "GitHubPRReviewSource",
        {"owner": "acme", "repository": "repo", "pull_number": 12},
    ),
    (
        "contribution_analyzer", "contribution_analyzer", "GitHubContributionSource",
        {
            "owner": "acme", "repository": "repo",
            "since": datetime(2025, 1, 1, tzinfo=timezone.utc),
            "until": datetime(2025, 2, 1, tzinfo=timezone.utc),
        },
    ),
]


def _service_symbol(name):
    return {
        "repo_health_check": "repo_health_check",
        "duplicate_issue_detector": "duplicate_issue_detector",
        "commit_impact_analyzer": "commit_impact_analyzer",
        "ci_failure_diagnoser": "ci_failure_diagnoser",
        "pr_review_analyzer": "pr_review_analyzer",
        "contribution_analyzer": "contribution_analyzer",
    }[name]


def _run_tool(server, name, arguments, *, raise_on_error=True):
    async def call():
        async with Client(server) as client:
            return await client.call_tool(
                name, arguments, raise_on_error=raise_on_error
            )
    return asyncio.run(call())


def test_mcp_tools_call_the_matching_core_service_and_existing_provider_adapter(monkeypatch):
    for tool_name, service_name, adapter_name, arguments in TOOL_CASES:
        clients = []

        def client_factory():
            client = FakeClient()
            clients.append(client)
            return client

        captured = {}

        def fake_service(request, source):
            captured["request"] = request
            captured["source"] = source
            return type("Report", (), {"to_dict": lambda self: {"tool": tool_name, "repository": "acme/repo"}})()

        monkeypatch.setattr(mcp_module, _service_symbol(service_name), fake_service)
        server = mcp_module.create_mcp_server(client_factory)
        result = _run_tool(server, tool_name, arguments)
        assert result.data == {"tool": tool_name, "repository": "acme/repo"}
        assert type(captured["source"]).__name__ == adapter_name
        assert captured["source"]._client is clients[0]
        assert clients[0].closed is True
        assert captured["request"].owner == "acme"


def test_mcp_validates_contract_inputs_before_provider_calls():
    clients = []
    server = mcp_module.create_mcp_server(lambda: clients.append(FakeClient()))
    result = _run_tool(
        server, "repo_health_check", {"owner": "../bad", "repository": "repo"},
        raise_on_error=False,
    )
    assert result.is_error is True
    assert "invalid_input" in str(result.content)
    assert clients == []


def test_mcp_maps_errors_to_safe_categories_without_exposing_tokens():
    token = "ghp_" + "S" * 28

    def failing_factory():
        raise RuntimeError(f"provider leaked {token}")

    result = _run_tool(
        mcp_module.create_mcp_server(failing_factory),
        "repo_health_check", {"owner": "acme", "repository": "repo"},
        raise_on_error=False,
    )
    assert result.is_error is True
    assert "internal_error" in str(result.content)
    assert token not in str(result.content)


def test_mcp_redacts_recognizable_secrets_from_successful_service_results(monkeypatch):
    token = "ghp_" + "A" * 25

    def fake_service(_request, _source):
        return type("Report", (), {"to_dict": lambda self: {
            "tool": "repo_health_check", "repository": "acme/repo",
            "nested": [{"evidence": f"Authorization: Bearer {token}", token: "key value"}],
            "key_excerpt": "-----BEGIN RSA PRIVATE KEY-----partial-key-material",
        }})()

    monkeypatch.setattr(mcp_module, "repo_health_check", fake_service)
    result = _run_tool(
        mcp_module.create_mcp_server(lambda: FakeClient()),
        "repo_health_check", {"owner": "acme", "repository": "repo"},
    )
    assert token not in str(result.data)
    assert "[REDACTED]" in str(result.data)
    assert "partial-key-material" not in str(result.data)


def test_mcp_requires_github_token_without_touching_firebase(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(mcp_module, "load_dotenv", lambda **_kwargs: False)
    result = _run_tool(
        mcp_module.create_mcp_server(),
        "repo_health_check", {"owner": "acme", "repository": "repo"},
        raise_on_error=False,
    )
    assert result.is_error is True
    assert "authentication_required" in str(result.content)
    assert "firebase" not in str(result.content).lower()


def test_mcp_validation_errors_do_not_echo_sensitive_inputs():
    token = "ghp_" + "V" * 25
    server = mcp_module.create_mcp_server(lambda: FakeClient())
    for arguments in (
        {"owner": [token], "repository": "repo"},
        {"owner": "acme", "repository": "repo", "github_token": token},
    ):
        result = _run_tool(server, "repo_health_check", arguments, raise_on_error=False)
        assert result.is_error is True
        assert token not in str(result.content)

