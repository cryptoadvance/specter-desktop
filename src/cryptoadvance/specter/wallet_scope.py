"""Request-local presentation filters, never authorization or wallet inventory."""
from dataclasses import dataclass
from typing import Tuple

from flask import abort, current_app as app, request
from flask_login import current_user

from .services.callbacks import add_wallet_scopes


@dataclass(frozen=True)
class WalletScope:
    id: str
    title: str
    wallet_aliases: Tuple[str, ...]


@dataclass(frozen=True)
class WalletScopeContext:
    user_id: str
    chain: str
    wallet_aliases: Tuple[str, ...]


def resolve_wallet_scope():
    """Resolve against this user's loaded wallets; never fall back on bad input."""
    manager = app.specter.wallet_manager
    inventory = {w.alias: w for w in list(manager.wallets.values())}
    requested = request.args.getlist("scope")
    if not requested or requested == ["all"]:
        return None, list(inventory.values())
    if len(requested) != 1:
        abort(404)
    provider, _, key = requested[0].partition(":")
    if not provider or not key:
        abort(404)
    context = WalletScopeContext(current_user.id, manager.chain, tuple(inventory))
    declarations = app.specter.service_manager.execute_ext_callbacks(
        add_wallet_scopes, context
    )
    scopes = declarations.get(provider, ())
    if not all(
        isinstance(scope, WalletScope)
        and isinstance(scope.id, str)
        and isinstance(scope.title, str)
        and isinstance(scope.wallet_aliases, tuple)
        and all(isinstance(alias, str) for alias in scope.wallet_aliases)
        for scope in scopes
    ):
        abort(404)
    matches = [scope for scope in scopes if scope.id == requested[0]]
    if len(matches) != 1:
        abort(404)
    scope = matches[0]
    return scope, [
        inventory[alias]
        for alias in dict.fromkeys(scope.wallet_aliases)
        if alias in inventory
    ]
