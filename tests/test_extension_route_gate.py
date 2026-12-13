"""Request-gate regression: blueprint identity, not a URL-prefix guess."""

from flask import Blueprint
from flask_login import login_user, logout_user
from unittest.mock import patch

def test_extension_route_gate_isolates_users_and_keeps_catalog(app_no_node):
    app = app_no_node
    from cryptoadvance.specter.server_endpoints.controller import require_extension_opt_in

    app.config["LOGIN_DISABLED"] = False
    bp = Blueprint("optin_test_endpoint", __name__, static_folder="static")
    bp.add_url_rule("/view", "view", lambda: "secret")
    app.register_blueprint(bp, url_prefix="/isolated-client/optin-test")
    app.extensions.setdefault("specter_extension_blueprints", {})[bp.name] = "optin-test"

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
            assert require_extension_opt_in() == "denied"
            alice.add_service("optin-test", autosave=False)
            assert require_extension_opt_in() is None
            logout_user()
            login_user(bob)
            assert require_extension_opt_in() == "denied"  # no bleed from A
            bob.add_service("optin-test", autosave=False)
            assert require_extension_opt_in() is None
            bob.remove_service("optin-test", autosave=False)
            assert require_extension_opt_in() == "denied"  # immediate disable
        with app.test_request_context("/services/choose"):
            assert require_extension_opt_in() is None
        with app.test_request_context("/isolated-client/optin-test/static/icon.svg"):
            assert require_extension_opt_in() is None
