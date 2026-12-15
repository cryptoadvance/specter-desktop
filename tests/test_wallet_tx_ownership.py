"""Ownership fallback when watch-only Core omits output derivations."""

from types import SimpleNamespace

from cryptoadvance.specter.wallet.txlist import WalletAwareTxItem


class TxWithoutDerivations(dict):
    is_taproot = False

    def __init__(self, known_addresses, outputs):
        super().__init__()
        self._addresses = known_addresses
        self.psbt = SimpleNamespace(inputs=[], outputs=outputs)


def test_known_wallet_output_is_mine_without_core_derivations():
    tx = TxWithoutDerivations(
        {"bcrt1qknown": object()},
        [SimpleNamespace(is_mine=False, address="bcrt1qknown")],
    )

    assert WalletAwareTxItem.ismine.fget(tx) is True
    assert tx["ismine"] is True


def test_foreign_output_is_not_mine_without_core_derivations():
    tx = TxWithoutDerivations(
        {"bcrt1qknown": object()},
        [SimpleNamespace(is_mine=False, address="bcrt1qforeign")],
    )

    assert WalletAwareTxItem.ismine.fget(tx) is False
    assert tx["ismine"] is False
