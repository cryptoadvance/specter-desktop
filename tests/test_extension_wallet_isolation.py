"""Node-backed wallet isolation with two authenticated users.

The extension route and private device checks live in the separate process-
restart integration test; this test verifies the wallet boundary with Core.
"""

from pathlib import Path

import pytest

from cryptoadvance.specter.device import Device
from cryptoadvance.specter.managers import device_manager as device_manager_module
from cryptoadvance.specter.specter_error import SpecterError


def test_two_users_cannot_use_each_others_core_wallet(app, specter_regtest_configured):
    specter = specter_regtest_configured
    specter.config["auth"]["method"] = "usernamepassword"
    users = specter.user_manager
    alice = users.create_user("pr2794_alice", "pr2794_alice", "password", {})
    bob = users.create_user("pr2794_bob", "pr2794_bob", "password", {})
    source = specter.device_manager.get_by_alias("trezor")
    key = next(key for key in source.keys if key.key_type == "wpkh")
    alice_device = alice.device_manager.add_device(
        "alice private", source.device_type, [key]
    )
    wallet = alice.wallet_manager.create_wallet(
        "pr2794_private_wallet", 1, "wpkh", [key], [alice_device]
    )
    assert wallet.alias in alice.wallet_manager.wallets
    assert wallet.alias not in bob.wallet_manager.wallets

    client = app.test_client()
    assert (
        client.post(
            "/auth/login", data={"username": alice.username, "password": "password"}
        ).status_code
        == 302
    )
    url = f"/wallets/wallet/{wallet.alias}/receive/"
    assert client.get(url).status_code == 200
    client.get("/auth/logout")
    assert (
        client.post(
            "/auth/login", data={"username": bob.username, "password": "password"}
        ).status_code
        == 302
    )
    overview = client.get("/wallets/wallets_overview/")
    assert overview.status_code == 200
    assert wallet.name.encode() not in overview.data
    # The wallet manager used by the real HTTP request is Bob's. A direct
    # cross-user alias cannot resolve, including on a state-changing request.
    get_response = client.get(url)
    assert get_response.status_code in (302, 403, 404), get_response.status_code
    post_response = client.post(url, data={"action": "newaddress"})
    assert post_response.status_code in (302, 403, 404), post_response.status_code
    assert wallet.alias in alice.wallet_manager.wallets


def test_addon_wallet_files_survive_device_disable_and_restore(
    app, specter_regtest_configured, monkeypatch
):
    """A wallet is unavailable without its device, but neither JSON is lost."""
    specter = specter_regtest_configured
    user = specter.user_manager.create_user(
        "pr2794_recovery", "pr2794_recovery", "password", {}
    )
    source = specter.device_manager.get_by_alias("trezor")
    key = next(key for key in source.keys if key.key_type == "wpkh")

    class AddonDevice(Device):
        device_type = "pr2794-addon-device"
        required_extension_id = "pr2794-addon"

    monkeypatch.setattr(
        device_manager_module,
        "all_device_classes",
        [*device_manager_module.all_device_classes, AddonDevice],
    )
    enabled = [True]
    manager = specter.service_manager
    original_enabled = manager.extension_enabled
    monkeypatch.setattr(
        manager,
        "extension_enabled",
        lambda extension_id: (
            enabled[0]
            if extension_id == AddonDevice.required_extension_id
            else original_enabled(extension_id)
        ),
    )
    device_manager = user.device_manager
    unrelated = device_manager.add_device("unrelated", source.device_type, [key])
    device = device_manager.add_device("addon key", AddonDevice.device_type, [key])
    wallet = user.wallet_manager.create_wallet(
        "pr2794_recovery_wallet", 1, "wpkh", [key], [device]
    )
    device_json, wallet_json = Path(device.fullpath), Path(wallet.fullpath)
    original_device, original_wallet = (
        device_json.read_bytes(),
        wallet_json.read_bytes(),
    )

    enabled[0] = False
    device_manager.update()
    assert device_manager.get_by_alias(device.alias) is None
    with pytest.raises(SpecterError, match="unavailable or disabled"):
        _ = wallet.devices
    # Listing an ordinary device must not touch the disabled wallet's signer.
    assert unrelated.wallets(user.wallet_manager) == []
    # Simulate the cold-start reconstruction of the user wallet manager while
    # the add-on is unavailable. Core can retain the wallet; Specter refuses
    # to operate without its concrete device and records the failed load.
    user._wallet_manager = None
    unavailable = user.wallet_manager
    assert wallet.name not in unavailable.wallets
    assert any(
        entry["alias"] == wallet.alias for entry in unavailable.failed_load_wallets
    )
    assert device_json.read_bytes() == original_device
    assert wallet_json.read_bytes() == original_wallet

    enabled[0] = True
    device_manager.update()
    user._wallet_manager = None
    restored = user.wallet_manager.get_by_alias(wallet.alias)
    assert type(restored.devices[0]) is AddonDevice
    assert device_json.read_bytes() == original_device
    assert wallet_json.exists()
