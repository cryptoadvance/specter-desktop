from cryptoadvance.specter.config import BaseConfig
from cryptoadvance.specter.services.inventory import INTERNAL, classify_extension


def test_reviewed_internal_inventory_matches_first_party_modules():
    assert set(INTERNAL.values()) == {
        "devhelp",
        "electrum",
        "notifications",
        "spectrum",
    }
    assert set(INTERNAL).issubset(BaseConfig.EXTENSION_LIST)
    for module in BaseConfig.EXTENSION_LIST:
        expected = "internal" if module in INTERNAL else "non-internal"
        assert classify_extension(module, module.split(".")[-2]) == expected


def test_reserved_internal_identity_cannot_be_spoofed():
    assert classify_extension("other.service", "electrum") == "unknown"
    assert (
        classify_extension("cryptoadvance.specterext.new.service", "new")
        == "non-internal"
    )
    assert (
        classify_extension("cryptoadvance.specterext.faucet.service", "electrum")
        == "unknown"
    )
    assert (
        classify_extension("cryptoadvance.specterext.electrum.service", "faucet")
        == "unknown"
    )
    assert classify_extension(None, None) == "unknown"
