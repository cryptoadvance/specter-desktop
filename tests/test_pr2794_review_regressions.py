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

    executor = CallbackExecutor({}, enforce_opt_in=True)
    callback = SimpleNamespace(id="after_serverpy_init_app")
    assert executor.callback_allowed(SimpleNamespace(id="electrum"), callback)
    assert not executor.callback_allowed(SimpleNamespace(id="faucet"), callback)


def test_device_display_copy_does_not_copy_manager_or_mutate_saved_keys():
    from cryptoadvance.specter.server_endpoints.devices import copy_device_for_display

    class Manager:
        def __deepcopy__(self, memo):
            raise AssertionError("display must not deepcopy RPC-backed device manager")

    saved = SimpleNamespace(
        manager=Manager(), keys=[SimpleNamespace(derivation="m/84h/0h/0h")]
    )
    displayed = copy_device_for_display(saved)
    assert displayed is not saved
    assert displayed.manager is saved.manager
    assert displayed.keys is not saved.keys
    assert displayed.keys[0] is not saved.keys[0]
    displayed.keys[0].derivation = "m/49h/0h/0h"
    assert saved.keys[0].derivation == "m/84h/0h/0h"
