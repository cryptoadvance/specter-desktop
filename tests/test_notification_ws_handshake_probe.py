"""Real sessionless internal broadcaster handshake through the extension gate."""

import time
from threading import Thread
from types import SimpleNamespace
from werkzeug.serving import make_server
from cryptoadvance.specterext.notifications.websockets_server_client import (
    WebsocketClient,
    WebsocketServer,
)


def test_sessionless_broadcaster_handshake_through_route_gate(app_no_node, monkeypatch):
    from flask import Blueprint
    from cryptoadvance.specterext.notifications.service import NotificationsService

    monkeypatch.setattr(
        NotificationsService,
        "blueprint",
        Blueprint("notifications_probe", __name__),
        raising=False,
    )
    app = app_no_node
    app.config["LOGIN_DISABLED"] = False
    from cryptoadvance.specterext.notifications.controller import notifications_endpoint

    app.register_blueprint(notifications_endpoint, url_prefix="/svc/notifications")
    app.extensions.setdefault("specter_extension_blueprints", {})[
        notifications_endpoint.name
    ] = "notifications"
    app.specter.service_manager._extension_modules[
        "notifications"
    ] = "cryptoadvance.specterext.notifications.service"
    notification_manager = SimpleNamespace(websocket_tokens={})
    notification_manager.websockets_server = WebsocketServer(notification_manager)
    app.specter.ext["notifications"] = SimpleNamespace(
        notification_manager=notification_manager
    )
    server = make_server("127.0.0.1", 0, app, threaded=True)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = WebsocketClient(
        "127.0.0.1", server.server_port, "svc/notifications/websocket", None, None
    )
    notification_manager.websockets_server.set_as_broadcaster(client.user_token)
    try:
        client.start()
        for _ in range(100):
            if notification_manager.websockets_server.get_connections_by_token(
                client.user_token
            ):
                break
            time.sleep(0.05)
        assert notification_manager.websockets_server.get_connections_by_token(
            client.user_token
        ), "broadcaster token never registered"
        client.quit_server()
    finally:
        if getattr(client, "websocket", None):
            client._close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=3)
