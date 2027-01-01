"""Node-free regressions for Liquid funded PSETs and change-address reuse."""

import csv
from unittest.mock import Mock, patch

import pytest
from embit.liquid.descriptor import LDescriptor
from embit.liquid.pset import LOutputScope, PSET
from embit.liquid.transaction import LTransaction, LTransactionInput, LTransactionOutput
from embit.script import Script

from cryptoadvance.specter.liquid.rpc import LiquidRPC
from cryptoadvance.specter.liquid.txlist import LTxList
from cryptoadvance.specter.liquid.wallet import LWallet
from cryptoadvance.specter.rpc import BitcoinRPC


def output(value, blinded):
    scope = LOutputScope()
    scope.value = value
    scope.asset = bytes(32)
    scope.script_pubkey = Script(b"\x51")
    if blinded:
        scope.blinding_pubkey = b"\x02" + bytes(32)
    return scope


@pytest.mark.parametrize(
    "blinded,expected_values",
    [
        (True, [100]),
        (False, [0, 100]),
    ],
)
def test_funded_pset_removes_zero_only_with_blinded_outputs(blinded, expected_values):
    pset = PSET(version=2)
    pset.outputs = [output(0, blinded), output(100, blinded)]
    funded = {"psbt": str(pset)}
    rpc = object.__new__(LiquidRPC)
    with patch.object(
        BitcoinRPC, "__getattr__", return_value=Mock(return_value=funded)
    ) as call:
        result = rpc.walletcreatefundedpsbt([], [], blind=False)

    call.assert_called_once_with("walletcreatefundedpsbt")
    assert [
        out.value for out in PSET.from_string(result["psbt"]).outputs
    ] == expected_values


@pytest.mark.parametrize("unconfirmed_amount,expected_index", [(0.25, 8), (0, 7)])
def test_liquid_change_address_checks_unconfirmed_funds(
    monkeypatch, unconfirmed_amount, expected_index
):
    wallet = object.__new__(LWallet)
    wallet.change_address = "change-address"
    wallet.change_index = 7
    wallet.fetch_transactions = Mock()
    wallet.check_utxo = Mock()
    wallet.get_info = Mock()
    wallet.getnewaddress = Mock()
    rpc = Mock()
    rpc.getreceivedbyaddress.side_effect = lambda address, minconf=1, assetlabel=None: {
        "bitcoin": unconfirmed_amount if minconf == 0 else 0
    }
    monkeypatch.setattr(LWallet, "rpc", property(lambda self: rpc))

    wallet.getdata()

    rpc.getreceivedbyaddress.assert_called_once_with(
        "change-address", minconf=0, assetlabel=None
    )
    assert wallet.change_index == expected_index
    if unconfirmed_amount:
        wallet.getnewaddress.assert_called_once_with(change=True)
    else:
        wallet.getnewaddress.assert_not_called()


@pytest.fixture
def liquid_txlist(tmp_path):
    """The transactions of a Liquid wallet which received a coin"""
    key = "02" + "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
    parent = Mock(descriptor=LDescriptor.from_string(f"wpkh({key})"), chain="elreg")
    tx = LTransaction(
        vin=[LTransactionInput(b"\x01" * 32, 0)],
        vout=[LTransactionOutput(b"\x02" * 32, 1000, Script(b"\x51"))],
    )
    txlist = LTxList(str(tmp_path / "txs.csv"), parent, Mock())
    txlist.add({tx.txid().hex(): {"hex": str(tx), "time": 1, "blockheight": 1}})
    return txlist


def test_liquid_transactions_are_not_filtered_out(liquid_txlist):
    """check_utxo() looks up every utxo in get_transactions(), see #2706"""
    transactions = liquid_txlist.get_transactions(current_blockheight=1)
    assert [tx["txid"] for tx in transactions] == list(liquid_txlist)


@pytest.fixture
def liquid_history(liquid_txlist):
    """Like Wallet.txlist(): address, amount and label are None"""
    transactions = liquid_txlist.get_transactions(current_blockheight=1)
    for tx in transactions:
        tx["label"] = None
    return transactions


@pytest.mark.parametrize("search", ["nomatch", "None", "> 1", "< 1"])
def test_search_liquid_history(app_no_node, liquid_history, search):
    from cryptoadvance.specter.server_endpoints.wallets.wallets_api import (
        process_txlist,
    )

    assert process_txlist(liquid_history, search=search) == ([], 0)
    txid = liquid_history[0]["txid"]
    assert process_txlist(liquid_history, search=txid) == (liquid_history, 1)


def test_sort_liquid_history(app_no_node, liquid_history):
    from cryptoadvance.specter.server_endpoints.wallets.wallets_api import (
        process_txlist,
    )

    with_amount = {**liquid_history[0], "amount": 0.5}
    txlist, _ = process_txlist(
        [with_amount, *liquid_history, *liquid_history], sortby="amount"
    )
    assert [tx["amount"] for tx in txlist] == [None, None, 0.5]


@pytest.mark.parametrize("prices", [False, True])
def test_export_liquid_history(app_no_node, liquid_history, prices):
    from cryptoadvance.specter.server_endpoints.wallets.wallets_api import (
        txlist_to_csv,
    )

    wallet = Mock()
    wallet.getlabel.side_effect = lambda address: address
    with app_no_node.test_request_context(), patch(
        "cryptoadvance.specter.server_endpoints.wallets.wallets_api.get_price_at",
        return_value=(1000, "$"),
    ):
        header, row = csv.reader(txlist_to_csv(wallet, liquid_history, prices))
    row = dict(zip(header, row))
    assert row["TxID"] == liquid_history[0]["txid"]
    assert row["Amount (BTC)"] == row["Address"] == row["Category"] == ""
    assert row["Value (USD)"] == "not supported"
