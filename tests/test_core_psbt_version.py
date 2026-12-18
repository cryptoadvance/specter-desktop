"""Keep Bitcoin Core funded PSBTs compatible with v0-only signers."""

from unittest.mock import MagicMock

import pytest

from cryptoadvance.specter.wallet.wallet import Wallet


@pytest.mark.parametrize(
    "core_version, expected_tail",
    [
        (300200, ()),  # Core 30.2 does not accept a seventh argument
        (310000, ()),
        (320000, (2, 0)),
        (320100, (2, 0)),  # Core 32.1 otherwise creates PSBT v2
        (330000, (2, 0)),
    ],
)
@pytest.mark.parametrize("fee_rate", [0, 5])
@pytest.mark.parametrize("readonly", [False, True])
def test_createpsbt_requests_v0_only_on_supported_bitcoin_core(
    core_version, expected_tail, fee_rate, readonly
):
    wallet = MagicMock()
    wallet.name = "test"
    wallet.MIN_FEE_RATE = 1
    wallet.amount_available = 1
    wallet.balance = {"trusted": 1}
    wallet.change_address = "change"
    wallet.manager.bitcoin_core_version_raw = core_version
    wallet.rpc.getchaintips.return_value = [{"height": 123}]
    wallet.rpc.walletcreatefundedpsbt.return_value = {"psbt": "funded"}
    wallet.fill_psbt.return_value = "filled"
    wallet.keys = []
    wallet._devices = []

    result = Wallet.createpsbt(
        wallet, ["destination"], [0.1], fee_rate=fee_rate, readonly=readonly
    )

    assert result is wallet.PSBTCls.return_value
    assert wallet.rpc.walletcreatefundedpsbt.call_count == 1
    args, kwargs = wallet.rpc.walletcreatefundedpsbt.call_args
    assert kwargs == {}
    assert args[:3] == ([], [{"destination": 0.1}], 123)
    assert args[4:] == (True, *expected_tail)
    assert args[3]["add_inputs"] is True
    if fee_rate:
        assert args[3]["feeRate"] == 0.00005
    else:
        assert "feeRate" not in args[3]
    assert wallet.save_pending_psbt.called is not readonly
