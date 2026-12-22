import json
from types import SimpleNamespace

import pytest

from cryptoadvance.specter.config import BaseConfig
from cryptoadvance.specter.managers.config_manager import ConfigManager
from cryptoadvance.specter.services.inventory import (
    INTERNAL,
    admin_selection,
    effective_enabled,
)
from cryptoadvance.specter.specter import Specter


@pytest.mark.parametrize("legacy", [None, "faucet", {"faucet": True}, ["faucet", []]])
def test_invalid_selection_fails_closed(legacy):
    config = {"services": legacy}
    for module, name in INTERNAL.items():
        assert effective_enabled(module, name, config)
    for module in BaseConfig.EXTENSION_LIST:
        if module not in INTERNAL:
            assert not effective_enabled(module, module.split(".")[-2], config)


def test_instance_selection_survives_reload(tmp_path):
    def load():
        instance = object.__new__(Specter)
        instance.data_folder = str(tmp_path)
        instance._config_manager = ConfigManager(str(tmp_path))
        instance.service_manager = SimpleNamespace(
            _extension_modules={
                **{name: module for module, name in INTERNAL.items()},
                "faucet": "cryptoadvance.specterext.faucet.service",
                "newaddon": "acme.specterext.newaddon.service",
            }
        )
        return instance

    module = "cryptoadvance.specterext.faucet.service"
    users = tmp_path / "users.json"
    users.write_text('[{"services": ["faucet"]}]')
    instance = load()
    assert not instance.extension_enabled(module, "faucet")
    legacy = dict(instance.config, services=["electrum", "faucet", "unknown"])
    (tmp_path / "config.json").write_text(json.dumps(legacy))
    instance = load()
    assert admin_selection(instance.config) == {"faucet", "unknown"}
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
    instance.update_services(["newaddon"])
    assert load().extension_enabled("acme.specterext.newaddon.service", "newaddon")
    assert json.loads(users.read_text()) == [{"services": ["faucet"]}]
