"""Per-user presentation settings. Wallet files and RPC names never change."""

from copy import deepcopy
from uuid import uuid4
from threading import RLock
from functools import wraps

from werkzeug.exceptions import NotFound


# Group edits share a single users.json file. Serialize read, save and rollback.
_group_lock = RLock()


def _serialized(method):
    @wraps(method)
    def locked(*args, **kwargs):
        with _group_lock:
            return method(*args, **kwargs)

    return locked


def _move(items, item, delta):
    start = items.index(item)
    target = start + delta
    if 0 <= target < len(items):
        items.insert(target, items.pop(start))


class WalletGroupsMixin:
    @property
    def wallet_groups(self):
        # List order is display order, both here and within each group.
        return self._wallet_groups.get(self.specter.chain, [])

    @_serialized
    def edit_wallet_groups(self, action, group_id="", alias="", name="", include=True):
        chain = self.specter.chain
        if not chain or self.wallet_manager.chain != chain:
            raise ValueError("Network changed")
        groups = deepcopy(self.wallet_groups)
        group = next((g for g in groups if g["id"] == group_id), None)
        if action in ("create", "update"):
            name = name.strip()
            if not name or len(name) > 64 or not name.isprintable():
                raise ValueError("Invalid group name")
            if any(
                g is not group and g["name"].casefold() == name.casefold()
                for g in groups
            ):
                raise ValueError("Duplicate group name")

        if action == "create" and not group_id:
            groups.append(
                dict(id=uuid4().hex, name=name, aliases=[], include_in_overall=True)
            )
        elif action == "assign" and (group or not group_id):
            if not any(w.alias == alias for w in self.wallet_manager.wallets.values()):
                raise ValueError("Unknown wallet")
            for other in groups:
                if alias in other["aliases"] and other is not group:
                    other["aliases"].remove(alias)
            if group and alias not in group["aliases"]:
                group["aliases"].append(alias)
        elif not group:
            raise ValueError("Unknown group")
        elif action == "update":
            group.update(name=name, include_in_overall=include)
        elif action == "delete":
            groups.remove(group)
        elif action in ("up", "down"):
            _move(groups, group, -1 if action == "up" else 1)
        elif action in ("earlier", "later"):
            aliases = group["aliases"]
            loaded = {w.alias for w in self.wallet_manager.wallets.copy().values()}
            visible = [a for a in aliases if a in loaded]
            _move(visible, alias, -1 if action == "earlier" else 1)
            ordered = iter(visible)
            group["aliases"] = [next(ordered) if a in loaded else a for a in aliases]
        else:
            raise ValueError("Unknown action")
        self._save_wallet_groups(chain, groups)

    def _save_wallet_groups(self, chain, groups):
        previous = self._wallet_groups
        self._wallet_groups = {**previous, chain: groups}
        try:
            self.save_info()
        except Exception:
            self._wallet_groups = previous
            raise

    @_serialized
    def forget_group_wallet(self, alias):
        groups = deepcopy(self.wallet_groups)
        for group in groups:
            if alias in group["aliases"]:
                group["aliases"].remove(alias)
                self._save_wallet_groups(self.specter.chain, groups)
                return

    def grouped_wallets(self):
        # Loading can be asynchronous. Never prune temporarily absent aliases.
        remaining = {w.alias: w for w in self.wallet_manager.wallets.copy().values()}
        sections = []
        for group in self.wallet_groups:
            members = [remaining.pop(a) for a in group["aliases"] if a in remaining]
            sections.append((group, members))
        sections.append(
            (None, sorted(remaining.values(), key=lambda w: w.name.casefold()))
        )
        return sections

    def overview_wallets(self, group_id=None, sections=None):
        if sections is None:
            sections = self.grouped_wallets()
        if group_id is not None:
            for group, wallets in sections:
                if group and group["id"] == group_id:
                    return wallets
            raise NotFound()
        return [
            w
            for group, wallets in sections
            if not group or group["include_in_overall"]
            for w in wallets
        ]
