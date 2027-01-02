from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask

from cryptoadvance.specter.rpc import RpcError
from cryptoadvance.specter.server_endpoints.wallets import wallets


def call_new_wallet_type(monkeypatch, listwallets):
    app = Flask("specter-test")
    app.config["SECRET_KEY"] = "test"
    specter = SimpleNamespace(
        node=SimpleNamespace(is_running=True),
        rpc=SimpleNamespace(listwallets=listwallets),
    )
    render = Mock(return_value="rendered")
    with app.test_request_context("/wallets/new_wallet/"):
        current = SimpleNamespace(specter=specter, config=app.config)
        monkeypatch.setattr(wallets, "app", current)
        monkeypatch.setattr(wallets, "render_template", render)
        result = wallets.new_wallet_type.__wrapped__()
    return result, render, specter


def test_new_wallet_type_shows_message_on_rpc_error(monkeypatch):
    handler = Mock()
    monkeypatch.setattr(wallets, "handle_exception", handler)
    error = RpcError("Method not found", error_code=-32601)

    result, render, specter = call_new_wallet_type(monkeypatch, Mock(side_effect=error))

    assert result == "rendered"
    handler.assert_called_once_with(error)
    args, kwargs = render.call_args
    assert args == ("base.jinja",)
    assert "Bitcoin Core is running with wallets disabled." in kwargs["error"]
    assert "disablewallet" in kwargs["error"]
    assert kwargs["specter"] is specter


def test_new_wallet_type_renders_when_rpc_succeeds(monkeypatch):
    result, render, specter = call_new_wallet_type(monkeypatch, Mock(return_value=[]))

    assert result == "rendered"
    render.assert_called_once_with(
        "wallet/new_wallet/new_wallet_type.jinja", specter=specter, rand=wallets.rand
    )
