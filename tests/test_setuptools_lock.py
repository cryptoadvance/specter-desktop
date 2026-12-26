import re
from pathlib import Path

from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]


def test_setuptools_is_hash_locked_for_hidapi():
    lock = (ROOT / "requirements.txt").read_text().replace("\\\n", "")
    assert re.search(r"^setuptools==\S+ +--hash=sha256:[0-9a-f]{64}\b", lock, re.M)


def test_setuptools_is_not_a_direct_dependency():
    # pyproject.toml reads runtime dependencies from this source file.
    lines = (ROOT / "requirements.in").read_text().splitlines()
    for line in lines:
        requirement = line.partition("#")[0].strip()
        if requirement:
            assert Requirement(requirement).name.lower() != "setuptools"
