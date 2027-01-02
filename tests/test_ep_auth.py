from unittest.mock import MagicMock

from cryptoadvance.specter.rpc import BitcoinRPC
from cryptoadvance.specterext.spectrum.bridge_rpc import BridgeRPC
from cryptoadvance.specterext.spectrum.spectrum_node import SpectrumNode


def test_rpcpasswordaspin_with_spectrum_node(app_no_node, monkeypatch, tmp_path):
    """The pin is Bitcoin Core's password, which a Spectrum node can't check"""
    specter = app_no_node.specter
    # Spectrum answers every call, whatever the password is
    spectrum = MagicMock()
    spectrum.jsonrpc.return_value = {"result": {}, "error": None, "id": 0}
    node = SpectrumNode(spectrum=spectrum, bridge=BridgeRPC(spectrum))
    assert node.rpc.test_connection()
    monkeypatch.setattr(type(specter), "node", node)
    monkeypatch.setitem(app_no_node.config, "LOGIN_DISABLED", False)
    monkeypatch.setitem(specter.config["auth"], "method", "rpcpasswordaspin")
    monkeypatch.setitem(specter.config["auth"], "rate_limit", 0)

    (tmp_path / "bitcoin.conf").write_text("rpcuser=bitcoin\nrpcpassword=correct\n")
    monkeypatch.setitem(
        app_no_node.config,
        "RASPIBLITZ_SPECTER_RPC_LOGIN_BITCOIN_CONF_LOCATION",
        str(tmp_path),
    )

    def core_multi(self, calls, **kwargs):
        if self.password != "correct":
            raise Exception("401 Unauthorized")
        return [{"result": {}, "error": None, "id": 0}]

    monkeypatch.setattr(BitcoinRPC, "multi", core_multi)
    login = MagicMock()
    monkeypatch.setattr(app_no_node, "login", login)

    client = app_no_node.test_client()
    url = f"{app_no_node.config['SPECTER_URL_PREFIX']}/auth/login"
    client.post(url, data={"password": "wrong"})
    login.assert_not_called()
    client.post(url, data={"password": "correct"})
    login.assert_called_once_with("admin", "correct")
