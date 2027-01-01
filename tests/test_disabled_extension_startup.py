"""Exercise real add-on discovery in a cold interpreter, not pytest's import cache."""

import os
from pathlib import Path
import subprocess
import sys


def test_disabled_extension_startup(tmp_path):
    src = Path(__file__).resolve().parents[1] / "src"
    subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve())],
        cwd=tmp_path,
        env=dict(os.environ, HOME=str(tmp_path), PYTHONPATH=str(src)),
        timeout=60,
        check=True,
    )


def probe():
    import threading
    from types import SimpleNamespace

    from apscheduler.schedulers.base import BaseScheduler
    from flask import Flask
    from cryptoadvance.specter.config import ProductionConfig
    from cryptoadvance.specter.specter import Specter
    from cryptoadvance.specter.managers.service_manager.service_manager import (
        ExtensionManager,
    )

    core = {"notifications", "spectrum", "devhelp"}
    modules = [
        name
        for name in ProductionConfig.EXTENSION_LIST
        if name.split(".")[-2] not in core
    ]
    expected = {name.split(".")[-2] for name in modules}
    assert {
        "electrum",
        "liquidissuer",
        "exfund",
        "faucet",
        "stacktrack",
        "timelockrecovery",
    } <= expected
    assert not set(modules).intersection(sys.modules)
    app = Flask(__name__)
    app.config.from_object(ProductionConfig)
    app.config.update(
        EXTENSION_LIST=modules,
        SERVICES_LOAD_FROM_CWD=False,
        SPECTER_CONFIGURATION_CLASS_FULLNAME="cryptoadvance.specter.config.ProductionConfig",
    )
    events = []

    def reject(event):
        # Also fail if an add-on catches the exception and continues loading.
        events.append(event)
        raise AssertionError(event)

    class NoWallet(SimpleNamespace):
        extension_enabled = Specter.extension_enabled

        @property
        def wallet_manager(self):
            reject("wallet_manager")

    user = NoWallet(services=[])
    app.specter = NoWallet(
        data_folder=str(Path.cwd()),
        config={"services": []},
        user_manager=SimpleNamespace(users=[user]),
    )

    def audit(event, args):
        if event == "exec":
            # Detect even a pure in-memory module-level side effect.
            filename = Path(args[0].co_filename)
            if filename.stem in {
                "service",
                "__init__",
            } and filename.parent.name in expected - {"electrum"}:
                reject(("disabled module executed", str(filename)))
        elif event == "open":
            path, _, flags = args
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                reject((event, path))
            # Stacktrack imports Python modules under server_endpoints/wallets.
            if Path(str(path)).absolute().is_relative_to(app.specter.data_folder):
                reject((event, path))
        elif event in {
            "os.mkdir",
            "os.remove",
            "os.rename",
            "os.rmdir",
            "os.system",
            "sqlite3.connect",
            "subprocess.Popen",
            "socket.connect",
            "socket.getaddrinfo",
            "socket.sendto",
        }:
            reject(event)

    with app.app_context():
        threading.Thread.start = lambda *a, **kw: reject("thread")
        BaseScheduler.add_job = lambda *a, **kw: reject("scheduled job")
        sys.addaudithook(audit)
        manager = ExtensionManager(app.specter, "alpha")
        assert {card.id for card in manager.catalog_sorted} == expected
        assert set(manager.services) == set(app.specter.ext) == {"electrum"}
        for module in modules:
            if module.split(".")[-2] != "electrum":
                assert module not in sys.modules
                assert module.rsplit(".", 1)[0] + ".controller" not in sys.modules
        assert {k for k, ext in manager.services.items() if ext.active} == {"electrum"}
        assert not events, events


if __name__ == "__main__":
    probe()
