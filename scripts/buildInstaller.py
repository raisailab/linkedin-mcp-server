"""Build the LinkedIn desktop installer for a specific commit of the public fork."""

import argparse
import hashlib
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "revision", help="Full commit SHA on raisailab/linkedin-mcp-server"
    )
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.revision):
        parser.error("Expected a full 40-character lowercase Git commit SHA")

    templates = Path(__file__).parent / "installer"
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, mode in (
            ("installLinkedin.command", 0o755),
            ("installLinkedin.ps1", 0o644),
        ):
            source = (templates / f"{name}.in").read_text(encoding="utf-8")
            if source.count("@revision@") != 1:
                parser.error(f"Missing or ambiguous revision in {name}")
            # Fixed timestamps and POSIX modes, even when built on Windows.
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (0o100000 | mode) << 16
            archive.writestr(entry, source.replace("@revision@", args.revision))

    path = Path("build/installLinkedin.zip")
    path.parent.mkdir(exist_ok=True)
    data = buffer.getvalue()
    path.write_bytes(data)
    checksum = f"{hashlib.sha256(data).hexdigest()}  {path.name}\n"
    path.with_suffix(".zip.sha256").write_text(checksum, encoding="ascii", newline="\n")
    print(checksum, end="")


if __name__ == "__main__":
    main()
