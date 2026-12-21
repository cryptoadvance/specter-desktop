import json

import pytest

from cryptoadvance.specter.managers.config_manager import ConfigManager
from cryptoadvance.specter.services.inventory import (
    INTERNAL,
    NON_INTERNAL,
    admin_selection,
    effective_enabled,
)
from cryptoadvance.specter.specter import Specter


@pytest.mark.parametrize("legacy", [None, "faucet", {"faucet": True}, ["faucet", []]])
def test_invalid_selection_fails_closed(legacy):
    config = {"services": legacy}
    for module, name in INTERNAL.items():
        assert effective_enabled(module, name, config)
    for module, name in NON_INTERNAL.items():
        assert not effective_enabled(module, name, config)


def test_instance_selection_survives_reload(tmp_path):
    def load():
        instance = object.__new__(Specter)
        instance.data_folder = str(tmp_path)
        instance._config_manager = ConfigManager(str(tmp_path))
        return instance

    module = "cryptoadvance.specterext.faucet.service"
    users = tmp_path / "users.json"
    users.write_text('[{"services": ["faucet"]}]')
    instance = load()
    assert not instance.extension_enabled(module, "faucet")
    legacy = dict(instance.config, services=["electrum", "faucet", "unknown"])
    (tmp_path / "config.json").write_text(json.dumps(legacy))
    instance = load()
    assert admin_selection(instance.config) == {"faucet"}
    assert instance.extension_enabled(module, "faucet")
    assert not instance.extension_enabled("other.service", "faucet")
    assert not instance.extension_enabled(module, "unknown")
    for bad in (["electrum"], ["unknown"], "faucet"):
        with pytest.raises(ValueError):
            instance.update_services(bad)
    assert load().extension_enabled(module, "faucet")
    instance.update_services([])
    instance = load()
    assert not instance.extension_enabled(module, "faucet")
    for internal, name in INTERNAL.items():
        assert instance.extension_enabled(internal, name)
    instance.update_services(["faucet", "faucet"])
    assert load().config["services"] == ["faucet"]
    assert json.loads(users.read_text()) == [{"services": ["faucet"]}]
