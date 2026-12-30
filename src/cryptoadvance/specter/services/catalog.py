"""Read literal extension declarations without importing even parent packages."""

import ast
import importlib.metadata
import json
import logging
import re
import sys
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from .inventory import INTERNAL

logger = logging.getLogger(__name__)

SPECTER_REPO = (
    "https://github.com/cryptoadvance/specter-desktop",
    "cryptoadvance/specter-desktop",
)
# Strict, so metadata can't inject other schemes/hosts into the chooser link.
GITHUB_REPO = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)


def _github_link(metadata):
    urls = [
        entry.split(",", 1)[-1].strip()
        for entry in metadata.get_all("Project-URL") or []
    ]
    urls.append(metadata.get("Home-page") or "")
    for url in urls:
        match = GITHUB_REPO.match(url)
        if match:
            org, repo = match.groups()
            return f"https://github.com/{org}/{repo}", f"{org}/{repo}"
    return None


@lru_cache(maxsize=None)
def repo_link(module):
    """(url, "org/repo") of an extension's GitHub repo, else None.

    Core extensions live in specter-desktop. Others are looked up in the
    metadata of the installed distribution that ships the module's file;
    nothing is imported.
    """
    if module in INTERNAL:
        return SPECTER_REPO
    if not isinstance(module, str) or not module:
        return None
    path = Path(*module.split(".")).with_suffix(".py").as_posix()
    top = module.split(".")[0]
    for name in importlib.metadata.packages_distributions().get(top, []):
        dist = importlib.metadata.distribution(name)
        if any(file.as_posix() == path for file in dist.files or []):
            return _github_link(dist.metadata)
    return None


# Catalog icons are served by a core route because a disabled extension has no
# static route. Only these types are read; SVG is served sandboxed (see route).
ICON_MIMETYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
MAX_ICON_BYTES = 256 * 1024


def read_icon(static_dir, icon):
    """Return (bytes, mimetype) for an icon inside static_dir, else None.

    The path comes from the extension's declaration, so it must not escape
    static_dir (no "..", absolute paths or symlinks pointing outside).
    """
    if not isinstance(icon, str) or not icon:
        return None
    # Guard malformed/unbounded declarations before any filesystem calls.
    if "\x00" in icon or len(icon) > 1024:
        logger.warning("Invalid catalog icon declaration; ignoring")
        return None
    mimetype = ICON_MIMETYPES.get(Path(icon).suffix.lower())
    if mimetype is None:
        logger.warning("Catalog icon %s has an unsupported type; ignoring", icon)
        return None
    try:
        root = Path(static_dir).resolve()
        path = (root / icon).resolve()
        if not path.is_relative_to(root):
            logger.warning("Catalog icon %s escapes %s; ignoring", icon, root)
            return None
        if not path.is_file():
            logger.warning("Catalog icon %s not found in %s", icon, root)
            return None
        if path.stat().st_size > MAX_ICON_BYTES:
            logger.warning("Catalog icon %s exceeds %d bytes", path, MAX_ICON_BYTES)
            return None
        return path.read_bytes(), mimetype
    except (OSError, ValueError):
        logger.warning("Catalog icon could not be read; ignoring", exc_info=True)
        return None


CATALOG_FILE = "specter-extension-catalog.json"


def write_catalog(path, modules):
    """Freeze only card metadata, never arbitrary class constants or source paths."""
    entries = {}
    for module in sorted(set(modules) - INTERNAL.keys()):
        card = read_card(module)
        if card is None:
            logger.warning(
                "Configured extension %s has no catalog card in frozen build", module
            )
            continue
        entry = vars(card).copy()
        icon = entry.pop("catalog_icon")
        if icon:
            entry["image"] = [icon[0].hex(), icon[1]]
        entries[module] = entry
    path.write_text(json.dumps(entries, sort_keys=True), encoding="utf-8")


def _frozen_card(root, module):
    try:
        entries = json.loads((root / CATALOG_FILE).read_text(encoding="utf-8"))
        fields = entries[module]
        if not isinstance(fields, dict):
            return None
        icon = None
        if "image" in fields:
            try:
                data, mime = fields["image"]
                if (
                    not isinstance(data, str)
                    or not data
                    or mime not in ICON_MIMETYPES.values()
                    or len(data) > 2 * MAX_ICON_BYTES
                ):
                    raise ValueError("unsupported frozen catalog icon")
                icon = bytes.fromhex(data), mime
            except (TypeError, ValueError):
                logger.warning(
                    "Invalid frozen catalog icon for %s; ignoring icon", module
                )
        return _card(fields, icon)
    except (OSError, KeyError, TypeError, ValueError):
        return None


def read_card(module):
    # find_spec on a dotted name imports its parents. In a frozen binary never
    # substitute loose sources from sys.path for the bundled module's identity.
    parts = module.split(".")
    if not all(part.replace("-", "_").isidentifier() for part in parts):
        return None
    if hasattr(sys, "_MEIPASS"):
        return _frozen_card(Path(sys._MEIPASS), module)
    paths = {
        Path(root, *parts).with_suffix(".py").resolve()
        for root in sys.path
        if isinstance(root, str)
    }
    sources = [path for path in paths if path.is_file()]
    if len(sources) != 1:
        return None
    try:
        tree = ast.parse(sources[0].read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, ValueError):
        return None
    candidates = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and any(
            isinstance(base, ast.Name) and base.id in {"Service", "Extension"}
            for base in node.bases
        )
    ]
    if len(candidates) != 1:
        return None
    fields = {}
    for stmt in candidates[0].body:
        if (
            not isinstance(stmt, ast.Assign)
            or len(stmt.targets) != 1
            or not isinstance(stmt.targets[0], ast.Name)
        ):
            continue
        key, value = stmt.targets[0].id, stmt.value
        if isinstance(value, ast.Constant):
            fields[key] = value.value
        elif key == "devstatus" and isinstance(value, ast.Name):
            fields[key] = value.id.removeprefix("devstatus_")
        elif (
            key == "optionality"
            and isinstance(value, ast.Attribute)
            and isinstance(value.value, ast.Name)
            and value.value.id == "ServiceOptionality"
            and value.attr in ("opt_in", "opt_out", "mandatory")
        ):
            fields[key] = value.attr
    return _card(fields, read_icon(sources[0].parent / "static", fields.get("icon")))


def _card(fields, icon):
    identity = fields.get("id")
    if (
        not isinstance(identity, str)
        or not identity
        or fields.get("devstatus") not in ("alpha", "beta", "prod")
        or fields.get("optionality", "opt_in") not in ("opt_in", "opt_out", "mandatory")
    ):
        return None
    return SimpleNamespace(
        id=identity,
        name=fields.get("name") if isinstance(fields.get("name"), str) else identity,
        desc=fields.get("desc") if isinstance(fields.get("desc"), str) else "",
        sort_priority=(
            fields.get("sort_priority")
            if isinstance(fields.get("sort_priority"), int)
            else 0
        ),
        devstatus=fields["devstatus"],
        optionality=fields.get("optionality", "opt_in"),
        # No static route exists for a catalog-only card; see catalog_icon.
        icon=None,
        catalog_icon=icon,
        catalog_only=True,
    )
