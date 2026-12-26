"""Persist the device specs' explicit selection before the Cypress server starts."""

from pathlib import Path
from types import SimpleNamespace

from cryptoadvance.specter.config import CypressTestConfig
from cryptoadvance.specter.managers.user_manager import UserManager


def select_electrum(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    specter = SimpleNamespace(
        data_folder=str(folder), config=CypressTestConfig.DEFAULT_SPECTER_CONFIG
    )
    users = UserManager(specter)
    admin = users.admin
    if admin is None:
        raise RuntimeError("Missing Cypress test admin")
    admin.add_service("electrum", autosave=False)
    users.save()


if __name__ == "__main__":
    folder = Path.home() / ".specter-cypress"
    if folder.is_symlink() or folder != Path(CypressTestConfig.SPECTER_DATA_FOLDER):
        raise SystemExit("Expected the isolated Cypress data directory")
    select_electrum(folder)
