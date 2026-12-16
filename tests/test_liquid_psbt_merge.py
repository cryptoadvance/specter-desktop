"""Liquid PSET merge regressions: finalized raw txs and sighash handling."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from embit import ec
from embit.liquid.networks import get_network
from embit.liquid.pset import PSET
from embit.liquid.transaction import (
    LTransaction,
    LTransactionInput,
    LTransactionOutput,
    TxInWitness,
)
from embit.psbt import PSBT
from embit.script import Script, Witness
from embit.transaction import SIGHASH, Transaction, TransactionInput, TransactionOutput

from cryptoadvance.specter.liquid.txlist import LTxList
from cryptoadvance.specter.liquid.rpc import LiquidRPC
from cryptoadvance.specter.liquid.util.pset import SpecterPSET, to_canonical_pset
from cryptoadvance.specter.util.psbt import SpecterPSBT, witness_items

ASSET = b"\x01" * 32
DEST = Script(b"\x00\x14" + b"\x02" * 20)
CHANGE = Script(b"\x00\x14" + b"\x03" * 20)
NETWORK = get_network("liquidv1")


def bitcoin_pending():
    tx = Transaction(
        vin=[TransactionInput(b"\x01" * 32, 0)],
        vout=[TransactionOutput(900, DEST)],
    )
    psbt = PSBT(tx)
    psbt.inputs[0].witness_utxo = TransactionOutput(1000, CHANGE)
    return SpecterPSBT(psbt, None, None)


def liquid_pending():
    tx = LTransaction(
        vin=[LTransactionInput(b"\x01" * 32, 0)],
        vout=[
            LTransactionOutput(ASSET, 900, DEST),
            LTransactionOutput(ASSET, 100, CHANGE),
        ],
    )
    pset = PSET(tx)
    pset.inputs[0].witness_utxo = LTransactionOutput(ASSET, 1000, CHANGE)
    return SpecterPSET(pset, None, NETWORK)


def test_witness_items_handles_bitcoin_and_liquid_inputs():
    btc_vin = TransactionInput(b"\x01" * 32, 0, witness=Witness([b"sig"]))
    liquid_vin = LTransactionInput(
        b"\x01" * 32, 0, witness=TxInWitness(script_witness=Witness([b"sig"]))
    )
    assert witness_items(btc_vin) == [b"sig"]
    assert witness_items(liquid_vin) == [b"sig"]


def test_liquid_finalized_raw_transaction_with_empty_scriptsig_is_accepted():
    """Elements Core finalizes into TxInWitness, leaving scriptSig empty."""
    psbt = liquid_pending()
    final = LTransaction.parse(psbt.psbt.tx.serialize())
    assert final.vin[0].script_sig.data == b""
    final.vin[0].witness = TxInWitness(script_witness=Witness([b"sig", b"pub"]))
    psbt.update(None, {"hex": final.serialize().hex()})
    assert psbt.raw == final.serialize()


def test_liquid_finalized_raw_transaction_without_witness_is_rejected():
    psbt = liquid_pending()
    final = LTransaction.parse(psbt.psbt.tx.serialize())
    with pytest.raises(ValueError, match="Final transaction"):
        psbt.update(None, {"hex": final.serialize().hex()})
    assert psbt.raw is None


def test_liquid_finalized_raw_uses_commitments_not_unblinded_output_values():
    psbt = liquid_pending()
    output = psbt.psbt.outputs[0]
    output.asset_commitment = b"\x0a" + b"\x04" * 32
    output.value_commitment = b"\x08" + b"\x05" * 32
    output.ecdh_pubkey = b"\x02" + b"\x06" * 32
    final = LTransaction.parse(psbt.psbt.tx.serialize())
    final.vout[0] = output.blinded_vout
    final.vin[0].witness = TxInWitness(script_witness=Witness([b"sig"]))
    assert final.vout[0].value != output.value
    psbt.update(None, {"hex": final.serialize().hex()})
    assert psbt.raw == final.serialize()

    # Confidential commitment/asset/nonce changes must not pass as the same output.
    psbt.raw = None
    final.vout[0].value = b"\x08" + b"\x07" * 32
    with pytest.raises(ValueError, match="Final transaction"):
        psbt.update(None, {"hex": final.serialize().hex()})
    assert psbt.raw is None


@pytest.mark.elm
def test_elements_blind_sign_finalize_and_merge_raw(elements_elreg):
    """Real confidential outputs and witness from Elements Core, not synthetic PSETs."""
    rpc = elements_elreg.get_rpc()
    rpc.createwallet("psbt_blind_sign_merge")
    wallet = LiquidRPC(
        user=rpc.user,
        password=rpc.password,
        port=rpc.port,
        host=rpc.host,
        protocol=rpc.protocol,
    ).wallet("psbt_blind_sign_merge")
    # Elements' initial free coins are OP_TRUE outputs. The controller's default
    # descriptor wallet does not import them; a legacy wallet recognizes them.
    rpc.createwallet("psbt_faucet", False, False, "", False, False, False)
    faucet = rpc.wallet("psbt_faucet")
    faucet.rescanblockchain()
    faucet.sendtoaddress(wallet.getnewaddress(), 1)
    faucet.generatetoaddress(
        1, faucet.getaddressinfo(faucet.getnewaddress())["unconfidential"]
    )
    assert wallet.getbalance() >= 1
    result = wallet.walletcreatefundedpsbt(
        [], [{wallet.getnewaddress(): 0.1}], 0, {"includeWatching": True}
    )
    pending = SpecterPSET(result["psbt"], None, get_network("liquidregtest"))
    assert any(out.is_blinded for out in pending.psbt.outputs)
    assert any(
        out.value is not None and out.value_commitment is not None
        for out in pending.psbt.outputs
    )
    signed = wallet.walletprocesspsbt(result["psbt"])
    finalized = wallet.finalizepsbt(signed["psbt"])
    assert finalized["complete"]
    assert finalized["hex"]
    final_tx = LTransaction.parse(bytes.fromhex(finalized["hex"]))
    assert any(not isinstance(out.value, int) for out in final_tx.vout)
    assert all(witness_items(vin) for vin in final_tx.vin)
    pending.update(signed["psbt"], raw=finalized, trusted=True)
    assert pending.raw.hex() == finalized["hex"]


@pytest.mark.elm
def test_native_blinded_wallet_change_signs_without_specter_canonicalization(
    elements_elreg,
    monkeypatch,
):
    """Control: native signing must retain explicit wallet-change data.

    Do not replace the wrapper with this bypass: counterparty-supplied explicit
    output fields are untrusted and must not be forwarded indiscriminately.
    """
    rpc = elements_elreg.get_rpc()
    rpc.createwallet("psbt_native_change")
    wallet = LiquidRPC(
        user=rpc.user,
        password=rpc.password,
        port=rpc.port,
        host=rpc.host,
        protocol=rpc.protocol,
    ).wallet("psbt_native_change")
    rpc.createwallet("psbt_native_faucet", False, False, "", False, False, False)
    faucet = rpc.wallet("psbt_native_faucet")
    faucet.rescanblockchain()
    # The preceding test can consume the initial OP_TRUE funds. Its recipient
    # wallet still holds the confirmed coins; fresh elreg blocks pay no subsidy.
    donor = (
        rpc.wallet("psbt_blind_sign_merge")
        if "psbt_blind_sign_merge" in rpc.listwallets()
        else faucet
    )
    donor.sendtoaddress(wallet.getnewaddress(), 0.2)
    faucet.generatetoaddress(
        1, faucet.getaddressinfo(faucet.getnewaddress())["unconfidential"]
    )
    destination = wallet.getaddressinfo(wallet.getnewaddress())["unconfidential"]
    original = wallet.walletcreatefundedpsbt([], [{destination: 0.1}], 0)["psbt"]
    pset = PSET.from_string(original)
    blinded = [out for out in pset.outputs if out.is_blinded]
    assert blinded and all(
        out.value is not None and out.asset is not None for out in blinded
    )

    # This is deliberately the *native* method on the same wallet RPC object.
    native_process = super(LiquidRPC, wallet).__getattr__("walletprocesspsbt")
    signed = native_process(original, True)
    assert signed["complete"]
    native_finalize = super(LiquidRPC, wallet).__getattr__("finalizepsbt")
    finalized = native_finalize(signed["psbt"])
    assert finalized["complete"]
    assert any(
        not isinstance(out.value, int)
        for out in LTransaction.parse(bytes.fromhex(finalized["hex"])).vout
    )

    # Specter's signing wrapper must also succeed without forwarding unverified
    # explicit fields from a different output.
    cleaned_original = PSET.from_string(
        to_canonical_pset(
            original, preserve_blinded_output=wallet._verified_owned_blinded_output
        )
    )
    assert any(
        out.is_blinded and out.value is not None and out.asset is not None
        for out in cleaned_original.outputs
    )
    wrapped = wallet.walletprocesspsbt(original, True)
    assert wrapped["complete"]
    assert native_finalize(wrapped["psbt"])["complete"]

    # A hostile PSET can lie about explicit amounts even for our own script.
    # The canonicalizer must remove those claims rather than forwarding them.
    hostile = PSET.from_string(original)
    hostile_change = next(out for out in hostile.outputs if out.is_blinded)
    hostile_change.value += 1
    cleaned = PSET.from_string(
        to_canonical_pset(
            str(hostile), preserve_blinded_output=wallet._verified_owned_blinded_output
        )
    )
    cleaned_change = next(out for out in cleaned.outputs if out.is_blinded)
    assert cleaned_change.value != hostile_change.value
    assert cleaned_change.value_blinding_factor is None

    # Even valid commitment data must not be forwarded for an output the
    # wallet does not own (the external signer can supply its own factors).
    with monkeypatch.context() as m:
        m.setattr(wallet, "getaddressinfo", lambda address: {"ismine": False})
        foreign = PSET.from_string(
            to_canonical_pset(
                original,
                preserve_blinded_output=wallet._verified_owned_blinded_output,
            )
        )
        assert all(
            out.value_blinding_factor is None
            for out in foreign.outputs
            if out.is_blinded
        )


@pytest.mark.elm
def test_real_counterparty_output_is_stripped_and_owned_change_signs(elements_elreg):
    """Use separate disposable Elements wallets rather than an ownership mock."""
    rpc = elements_elreg.get_rpc()
    rpc.createwallet("live2773_sender")
    rpc.createwallet("live2773_counterparty")
    rpc.createwallet("live2773_faucet", False, False, "", False, False, False)
    sender = LiquidRPC(
        user=rpc.user,
        password=rpc.password,
        port=rpc.port,
        host=rpc.host,
        protocol=rpc.protocol,
    ).wallet("live2773_sender")
    counterparty = rpc.wallet("live2773_counterparty")
    faucet = rpc.wallet("live2773_faucet")
    faucet.rescanblockchain()
    donor = (
        rpc.wallet("psbt_blind_sign_merge")
        if "psbt_blind_sign_merge" in rpc.listwallets()
        else faucet
    )
    donor.sendtoaddress(sender.getnewaddress(), 0.2)
    faucet.generatetoaddress(
        1, faucet.getaddressinfo(faucet.getnewaddress())["unconfidential"]
    )
    assert sender.getbalance() >= 0.2
    foreign_addr = counterparty.getnewaddress()
    assert sender.getaddressinfo(foreign_addr)["ismine"] is False
    original = sender.walletcreatefundedpsbt([], [{foreign_addr: 0.1}], 0)["psbt"]
    before = PSET.from_string(original)
    foreign_script = counterparty.getaddressinfo(foreign_addr)["scriptPubKey"]
    foreign = next(
        out for out in before.outputs if out.script_pubkey.data.hex() == foreign_script
    )
    own = [out for out in before.outputs if out.is_blinded and out is not foreign]
    assert foreign.is_blinded and own
    assert foreign.value is not None and foreign.value_blinding_factor is not None
    assert all(
        out.value is not None and out.value_blinding_factor is not None for out in own
    )

    clean = PSET.from_string(
        to_canonical_pset(
            original, preserve_blinded_output=sender._verified_owned_blinded_output
        )
    )
    cleaned_foreign = next(
        out for out in clean.outputs if out.script_pubkey == foreign.script_pubkey
    )
    assert cleaned_foreign.value_blinding_factor is None
    assert cleaned_foreign.asset_blinding_factor is None
    assert (
        cleaned_foreign.value != foreign.value
        and cleaned_foreign.asset != foreign.asset
    )
    assert any(
        out.is_blinded and out.value_blinding_factor is not None
        for out in clean.outputs
        if out.script_pubkey != foreign.script_pubkey
    )
    signed = sender.walletprocesspsbt(original, True)
    assert signed["complete"]
    finalized = sender.finalizepsbt(signed["psbt"])
    assert finalized["complete"] and finalized["hex"]


def test_canonicalization_drops_untrusted_blinded_output_explicit_fields():
    """Safety boundary for any future fix of wallet-owned change handling."""
    pset = liquid_pending().psbt
    foreign = pset.outputs[0]
    foreign.asset_commitment = b"\x0a" + b"\x04" * 32
    foreign.value_commitment = b"\x08" + b"\x05" * 32
    foreign.value_blinding_factor = b"\x11" * 32
    foreign.asset_blinding_factor = b"\x12" * 32
    canonical = PSET.from_string(to_canonical_pset(str(pset)))
    assert canonical.outputs[0].is_blinded
    # In v0 embit rehydrates the blinded transaction commitment as the
    # scope's value/asset; it must not retain the adversary's explicit claims.
    assert canonical.outputs[0].value != 900
    assert canonical.outputs[0].asset != ASSET
    assert canonical.outputs[0].value_blinding_factor is None
    assert canonical.outputs[0].asset_blinding_factor is None
    assert canonical.outputs[0].value_commitment == foreign.value_commitment
    assert canonical.outputs[0].asset_commitment == foreign.asset_commitment


def test_bitcoin_finalized_raw_transaction_with_witness_is_accepted():
    psbt = bitcoin_pending()
    final = Transaction.parse(psbt.psbt.tx.serialize())
    final.vin[0].witness = Witness([b"sig"])
    psbt.update(None, {"hex": final.serialize().hex()})
    assert psbt.raw == final.serialize()


def test_liquid_trusted_merge_keeps_core_filled_utxo():
    psbt = liquid_pending()
    psbt.psbt.inputs[0].witness_utxo = None
    incoming = PSET.parse(psbt.psbt.serialize())
    incoming.inputs[0].witness_utxo = LTransactionOutput(ASSET, 1000, CHANGE)
    psbt.update(str(incoming), trusted=True)
    assert psbt.psbt.inputs[0].utxo.value == 1000


def test_liquid_untrusted_partial_signature_survives_pset_roundtrip():
    """An external Liquid signer's PSET must retain its signature after merge."""
    pending = liquid_pending()
    incoming = PSET.parse(pending.psbt.serialize())
    pub = ec.PrivateKey(b"\x01" * 32).get_public_key()
    incoming.inputs[0].partial_sigs[pub] = b"test-signature"

    pending.update(str(incoming))
    serialized = pending.psbt.serialize()
    restored = PSET.parse(serialized)
    assert restored.inputs[0].partial_sigs[pub] == b"test-signature"
    assert [out.value for out in restored.outputs] == [900, 100]


def test_liquid_untrusted_merge_rejects_final_fields():
    psbt = liquid_pending()
    incoming = PSET.parse(psbt.psbt.serialize())
    incoming.inputs[0].final_scriptwitness = Witness([b"sig"])
    with pytest.raises(ValueError, match="final fields"):
        psbt.update(str(incoming))
    assert psbt.psbt.inputs[0].final_scriptwitness is None


def test_liquid_txlist_merges_core_pset_as_trusted(monkeypatch):
    raw_tx = LTransaction.parse(liquid_pending().psbt.tx.serialize())
    core_pset = str(liquid_pending().psbt)
    rpc = Mock()
    rpc.walletprocesspsbt.return_value = {"psbt": core_pset}
    txlist = LTxList.__new__(LTxList)
    txlist.parent = SimpleNamespace(rpc=rpc, descriptor=None, network=NETWORK)
    seen = {}

    def fake_update(self, b64psbt, raw=None, trusted=False):
        seen.update(b64psbt=b64psbt, trusted=trusted)

    monkeypatch.setattr(SpecterPSET, "update", fake_update)
    txlist._get_psbt(raw_tx)
    assert seen == {"b64psbt": core_pset, "trusted": True}


def test_sighash_default_is_zero_in_embit():
    assert SIGHASH.DEFAULT == 0
    assert SIGHASH.ALL == 1


def test_bitcoin_taproot_sighash_default_is_mergeable():
    psbt = bitcoin_pending()
    incoming = PSBT.parse(psbt.psbt.serialize())
    pub = ec.PrivateKey(b"\x01" * 32).get_public_key()
    incoming.inputs[0].sighash_type = SIGHASH.DEFAULT
    incoming.inputs[0].partial_sigs[pub] = b"signature"
    psbt.update(str(incoming))
    assert psbt.psbt.inputs[0].partial_sigs[pub] == b"signature"


def test_liquid_taproot_sighash_default_is_mergeable():
    psbt = liquid_pending()
    incoming = PSET.parse(psbt.psbt.serialize())
    pub = ec.PrivateKey(b"\x01" * 32).get_public_key()
    incoming.inputs[0].sighash_type = SIGHASH.DEFAULT
    incoming.inputs[0].partial_sigs[pub] = b"signature"
    psbt.update(str(incoming))
    assert psbt.psbt.inputs[0].partial_sigs[pub] == b"signature"


@pytest.mark.parametrize("sighash", [2, 3, 0x81])
def test_liquid_merge_rejects_non_default_sighash(sighash):
    psbt = liquid_pending()
    incoming = PSET.parse(psbt.psbt.serialize())
    incoming.inputs[0].sighash_type = sighash
    with pytest.raises(ValueError, match="sighash"):
        psbt.update(str(incoming))
    assert psbt.psbt.inputs[0].sighash_type is None
