import logging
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


def test_disabled_addon_does_not_register_device_classes(mock_specter, mock_flaskapp):
    # Electrum declares a device module. A global flag without a consenting
    # user must not import/register that module during catalog discovery.
    mock_flaskapp.config["EXTENSION_LIST"] = [
        "cryptoadvance.specterext.electrum.service"
    ]
    mock_specter.config = {"services": ["electrum"]}
    mock_specter.user_manager.users = [SimpleNamespace(services=[])]
    with mock_flaskapp.app_context(), patch.object(
        ExtensionManager, "register_blueprint_for_ext"
    ), patch.object(ExtensionManager, "register_devices_from_ext") as register:
        manager = ExtensionManager(mock_specter, "prod")
        manager.register_selected_devices()
        register.assert_not_called()
        mock_specter.user_manager.users = [SimpleNamespace(services=["electrum"])]
        manager.register_selected_devices()
        register.assert_called_once()


def test_selected_devices_load_only_after_consent_without_duplicates(tmp_path):
    """The selected add-on device becomes available after user loading."""
    from cryptoadvance.specter.devices import __all__ as all_devices

    user = SimpleNamespace(services=[])
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._services = {
        "electrum": ElectrumService(
            active=False, specter=SimpleNamespace(data_folder=str(tmp_path))
        )
    }
    manager.specter = SimpleNamespace(user_manager=SimpleNamespace(users=[user]))
    before = all_devices[:]
    try:
        manager.register_selected_devices()
        assert all_devices == before
        user.services = ["electrum"]
        manager.register_selected_devices()
        from cryptoadvance.specterext.electrum.devices.electrum import Electrum

        assert all_devices.count(Electrum) == 1
        manager.register_selected_devices()
        assert all_devices.count(Electrum) == 1

        from flask_login import LoginManager, UserMixin, login_user
        from cryptoadvance.specter.managers.device_manager import DeviceManager

        app = Flask(__name__)
        app.secret_key = "test"
        LoginManager(app)
        dm = DeviceManager(str(tmp_path / "devices"))
        specter = SimpleNamespace(chain="main", is_liquid=False, node=MagicMock())

        def check_selection(uid, services, visible):
            with app.test_request_context("/"):
                account = UserMixin()
                account.id = uid
                account.services = services
                assert login_user(account)
                assert (Electrum in dm.supported_devices) == visible
                assert (Electrum in dm.supported_devices_for_chain(specter)) == visible

        check_selection("alice", user.services, True)
        check_selection("bob", [], False)
        user.services.clear()
        check_selection("alice", user.services, False)
        check_selection("bob", [], False)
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

    class Collision(Dynamic):
        id = "electrum"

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
        assert "Unclassified extension stacktrack" in caplog.text

        def active():
            return {k for k, ext in manager.services.items() if ext.active}

        assert active() == {"electrum"}
        manager.set_active_services(["faucet", "stacktrack"])
        assert active() == {"electrum", "faucet"}
        manager.set_active_services([])
        assert active() == {"electrum"}

        register.reset_mock()
        dynamic.return_value = [Collision]
        with pytest.raises(
            ExtensionException, match="Duplicate extension ID: electrum"
        ):
            ExtensionManager(Instance(), "alpha")
        register.assert_not_called()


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
