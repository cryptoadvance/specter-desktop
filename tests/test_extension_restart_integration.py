"""Cold-process lifecycle of an installed add-on, using the real app and users.

No node is needed: the wallet assertions cover user isolation of managers,
not funded wallet creation or transaction signing.
"""

import os
from pathlib import Path
import pickle
import subprocess
import sys

MODULE = "restartprobe.specterext.addon.service"
SOURCE = Path(__file__).resolve().parents[1] / "src"


def test_extension_restart_lifecycle_and_two_users(tmp_path):
    # Install a disposable, genuinely importable extension (not a patched class).
    root = tmp_path / "packages"
    package = root / "restartprobe" / "specterext" / "addon"
    package.mkdir(parents=True)
    for directory in (root / "restartprobe", package.parent, package):
        (directory / "__init__.py").write_text("")
    (package / "static").mkdir()
    (package / "static" / "icon.png").write_bytes(b"not a real icon")
    (package / "service.py").write_text(
        "from cryptoadvance.specter.services.service import Extension\n"
        "class RestartAddon(Extension):\n"
        '    id = "addon"\n'
        '    name = "Restart probe"\n'
        '    icon = "icon.png"\n'
        '    devstatus = "prod"\n'
        "    has_blueprint = True\n"
        '    blueprint_module = "restartprobe.specterext.addon.controller"\n'
        '    devices = ["restartprobe.specterext.addon.devices"]\n'
        "    def callback_after_serverpy_init_app(self, scheduler):\n"
        '        scheduler.add_job(id="addon_probe", func=self.tick, '
        'trigger="interval", seconds=60)\n'
        "    def callback_flask_before_request(self, *args, **kwargs):\n"
        '        self.calls = getattr(self, "calls", 0) + 1\n'
        "    def tick(self):\n"
        '        self.jobs = getattr(self, "jobs", 0) + 1\n'
    )
    (package / "controller.py").write_text(
        "from .service import RestartAddon\n"
        "from flask_login import login_required\n"
        '@RestartAddon.blueprint.route("/")\n'
        "@login_required\n"
        "def index():\n"
        '    return "addon index"\n'
        '@RestartAddon.blueprint.route("/probe")\n'
        "@login_required\n"
        "def probe():\n"
        '    return "addon reached"\n'
    )
    (package / "devices.py").write_text(
        "from cryptoadvance.specter.devices.generic import GenericDevice\n"
        "class AddonDevice(GenericDevice):\n"
        '    device_type = "restart-addon-device"\n'
    )
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        PYTHONPATH=os.pathsep.join((str(root), str(SOURCE))),
    )
    for phase in ("disabled", "enabled", "stopped", "restored"):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), str(tmp_path), phase],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert result.returncode == 0, (
            phase,
            result.stderr[-1800:],
        )


def probe(data, phase):
    from cryptoadvance.specter.config import TestConfig
    from cryptoadvance.specter.server import create_app, init_app
    from cryptoadvance.specter.services.controller import restart_pending
    from cryptoadvance.specter.services import callbacks
    from cryptoadvance.specter.specter import Specter
    from cryptoadvance.specter.specter_error import SpecterError
    from cryptoadvance.specter.managers.service_manager.callback_executor import (
        ExtensionScheduler,
    )

    class IntegrationConfig(TestConfig):
        EXTENSION_LIST = [MODULE]
        SERVICES_LOAD_FROM_CWD = False
        SPECTER_DATA_FOLDER = str(data / "data")
        SKIP_HWI_INITIALISATION_AT_STARTUP = True

    app = create_app(config=IntegrationConfig)

    class JobSurface:
        id = "probe"

        def modify(self, **kwargs):
            raise AssertionError("job mutation bypassed the guard")

    class SchedulerSurface:
        task = object()
        scheduler = object()
        modify_job = object()

        def add_job(self, *args, **kwargs):
            return JobSurface()

        def get_job(self, *args, **kwargs):
            return JobSurface()

        def get_jobs(self, *args, **kwargs):
            return [JobSurface()]

    guarded = ExtensionScheduler(SchedulerSurface(), lambda: True)
    for unsupported in ("task", "scheduler", "modify_job"):
        try:
            getattr(guarded, unsupported)
            assert False, f"{unsupported} unexpectedly bypassed add_job"
        except AttributeError:
            pass
    for job in (
        guarded.add_job("probe", lambda: None),
        guarded.get_job("probe"),
        *guarded.get_jobs(),
    ):
        assert job is not None
        assert job.id == "probe"
        try:
            job.modify(func=lambda: None)
            assert False, "job mutation unexpectedly bypassed add_job"
        except AttributeError:
            pass
    # Use production registration (the TESTING controller-reload workaround can
    # silently swallow a duplicate-route assertion before recording the gate).
    app.config.update(TESTING=False, WTF_CSRF_ENABLED=False, LOGIN_DISABLED=False)
    with app.app_context():
        instance = Specter(
            data_folder=IntegrationConfig.SPECTER_DATA_FOLDER,
            checker_threads=False,
            initialize=False,
        )
        init_app(app, specter=instance)
        manager = instance.service_manager
        instance.config["auth"]["method"] = "usernamepassword"
        app.config["LOGIN_DISABLED"] = False
        app.login_manager.session_protection = None
        users = instance.user_manager
        client = app.test_client()
        path = "/svc/addon/probe"
        device_file = data / "data" / "devices_alice" / "private.json"
        if phase == "disabled":
            assert MODULE not in sys.modules
            assert "addon" in manager._catalog_only
            assert "addon" not in manager.services
            assert "restartprobe.specterext.addon.devices" not in sys.modules
            assert not (data / "data" / "extensions" / "addon").exists()
            alice = users.create_user("alice", "alice", "password", {})
            bob = users.create_user("bob", "bob", "password", {})
            alice.add_service("addon")  # legacy menu selection is not authorization
            assert client.get(path).status_code == 404
            assert (
                client.post(
                    "/auth/login", data={"username": "admin", "password": "admin"}
                ).status_code
                == 302
            )
            assert (
                client.post(
                    "/services/choose/addon/selection", data={"action": "enable"}
                ).status_code
                == 302
            )
            assert instance.config["services"] == ["addon"]
            assert restart_pending(manager) == ["Restart probe"]
            assert "addon" not in manager.services
            assert client.get(path).status_code == 404
        elif phase == "enabled":
            assert instance.config["services"] == ["addon"]
            assert "addon" in manager.services
            assert app.extensions.get("specter_extension_blueprints") == {
                "addon_endpoint": "addon"
            }, (
                list(app.extensions),
                list(app.blueprints),
                [
                    rule.endpoint
                    for rule in app.url_map.iter_rules()
                    if "addon" in rule.rule
                ],
            )
            assert not restart_pending(manager)
            addon = manager.services["addon"]
            job = app.apscheduler.get_job("addon_probe")
            assert job is not None
            assert job.func is not addon.tick
            # A persistent job store must reject this local guard rather than
            # deserialize it back to the unguarded original callable.
            try:
                pickle.dumps(job.func)
            except (AttributeError, pickle.PicklingError):
                pass
            else:
                raise AssertionError("scheduler guard serialized without policy")
            job.func()  # run a real registered job synchronously, no clock race
            assert addon.jobs == 1
            before_calls = getattr(addon, "calls", 0)
            manager.execute_ext_callbacks(callbacks.flask_before_request)
            assert addon.calls == before_calls + 1
            alice, bob = users.get_user("alice"), users.get_user("bob")
            assert alice.services == ["addon"] and bob.services == []
            assert alice.wallet_manager.data_folder != bob.wallet_manager.data_folder
            assert alice.wallet_manager.device_manager is alice.device_manager
            assert bob.wallet_manager.device_manager is bob.device_manager
            assert alice.device_manager.data_folder != bob.device_manager.data_folder
            assert client.get(path).status_code == 302  # extension's login_required
            assert (
                client.post(
                    "/auth/login", data={"username": "alice", "password": "password"}
                ).status_code
                == 302
            )
            assert client.get(path).data == b"addon reached"
            from restartprobe.specterext.addon.devices import AddonDevice

            assert AddonDevice in alice.device_manager.supported_devices
            device = alice.device_manager.add_device(
                "private", AddonDevice.device_type, []
            )
            assert Path(device.fullpath) == device_file
            assert bob.device_manager.devices_names == []
            from flask import url_for

            with app.test_request_context():
                device_url = url_for(
                    "devices_endpoint.device", device_alias=device.alias
                )
            # The extension route is globally available, but a second real
            # login must not gain access to Alice's private device alias.
            client.get("/auth/logout")
            assert (
                client.post(
                    "/auth/login", data={"username": "bob", "password": "password"}
                ).status_code
                == 302
            )
            bob_device_get = client.get(device_url)
            assert bob_device_get.status_code == 302, (
                bob_device_get.status_code,
                bob_device_get.data[-300:],
            )
            assert client.post(device_url, data={"action": "forget"}).status_code == 302
            assert device_file.exists()
            assert (
                client.post(
                    "/services/choose/addon/selection", data={"action": "disable"}
                ).status_code
                == 403
            )
            # A different authenticated account can access the globally enabled add-on.
            assert client.get(path).data == b"addon reached"
            assert bob.services == []
            assert (
                client.post(
                    "/auth/login", data={"username": "admin", "password": "admin"}
                ).status_code
                == 302
            )
            admin_response = client.post(
                "/services/choose/addon/selection", data={"action": "disable"}
            )
            assert admin_response.status_code == 409, (
                admin_response.status_code,
                admin_response.data[:300],
            )
            assert b"saved devices" in admin_response.data
            assert instance.config["services"] == ["addon"]
            assert device_file.exists()
            # A manual config change/uninstall is still possible outside the
            # chooser. The remaining phases verify that this exceptional path
            # fails closed without converting or deleting stored device data.
            instance.update_services([])
            assert instance.config["services"] == []
            assert restart_pending(manager) == ["Restart probe"]
            assert "addon" in manager.services
            before_calls = addon.calls
            manager.execute_ext_callbacks(callbacks.flask_before_request)
            assert addon.calls == before_calls
            # Already-scheduled extension-owned jobs must not perform work
            # after an administrator disables the extension.
            assert app.apscheduler.get_job("addon_probe") is job
            job.func()
            assert addon.jobs == 1
            gated = client.get(path)
            assert gated.status_code == 403, (
                gated.status_code,
                manager.extension_enabled("addon"),
                app.extensions.get("specter_extension_blueprints"),
            )
            assert AddonDevice not in alice.device_manager.supported_devices
            try:
                alice.device_manager.add_device("blocked", AddonDevice.device_type, [])
            except SpecterError:
                pass
            else:
                raise AssertionError("disabled device creation succeeded")
            alice.device_manager.update()
            assert alice.device_manager.devices_names == []
            assert device_file.exists()
        elif phase == "stopped":
            assert "addon" not in manager.services
            assert "addon" in manager._catalog_only
            assert "restartprobe.specterext.addon.devices" not in sys.modules
            # Do not silently reinterpret an unavailable extension device as
            # GenericDevice. Preserve its JSON for later reactivation.
            assert users.get_user("alice").device_manager.devices_names == []
            assert users.get_user("bob").device_manager.devices_names == []
            assert device_file.exists()
            assert client.get(path).status_code == 404
            assert instance.config["services"] == []
            assert (
                client.post(
                    "/auth/login", data={"username": "admin", "password": "admin"}
                ).status_code
                == 302
            )
            assert (
                client.post(
                    "/services/choose/addon/selection", data={"action": "enable"}
                ).status_code
                == 302
            )
            assert restart_pending(manager) == ["Restart probe"]
        elif phase == "restored":
            from restartprobe.specterext.addon.devices import AddonDevice

            alice, bob = users.get_user("alice"), users.get_user("bob")
            assert type(alice.device_manager.get_by_alias("private")) is AddonDevice
            assert bob.device_manager.devices_names == []
            assert device_file.exists()
            assert client.get(path).status_code == 302
            alice.device_manager.remove_device(
                alice.device_manager.get_by_alias("private")
            )
            assert not device_file.exists()
            assert (
                client.post(
                    "/auth/login", data={"username": "admin", "password": "admin"}
                ).status_code
                == 302
            )
            assert (
                client.post(
                    "/services/choose/addon/selection", data={"action": "disable"}
                ).status_code
                == 302
            )
            assert instance.config["services"] == []


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2])
