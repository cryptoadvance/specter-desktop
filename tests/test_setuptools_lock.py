from importlib.metadata import requires
from pathlib import Path

from packaging.requirements import Requirement


def test_setuptools_is_locked_but_not_a_direct_dependency():
    lock = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text()
    entries = lock.replace("\\\n", "").splitlines()
    (pin,) = [line for line in entries if line.startswith("setuptools==")]
    assert "--hash=sha256:" in pin

    dependencies = requires("cryptoadvance-specter")
    assert dependencies
    assert "setuptools" not in {Requirement(dep).name.lower() for dep in dependencies}
