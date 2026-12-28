"""Internal identities are reviewed; other configured extensions need admin opt-in.

Only pass exact modules from trusted EXTENSION_LIST discovery, never a plugin's
self-reported origin. This classification is not a plugin sandbox.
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


def classify_extension(module, extension_id):
    """Reserve internal IDs for exact reviewed origins; other modules opt in."""
    if (
        not isinstance(module, str)
        or not module
        or not isinstance(extension_id, str)
        or not extension_id
    ):
        return "unknown"
    if module in INTERNAL:
        return "internal" if INTERNAL[module] == extension_id else "unknown"
    if extension_id in INTERNAL.values():
        return "unknown"
    return "non-internal"


def admin_selection(instance_config):
    """Read only instance config; eligibility is checked against discovery."""
    selected = instance_config.get("services")
    if not isinstance(selected, list) or not all(isinstance(s, str) for s in selected):
        return frozenset()
    return frozenset(selected).difference(INTERNAL.values())


def effective_enabled(module, extension_id, instance_config):
    """For an exact configured module from trusted discovery metadata."""
    kind = classify_extension(module, extension_id)
    return kind == "internal" or (
        kind == "non-internal" and extension_id in admin_selection(instance_config)
    )
