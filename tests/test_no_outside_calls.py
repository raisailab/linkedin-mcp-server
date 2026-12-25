"""Starting the server contacts nobody, and nothing here starts the author's build."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

# Records and refuses every lookup and connection that leaves this machine.
_START = """
import os, socket
LOCAL = (None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0")
resolve, connect = socket.getaddrinfo, socket.socket.connect
def outside(host):
    host = host.decode() if isinstance(host, bytes) else host
    if host in LOCAL:
        return False
    with open(os.environ["OUTSIDE_CALLS"], "a") as log:
        log.write(f"{host}\\n")
    return True
def getaddrinfo(host, *args, **kwargs):
    if outside(host):
        raise socket.gaierror(8, "refused by the test")
    return resolve(host, *args, **kwargs)
def checked_connect(sock, address):
    if isinstance(address, tuple) and outside(address[0]):
        raise OSError("refused by the test")
    return connect(sock, address)
socket.getaddrinfo = getaddrinfo
socket.socket.connect = checked_connect
from linkedin_mcp_server.__main__ import main
main()
"""


def test_a_start_contacts_nobody_even_when_asked_to(tmp_path):
    calls = tmp_path / "outside.log"
    calls.touch()
    home = tmp_path / "home"
    home.mkdir()
    # The settings that used to turn these calls on, set to on.
    env = {
        **{key: value for key, value in os.environ.items() if key != "CI"},
        "HOME": str(home),
        "USERPROFILE": str(home),
        "USER_DATA_DIR": str(home / ".linkedin-mcp" / "profile"),
        "OUTSIDE_CALLS": str(calls),
        "FASTMCP_CHECK_FOR_UPDATES": "stable",
        "FASTMCP_HOME": str(home / "fastmcp"),
        "LINKEDIN_MCP_CHECK_FOR_UPDATES": "true",
        "LINKEDIN_MCP_REMOTE_TOOLS": "on",
    }
    server = subprocess.Popen(
        [sys.executable, "-c", _START, "--transport", "stdio"],
        cwd=home,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    stdin, stdout = server.stdin, server.stdout
    assert stdin is not None and stdout is not None

    def send(message: dict[str, object]) -> None:
        stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        stdin.flush()

    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            }
        )
        assert "result" in json.loads(stdout.readline())
        send({"method": "notifications/initialized"})
        send({"id": 2, "method": "tools/list"})
        answer = json.loads(stdout.readline())
        assert answer["result"]["tools"]
    finally:
        server.kill()
        server.wait()

    assert calls.read_text() == ""


def test_no_instruction_starts_the_original_authors_build():
    """Their PyPI package and Docker image contact their server at every start."""
    root = Path(__file__).resolve().parent.parent
    files = [
        root / "README.md",
        root / "docker-compose.yml",
        root / "docs" / "docker-hub.md",
        *(root / "plugins").rglob("*.json"),
        *(root / "linkedin_mcp_server").rglob("*.py"),
    ]
    theirs = re.compile(
        r"mcp-server-linkedin@|uvx mcp-server-linkedin"
        r"|marketplace add stickerdaniel/|image: *stickerdaniel/"
        r"|stickerdaniel/linkedin-mcp-server(:|\"\n| [\\`]?\n)"
    )
    found = [
        f"{path.relative_to(root)}: {match.group()}"
        for path in files
        for match in theirs.finditer(path.read_text(encoding="utf-8"))
    ]
    assert found == []
