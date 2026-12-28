"""Node-backed wallet isolation with two authenticated users.

The extension route and private device checks live in the separate process-
restart integration test; this test verifies the wallet boundary with Core.
"""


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
