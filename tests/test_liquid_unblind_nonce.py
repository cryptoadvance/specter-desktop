"""Node-free regressions for outputs whose nonce doesn't match the wallet seed."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from embit.ec import PrivateKey

from cryptoadvance.specter.liquid import rpc, txlist


def test_unblind_keeps_values_when_the_nonce_does_not_match():
    # range proof message with a blinding pubkey for output 0
    message = b"\x05\x01" + bytes(4) + b"\x21" + b"\x02" * 33 + b"\x00"
    asset = b"\x01" * 32
    out = SimpleNamespace(
        value=b"\x08" * 33,
        asset=b"\x0a" * 33,
        script_pubkey=Mock(),
        ecdh_pubkey=b"another key",
        unblind=lambda *args, **kwargs: (1000, asset, b"", b"", message, 0, 0),
        witness=SimpleNamespace(range_proof=SimpleNamespace(is_empty=False)),
    )
    item = SimpleNamespace(
        descriptor=SimpleNamespace(is_blinded=True, blinding_key=Mock()),
        network=Mock(),
        tx=SimpleNamespace(vout=[out]),
    )

    with patch.multiple(
        txlist,
        slip77=Mock(),
        PSET=Mock(return_value=Mock(txseed=Mock(return_value=bytes(32)))),
        tagged_hash=Mock(return_value=b"\x01" * 32),
    ):
        txlist.LTxItem._unblind(item)

    assert (out.value, out.asset) == (1000, asset)


def test_rpc_goes_on_after_an_output_whose_nonce_does_not_match():
    key = b"\x01" * 32
    asset = b"\x01" * 32
    # range proof message with blinding pubkeys for outputs 0 and 2
    message = b"".join(
        b"\x05\x01" + bytes([i]) + bytes(3) + b"\x21" + b"\x02" * 33 for i in (0, 2)
    )

    def output(value, ecdh_pubkey, unblind, script=b"\x51"):
        return SimpleNamespace(
            value=value,
            asset=asset,
            script_pubkey=SimpleNamespace(data=script),
            ecdh_pubkey=ecdh_pubkey,
            unblind=unblind,
            witness=Mock(),
        )

    refuse = Mock(side_effect=RuntimeError("Failed to rewind the proof"))
    read = Mock(return_value=(1000, asset, b"", b"", message + b"\x00", 0, 0))
    commitment = b"\x08" * 33
    tx = SimpleNamespace(
        vout=[
            output(commitment, b"another key", refuse),
            output(commitment, b"", read),
            output(commitment, PrivateKey(key).sec(), refuse),
            output(250, b"", refuse, script=b""),
        ]
    )
    calls = {
        "decoderawtransaction": lambda raw: {
            "vout": [{"scriptPubKey": {}} for _ in tx.vout]
        },
        "unblindrawtransaction": refuse,
        "getblockchaininfo": lambda: {"chain": "elreg"},
    }
    client = rpc.LiquidRPC.__new__(rpc.LiquidRPC)
    client._master_blinding_key = Mock()

    with patch.object(
        rpc.BitcoinRPC, "__getattr__", lambda self, name: calls[name]
    ), patch.multiple(
        rpc,
        LTransaction=Mock(from_string=Mock(return_value=tx)),
        PSET=Mock(return_value=Mock(txseed=Mock(return_value=bytes(32)))),
        get_network=Mock(),
        slip77=Mock(),
        tagged_hash=Mock(return_value=key),
        unblind=Mock(return_value=(2000, asset, b"", b"", b"", 0, 0)),
    ):
        decoded = client.decoderawtransaction("00")

    assert "value" not in decoded["vout"][0]
    assert decoded["vout"][1]["value"] == 0.00001
    assert decoded["vout"][2]["value"] == 0.00002
    assert decoded["fee"] == 0.0000025
