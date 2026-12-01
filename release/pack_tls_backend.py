"""Build the opt-in Windows TLS payload from pinned, hash-checked PyPI wheels."""

from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def pack(destination):
    lock = Path(__file__).with_name("requirements-tls-win-x64.txt")
    with tempfile.TemporaryDirectory() as directory:
        site = Path(directory)
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            "--no-input", "--only-binary=:all:", "--require-hashes", "--no-deps",
            "--no-compile", "--target", str(site), "-r", str(lock),
        ], check=True)
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(site.rglob("*")):
                if path.is_file() and path.relative_to(site).parts[0] != "bin":
                    archive.write(path, path.relative_to(site))


if __name__ == "__main__":
    pack(Path(sys.argv[1]))
