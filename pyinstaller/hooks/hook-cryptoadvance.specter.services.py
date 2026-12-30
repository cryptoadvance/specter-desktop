import logging
from pathlib import Path
from PyInstaller.config import CONF
from cryptoadvance.specter.config import ProductionConfig
from cryptoadvance.specter.managers.service_manager import ExtensionManager
from cryptoadvance.specter.services.catalog import CATALOG_FILE, write_catalog

logger = logging.getLogger(__name__)

# Collecting template and static files from the different services in src/cryptoadvance/specter/services
service_template_datas = [
    (service_dir, "templates")
    for service_dir in ExtensionManager.get_service_x_dirs("templates")
]
service_static_datas = [
    (service_dir, "static")
    for service_dir in ExtensionManager.get_service_x_dirs("static")
]

# Collect Packages from the services, including service- and controller-classes
service_packages = ExtensionManager.get_service_packages()


catalog = Path(CONF["workpath"]) / CATALOG_FILE
# Frozen catalog cards reflect the build configuration; runtime EXTENSION_LIST
# changes cannot add cards for modules not configured when this bundle was built.
write_catalog(
    catalog, set(service_packages).intersection(ProductionConfig.EXTENSION_LIST)
)
datas = [*service_template_datas, *service_static_datas, (str(catalog), ".")]

hiddenimports = [*service_packages]

logger.info(f"specter-hook datas: {datas}")
logger.info(f"specter-hook hiddenimports: {hiddenimports}")
