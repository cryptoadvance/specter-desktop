from cryptoadvance.specter.config import BaseConfig
from cryptoadvance.specter.services.inventory import (
    INTERNAL,
    NON_INTERNAL,
    classify_extension,
)


def test_reviewed_extension_inventory():
    assert set(INTERNAL.values()) == {
        "devhelp",
        "electrum",
        "notifications",
        "spectrum",
    }
    assert set(NON_INTERNAL.values()) == {
        "exfund",
        "faucet",
        "liquidissuer",
        "stacktrack",
        "timelockrecovery",
    }
    assert set(INTERNAL).isdisjoint(NON_INTERNAL)
    assert set(BaseConfig.EXTENSION_LIST) == set(INTERNAL) | set(NON_INTERNAL)
    for module in BaseConfig.EXTENSION_LIST:
        expected = "internal" if module in INTERNAL else "non-internal"
        assert classify_extension(module, module.split(".")[-2]) == expected


def test_unreviewed_or_mismatched_identity_is_unknown():
    assert classify_extension("other.service", "electrum") == "unknown"
    assert (
        classify_extension("cryptoadvance.specterext.new.service", "new") == "unknown"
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
