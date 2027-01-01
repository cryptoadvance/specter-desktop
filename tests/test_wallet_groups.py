from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from werkzeug.exceptions import NotFound

from cryptoadvance.specter.user import User


def make_user(admin=False):
    specter = SimpleNamespace(config={"uid": "demo"}, chain="main")
    user = User("u", "User", {}, {}, specter, is_admin=admin)
    user.save_info = Mock()
    user._wallet_manager = SimpleNamespace(
        chain="main",
        wallets={a: SimpleNamespace(alias=a, name=a) for a in "abc"},
    )
    return user


@pytest.mark.parametrize("admin", [False, True])
def test_group_settings(admin):
    user = make_user(admin)
    assert user.wallet_groups == []
    user.edit_wallet_groups("create", name="Savings")
    gid = user.wallet_groups[0]["id"]
    user.edit_wallet_groups("assign", group_id=gid, alias="a")
    assert user.wallet_groups[0]["include_in_overall"]
    assert User.from_json(user.json, user.specter).wallet_groups == user.wallet_groups
    assert make_user().wallet_groups == []
    user.specter.chain = "liquidv1"
    assert user.wallet_groups == []
    user.specter.chain = "main"
    assert user.wallet_groups[0]["aliases"] == ["a"]
    assert user.save_info.call_count == 2


def test_group_selection_and_order():
    user = make_user()
    change = user.edit_wallet_groups
    change("create", name="First")
    change("create", name="Second")
    first, second = [g["id"] for g in user.wallet_groups]
    change("assign", first, "a")
    change("assign", first, "b")
    change("earlier", first, "b")
    assert user.wallet_groups[0]["aliases"] == ["b", "a"]
    change("assign", second, "b")
    change("up", second)
    change("update", first, name="Excluded", include=False)
    a, b, c = user.wallet_manager.wallets.values()
    a.name = "Renamed"
    assert user.overview_wallets(first) == [a]
    assert user.overview_wallets() == [b, c]
    assert user.wallet_groups[1]["name"] == "Excluded"
    change("assign", "", "b")
    assert user.overview_wallets(second) == []
    change("delete", first)
    assert user.overview_wallets() == [b, c, a]
    with pytest.raises(NotFound):
        user.overview_wallets(first)


def test_deletion_and_loading():
    user = make_user()
    user.edit_wallet_groups("create", name="First")
    gid = user.wallet_groups[0]["id"]
    user.edit_wallet_groups("assign", gid, "a")
    wallet = user.wallet_manager.wallets.pop("a")
    assert not user.overview_wallets(gid)
    assert user.wallet_groups[0]["aliases"] == ["a"]
    user.forget_group_wallet("a")
    user.wallet_manager.wallets["a"] = wallet
    assert not user.overview_wallets(gid)
    assert wallet in user.overview_wallets()


def test_move_skips_unavailable_wallets():
    user = make_user()
    user.edit_wallet_groups("create", name="Test")
    gid = user.wallet_groups[0]["id"]
    for alias in "abc":
        user.edit_wallet_groups("assign", gid, alias)
    user.wallet_manager.wallets.pop("b")
    user.edit_wallet_groups("earlier", gid, "c")
    assert user.wallet_groups[0]["aliases"] == ["c", "b", "a"]


def test_failed_save_does_not_undo_concurrent_edit():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    user = make_user()
    started, other_saved = Event(), Event()

    def save():
        if not started.is_set():
            started.set()
            other_saved.wait(0.25)
            raise OSError()
        other_saved.set()

    user.save_info = save
    with ThreadPoolExecutor(2) as pool:
        failed = pool.submit(user.edit_wallet_groups, "create", name="Failed")
        assert started.wait(2)
        user.edit_wallet_groups("create", name="Saved")
        with pytest.raises(OSError):
            failed.result()
    assert [g["name"] for g in user.wallet_groups] == ["Saved"]


@pytest.mark.parametrize("alias", [None, "failed"])
def test_failed_wallet_cleanup(monkeypatch, alias):
    import json
    from flask import Flask
    from flask_login import LoginManager
    from cryptoadvance.specter.server_endpoints.wallets import wallets

    app = Flask(__name__)
    user = make_user()
    LoginManager(app).request_loader(lambda request: user)
    app.specter = user.specter
    manager = app.specter.wallet_manager = user.wallet_manager
    manager.update = Mock()
    entry = {"fullpath": "failed.json"}
    if alias:
        entry["alias"] = alias
    manager.failed_load_wallets = [entry]
    events = []
    monkeypatch.setattr(wallets, "delete_file", events.append)
    user.forget_group_wallet = events.append
    app.register_blueprint(wallets.wallets_endpoint)
    response = app.test_client().post(
        "/failed_wallets/",
        data={"action": "delete_failed_wallet", "wallet_data": json.dumps(entry)},
    )
    assert response.status_code == 302
    assert events == [
        "failed.json",
        "failed.json.bkp",
        "failed_addr.csv",
        "failed_txs.csv",
    ] + ([alias] if alias else [])


def test_management_endpoint():
    from flask import Flask
    from flask_login import LoginManager
    from cryptoadvance.specter.server_endpoints.wallets import wallets_endpoint

    from flask_babel import Babel

    app = Flask(__name__)
    Babel(app)
    user = make_user()
    LoginManager(app).request_loader(lambda request: user)
    app.specter = user.specter
    app.register_blueprint(wallets_endpoint)
    client = app.test_client()

    def post(**fields):
        return client.post(
            "/wallet_groups/", data={"chain": "main", **fields}
        ).status_code

    assert post(action="create", name="Savings", chain="regtest") == 400
    assert post(action="create", name="Savings") == 302
    gid = user.wallet_groups[0]["id"]
    assert post(action="assign", alias="unknown", group_id=gid) == 400
    assert post(action="assign", alias="a", group_id=gid) == 302
    assert post(action="update", name="Reserve", group_id=gid) == 302
    assert [w.alias for w in user.overview_wallets()] == ["b", "c"]
    assert post(action="delete", group_id=gid) == 302
    assert len(user.overview_wallets()) == 3
