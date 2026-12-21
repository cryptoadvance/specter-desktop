"""Reviewed service identities, not a discovery rule or a plugin sandbox.

Keys are exact configured modules; values are expected service IDs. Use only
with trusted installation metadata, never a plugin's self-reported origin.
"""

from types import MappingProxyType

INTERNAL = MappingProxyType(
    {
        "cryptoadvance.specterext.devhelp.service": "devhelp",
        "cryptoadvance.specterext.electrum.service": "electrum",
        "cryptoadvance.specterext.notifications.service": "notifications",
        "cryptoadvance.specterext.spectrum.service": "spectrum",
    }
)
NON_INTERNAL = MappingProxyType(
    {
        "cryptoadvance.specterext.exfund.service": "exfund",
        "cryptoadvance.specterext.faucet.service": "faucet",
        "cryptoadvance.specterext.liquidissuer.service": "liquidissuer",
        "cryptoadvance.specterext.stacktrack.service": "stacktrack",
        "oren-z0.specterext.timelockrecovery.service": "timelockrecovery",
    }
)


def classify_extension(module, extension_id):
    """Unknown or mismatched identities require review, not admin opt-in."""
    if module in INTERNAL and INTERNAL[module] == extension_id:
        return "internal"
    if module in NON_INTERNAL and NON_INTERNAL[module] == extension_id:
        return "non-internal"
    return "unknown"


def admin_selection(instance_config):
    """Read only the instance config, never a user's serialized preferences."""
    selected = instance_config.get("services")
    if not isinstance(selected, list) or not all(isinstance(s, str) for s in selected):
        return frozenset()
    return frozenset(NON_INTERNAL.values()).intersection(selected)


def effective_enabled(module, extension_id, instance_config):
    """For a deployment-eligible identity from trusted discovery metadata."""
    kind = classify_extension(module, extension_id)
    return kind == "internal" or (
        kind == "non-internal" and extension_id in admin_selection(instance_config)
    )
