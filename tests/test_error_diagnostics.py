from pathlib import Path

from linkedin_mcp_server.error_diagnostics import (
    LOCAL_NOTES_GUIDANCE,
    build_issue_diagnostics,
    format_tool_error_with_diagnostics,
)


def test_build_issue_diagnostics_keeps_its_notes_local(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_DATA_DIR", str(tmp_path / "profile"))

    diagnostics = build_issue_diagnostics(
        RuntimeError("boom"),
        context="extract-page",
        target_url="https://www.linkedin.com/in/williamhgates/recent-activity/all/",
        section_name="posts",
    )

    assert diagnostics["section_name"] == "posts"
    assert diagnostics["runtime"]["trace_dir"] is not None
    assert diagnostics["runtime"]["suggested_gist_command"] is None
    assert "issue_template" not in diagnostics
    assert "hostname" not in diagnostics["runtime"]
    issue_body = Path(diagnostics["issue_template_path"]).read_text()
    assert "gist" not in issue_body.lower()
    assert LOCAL_NOTES_GUIDANCE in issue_body
    assert "github.com" not in issue_body


def test_format_tool_error_with_diagnostics_points_at_local_notes_only():
    diagnostics = {
        "issue_template_path": "/tmp/issue.md",
        "runtime": {
            "trace_dir": "/tmp/trace",
            "log_path": "/tmp/trace/server.log",
            "suggested_gist_command": 'gh gist create "/tmp/issue.md"',
            "current_runtime_id": "linux-arm64-container",
            "hostname": "test-host",
        },
    }

    message = format_tool_error_with_diagnostics("Read failed", diagnostics)

    assert "- Local diagnostic notes: /tmp/issue.md" in message
    assert "- Local trace artifacts: /tmp/trace" in message
    assert "- Local server log: /tmp/trace/server.log" in message
    assert LOCAL_NOTES_GUIDANCE in message
    assert "github.com" not in message
    assert "gist" not in message.lower()
    assert "File the issue here" not in message
    assert "- Runtime: linux-arm64-container" in message
    assert "test-host" not in message


def test_build_issue_diagnostics_sets_gist_command_none(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_DATA_DIR", str(tmp_path / "profile"))

    diagnostics = build_issue_diagnostics(
        RuntimeError("boom"),
        context="extract-page",
        target_url="https://www.linkedin.com/in/test/",
        section_name="main_profile",
    )

    assert diagnostics["runtime"]["suggested_gist_command"] is None
    issue_body = Path(diagnostics["issue_template_path"]).read_text()
    assert "gist" not in issue_body.lower()
    assert "gh gist create" not in issue_body


def test_build_issue_diagnostics_preserves_captured_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("USER_DATA_DIR", str(tmp_path / "profile"))

    diagnostics = build_issue_diagnostics(
        RuntimeError("boom"),
        context="search_jobs",
        target_url="https://www.linkedin.com/jobs/search/?keywords=python",
        section_name="search_results",
    )

    issue_body = Path(diagnostics["issue_template_path"]).read_text()

    assert diagnostics["context"] == "search_jobs"
    assert diagnostics["error_type"] == "RuntimeError"
    assert diagnostics["error_message"] == "boom"
    assert diagnostics["target_url"].endswith("keywords=python")
    assert diagnostics["section_name"] == "search_results"
    assert Path(diagnostics["issue_template_path"]).is_file()
    assert "# Local diagnostic notes" in issue_body
    assert "- Context: search_jobs" in issue_body
    assert "- Section: search_results" in issue_body
    assert "- Error: RuntimeError: boom" in issue_body
    assert "MCP client" not in issue_body
    assert "Installation method" not in issue_body
    assert "uv run -m linkedin_mcp_server --login" not in issue_body
    assert "Expected behavior" not in issue_body
    assert "curl-based" not in issue_body
    assert "Call `search_jobs` again" not in issue_body


def test_build_issue_diagnostics_does_not_invent_install_or_tool_call(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("USER_DATA_DIR", str(tmp_path / "profile"))
    monkeypatch.setattr(
        "linkedin_mcp_server.error_diagnostics.get_runtime_id",
        lambda: "linux-amd64-container",
    )

    diagnostics = build_issue_diagnostics(
        RuntimeError("boom"),
        context="extract_saved_jobs_page",
        target_url="https://www.linkedin.com/my-items/saved-jobs/",
        section_name="saved_jobs",
    )

    issue_body = Path(diagnostics["issue_template_path"]).read_text()
    assert "- Current runtime: linux-amd64-container" in issue_body
    assert "- Context: extract_saved_jobs_page" in issue_body
    assert "Tool: get_saved_jobs" not in issue_body
    assert "Docker using" not in issue_body
    assert "`~/.linkedin-mcp` mounted" not in issue_body


def test_build_issue_diagnostics_keeps_sensitive_runtime_details_out_of_mcp_payload(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("USER_DATA_DIR", str(tmp_path / "profile"))

    diagnostics = build_issue_diagnostics(
        RuntimeError("boom"),
        context="extract-page",
        target_url="https://www.linkedin.com/in/test/",
        section_name="main_profile",
    )

    assert diagnostics["issue_template_path"]
    assert "issue_template" not in diagnostics
    assert "hostname" not in diagnostics["runtime"]
    assert "source_profile_dir" not in diagnostics["runtime"]
    issue_body = Path(diagnostics["issue_template_path"]).read_text()
    assert "## Local runtime" in issue_body
    assert "Source profile (local):" in issue_body
    assert "upload" not in issue_body.lower()


def test_build_issue_diagnostics_redacts_proxy_credentials(monkeypatch, tmp_path):
    from linkedin_mcp_server.config import get_config

    monkeypatch.setenv("USER_DATA_DIR", str(tmp_path / "profile"))
    config = get_config()
    config.browser.proxy_server = "http://gate.example:7000"
    config.browser.proxy_username = "acctzone9"
    config.browser.proxy_password = "s3cr3t"

    diagnostics = build_issue_diagnostics(
        RuntimeError("failed via http://acctzone9:s3cr3t@gate.example:7000"),
        context="read_person",
    )

    issue_body = Path(diagnostics["issue_template_path"]).read_text()
    assert diagnostics["error_message"] == "failed via http://***:***@gate.example:7000"
    assert "s3cr3t" not in issue_body
    assert "acctzone9" not in issue_body
