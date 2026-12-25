"""Node-free regression for outputs whose nonce doesn't match the wallet seed."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from cryptoadvance.specter.liquid import txlist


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
