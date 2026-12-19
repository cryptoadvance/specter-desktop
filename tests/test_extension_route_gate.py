"""Request-gate regression: blueprint identity, not a URL-prefix guess."""

from flask import Blueprint
from flask_login import login_user, logout_user
from unittest.mock import patch, Mock


def test_extension_route_gate_isolates_users_and_keeps_catalog(app_no_node):
    app = app_no_node
    from cryptoadvance.specter.server_endpoints.controller import (
        require_extension_opt_in,
    )

    app.config["LOGIN_DISABLED"] = False
    bp = Blueprint("optin_test_endpoint", __name__, static_folder="static")
    bp.add_url_rule("/view", "view", lambda: "secret")
    app.register_blueprint(bp, url_prefix="/isolated-client/optin-test")
    app.extensions.setdefault("specter_extension_blueprints", {})[
        bp.name
    ] = "optin-test"

    # Exercise Flask's real before_request chain as well as the direct gate.
    with app.test_client() as client:
        response = client.get("/isolated-client/optin-test/view")
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]
        assert b"secret" not in response.data

    manager = app.specter.user_manager
    alice = manager.create_user("optin_alice", "optin_alice", "password", {})
    bob = manager.create_user("optin_bob", "optin_bob", "password", {})
    # Deliberately keep this test on the gate, rather than relying on a global
    # login-disabled test setting or on the existence of a bundled extension.
    with patch.object(app.login_manager, "unauthorized", return_value="denied"):
        with app.test_request_context("/isolated-client/optin-test/view"):
            assert require_extension_opt_in() == "denied"  # anonymous
            login_user(alice)
            assert require_extension_opt_in() == (
                "Extension is not enabled for this user",
                403,
            )
            alice.add_service("optin-test", autosave=False)
            assert require_extension_opt_in() is None
            logout_user()
            login_user(bob)
            assert require_extension_opt_in() == (
                "Extension is not enabled for this user",
                403,
            )  # no bleed from A
            bob.add_service("optin-test", autosave=False)
            assert require_extension_opt_in() is None
            bob.remove_service("optin-test", autosave=False)
            assert require_extension_opt_in() == (
                "Extension is not enabled for this user",
                403,
            )  # immediate disable
        with app.test_request_context("/services/choose"):
            assert require_extension_opt_in() is None
        with app.test_request_context("/isolated-client/optin-test/static/icon.svg"):
            assert require_extension_opt_in() is None


def test_extension_route_gate_real_authenticated_requests(app_no_node):
    app = app_no_node
    app.config["LOGIN_DISABLED"] = False
    app.login_manager.session_protection = None
    bp = Blueprint("optin_real_endpoint", __name__)
    bp.add_url_rule("/view", "view", lambda: "secret")
    app.register_blueprint(bp, url_prefix="/optin-real")
    app.extensions.setdefault("specter_extension_blueprints", {})[
        bp.name
    ] = "optin-real"
    manager = app.specter.user_manager
    alice = manager.create_user("optin_real_alice", "optin_real_alice", "password", {})
    bob = manager.create_user("optin_real_bob", "optin_real_bob", "password", {})
    app.specter.config["auth"]["method"] = "usernamepassword"
    client = app.test_client()
    login_response = client.post(
        "/auth/login", data={"username": "optin_real_alice", "password": "password"}
    )
    assert login_response.status_code == 302
    alice.add_service("optin-real")
    response = client.get("/optin-real/view")
    assert response.status_code == 200, (response.status_code, response.data)
    assert response.data == b"secret"
    alice.remove_service("optin-real")
    assert client.get("/optin-real/view").status_code == 403
    with client.session_transaction() as session:
        session["_user_id"] = bob.id
    assert client.get("/optin-real/view").status_code == 403


def test_core_service_routes_do_not_require_addon_opt_in(app_no_node):
    app = app_no_node
    from cryptoadvance.specter.server_endpoints.controller import (
        require_extension_opt_in,
    )

    # Exercise the route gate with representative core-service blueprint IDs.
    from flask import request

    for service_id in ("notifications", "spectrum", "devhelp"):
        bp = Blueprint(f"{service_id}_gate_test", __name__)
        bp.add_url_rule("/view", "view", lambda: "core")
        app.register_blueprint(bp, url_prefix=f"/gate-test/{service_id}")
        app.extensions.setdefault("specter_extension_blueprints", {})[
            bp.name
        ] = service_id
        with app.test_request_context(f"/gate-test/{service_id}/view"):
            assert request.blueprint == bp.name
            assert require_extension_opt_in() is None


def test_internal_notifications_websocket_request_is_not_redirected(app_no_node):
    """The broadcaster has no session; its websocket route must reach the view.

    This tests Flask dispatch with a simulated blueprint, not a real websocket
    handshake or background thread. The fixture does not load notifications.
    """
    app = app_no_node
    app.config["LOGIN_DISABLED"] = False
    server = Mock(return_value="websocket reached")
    bp = Blueprint("notification_dispatch_test", __name__)
    bp.add_url_rule("/websocket", "websocket", lambda: server())
    app.register_blueprint(bp, url_prefix="/svc/notifications")
    app.extensions.setdefault("specter_extension_blueprints", {})[
        bp.name
    ] = "notifications"
    with app.test_client() as client:
        response = client.get("/svc/notifications/websocket")
    assert response.status_code == 200
    assert response.data == b"websocket reached"
    server.assert_called_once()
