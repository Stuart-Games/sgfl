"""Run only the stable Lune binary reviewed for this SGFL release.

Pins live in the installed package, never in project configuration or a remote
'latest' response. Advancing a pin requires testing the new serializer.
"""

import hashlib
from io import BytesIO
import os
from pathlib import Path
import platform
import shutil
import tempfile
from urllib.parse import urlparse
from zipfile import BadZipFile, ZipFile

from .util import SGFLError, announceStep

VERSION = "0.11.2"
# Official github.com/lune-org/lune/releases/tag/v0.11.2 assets. Each pair
# contains the GitHub archive SHA-256 and the extracted executable SHA-256.
DIGESTS = {
    "linux-aarch64": (
        "54cddb21812ef229769036b63ddd69ab1fecdc66f72ee1559f5c7874bf2ec33a",
        "08eae7e11906782a24e1e891b130954f82c4a9c64f748dbaa050620c2a3ed730",
    ),
    "linux-x86_64": (
        "319d7ffaca3a0c18ce3bea918f05a9c4d92baec66b9dde4b497d528bdead6b7e",
        "98751224493bd3ada0fe1d7ca621fab1a88e7f50cdb698ab13f19ad0e79e1840",
    ),
    "macos-aarch64": (
        "36f4fddf552d1f18d33dfde431085a57a849f4f76b400dcaeca4d81a95557593",
        "485312f387d9be09683b1f40aa98b11e04aa6a1f23e45784ec56a2480ecdf17d",
    ),
    "macos-x86_64": (
        "6cc504d9910ec77f0c5b06bfe3d0a3bbf0d68220115eb8a84418ec0d0f71988a",
        "449bf5bf15afdbdbbe57642a4247cc156e7716c5f3fe5e1aa0d2128c102dc891",
    ),
    "windows-aarch64": (
        "bf152ed4070405864abc5a92f36655ef6a2d4d92e36f32151869ec55fdb4553e",
        "547fe86236d23297c63263ce90c703325e97bfa451c37112a96367c85ead3001",
    ),
    "windows-x86_64": (
        "6d57c0becb358e5865abc60a5b8c442f4a48e3882439c6e7c39f24216b623790",
        "78e4ad166e37f7997954403b0f84e521fa8bc2f20c3823e5f4c2ba67ce942a18",
    ),
}
_MAX_SIZE = 32 * 1024 * 1024


def _target():
    system = platform.system().lower()
    machine = platform.machine().lower()
    system = "macos" if system == "darwin" else system
    cpu = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)
    target = f"{system}-{cpu}"
    if target not in DIGESTS:
        raise SGFLError(f"No verified Lune {VERSION} binary for {target}.")
    return target


def _download(target):
    import requests

    url = f"https://github.com/lune-org/lune/releases/download/v{VERSION}/lune-{VERSION}-{target}.zip"
    allowed = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
    try:
        with requests.Session() as session:
            session.trust_env = False  # No automatic .netrc login on this public download.
            for _ in range(3):
                parsed = urlparse(url)
                if parsed.scheme != "https" or parsed.netloc not in allowed:
                    raise SGFLError("Unexpected redirect downloading Lune.")
                with session.get(url, timeout=30, stream=True, allow_redirects=False) as response:
                    if response.is_redirect:
                        url = response.headers["Location"]
                        continue
                    response.raise_for_status()
                    return response.raw.read(_MAX_SIZE + 1)
    except requests.RequestException as err:
        raise SGFLError(f"Could not download Lune {VERSION}.", details=type(err).__name__) from err
    raise SGFLError("Too many redirects downloading Lune.")


def _verifiedZip(data, name, hashes):
    if len(data) > _MAX_SIZE or hashlib.sha256(data).hexdigest() != hashes[0]:
        raise SGFLError("Lune archive checksum mismatch. Nothing installed.")
    try:
        with ZipFile(BytesIO(data)) as archive:
            if archive.namelist() != [name] or archive.getinfo(name).file_size > _MAX_SIZE:
                raise SGFLError("Unexpected Lune archive contents.")
            binary = archive.read(name)
    except BadZipFile as err:
        raise SGFLError("Invalid Lune archive.") from err
    if hashlib.sha256(binary).hexdigest() != hashes[1]:
        raise SGFLError("Lune executable checksum mismatch. Nothing installed.")
    return binary


def executable(state: Path) -> str:
    target = _target()
    name = "lune.exe" if target.startswith("windows-") else "lune"
    hashes = DIGESTS[target]
    managed = state / "tools" / VERSION / target / name
    rokit = Path.home() / ".rokit" / "tool-storage" / "lune-org" / "lune" / VERSION / name
    for path in (managed, rokit):
        if not path.exists():
            continue
        if (path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_SIZE
                or hashlib.sha256(path.read_bytes()).hexdigest() != hashes[1]):
            raise SGFLError(f"Lune {VERSION} failed verification at {path}. Refusing to run it.")
        return str(path)

    # A standalone install is also usable. Do not run an unknown PATH shim
    # even for --version, which already executes arbitrary code.
    installed = shutil.which(name)
    if installed and Path(installed).stat().st_size <= _MAX_SIZE:
        if hashlib.sha256(Path(installed).read_bytes()).hexdigest() == hashes[1]:
            return str(Path(installed).resolve())
    if os.environ.get("SGFL_OFFLINE") == "1":
        raise SGFLError(f"Verified Lune {VERSION} is unavailable offline. Preinstall it with Rokit.")

    announceStep(f"Installing SGFL's pinned Lune {VERSION} for {target}.")
    binary = _verifiedZip(_download(target), name, hashes)
    managed.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = tempfile.NamedTemporaryFile(dir=managed.parent, delete=False)
    try:
        with tmp:
            tmp.write(binary)
        Path(tmp.name).chmod(0o700)
        os.replace(tmp.name, managed)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return str(managed)
