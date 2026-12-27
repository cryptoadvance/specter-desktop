"""Read literal extension declarations without importing even parent packages."""

import ast
import sys
from pathlib import Path
from types import SimpleNamespace


def read_card(module):
    # find_spec on a dotted name imports its parents. Only support plain source
    # installs here; ambiguous or unavailable declarations must not trigger imports.
    parts = module.split(".")
    if not all(part.replace("-", "_").isidentifier() for part in parts):
        return None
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
    identity = fields.get("id")
    if (
        not isinstance(identity, str)
        or not identity
        or fields.get("devstatus") not in ("alpha", "beta", "prod")
    ):
        return None
    return SimpleNamespace(
        id=identity,
        name=fields.get("name") if isinstance(fields.get("name"), str) else identity,
        desc=fields.get("desc") if isinstance(fields.get("desc"), str) else "",
        sort_priority=fields.get("sort_priority")
        if isinstance(fields.get("sort_priority"), int)
        else 0,
        devstatus=fields["devstatus"],
        icon=None,
        catalog_only=True,
    )
