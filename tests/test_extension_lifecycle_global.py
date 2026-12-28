"""Instance policy for lifecycle discovery, direct device registration and UI."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask
from jinja2 import Environment, FileSystemLoader

from cryptoadvance.specter.managers.service_manager import ExtensionManager
from cryptoadvance.specter.services.service import Extension


MODULE = "cryptoadvance.specter.managers.service_manager.service_manager"
TEMPLATES = Path(__file__).resolve().parents[1] / "src/cryptoadvance/specter/templates"


def test_disabled_configured_addon_is_catalog_only(monkeypatch, tmp_path):
    marker = tmp_path / "constructed"

    class Addon(Extension):
        __module__ = "acme.addon.service"
        id = "addon"
        name = "Catalog fixture"
        devstatus = "prod"
        icon = "addon.svg"

        def __init__(self, active, specter):
            marker.write_text(str(active))
            super().__init__(active=active, specter=specter)

    app = Flask(__name__)
    app.config.update(EXTENSION_LIST=[Addon.__module__])
    monkeypatch.setattr(
        MODULE + ".read_card",
        lambda module: SimpleNamespace(
            id=Addon.id,
            name=Addon.name,
            icon=None,
            devstatus=Addon.devstatus,
            catalog_only=True,
        ),
    )
    selected = set()
    specter = SimpleNamespace(
        data_folder=str(tmp_path),
        extension_enabled=lambda module, name: name in selected,
    )
    monkeypatch.setattr(
        MODULE + ".get_classlist_of_type_clazz_from_modulelist",
        lambda *args, **kwargs: [Addon],
    )
    configure, register = Mock(), Mock()
    monkeypatch.setattr(ExtensionManager, "configure_service_for_module", configure)
    monkeypatch.setattr(ExtensionManager, "register_blueprint_for_ext", register)
    with app.app_context():
        manager = ExtensionManager(specter, "alpha")
        assert (marker.exists(), register.call_count) == (False, 0)
        configure.assert_not_called()
        assert not manager.services and not specter.ext
        (card,) = manager.catalog_sorted
        assert card.name == Addon.name and card.icon is None
        selected.add(Addon.id)
        restarted = ExtensionManager(specter, "alpha")
        assert marker.read_text() == "True"
        register.assert_called_once_with(Addon, restarted.services[Addon.id])


def test_unknown_identity_never_constructed_or_imported(monkeypatch, tmp_path):
    class Unknown(Extension):
        __module__ = "unconfigured.addon.service"
        id = "unreviewed"
        devstatus = "prod"

        def __init__(self, *args, **kwargs):
            raise AssertionError("unknown identity constructed")

    class Enabled(Extension):
        __module__ = "acme.addon.service"
        id = "enabled"
        name = "Enabled"
        devstatus = "prod"

    app = Flask(__name__)
    app.config.update(EXTENSION_LIST=[Enabled.__module__], SERVICES_LOAD_FROM_CWD=True)
    monkeypatch.setattr(
        MODULE + ".read_card",
        lambda module: SimpleNamespace(id=Enabled.id, devstatus=Enabled.devstatus),
    )
    specter = SimpleNamespace(
        data_folder=str(tmp_path),
        ext={},
        extension_enabled=lambda module, extension_id: (
            module == Enabled.__module__ and extension_id == Enabled.id
        ),
    )
    monkeypatch.setattr(
        MODULE + ".get_classlist_of_type_clazz_from_modulelist",
        lambda *args, **kwargs: [Enabled],
    )
    cwd_discovery = Mock(side_effect=AssertionError("CWD discovery imported code"))
    monkeypatch.setattr(MODULE + ".get_subclasses_for_clazz_in_cwd", cwd_discovery)
    monkeypatch.setattr(
        ExtensionManager, "configure_service_for_module", lambda *args: None
    )
    registered = Mock()
    monkeypatch.setattr(ExtensionManager, "register_blueprint_for_ext", registered)
    executor = Mock(return_value=SimpleNamespace(execute_ext_callbacks=lambda *a: None))
    monkeypatch.setattr(MODULE + ".CallbackExecutor", executor)
    with app.app_context():
        manager = ExtensionManager(specter, "alpha")
    assert list(manager.services) == ["enabled"]
    assert "unreviewed" not in specter.ext
    cwd_discovery.assert_not_called()
    registered.assert_called_once()
    assert registered.call_args.args[0] is Enabled
    assert executor.call_count == 1


def test_device_registration_rechecks_discovery_and_instance_policy(monkeypatch):
    manager = ExtensionManager.__new__(ExtensionManager)
    allowed = SimpleNamespace(id="addon")
    manager._services = {"addon": allowed}
    manager.extension_enabled = Mock(return_value=False)
    extractor = Mock(return_value=[])
    monkeypatch.setattr(
        ExtensionManager, "extract_thing_classes_from_extension", extractor
    )
    manager.register_devices_from_ext(allowed)
    manager.extension_enabled.assert_called_once_with("addon")
    extractor.assert_not_called()
    manager.extension_enabled.return_value = True
    manager.register_devices_from_ext(SimpleNamespace(id="addon"))
    extractor.assert_not_called()
    manager.register_devices_from_ext(allowed)
    extractor.assert_called_once()


def test_first_party_settings_do_not_offer_legacy_user_toggle():
    root = TEMPLATES.parents[1] / "specterext"
    for extension in ("spectrum", "notifications", "devhelp"):
        controller = (root / extension / "controller.py").read_text()
        assert "user.add_service(" not in controller
        assert "user.remove_service(" not in controller
        templates = root / extension / "templates" / extension
        for path in templates.rglob("*.jinja"):
            assert 'name="show_menu"' not in path.read_text()


def test_injections_ignore_legacy_user_selection():
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)))

    class Addon:
        id = "addon"
        name = "Addon"
        icon = "icon.png"
        visible_in_sidebar = True

        def inject_in_basejinja_head(self):
            return "head-marker"

        def inject_in_basejinja_body_top(self):
            return "top-marker"

        def inject_in_basejinja_body_bottom(self):
            return "bottom-marker"

    addon = Addon()
    manager = SimpleNamespace(
        services={addon.id: addon}, extension_enabled=lambda _id: True
    )
    specter = SimpleNamespace(service_manager=manager)
    env.globals["url_for"] = lambda endpoint, **kw: "/" + endpoint
    for path, marker in (
        ("services/inject_in_basejinja_head.jinja", "head-marker"),
        ("services/inject_in_basejinja_body_top.jinja", "top-marker"),
        ("services/inject_in_basejinja_body_bottom.jinja", "bottom-marker"),
    ):
        template = env.get_template(path)
        for legacy in ([], [addon.id]):
            assert marker in template.render(
                specter=specter, current_user=SimpleNamespace(services=legacy)
            )
        manager.extension_enabled = lambda _id: False
        assert marker not in template.render(
            specter=specter, current_user=SimpleNamespace(services=[addon.id])
        )
        manager.extension_enabled = lambda _id: True


def test_sidebar_follows_enablement_and_user_menu_choice():
    """Sidebar = enabled AND (user's show/hide choice, else plugin default)."""
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
    env.globals["url_for"] = lambda endpoint, **kw: "/" + endpoint

    class Addon(Extension):
        id = "addon"
        name = "Addon"
        icon = "icon.png"

    addon = Addon.__new__(Addon)
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._services = {addon.id: addon}
    enabled = {addon.id}
    manager.extension_enabled = lambda ext_id: ext_id in enabled
    template = env.get_template(
        "includes/sidebar/components/sidebar_services_list.jinja"
    )

    def render(**user):
        return template.render(
            specter=SimpleNamespace(service_manager=manager),
            current_user=SimpleNamespace(**user),
        )

    # opt_in default: hidden until the user shows it
    assert "Addon" not in render(services=[], hidden_services=[])
    assert "Addon" in render(services=[addon.id], hidden_services=[])
    enabled.clear()
    assert "Addon" not in render(services=[addon.id], hidden_services=[])
