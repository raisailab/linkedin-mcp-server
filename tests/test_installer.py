"""Exercise the downloadable launchers without installing software or signing in."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

builder = Path(__file__).resolve().parents[1] / "scripts/buildInstaller.py"
revision = "1234567890abcdef" * 2 + "12345678"


def build(folder: Path) -> Path:
    subprocess.run([sys.executable, str(builder), revision], cwd=folder, check=True)
    return folder / "build/installLinkedin.zip"


def test_download_is_reproducible_and_pins_both_launchers(tmp_path: Path):
    path = build(tmp_path)
    data = path.read_bytes()
    assert build(tmp_path).read_bytes() == data
    digest = hashlib.sha256(data).hexdigest()
    assert (
        path.with_suffix(".zip.sha256").read_text().strip() == f"{digest}  {path.name}"
    )
    with ZipFile(path) as archive:
        assert sorted(archive.namelist()) == [
            "installLinkedin.command",
            "installLinkedin.ps1",
        ]
        assert archive.getinfo("installLinkedin.command").external_attr >> 16 & 0o111
        for name in archive.namelist():
            source = archive.read(name).decode()
            assert (
                f"https://github.com/raisailab/linkedin-mcp-server/archive/{revision}.zip"
                in source
            )
            assert "LINKEDIN_MCP_REMOTE_TOOLS=off" in source
            assert "LINKEDIN_MCP_CHECK_FOR_UPDATES=false" in source


def test_invalid_revision_does_not_create_an_installer(tmp_path: Path):
    result = subprocess.run([sys.executable, str(builder), "main"], cwd=tmp_path)
    assert result.returncode != 0
    assert not (tmp_path / "build/installLinkedin.zip").exists()


@pytest.fixture
def installer(tmp_path: Path):
    if os.name == "nt":
        pytest.skip("POSIX launcher")
    with ZipFile(build(tmp_path)) as archive:
        launcher = archive.extract("installLinkedin.command", tmp_path)
    home = tmp_path / "user with spaces"
    bin_dir = home / ".cannylist/linkedin/bin"
    bin_dir.mkdir(parents=True)
    (bin_dir.parent / "pyvenv.cfg").touch()
    (bin_dir / "grep").symlink_to(shutil.which("grep") or "/usr/bin/grep")

    def stub(name: str, body: str):
        executable = bin_dir / name
        executable.write_text("#!/bin/sh\n" + body)
        executable.chmod(0o755)

    stub("uname", "echo Linux")
    stub("google-chrome", 'echo "$version"')
    stub("python", "exit 0")
    stub("uv", 'exit "${uvResult:-0}"')
    stub(
        "mcp-server-linkedin",
        """
echo "$1 $CHROME_PATH" >> "$HOME/log"
if [ "$1" = --status ]; then echo "$report"; exit "$statusCode"; fi
test "$1" = --login
""",
    )
    for client in ("codex", "claude"):
        stub(
            client,
            """
case "$2" in
  get) if [ -f "$HOME/entry" ]; then /bin/cat "$HOME/entry"; else echo 'No MCP server named "linkedin".'; exit 1; fi ;;
  list) echo "$existing" ;;
  add) echo "$0 $*" >> "$HOME/log"; echo '"enabled": true' "$*" > "$HOME/entry" ;;
  *) exit 2 ;;
esac
""",
        )
    log = home / "log"
    log.touch()

    def run(client="codex", **env):
        result = subprocess.run(
            ["/bin/sh", launcher, client],
            env={
                "HOME": str(home),
                "PATH": str(bin_dir),
                "version": "Google Chrome 158.0",
                "report": "Session is valid",
                "statusCode": "0",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=15,
            cwd=tmp_path,
        )
        return result, log.read_text()

    return run


@pytest.mark.parametrize(
    ("client", "reason"),
    [
        ("codex", "No valid source session found"),
        ("claude", "Session expired or invalid"),
    ],
)
def test_missing_session_then_repeat_install(installer, client, reason):
    result, log = installer(client, statusCode="1", report=reason)
    assert result.returncode == 0, result.stderr
    assert f"/{client} mcp add" in log
    assert "CHROME_PATH=" in log and "google-chrome" in log
    assert "LINKEDIN_MCP_REMOTE_TOOLS=off" in log
    assert "LINKEDIN_MCP_CHECK_FOR_UPDATES=false" in log
    assert "--login" in log
    assert (
        "codex resume --last" if client == "codex" else "claude --continue"
    ) in result.stdout
    result, log = installer(client)
    assert result.returncode == 0, result.stderr
    assert log.count("mcp add") == log.count("--login") == 1


def test_disabled_codex_is_preserved_without_reporting_success(installer, tmp_path):
    home = tmp_path / "user with spaces"
    entry = home / "entry"
    disabled = f'"enabled": false, "{home}/.cannylist/linkedin/bin/mcp-server-linkedin" "{home}/.cannylist/linkedin/bin/google-chrome"'
    entry.write_text(disabled)
    result, log = installer()
    assert result.returncode != 0
    assert "disabled" in result.stderr.lower()
    assert entry.read_text() == disabled
    assert log == ""


@pytest.mark.parametrize(
    "env",
    [
        {"version": "Chromium 156"},
        {"version": "Google Chrome for Testing 156"},
        {"uvResult": "1"},
        {"statusCode": "1", "report": "Profile busy"},
        {"statusCode": "1", "report": "Browser download failed"},
        {"existing": "plugin:linkedin-mcp-server:linkedin"},
    ],
)
def test_conflict_or_setup_failure_never_registers_or_logs_in(installer, env):
    result, log = installer(**env)
    assert result.returncode != 0
    assert "mcp add" not in log
    assert "--login" not in log


@pytest.mark.skipif(os.name == "nt", reason="POSIX launcher")
@pytest.mark.parametrize(
    "scenario", ["fresh", "download_failure", "interrupted", "missing_python"]
)
def test_bootstrap_without_chrome_uv_or_python(tmp_path: Path, scenario: str):
    download_fails = scenario == "download_failure"
    incomplete = tmp_path / ".cannylist/linkedin"
    if scenario in ("interrupted", "missing_python"):
        incomplete.mkdir(parents=True)
        (incomplete / "keep").write_text("original")
        if scenario == "missing_python":
            (incomplete / "pyvenv.cfg").touch()
    with ZipFile(build(tmp_path)) as archive:
        launcher = archive.extract("installLinkedin.command", tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    for name in ("sh", "mkdir", "mv", "rm", "rmdir"):
        (tools / name).symlink_to("/bin/" + name)

    def stub(name: str, body: str):
        executable = tools / name
        executable.write_text("#!/bin/sh\nset -eu\n" + body)
        executable.chmod(0o755)

    stub(
        "mktemp",
        'if [ "$#" = 1 ]; then /usr/bin/mktemp -d "$TMPDIR/chrome.XXXXXX"; else /usr/bin/mktemp "$@"; fi',
    )
    stub("uname", 'if [ "$1" = -s ]; then echo Linux; else echo x86_64; fi')
    stub("apt", "exit 1")
    stub(
        "sudo",
        """
test "$1 $2" = 'apt install' && test -f "$3" || exit 1
/bin/cp "$HOME/tools/browser" "$HOME/tools/google-chrome"
""",
    )
    stub("browser", "echo 'Google Chrome 158.0'")
    stub("uv", "exit 1")  # Keep any host uv out of the test.
    stub(
        "curl",
        """
echo "$4" >> "$HOME/requests"
case "$4" in
  https://dl.google.com/linux/direct/*.deb) echo package > "$6"; exit "$fail" ;;
  https://astral.sh/uv/install.sh)
    echo 'mkdir -p "$UV_INSTALL_DIR"; /bin/cp "$HOME/tools/manager" "$UV_INSTALL_DIR/uv"' ;;
  *) exit 1 ;;
esac
""",
    )
    stub(
        "manager",
        """
case "$1 ${2:-}" in
  '--no-config venv')
    mkdir -p "$5/bin"
    echo virtualenv > "$5/pyvenv.cfg"
    /bin/cp "$HOME/tools/browser" "$5/bin/python" ;;
  '--no-config pip')
    /bin/cp "$HOME/tools/server" "$HOME/.cannylist/linkedin/bin/mcp-server-linkedin" ;;
  '--version ') exit 0 ;;
  *) exit 1 ;;
esac
""",
    )
    stub("server", 'test "$1" = --status && echo "Session is valid"')
    result = subprocess.run(
        ["/bin/sh", launcher, "manual"],
        env={
            "HOME": str(tmp_path),
            "TMPDIR": str(downloads),
            "PATH": str(tools),
            "fail": str(int(download_fails)),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
        cwd=tmp_path,
    )
    requests = (tmp_path / "requests").read_text().splitlines()
    assert "google-chrome-stable" in requests[0]
    if download_fails:
        assert result.returncode != 0
        assert len(requests) == 1
        assert not (tmp_path / ".cannylist").exists()
    else:
        assert result.returncode == 0, result.stderr
        assert requests[1:] == ["https://astral.sh/uv/install.sh"]
        assert f"CHROME_PATH={tools}/google-chrome" in result.stdout
        if scenario in ("interrupted", "missing_python"):
            assert not (incomplete / "keep").exists()
            assert next(incomplete.parent.rglob("keep")).read_text() == "original"
            assert (incomplete / "bin/python").exists()
    assert not list(downloads.iterdir())


@pytest.fixture
def windows_installer(tmp_path: Path):
    """Run the real PowerShell launcher with stand-ins for uv, the server and the clients."""
    if os.name != "nt":
        pytest.skip("PowerShell launcher")
    with ZipFile(build(tmp_path)) as archive:
        launcher = archive.extract("installLinkedin.ps1", tmp_path)
    home = tmp_path / "user with spaces"
    scripts = home / ".cannylist/linkedin/Scripts"
    scripts.mkdir(parents=True)
    (scripts.parent / "pyvenv.cfg").touch()
    (scripts / "python.exe").touch()
    tools = tmp_path / "tools"
    tools.mkdir()
    system = Path(os.environ["SystemRoot"]) / "System32"
    powershell = system / "WindowsPowerShell/v1.0/powershell.exe"

    # A real Python process prints the report, so its output encoding is real too.
    (tools / "server.py").write_text(
        """
import os, sys
with open(os.path.join(os.environ["USERPROFILE"], "log"), "a") as log:
    log.write(sys.argv[1] + "\\n")
if sys.argv[1] == "--status":
    print(os.environ["symbol"].encode("ascii").decode("unicode_escape"), os.environ["report"])
    sys.exit(int(os.environ["statusCode"]))
""",
        encoding="utf-8",
    )
    (tools / "client.py").write_text(
        """
import json, os, sys
home = os.environ["USERPROFILE"]
entry = os.path.join(home, "entry")
args = sys.argv[2:]
if args[:2] == ["mcp", "list"]:
    print("linkedin" if os.path.exists(entry) else "No MCP servers configured")
elif args[:2] == ["mcp", "get"]:
    print(open(entry).read())
elif args[:2] == ["mcp", "add"]:
    with open(os.path.join(home, "added"), "a") as added:
        added.write(json.dumps(args) + chr(10))
    command = args[args.index("--") + 1]
    chrome = next(a for a in args if a.startswith("CHROME_PATH=")).split("=", 1)[1]
    with open(entry, "w") as out:
        if sys.argv[1] == "codex":
            json.dump({"enabled": True, "transport": {"command": command, "env": {"CHROME_PATH": chrome}}}, out, indent=2)
        else:
            out.write("Command: " + command + chr(10) + "CHROME_PATH=" + chrome)
else:
    sys.exit(2)
""",
        encoding="utf-8",
    )

    def executable(path: Path, body: str):
        source = (
            "using System; using System.Diagnostics; class Stub { "
            "static int Main(string[] args) { " + body + " } }"
        )
        command = (
            f"Add-Type -TypeDefinition '{source}' -OutputAssembly '{path}' "
            "-OutputType ConsoleApplication"
        )
        subprocess.run([powershell, "-NoProfile", "-Command", command], check=True)

    executable(tools / "uv.exe", "return 0;")
    executable(
        scripts / "mcp-server-linkedin.exe",
        "var info = new ProcessStartInfo("
        'Environment.GetEnvironmentVariable("stubPython"), '
        'Environment.GetEnvironmentVariable("stubServer") + " " + args[0]); '
        "info.UseShellExecute = false; var p = Process.Start(info); "
        "p.WaitForExit(); return p.ExitCode;",
    )

    def run(client: str | None, installed=("codex", "claude"), **env):
        for name in ("codex", "claude"):
            shim = tools / f"{name}.ps1"
            shim.unlink(missing_ok=True)
            if name in installed:
                # The shape of the shim that npm writes.
                shim.write_text(
                    f'& "{sys.executable}" "{tools / "client.py"}" {name} $args\n'
                    "exit $LASTEXITCODE\n",
                    encoding="utf-8",
                )
        keep = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "TEMP", "TMP")
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                launcher,
                *([client] if client else []),
            ],
            env={
                **{key: os.environ[key] for key in keep if key in os.environ},
                "USERPROFILE": str(home),
                "HOMEDRIVE": home.drive,
                "HOMEPATH": str(home)[len(home.drive) :],
                "PATHEXT": ".COM;.EXE;.BAT;.CMD",
                "PATH": os.pathsep.join(map(str, (tools, system, powershell.parent))),
                "stubPython": sys.executable,
                "stubServer": str(tools / "server.py"),
                "symbol": "\\u2705",
                "report": "Session is valid",
                "statusCode": "0",
                **env,
            },
            input="\n",
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            cwd=tmp_path,
        )
        added = home / "added"
        log = home / "log"
        return (
            result,
            [json.loads(line) for line in added.read_text().splitlines()]
            if added.exists()
            else [],
            log.read_text().split() if log.exists() else [],
        )

    return run


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_windows_signs_in_once_and_keeps_the_command_separator(
    windows_installer, client
):
    result, added, log = windows_installer(
        client,
        symbol="\\u274c",
        report="No valid source session found",
        statusCode="1",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert log == ["--status", "--login"]
    assert len(added) == 1
    command = added[0][added[0].index("--") + 1 :]
    assert command[0].endswith("mcp-server-linkedin.exe")
    assert command[1:] == ["--transport", "stdio"]
    assert "Press Enter" not in result.stdout
    result, added, log = windows_installer(client)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(added) == 1
    assert log.count("--login") == 1


def test_windows_holds_a_double_clicked_window_open(windows_installer):
    result, _, _ = windows_installer(None, installed=("codex",))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LinkedIn setup complete" in result.stdout
    assert "Press Enter to close" in result.stdout
    result, _, log = windows_installer(
        None, installed=("codex",), report="Profile busy", statusCode="1"
    )
    assert result.returncode == 1
    assert "Setup stopped" in result.stderr and "Profile busy" in result.stderr
    assert "Press Enter to close" in result.stdout
    assert "--login" not in log
