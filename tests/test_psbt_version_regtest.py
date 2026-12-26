"""Bitcoin Core regtest coverage for Specter's three unsigned spending paths.

Node/wallet setup errors are deliberately outside the version assertions: a failed
fixture or broadcast is not evidence that a PSBT version regression was reached.
"""

from uuid import uuid4

from embit.psbt import PSBT

import pytest

from cryptoadvance.specter.process_controller.bitcoind_controller import (
    BitcoindPlainController,
)
from fix_devices_and_wallets import create_hot_wallet_device


@pytest.fixture(scope="session")
def bitcoin_regtest(request):
    # Isolate RPC-only tests from a host's P2P binding (Core 32 may try to
    # listen on the RPC port when the controller supplies legacy -port).
    # The full suite already runs a shared Core node on RPC port 18543.
    controller = BitcoindPlainController(
        bitcoind_path="tests/bitcoin/bin/bitcoind", rpcport=18547
    )
    # The existing shared controller's createwallet("") setup fails on 32.1;
    # prepare a disposable named faucet wallet instead of changing that fixture.
    controller._start_node(
        cleanup_at_exit=True, cleanup_hard=True, extra_args=["-listen=0"]
    )
    try:
        controller.wait_for_node(controller.rpcconn)
        assert controller.version() == request.config.getoption("--bitcoind-version")
        rpc = controller.get_rpc()
        rpc.createwallet("psbt_version_faucet")
        faucet = rpc.wallet("psbt_version_faucet")
        rpc.generatetoaddress(101, faucet.getnewaddress())
        yield controller
    finally:
        controller.stop_bitcoind()


def test_spending_paths_emit_psbt_v0(bitcoin_regtest, specter_regtest_configured):
    specter = specter_regtest_configured
    device = create_hot_wallet_device(specter)
    key = next(key for key in device.keys if key.key_type == "wpkh")
    wallet = specter.wallet_manager.create_wallet(
        "psbt_version_" + uuid4().hex[:8], 1, "wpkh", [key], [device]
    )
    faucet = bitcoin_regtest.get_rpc().wallet("psbt_version_faucet")
    faucet.sendtoaddress(wallet.getnewaddress(), 1)
    bitcoin_regtest.get_rpc().generatetoaddress(1, faucet.getnewaddress())
    wallet.update()

    destination = wallet.getnewaddress()
    created = wallet.createpsbt([destination], [0.1], fee_rate=2, readonly=True)
    assert created.psbt.version is None, "createpsbt must emit PSBT v0"

    # A real unconfirmed replaceable transaction is required for the RBF
    # paths. No fake txid, stubbed PSBT or mocked Core funding call here.
    signed = device.sign_psbt(str(created), wallet, "")["psbt"]
    finalized = wallet.rpc.finalizepsbt(signed)
    assert finalized["complete"], "wallet signing/finalization setup failed"
    txid = wallet.rpc.sendrawtransaction(finalized["hex"])
    wallet.update()

    bumped = wallet.bumpfee(txid, fee_rate=5)
    assert (
        PSBT.from_string(bumped["base64"]).version is None
    ), "bumpfee must emit PSBT v0"
    cancelled = wallet.canceltx(txid, fee_rate=5)
    assert (
        PSBT.from_string(cancelled["base64"]).version is None
    ), "canceltx must emit PSBT v0"
