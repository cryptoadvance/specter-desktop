import logging
import json
import sys
import pytest
from pathlib import PosixPath, Path
from types import SimpleNamespace
import os
from unittest.mock import MagicMock
from unittest.mock import patch
from flask import Flask
from cryptoadvance.specter.managers.service_manager import ExtensionManager
from cryptoadvance.specter.services.callbacks import after_serverpy_init_app

from cryptoadvance.specterext.devhelp.service import DevhelpService
from cryptoadvance.specterext.devhelp.devices.devhelpdevice import DevhelpDevice
from cryptoadvance.specterext.electrum.service import ElectrumService
from cryptoadvance.specter.services.service import Extension


def test_disabled_extension_discovery_does_not_create_storage(tmp_path):
    class CatalogExtension(Extension):
        id = "catalog-only"
        name = "Catalog only"

    specter = SimpleNamespace(data_folder=str(tmp_path))
    disabled = CatalogExtension(active=False, specter=specter)
    folder = tmp_path / "extensions" / "catalog-only"
    assert disabled.data_folder == str(folder)
    assert not folder.exists()

    enabled = CatalogExtension(active=True, specter=specter)
    assert enabled.data_folder == str(folder)
    assert not folder.exists()
    assert enabled.ensure_data_folder() == str(folder)
    assert folder.is_dir()
    (folder / "existing.txt").write_text("retained")
    enabled.ensure_data_folder()
    assert (folder / "existing.txt").read_text() == "retained"


def test_global_service_flag_alone_must_not_create_addon_storage(tmp_path):
    """An admin-wide setting must not authorize per-user runtime side effects."""

    class CatalogExtension(Extension):
        id = "catalog-only"
        name = "Catalog only"

    specter = SimpleNamespace(data_folder=str(tmp_path))
    # ExtensionManager passes active=True for config['services'] even if no
    # user has selected this extension. No user consent is represented here.
    CatalogExtension(active=True, specter=specter)
    assert not (tmp_path / "extensions" / "catalog-only").exists()


def test_global_device_policy(tmp_path, monkeypatch):
    from flask_login import LoginManager, login_user
    from werkzeug.exceptions import Forbidden
    from cryptoadvance.specter.devices import __all__ as all_devices
    from cryptoadvance.specter.devices.generic import GenericDevice
    from cryptoadvance.specter.server_endpoints.devices import (
        new_device_keys,
        new_device_mnemonic,
        new_device_manual,
    )
    from cryptoadvance.specter.specter import Specter
    from cryptoadvance.specter.specter_error import SpecterError
    from cryptoadvance.specter.user import User
    from cryptoadvance.specterext.electrum.devices.electrum import Electrum

    class OptionalDevice(GenericDevice):
        device_type = "optional-test"

    class Instance:
        extension_enabled = Specter.extension_enabled
        data_folder = str(tmp_path)
        config = {
            "services": [],
            "uid": "test",
            "testing": {"allow_threading_for_testing": False},
        }
        user_manager = SimpleNamespace(users=[])
        chain, is_liquid, node, rpc = "main", False, MagicMock(), None

        def update_services(self, names):
            self.config["services"] = names

    instance = Instance()
    manager = ExtensionManager.__new__(ExtensionManager)
    instance.service_manager = manager
    manager.specter = instance
    manager._extension_modules = {
        "electrum": ElectrumService.__module__,
        "faucet": "cryptoadvance.specterext.faucet.service",
    }
    manager._services = {
        "electrum": ElectrumService(active=True, specter=instance),
        "faucet": SimpleNamespace(id="faucet", active=False),
    }
    extract = manager.extract_thing_classes_from_extension

    def devices(kind, base, ext):
        if ext.id == "faucet":
            assert manager.extension_enabled(ext.id)
            return [OptionalDevice]
        return extract(kind, base, ext)

    monkeypatch.setattr(
        ExtensionManager, "extract_thing_classes_from_extension", staticmethod(devices)
    )
    alice = User("alice", "alice", None, {}, instance, services=["faucet"])
    bob = User("bob", "bob", None, {}, instance, services=[])
    instance.user_manager = SimpleNamespace(users=[alice, bob])
    app = Flask(__name__)
    app.specter = instance
    app.secret_key = "test"
    LoginManager(app)
    before = all_devices[:]
    try:
        manager.register_selected_devices()
        assert OptionalDevice not in all_devices
        manager.register_selected_devices()
        assert all_devices.count(Electrum) == 1

        def check(visible):
            for account in (alice, bob):
                with app.test_request_context(
                    "/",
                    method="POST",
                    data={
                        "device_type": OptionalDevice.device_type,
                        "action": "newcolddevice",
                    },
                ):
                    assert login_user(account)
                    dm = instance.device_manager = account.device_manager
                    choices = dm.supported_devices_for_chain(instance)
                    assert Electrum in choices
                    assert (OptionalDevice in choices) == visible
                    if not visible:
                        for view in (new_device_keys, new_device_mnemonic):
                            with pytest.raises(Forbidden):
                                view(OptionalDevice.device_type)
                        with pytest.raises(Forbidden):
                            new_device_manual()
                        with pytest.raises(SpecterError):
                            dm.add_device("blocked", OptionalDevice.device_type, [])

        check(False)
        manager.set_active_services(["faucet"])
        check(True)
        saved = alice.device_manager.add_device(
            "private", OptionalDevice.device_type, []
        )
        original = Path(saved.fullpath).read_bytes()
        ordinary = alice.device_manager.add_device("ordinary", "other", [])
        ordinary_file = Path(ordinary.fullpath)
        ordinary_json = json.loads(ordinary_file.read_text())
        ordinary_json["name"] = "private"
        ordinary_file.write_text(json.dumps(ordinary_json))
        saved_mtime = Path(saved.fullpath).stat().st_mtime_ns
        os.utime(
            ordinary_file,
            ns=(saved_mtime + 1_000_000_000, saved_mtime + 1_000_000_000),
        )
        assert manager.has_saved_extension_devices("faucet")
        alice.device_manager.remove_device(ordinary)
        with pytest.raises(SpecterError, match="saved devices"):
            manager.set_active_services([])
        assert instance.config["services"] == ["faucet"]
        # A manual config override remains possible; retained JSON must still
        # be unavailable rather than converted to a generic device.
        instance.update_services([])
        manager.register_selected_devices()
        check(False)
        manager.set_active_services(["faucet"])
        check(True)
        assert all_devices.count(OptionalDevice) == 1
        assert Path(saved.fullpath).read_bytes() == original
        assert alice.device_manager.devices_names == ["private"]
        assert bob.device_manager.devices_names == []
        assert alice.wallet_manager.data_folder != bob.wallet_manager.data_folder
        assert alice.wallet_manager.device_manager is alice.device_manager
        assert bob.wallet_manager.device_manager is bob.device_manager
    finally:
        all_devices[:] = before


def test_manager_instance_selection(mock_flaskapp, tmp_path, caplog):
    from cryptoadvance.specter.specter import Specter
    from cryptoadvance.specter.services import ExtensionException

    class Instance:
        extension_enabled = Specter.extension_enabled
        data_folder = str(tmp_path)
        config = {"services": ["stacktrack"]}

        def update_services(self, names):
            self.config["services"] = names

    class Dynamic(Extension):
        __module__ = "cryptoadvance.specterext.stacktrack.service"
        id = "stacktrack"
        name = "Dynamic"
        devstatus = "prod"

    mock_flaskapp.config.update(
        EXTENSION_LIST=[
            ElectrumService.__module__,
            "cryptoadvance.specterext.faucet.service",
        ],
        SERVICES_LOAD_FROM_CWD=True,
    )
    with mock_flaskapp.app_context(), patch.object(
        ExtensionManager, "register_blueprint_for_ext"
    ) as register, patch.object(
        ExtensionManager, "configure_service_for_module"
    ), patch(
        ExtensionManager.__module__ + ".get_subclasses_for_clazz_in_cwd",
        return_value=[Dynamic, ElectrumService],
    ) as dynamic:
        manager = ExtensionManager(Instance(), "alpha")
        dynamic.assert_not_called()
        assert "SERVICES_LOAD_FROM_CWD ignored" in caplog.text

        def active():
            return {k for k, ext in manager.services.items() if ext.active}

        assert active() == {"electrum"}
        manager.set_active_services(["faucet", "stacktrack"])
        assert active() == {"electrum"}
        assert {card.id for card in manager.catalog_sorted} == {"electrum", "faucet"}
        manager = ExtensionManager(manager.specter, "alpha")
        assert active() == {"electrum", "faucet"}
        manager.set_active_services([])
        assert active() == {"electrum"}

        register.reset_mock()
        dynamic.return_value = [Dynamic]
        ExtensionManager(Instance(), "alpha")
        dynamic.assert_not_called()


def test_ExtensionManager2(mock_specter, mock_flaskapp, caplog):
    ctx = mock_flaskapp.app_context()
    ctx.push()
    sm = ExtensionManager(mock_specter, "alpha")
    # We have passed the TestConfig which is (hopefully) not existing in the Devhelp Extension
    # So the ExtensionManager will move up the dependency tree of TestConfig until it finds
    # a Config and will copy the keys into the flask-config
    assert mock_flaskapp.config["DEVELOPER_JAVASCRIPT_PYTHON_CONSOLE"] == False
    assert sm.services["devhelp"] != None

    sm.execute_ext_callbacks(after_serverpy_init_app, scheduler=None)


def test_is_class_from_loaded_extension(mock_specter, mock_flaskapp):
    with mock_flaskapp.app_context():
        sm = ExtensionManager(mock_specter, "alpha")
        assert type(sm.services_sorted[0]) == DevhelpService
        assert sm.is_class_from_loaded_extension(DevhelpDevice)
        assert sm.is_class_from_loaded_extension(DevhelpService)
        assert not sm.is_class_from_loaded_extension(ElectrumService)


@pytest.mark.skip(reason="The .buildenv directoy does not exist on the CI-Infra")
def test_ExtensionManager_get_service_x_dirs(caplog):
    caplog.set_level(logging.DEBUG)
    try:
        os.chdir("./pyinstaller")
        # THis is usefull in the pytinstaller/specterd.spec
        dirs = ExtensionManager.get_service_x_dirs("templates")
        # As the tests are executed in a development-environment (pip3 install -e .), the results we get back here
        # are not the same than the one we would get back when really are building. Because in that case,
        # the .buildenv would the environment and no symlinks would link to src/cryptoadavance...
        expected_folder = (
            f"../.buildenv/lib/python{sys.version_info[0]}.{sys.version_info[1]}/src"
        )
        # however, in the real build, you get something like:
        # ../.buildenv/lib/python3.8/site-packages/cryptoadvance/specter/services/swan/templates
        assert f"{expected_folder}/cryptoadvance/specterext/devhelp/templates" in [
            str(dir) for dir in dirs
        ]
        for path in dirs:
            assert str(path).endswith("templates")

        dirs = ExtensionManager.get_service_x_dirs("static")
        assert f"{expected_folder}/cryptoadvance/specterext/devhelp/static" in [
            str(dir) for dir in dirs
        ]
        print(dirs)
        assert len(dirs) >= 2000
        assert False
    finally:
        os.chdir("../")


def test_ServiceManager_get_service_packages(caplog):
    caplog.set_level(logging.DEBUG)

    packages = ExtensionManager.get_service_packages()
    assert "cryptoadvance.specterext.electrum.service" in packages
    assert "cryptoadvance.specterext.electrum.devices.electrum" in packages
    assert "cryptoadvance.specterext.electrum.devices.electrum" in packages
    assert "cryptoadvance.specterext.devhelp.service" in packages
    assert "cryptoadvance.specterext.liquidissuer.service" in packages
    assert "oren-z0.specterext.timelockrecovery.service" in packages

    assert "cryptoadvance.specter.util.migrations.migration_0000" in packages
    assert "cryptoadvance.specter.util.migrations.migration_0001" in packages
    assert "cryptoadvance.specter.util.migrations.migration_0002" in packages

    # This needs to be adjusted with each new extension
    # We don't need to assert every single package but we also ensure with that, that we don't
    # loose anything on the way of changing something in the service_manager

    # 3 migration classes
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specter.util.migrations.")
            ]
        )
        == 3
    )
    # service, controller, config, device
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.devhelp.")
            ]
        )
        == 4
    )
    # service, controller, device
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.electrum.")
            ]
        )
        == 3
    )
    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.exfund.")
            ]
        )
        == 3
    )
    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.faucet.")
            ]
        )
        == 3
    )
    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.liquidissuer.")
            ]
        )
        == 3
    )
    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.notifications.")
            ]
        )
        == 3
    )
    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.spectrum.")
            ]
        )
        == 3
    )
    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("cryptoadvance.specterext.stacktrack.")
            ]
        )
        == 3
    )

    # service, controller, config
    assert (
        len(
            [
                package
                for package in packages
                if package.startswith("oren-z0.specterext.timelockrecovery.")
            ]
        )
        == 3
    )

    # Sum it up
    for package in sorted(packages):
        print(package)

    assert len(packages) == 31


def test_ServiceManager_make_path_relative(caplog):
    caplog.set_level(logging.DEBUG)
    arr = [
        Path(
            "/home/kim/src/specter-desktop/.buildenv/lib/python3.8/site-packages/cryptoadvance/specter/services/swan/templates"
        ),
        Path("wurstbrot/something/.env/site-packages/the_rest"),
    ]
    arr = [ExtensionManager._make_path_relative(path) for path in arr]
    assert arr[0] == PosixPath(
        "site-packages/cryptoadvance/specter/services/swan/templates"
    )
    assert arr[1] == PosixPath("site-packages/the_rest")


@pytest.fixture
def mock_specter():
    specter_mock = MagicMock()
    specter_mock.config = {"services": {}}
    return specter_mock


@pytest.fixture
def mock_flaskapp(mock_specter):

    flaskapp_mock = Flask(__name__)
    flaskapp_mock.config["EXTENSION_LIST"] = [
        "cryptoadvance.specterext.devhelp.service",
    ]
    flaskapp_mock.config["ISOLATED_CLIENT_EXT_URL_PREFIX"] = "/spc/ext"
    flaskapp_mock.config["EXT_URL_PREFIX"] = "/ext"
    # The ExtensionManager is a flask-aware component. It will load all the services
    # however, in order to configure them, he needs to know about the configuration
    # of the specterApp.
    flaskapp_mock.config[
        "SPECTER_CONFIGURATION_CLASS_FULLNAME"
    ] = "cryptoadvance.specter.config.TestConfig"
    return flaskapp_mock
