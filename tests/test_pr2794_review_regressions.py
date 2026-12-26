"""Regression checks for extension classification and device display copies."""

import copy
from types import SimpleNamespace

from cryptoadvance.specter.services.inventory import (
    classify_extension,
    effective_enabled,
)


def test_configured_external_module_is_non_internal_without_new_allowlist_entry():
    module = "acme.specterext.newaddon.service"
    assert classify_extension(module, "newaddon") == "non-internal"
    assert effective_enabled(module, "newaddon", {"services": ["newaddon"]})
    assert not effective_enabled(module, "newaddon", {"services": []})


def test_reserved_internal_id_cannot_be_claimed_by_other_module():
    assert classify_extension("acme.specterext.fake.service", "electrum") == "unknown"
    assert not effective_enabled(
        "acme.specterext.fake.service", "electrum", {"services": ["electrum"]}
    )
    assert classify_extension(None, "newaddon") == "unknown"


def test_electrum_callbacks_use_same_internal_inventory_as_routes():
    from cryptoadvance.specter.managers.service_manager.callback_executor import (
        CallbackExecutor,
    )

    executor = CallbackExecutor(
        {}, enforce_opt_in=True, extension_enabled=lambda name: name == "electrum"
    )
    callback = SimpleNamespace(id="after_serverpy_init_app")
    assert executor.callback_allowed(SimpleNamespace(id="electrum"), callback)
    assert not executor.callback_allowed(SimpleNamespace(id="faucet"), callback)


def test_enabled_external_can_append_to_internal_middleware_without_request():
    from unittest.mock import patch
    from cryptoadvance.specter.managers.service_manager.callback_executor import (
        CallbackExecutor,
    )
    from cryptoadvance.specter.services.callbacks import adjust_view_model

    internal = SimpleNamespace(
        id="electrum", callback_adjust_view_model=lambda model: model + ["internal"]
    )
    external = SimpleNamespace(
        id="addon", callback_adjust_view_model=lambda model: model + ["external"]
    )
    enabled = {"electrum"}
    executor = CallbackExecutor(
        {}, enforce_opt_in=True, extension_enabled=lambda name: name in enabled
    )
    with patch.object(
        CallbackExecutor, "services_sorted", property(lambda self: [internal, external])
    ):
        assert executor.execute_ext_callbacks(adjust_view_model, []) == ["internal"]
        enabled.add("addon")
        assert executor.execute_ext_callbacks(adjust_view_model, []) == [
            "internal",
            "external",
        ]
        enabled.remove("addon")
        assert executor.execute_ext_callbacks(adjust_view_model, []) == ["internal"]


def test_device_deepcopy_preserves_live_manager_and_copies_mutable_keys(tmp_path):
    from cryptoadvance.specter.devices.generic import GenericDevice
    from cryptoadvance.specter.managers.device_manager import DeviceManager

    class RpcBackedServiceManager:
        def __deepcopy__(self, memo):
            raise AssertionError("deepcopy must not traverse live service manager")

    manager = DeviceManager(str(tmp_path), service_manager=RpcBackedServiceManager())
    saved = GenericDevice(
        "sample", "sample", [SimpleNamespace(derivation="m/84h/0h/0h")], "", "", manager
    )
    displayed = copy.deepcopy(saved)
    assert displayed is not saved
    assert displayed.manager is manager
    assert displayed.keys is not saved.keys
    assert displayed.keys[0] is not saved.keys[0]
    displayed.keys[0].derivation = "m/49h/0h/0h"
    assert saved.keys[0].derivation == "m/84h/0h/0h"
