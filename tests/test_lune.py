"""No real downloads or executable launches."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
import requests

from sgfl import lune
from sgfl.util import SGFLError


def archive(name="lune", payload=b"verified"):
    data = BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr(name, payload)
    return data.getvalue()


def hashes(data):
    return sha256(data).hexdigest(), sha256(b"verified").hexdigest()


@pytest.fixture
def install(monkeypatch, tmp_path):
    data = archive()
    monkeypatch.setattr(lune, "_target", lambda: "macos-aarch64")
    monkeypatch.setitem(lune.DIGESTS, "macos-aarch64", hashes(data))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(lune.shutil, "which", lambda name: None)
    monkeypatch.delenv("SGFL_OFFLINE", raising=False)
    calls = []

    def download(target):
        calls.append(target)
        return data

    monkeypatch.setattr(lune, "_download", download)
    return calls


def test_installs_once_rechecks_and_fails_closed_on_tampering(install, tmp_path):
    path = Path(lune.executable(tmp_path))
    assert path.read_bytes() == b"verified"
    assert lune.executable(tmp_path) == str(path)
    path.write_bytes(b"changed")
    with pytest.raises(SGFLError, match="verification"):
        lune.executable(tmp_path)
    assert install == ["macos-aarch64"]


def test_offline_uses_verified_rokit_binary_only(install, tmp_path, monkeypatch):
    monkeypatch.setenv("SGFL_OFFLINE", "1")
    with pytest.raises(SGFLError, match="offline"):
        lune.executable(tmp_path)
    tool = tmp_path / ".rokit/tool-storage/lune-org/lune" / lune.VERSION / "lune"
    tool.parent.mkdir(parents=True)
    tool.write_bytes(b"verified")
    assert lune.executable(tmp_path) == str(tool)
    assert not install


def test_never_extracts_unexpected_files_or_accepts_wrong_payload():
    with pytest.raises(SGFLError, match="archive checksum"):
        lune._verifiedZip(b"changed", "lune", hashes(archive()))
    for data in (archive("../lune"), archive(payload=b"wrong"), b"invalid archive"):
        with pytest.raises(SGFLError):
            lune._verifiedZip(data, "lune", hashes(data))


def test_redirect_cannot_send_credentials_or_visit_external_host(monkeypatch):
    def get(self, url, **kwargs):
        assert not self.trust_env and not kwargs["allow_redirects"]
        assert url.startswith("https://github.com/lune-org/lune/releases/download/")
        reply = requests.Response()
        reply.status_code = 302
        reply.headers["Location"] = "http://other.invalid/lune.zip"
        reply._content_consumed = True
        return reply

    monkeypatch.setattr(requests.Session, "get", get)
    with pytest.raises(SGFLError, match="Unexpected redirect"):
        lune._download("linux-x86_64")
