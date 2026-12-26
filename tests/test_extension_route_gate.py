"""Request-gate regression: blueprint identity, not a URL-prefix guess."""

from flask import Blueprint
from flask_login import login_user, logout_user
from unittest.mock import patch, Mock
from types import SimpleNamespace
import re
from cryptoadvance.specter.managers.service_manager.callback_executor import (
    CallbackExecutor,
)
from cryptoadvance.specter.services import callbacks


def test_callbacks_follow_global_policy_with_or_without_request(app_no_node):
    app = app_no_node
    alice = app.specter.user_manager.create_user(
        "callback_alice", "callback_alice", "password", {}
    )
    bob = app.specter.user_manager.create_user(
        "callback_bob", "callback_bob", "password", {}
    )
    addon = Mock(id="optin-test")
    core = Mock(id="notifications")
    enabled = {"notifications"}
    executor = CallbackExecutor(
        {}, enforce_opt_in=True, extension_enabled=lambda name: name in enabled
    )
    with patch.object(
        CallbackExecutor, "services_sorted", property(lambda self: [addon, core])
    ):
        # A globally enabled add-on can append to any callback, including
        # lifecycle callbacks without a request and middleware callbacks.
        with app.test_request_context("/"):
            login_user(alice)
            result = executor.execute_ext_callbacks(callbacks.afterExtensionManagerInit)
            assert "optin-test" not in result
            assert "notifications" in result
            enabled.add("optin-test")
            result = executor.execute_ext_callbacks(
                callbacks.flask_before_request, "request"
            )
            assert "optin-test" in result
            logout_user()
            login_user(bob)
            result = executor.execute_ext_callbacks(
                callbacks.flask_before_request, "request"
            )
            assert "optin-test" in result
            logout_user()
            result = executor.execute_ext_callbacks(
                callbacks.flask_before_request, "request"
            )
            assert "optin-test" in result
        assert "optin-test" in executor.execute_ext_callbacks(
            callbacks.afterExtensionManagerInit
        )
        enabled.remove("optin-test")
        assert "optin-test" not in executor.execute_ext_callbacks(
            callbacks.afterExtensionManagerInit
        )


def test_disabled_addon_cannot_schedule_background_work(app_no_node):
    from flask_apscheduler import APScheduler

    manager = app_no_node.specter.service_manager
    scheduler = APScheduler()

    def probe(service_id):
        service = Mock(id=service_id)

        def on_start(scheduler):
            scheduler.add_job(
                id=service.id, func=service.tick, trigger="interval", seconds=5
            )

        service.callback_after_serverpy_init_app.side_effect = on_start
        return service

    addon = probe("optin-test")
    core = probe("notifications")
    manager._extension_modules[
        "notifications"
    ] = "cryptoadvance.specterext.notifications.service"
    with patch.object(
        CallbackExecutor, "services_sorted", property(lambda self: [addon, core])
    ):
        manager.execute_ext_callbacks(
            callbacks.after_serverpy_init_app, scheduler=scheduler
        )

    # Run pending jobs synchronously: no scheduler thread or timing assumptions.
    jobs = scheduler.get_jobs()
    assert [job.id for job in jobs] == [core.id]
    for job in jobs:
        job.func(*job.args, **job.kwargs)
    core.tick.assert_called_once_with()
    addon.callback_after_serverpy_init_app.assert_not_called()
    addon.tick.assert_not_called()


def test_registration_does_not_auto_enroll_bundled_addons(app_no_node):
    """Opt-out/mandatory metadata cannot silently become user consent."""
    app = app_no_node
    manager = app.specter.service_manager
    manager._services["fake-opt-out"] = SimpleNamespace(
        id="fake-opt-out", optionality="opt_out"
    )
    manager._services["fake-mandatory"] = SimpleNamespace(
        id="fake-mandatory", optionality="mandatory"
    )
    existing = app.specter.user_manager.create_user(
        "previous_selection", "previous_selection", "password", {}
    )
    existing.add_service("previously-selected")
    app.config["WTF_CSRF_ENABLED"] = False
    with patch("cryptoadvance.specter.server_endpoints.auth.rate_limit"), patch.object(
        app.specter.otp_manager, "validate_new_user_otp", return_value=True
    ), patch.object(app.specter.otp_manager, "remove_new_user_otp"):
        response = app.test_client().post(
            "/auth/register",
            data={"username": "fresh_optin", "password": "password", "otp": "test"},
        )
    assert response.status_code == 302, response.data
    fresh = app.specter.user_manager.get_user_by_username("fresh_optin")
    assert fresh is not None
    assert fresh.services == []
    assert existing.services == ["previously-selected"]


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
    app.specter.service_manager._extension_modules["optin-test"] = "acme.optin.service"
    app.specter.config["services"] = []

    # Exercise Flask's real before_request chain as well as the direct gate.
    with app.test_client() as client:
        response = client.get("/isolated-client/optin-test/view")
        assert response.status_code == 403
        assert b"secret" not in response.data

    manager = app.specter.user_manager
    alice = manager.create_user("optin_alice", "optin_alice", "password", {})
    bob = manager.create_user("optin_bob", "optin_bob", "password", {})
    # Legacy per-user choices neither grant nor revoke a global capability.
    with patch.object(app.login_manager, "unauthorized", return_value="denied"):
        with app.test_request_context("/isolated-client/optin-test/view"):
            assert require_extension_opt_in() == (
                "Extension is not enabled for this instance",
                403,
            )
            login_user(alice)
            assert require_extension_opt_in() == (
                "Extension is not enabled for this instance",
                403,
            )
            alice.add_service("optin-test", autosave=False)
            assert require_extension_opt_in() == (
                "Extension is not enabled for this instance",
                403,
            )
            app.specter.config["services"] = ["optin-test"]
            assert require_extension_opt_in() is None
            logout_user()
            login_user(bob)
            assert require_extension_opt_in() is None
            app.specter.config["services"] = []
            assert require_extension_opt_in() == (
                "Extension is not enabled for this instance",
                403,
            )  # immediate disable for both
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
    app.specter.service_manager._extension_modules["optin-real"] = "acme.optin.real"
    app.specter.config["services"] = []
    manager = app.specter.user_manager
    alice = manager.create_user("optin_real_alice", "optin_real_alice", "password", {})
    bob = manager.create_user("optin_real_bob", "optin_real_bob", "password", {})
    app.specter.config["auth"]["method"] = "usernamepassword"
    client = app.test_client()
    login_response = client.post(
        "/auth/login", data={"username": "optin_real_alice", "password": "password"}
    )
    assert login_response.status_code == 302
    alice.add_service("optin-real")  # legacy consent is not global consent
    assert client.get("/optin-real/view").status_code == 403
    app.specter.config["services"] = ["optin-real"]
    response = client.get("/optin-real/view")
    assert response.status_code == 200, (response.status_code, response.data)
    assert response.data == b"secret"
    alice.remove_service("optin-real")
    assert client.get("/optin-real/view").status_code == 200
    with client.session_transaction() as session:
        session["_user_id"] = bob.id
    assert client.get("/optin-real/view").status_code == 200
    app.specter.config["services"] = []
    assert client.get("/optin-real/view").status_code == 403


def test_template_injection_follows_instance_policy_for_both_users(app_no_node):
    from flask import render_template

    app = app_no_node
    app.config["LOGIN_DISABLED"] = False
    manager = app.specter.user_manager
    alice = manager.create_user("inject_alice", "inject_alice", "password", {})
    bob = manager.create_user("inject_bob", "inject_bob", "password", {})
    addon = SimpleNamespace(id="inject_probe")
    slots = ("head", "body_top", "body_bottom")
    hooks = {}
    for slot in slots:
        hook = Mock(return_value=f'<script type="application/json">"{slot}"</script>')
        setattr(addon, f"inject_in_basejinja_{slot}", hook)
        hooks[slot] = hook

    def check_render(user, enabled):
        with app.test_request_context("/"):
            assert login_user(user)
            for slot, hook in hooks.items():
                hook.reset_mock()
                html = render_template(
                    f"services/inject_in_basejinja_{slot}.jinja", specter=app.specter
                )
                if enabled:
                    hook.assert_called_once_with()
                    assert hook.return_value in html
                else:
                    hook.assert_not_called()
                    assert hook.return_value not in html
            logout_user()

    service_manager = app.specter.service_manager
    service_manager._extension_modules[addon.id] = "acme.specterext.inject.service"
    with patch.dict(service_manager.services, {addon.id: addon}):
        alice.add_service(addon.id)
        app.specter.config["services"] = []
        check_render(alice, False)
        check_render(bob, False)
        app.specter.config["services"] = [addon.id]
        check_render(alice, True)
        check_render(bob, True)
        alice.remove_service(addon.id)
        check_render(alice, True)
        app.specter.config["services"] = []
        check_render(alice, False)


def test_core_service_routes_do_not_require_addon_opt_in(app_no_node):
    app = app_no_node
    from cryptoadvance.specter.server_endpoints.controller import (
        require_extension_opt_in,
    )

    # Exercise the route gate with representative core-service blueprint IDs.
    from flask import request

    for service_id in ("notifications", "spectrum", "devhelp", "electrum"):
        from cryptoadvance.specter.services.inventory import INTERNAL

        app.specter.service_manager._extension_modules[service_id] = next(
            module for module, name in INTERNAL.items() if name == service_id
        )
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
    app.specter.service_manager._extension_modules[
        "notifications"
    ] = "cryptoadvance.specterext.notifications.service"
    with app.test_client() as client:
        response = client.get("/svc/notifications/websocket")
    assert response.status_code == 200
    assert response.data == b"websocket reached"
    server.assert_called_once()


def test_chooser_post_requires_login_csrf_and_installed_id(app_no_node):
    app = app_no_node
    app.config.update(LOGIN_DISABLED=False, WTF_CSRF_ENABLED=True)
    app.login_manager.session_protection = None
    app.specter.config["auth"]["method"] = "usernamepassword"

    class ListedAddon:
        devstatus = "prod"
        id = "optin-chooser-test"
        icon = None
        name = "Chooser test"
        desc = "Installed extension"

        def inject_in_basejinja_head(self):
            return ""

        def inject_in_basejinja_body_top(self):
            return ""

        def inject_in_basejinja_body_bottom(self):
            return ""

    app.specter.service_manager._services[ListedAddon.id] = ListedAddon()
    app.specter.service_manager._extension_modules[
        ListedAddon.id
    ] = "acme.specterext.chooser.service"
    app.specter.config["services"] = ["electrum", "stale-id"]
    manager = app.specter.user_manager
    alice = manager.create_user("chooser_alice", "chooser_alice", "password", {})
    bob = manager.create_user("chooser_bob", "chooser_bob", "password", {})
    path = "/services/choose/optin-chooser-test/selection"
    client = app.test_client()
    assert client.get(path).status_code in (302, 405)  # app redirects 405 to error page
    assert client.post(path, data={"action": "enable"}).status_code in (
        302,
        400,
    )  # CSRF
    assert alice.services == []

    # Login itself is CSRF-protected; obtain its token from the real form.
    login_page = client.get("/auth/login")
    token = re.search(rb'name="csrf_token" value="([^"]+)', login_page.data).group(1)
    anonymous = client.post(path, data={"csrf_token": token, "action": "enable"})
    assert anonymous.status_code == 302
    assert "/auth/login" in anonymous.headers["Location"]
    assert alice.services == []
    assert (
        client.post(
            "/auth/login",
            data={
                "username": alice.username,
                "password": "password",
                "csrf_token": token,
            },
        ).status_code
        == 302
    )
    page = client.get("/services/choose")
    assert page.status_code == 200, page.data[:500]
    assert b"Disabled for this instance" in page.data
    assert b"optin-chooser-test/selection" not in page.data
    token = re.search(rb'name="csrf_token" value="([^"]+)', page.data).group(1)
    rejected = client.post(path, data={"action": "enable"})
    assert (
        rejected.status_code == 302
        and rejected.headers["Location"].endswith("/services/choose") is False
    )
    assert alice.services == []
    assert (
        client.post(path, data={"csrf_token": token, "action": "wrong"}).status_code
        == 403
    )
    assert app.specter.config["services"] == ["electrum", "stale-id"]
    alice.is_admin = True
    assert b"optin-chooser-test/selection" in client.get("/services/choose").data
    assert (
        client.post(path, data={"csrf_token": token, "action": "wrong"}).status_code
        == 400
    )
    for internal_id in ("notifications", "electrum"):
        assert client.post(
            f"/services/choose/{internal_id}/selection",
            data={"csrf_token": token, "action": "disable"},
        ).status_code == (
            400 if internal_id in app.specter.service_manager._services else 404
        )
    assert (
        client.post(
            "/services/choose/absent/selection",
            data={"csrf_token": token, "action": "enable"},
        ).status_code
        == 404
    )
    assert (
        client.post(path, data={"csrf_token": token, "action": "enable"}).status_code
        == 302
    )
    assert app.specter.config["services"] == [ListedAddon.id]
    assert alice.services == []
    assert bob.services == []
    with client.session_transaction() as session:
        session["_user_id"] = bob.id
    assert b"Enabled for this instance" in client.get("/services/choose").data
    assert bob.services == []
    with client.session_transaction() as session:
        session["_user_id"] = alice.id
    assert b"Enabled for this instance" in client.get("/services/choose").data
    assert (
        client.post(path, data={"csrf_token": token, "action": "disable"}).status_code
        == 302
    )
    assert app.specter.config["services"] == []
    assert alice.services == []
    assert bob.services == []
