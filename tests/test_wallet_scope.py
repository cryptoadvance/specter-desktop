import csv
import json
from importlib import import_module
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from flask import Flask, render_template
from flask_babel import Babel
from jinja2 import PackageLoader
from werkzeug.exceptions import NotFound

from cryptoadvance.specter.managers.service_manager.callback_executor import (
    CallbackExecutor,
)
from cryptoadvance.specter.managers.wallet_manager import WalletManager
from cryptoadvance.specter.wallet_scope import WalletScope


class Favorites:
    id = "favorites"

    def callback_add_wallet_scopes(self, context):
        assert (context.user_id, context.chain, context.wallet_aliases) == (
            "alice",
            "regtest",
            ("a", "b"),
        )
        duplicate = WalletScope("favorites:duplicate", "Duplicate", ("a",))
        return [
            WalletScope("favorites:one", "Savings", ("b", "missing", "b")),
            WalletScope("favorites:none", "Empty", ()),
            WalletScope("foreign:one", "Wrong namespace", ("a",)),
            duplicate,
            duplicate,
        ]


def wallet(alias, value):
    row = dict(
        address=alias,
        time=value,
        amount=value,
        flow_amount=value,
        txid=alias,
        category="receive",
    )
    return SimpleNamespace(
        alias=alias,
        balance={"trusted": value, "assets": {"token": {"trusted": value}}},
        txlist=lambda **kwargs: [row],
        full_utxo=[row],
        getlabel=str.upper,
        gettransaction=lambda txid: {},
        update_balance=lambda: None,
        check_utxo=lambda: None,
        amount_total=value,
        amount_confirmed=value,
        amount_unconfirmed=0,
        amount_immature=0,
        rescan_progress=0.5,
    )


@pytest.fixture
def overview(monkeypatch):
    manager = WalletManager.__new__(WalletManager)
    manager.chain = "regtest"
    manager.wallets = {"Alpha": wallet("a", 2), "Bravo": wallet("b", 5)}
    executor = CallbackExecutor(
        {"favorites": Favorites()},
        enforce_opt_in=True,
        extension_enabled=lambda key: True,
    )
    app = Flask(__name__)
    Babel(app)
    app.csrf = SimpleNamespace(exempt=lambda f: f)
    app.specter = SimpleNamespace(
        wallet_manager=manager,
        config={},
        info={},
        is_liquid=False,
        node=SimpleNamespace(
            alias="test",
            no_tx_hint=lambda: app.jinja_env.from_string('<div id="no-tx-hint"></div>'),
        ),
        price_provider="",
        unit="btc",
        check_blockheight=lambda: None,
        service_manager=SimpleNamespace(
            services=executor.extensions,
            execute_ext_callbacks=executor.execute_ext_callbacks,
        ),
    )
    app.jinja_loader = PackageLoader("cryptoadvance.specter")
    app.jinja_env.filters.update(
        btcunitamount_fixed_decimals=str,
        altunit=str,
        assetlabel=str,
    )
    app.jinja_env.globals.update(csrf_token=str, url_for=lambda *args, **kwargs: "/")
    monkeypatch.setattr(
        "cryptoadvance.specter.wallet_scope.current_user", SimpleNamespace(id="alice")
    )
    with app.app_context():
        from cryptoadvance.specter.server_endpoints.filters import average_of_attribute

        app.jinja_env.filters["average_of_attribute"] = average_of_attribute
        api = import_module(
            "cryptoadvance.specter.server_endpoints.wallets.wallets_api"
        )
        web = import_module("cryptoadvance.specter.server_endpoints.wallets.wallets")

    def render_overview(template, **context):
        vm = context["wallets_overview_vm"]
        return render_template(
            vm.balance_overview_include, **context
        ) + render_template(vm.tx_table_include, **context)

    monkeypatch.setattr(web, "render_template", render_overview)
    return (
        app,
        executor,
        [
            web.wallets_overview,
            api.wallets_overview_txlist,
            api.wallets_overview_utxo_list,
            api.wallet_overview_txs_csv,
            api.wallet_overview_utxo_csv,
        ],
    )


@pytest.mark.parametrize(
    "query,total,expected",
    [
        ("", 7, ["b", "a"]),
        ("scope=all", 7, ["b", "a"]),
        ("scope=favorites:one", 5, ["b"]),
        ("scope=favorites:none", 0, []),
    ],
)
def test_overview(overview, query, total, expected):
    assert_selection(overview, query, total, expected)


def assert_selection(overview, query, total, expected):
    app, executor, views = overview
    for view in views:
        with app.test_request_context("/?" + query):
            response = view.__wrapped__()
            if view == views[0]:
                assert ("_balances_wallet_rescan_percents" in response) == bool(
                    expected
                )
                assert (
                    f'id="fullbalance_amount" class="right-align">{total}<' in response
                )
                if "favorites:" in query:
                    assert f'overview-scope="{query[6:]}"' in response
                    title = "Savings" if expected else "Empty"
                    assert f'<h2 id="overview-scope-title">{title}</h2>' in response
                else:
                    assert 'id="overview-scope-title"' not in response
            elif view.__name__.endswith("csv"):
                rows = list(csv.reader(response.get_data(as_text=True).splitlines()))
                assert rows[0][0] == "Wallet"
                assert [row[0] for row in rows[1:]] == expected
            else:
                assert [
                    row["wallet_alias"] for row in json.loads(response["txlist"])
                ] == expected
    assert (
        app.specter.wallet_manager.joined_balance()["assets"]["token"]["trusted"] == 7
    )


@pytest.mark.parametrize("failure", ["raises", "malformed", "partial"])
def test_provider_failure_is_local(overview, failure, caplog):
    class Broken:
        id = "broken"
        sort_priority = 100

        def callback_add_wallet_scopes(self, context):
            if failure == "raises":
                raise RuntimeError("private-wallet-alias")
            if failure == "malformed":
                return [{"id": "broken:one"}]
            return self.partial()

        def partial(self):
            yield WalletScope("broken:one", "Partial", ("a",))
            raise RuntimeError("private-wallet-alias")

    app, executor, views = overview
    executor.extensions["broken"] = Broken()
    assert_selection(overview, "scope=favorites:one", 5, ["b"])
    for view in views:
        with app.test_request_context("/?scope=broken:one"), pytest.raises(NotFound):
            view.__wrapped__()
    if failure in ("raises", "partial"):
        assert "Wallet scope provider broken failed (RuntimeError)" in caplog.messages
        assert "private-wallet-alias" not in caplog.text
        assert all(r.exc_info is None for r in caplog.records if "broken" in r.message)


def test_invalid_or_disabled_never_exports_all(overview):
    app, executor, views = overview
    for view in views:
        for key in (
            "",
            "foreign:one",
            "favorites:duplicate",
            "favorites:missing",
            "all&scope=favorites:none",
        ):
            with app.test_request_context("/?scope=" + key), pytest.raises(NotFound):
                view.__wrapped__()
    executor.extension_enabled = lambda key: False
    for view in views:
        with app.test_request_context("/?scope=favorites:one"), pytest.raises(NotFound):
            view.__wrapped__()


def check_filtered_pages(page, table, endpoint):
    def check_reload(action, indices):
        with page.expect_response(
            lambda r: urlsplit(r.url).path == "/" + endpoint.__name__, timeout=5000
        ) as reload:
            table.evaluate(action)
        assert reload.value.ok
        rows = json.loads(reload.value.json()["txlist"])
        expected = [["b", f"match-b-{i}"] for i in indices]
        assert [[row["wallet_alias"], row["txid"]] for row in rows] == expected
        page.wait_for_function(
            """expected => {
                const table = document.querySelector('tx-table');
                const rows = [...table.shadowRoot.querySelectorAll('tx-row')];
                return JSON.stringify(rows.map(r => [r.dataset.wallet, r.tx.txid]))
                    === JSON.stringify(expected);
            }""",
            arg=expected,
            timeout=5000,
        )

    check_reload(
        "t => { t.searchInput.value = 'match'; t.searchInput.onchange(); }",
        range(26, 1, -1),
    )
    # Header clicks are disabled in tx-table; exercise the component's sort state.
    check_reload(
        "t => { t.sortdir = 'asc'; t.updateExportUrl(); t.update(); }", range(1, 26)
    )
    check_reload("t => t.paginationNext.click()", [26])


@pytest.mark.parametrize(
    "scope,expected", [("favorites:one", ["b"]), ("favorites:none", [])]
)
def test_scope_browser(overview, scope, expected):
    """Optional: pip install playwright; playwright install chromium; pytest tests/test_wallet_scope.py."""
    from pathlib import Path
    from threading import Thread

    from werkzeug.serving import make_server

    playwright = pytest.importorskip("playwright.sync_api")
    app, _, views = overview
    for w in app.specter.wallet_manager.wallets.values():
        # Both wallets match the search; the newest row in each does not.
        w.full_utxo = [
            dict(w.full_utxo[0], time=i, confirmations=1, txid=f"match-{w.alias}-{i}")
            for i in range(1, 28)
        ]
        w.full_utxo[-1]["txid"] = "other"
        w.txlist = lambda w=w, **kwargs: list(w.full_utxo)
    app.static_folder = str(
        Path(__file__).parents[1] / "src/cryptoadvance/specter/static"
    )
    app.jinja_env.globals["url_for"] = lambda name, **kw: (
        "/static/" + kw["filename"] if name == "static" else "/" + name.split(".")[-1]
    )

    @app.route("/")
    def index():
        return (
            '<script src="/static/helpers.js"></script><main>'
            + views[0].__wrapped__()
            + "</main>"
        )

    for view in views[1:]:
        method = "GET" if view.__name__.endswith("csv") else "POST"
        app.add_url_rule(
            "/" + view.__name__, view_func=view.__wrapped__, methods=[method]
        )

    with make_server("127.0.0.1", 0, app) as server, playwright.sync_playwright() as pw:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            browser = pw.chromium.launch()
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(error.stack))
            page.goto(
                f"http://127.0.0.1:{server.server_port}/?scope={scope}",
                wait_until="networkidle",
            )
            heading = page.locator("#overview-scope-title")
            assert heading.is_visible()
            assert heading.inner_text() == ("Savings" if expected else "Empty")
            table = page.locator("tx-table")
            for mode, endpoint, export in [
                ("utxo", views[2], views[4]),
                ("txlist", views[1], views[3]),
            ]:
                if mode == "txlist" and expected:
                    table.evaluate(
                        """t => {
                            t.idx = 0;
                            t.search = t.searchInput.value = '';
                            t.sortdir = 'desc';
                        }"""
                    )
                with page.expect_response(
                    lambda r: r.request.method == "POST", timeout=5000
                ) as reload:
                    table.evaluate("(t, mode) => t[mode + 'ViewBtn'].click()", mode)
                response = reload.value
                assert urlsplit(response.url).path == "/" + endpoint.__name__
                assert response.ok
                rows = json.loads(response.json()["txlist"])
                assert [row["wallet_alias"] for row in rows] == expected * 25
                page.wait_for_function(
                    "document.querySelector('tx-table').emptyRow.classList.contains('hidden')",
                    timeout=5000,
                )
                assert not errors
                assert (
                    table.locator("tx-row").evaluate_all(
                        "rows => rows.map(r => [r.dataset.mode, r.dataset.wallet])"
                    )
                    == [[mode + "-overview", alias] for alias in expected] * 25
                )
                if expected:
                    check_filtered_pages(page, table, endpoint)
                with page.expect_download(timeout=5000) as download:
                    table.evaluate("t => t.export.click()")
                assert urlsplit(download.value.url).path == "/" + export.__name__
                with download.value.path().open(newline="") as stream:
                    reader = csv.reader(stream)
                    header = next(reader)
                    assert header[0] == "Wallet"
                    txid = header.index("TxID")
                    assert [(row[0], row[txid]) for row in reader] == [
                        (alias, f"match-{alias}-{i}")
                        for alias in expected
                        for i in range(1, 27)
                    ]
                assert not errors
            browser.close()
        finally:
            server.shutdown()
            thread.join()
