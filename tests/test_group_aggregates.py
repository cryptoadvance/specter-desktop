import json
from importlib import import_module
from types import SimpleNamespace

import pytest
from flask import Flask
from jinja2 import Environment, PackageLoader
from werkzeug.exceptions import NotFound

from cryptoadvance.specter.managers.wallet_manager import WalletManager


def wallet(alias, value):
    row = {"address": alias, "time": value}
    return SimpleNamespace(
        alias=alias,
        balance={"trusted": value, "assets": {"token": {"trusted": value}}},
        txlist=lambda **kwargs: [row],
        full_utxo=[row],
        getlabel=str.upper,
        amount_total=value,
        amount_confirmed=value,
        amount_unconfirmed=0,
        amount_immature=0,
        rescan_progress=None,
    )


@pytest.fixture
def manager():
    manager = WalletManager.__new__(WalletManager)
    manager.chain = "regtest"
    manager.wallets = {"a": wallet("a", 2), "b": wallet("b", 5)}
    return manager


def test_wallet_selection(manager):
    selected = [manager.wallets["a"]]
    assert manager.joined_balance(wallets=selected) == selected[0].balance
    assert manager.joined_balance()["assets"]["token"]["trusted"] == 7
    assert manager.joined_balance(wallets=[]) == {}
    for aggregate in (manager.full_txlist, manager.full_utxo):
        assert [row["wallet_alias"] for row in aggregate()] == ["b", "a"]
        assert [row["wallet_alias"] for row in aggregate(wallets=selected)] == ["a"]
        assert aggregate(wallets=[]) == []


@pytest.mark.parametrize(
    "view",
    [
        "wallets_overview_txlist",
        "wallets_overview_utxo_list",
        "wallet_overview_txs_csv",
        "wallet_overview_utxo_csv",
    ],
)
def test_overview_selection(manager, view, monkeypatch):
    app = Flask(__name__)
    app.csrf = SimpleNamespace(exempt=lambda f: f)
    app.specter = SimpleNamespace(
        wallet_manager=manager, config={}, info={}, is_liquid=False
    )
    with app.app_context():
        api = import_module(
            "cryptoadvance.specter.server_endpoints.wallets.wallets_api"
        )

    def select(group):
        if group == "missing":
            raise NotFound()
        return [] if group == "empty" else [manager.wallets[group or "a"]]

    monkeypatch.setattr(api, "current_user", SimpleNamespace(overview_wallets=select))
    monkeypatch.setattr(
        api, "txlist_to_csv", lambda _, rows, *args, **kwargs: iter([json.dumps(rows)])
    )
    endpoint = getattr(api, view).__wrapped__
    for query, expected in [("", ["a"]), ("?group=b", ["b"]), ("?group=empty", [])]:
        with app.test_request_context("/" + query):
            response = endpoint()
            rows = json.loads(
                response.data if view.endswith("csv") else response["txlist"]
            )
            assert [row["wallet_alias"] for row in rows] == expected
    with app.test_request_context("/?group=missing"), pytest.raises(NotFound):
        endpoint()


def test_balance_overview(manager):
    env = Environment(loader=PackageLoader("cryptoadvance.specter"), autoescape=True)
    env.filters.update(
        btcunitamount_fixed_decimals=str,
        altunit=str,
        assetlabel=str,
        average_of_attribute=lambda values, attribute: None,
    )
    env.globals.update(
        _=str, csrf_token=str, url_for=lambda endpoint, group=None: f"/?group={group}"
    )
    template = env.get_template("wallet/overview/balance_overview.jinja")
    group = dict(id="g", name="Savings", include_in_overall=False)
    html = template.render(
        specter=SimpleNamespace(
            wallet_manager=manager, is_liquid=True, asset_labels={}
        ),
        overview_wallets=[],
        overview_group=None,
        group_summaries=[(group, [manager.wallets["b"]])],
    )
    assert html.count('id="fullbalance_amount"') == 1
    assert 'id="fullbalance_amount" class="right-align">0<' in html
    assert "Savings" in html and "?group=g" in html
    assert "token" in html and ">5<" in html
