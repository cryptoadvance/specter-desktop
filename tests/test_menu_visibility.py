"""Per-user sidebar visibility with a per-plugin default (optionality)."""

from types import SimpleNamespace
from unittest.mock import Mock

from cryptoadvance.specter.managers.service_manager import ExtensionManager
from cryptoadvance.specter.services.service import ServiceOptionality


def _manager(*exts, enabled=None):
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._services = {ext.id: ext for ext in exts}
    enabled = {ext.id for ext in exts} if enabled is None else enabled
    manager.extension_enabled = lambda ext_id: ext_id in enabled
    return manager


def _ext(ext_id, optionality=ServiceOptionality.opt_in, visible=True):
    return SimpleNamespace(
        id=ext_id, optionality=optionality, visible_in_sidebar=visible
    )


def test_default_follows_optionality():
    user = SimpleNamespace(services=[], hidden_services=[])
    opt_in, opt_out, mandatory = (
        _ext("in"),
        _ext("out", ServiceOptionality.opt_out),
        _ext("must", ServiceOptionality.mandatory),
    )
    manager = _manager(opt_in, opt_out, mandatory)
    assert not manager.shown_in_menu(user, opt_in)
    assert manager.shown_in_menu(user, opt_out)
    assert manager.shown_in_menu(user, mandatory)
    assert not manager.menu_toggleable(mandatory)


def test_user_choice_overrides_default():
    opt_in, opt_out = _ext("in"), _ext("out", ServiceOptionality.opt_out)
    manager = _manager(opt_in, opt_out)
    user = SimpleNamespace(services=["in"], hidden_services=["out"])
    assert manager.shown_in_menu(user, opt_in)
    assert not manager.shown_in_menu(user, opt_out)


def test_legacy_opt_out_hidden_choice_migrates_on_load():
    from cryptoadvance.specter.user import User

    opt_in = _ext("in")
    opt_out = _ext("out", ServiceOptionality.opt_out)
    kept = _ext("kept", ServiceOptionality.opt_out)
    manager = _manager(opt_in, opt_out, kept)
    manager._catalog_only = {
        "catalog": SimpleNamespace(id="catalog", optionality="opt_out")
    }
    specter = SimpleNamespace(service_manager=manager, config={"uid": "test"})
    legacy = {
        "id": "1",
        "username": "legacy",
        "password": "hash",
        "is_admin": False,
        "config": {},
        "services": ["kept"],
    }
    user = User.from_json(legacy, specter)
    assert user.hidden_services == ["out", "catalog"]
    assert not manager.shown_in_menu(user, opt_out)
    assert manager.shown_in_menu(user, kept)
    assert user.json["hidden_services"] == ["out", "catalog"]
    reloaded = User.from_json(user.json, specter)
    assert reloaded.hidden_services == ["out", "catalog"]
    # A user who already has a new-format choice must keep that choice.
    already_migrated = User.from_json(dict(legacy, hidden_services=[]), specter)
    assert manager.shown_in_menu(already_migrated, opt_out)
    # Storage fixtures and early deserialization may use a manager placeholder.
    placeholder = SimpleNamespace(service_manager=Mock(), config={"uid": "test"})
    assert User.from_json(legacy, placeholder).hidden_services == []


def test_never_shown_when_disabled_unloaded_or_invisible():
    user = SimpleNamespace(services=["off", "hidden"], hidden_services=[])
    off, invisible = _ext("off"), _ext("hidden", visible=False)
    manager = _manager(off, invisible, enabled={"hidden"})
    assert not manager.shown_in_menu(user, off)
    assert not manager.shown_in_menu(user, invisible)
    assert not manager.menu_toggleable(invisible)
    assert not manager.shown_in_menu(user, _ext("notloaded"))
    # anonymous users have no choices; defaults apply
    assert not manager.shown_in_menu(SimpleNamespace(), off)


def test_user_persists_hidden_services(app_no_node):
    manager = app_no_node.specter.user_manager
    user = manager.create_user("menu_user", "menu_user", "password", {})
    user.remove_service("addon")
    assert user.hidden_services == ["addon"]
    assert user.json["hidden_services"] == ["addon"]
    user.add_service("addon")
    assert user.hidden_services == [] and user.services == ["addon"]
    user.remove_service("addon")
    reloaded = type(user).from_json(user.json, app_no_node.specter)
    assert reloaded.hidden_services == ["addon"] and reloaded.services == []


def test_menu_route_sets_user_choice(app_no_node):
    from flask_login import login_user

    from cryptoadvance.specter.services.controller import set_menu_visibility

    app = app_no_node
    app.config["LOGIN_DISABLED"] = False
    manager = app.specter.service_manager
    ext = _ext("menuaddon")
    manager._services[ext.id] = ext
    original_enabled = manager.extension_enabled
    manager.extension_enabled = lambda ext_id: ext_id == ext.id or original_enabled(
        ext_id
    )
    user = app.specter.user_manager.create_user(
        "menu_route", "menu_route", "password", {}
    )
    try:
        for form, shown in (({"show": ["0", "1"]}, True), ({"show": "0"}, False)):
            with app.test_request_context(
                f"/services/choose/{ext.id}/menu", method="POST", data=form
            ):
                login_user(user)
                assert set_menu_visibility(ext.id).status_code == 302
            assert manager.shown_in_menu(user, ext) is shown
        with app.test_request_context("/services/choose/x/menu", method="POST"):
            login_user(user)
            assert set_menu_visibility("unknown")[1] == 404
    finally:
        manager._services.pop(ext.id, None)
        manager.extension_enabled = original_enabled
