from inspect import signature

import pytest
from typer.testing import CliRunner


@pytest.fixture
def jsonRunner():
    """Capture JSON on stdout and diagnostics on stderr like a real subprocess."""
    # Click 8.1 (Python 3.9) mixes the two by default. Newer runners always
    # separate them and no longer accept the keyword.
    if "mix_stderr" in signature(CliRunner).parameters:
        return CliRunner(mix_stderr=False)
    return CliRunner()


@pytest.fixture
def isolatedCwd(tmp_path, monkeypatch):
    """Chdir into an empty tmp dir. util.getFileURI()/getAbsoluteFileURI() calls
    Path.cwd() fresh on every call, so functions built on it (collectEntryFiles,
    runProjectionSave's writes, ...) automatically respect this."""
    monkeypatch.chdir(tmp_path)
    return tmp_path
