import json
import logging
import os
from importlib import import_module
from inspect import isclass
from pathlib import Path
from pkgutil import iter_modules
import sys

from typing import Dict, List

from cryptoadvance.specter.config import ProductionConfig
from cryptoadvance.specter.device import Device
from cryptoadvance.specter.managers.service_manager.callback_executor import (
    CallbackExecutor,
)
from cryptoadvance.specter.specter_error import SpecterError
from cryptoadvance.specter.user import User
from cryptoadvance.specter.util.reflection import get_template_static_folder
from flask import current_app as app
from flask import url_for
from flask.blueprints import Blueprint

from cryptoadvance.specter.util.specter_migrator import SpecterMigration

from ...services.catalog import read_card
from ...services.inventory import INTERNAL, classify_extension
from ...services.service import Extension, ServiceOptionality
from ...services import callbacks, ExtensionException
from ...util.reflection import (
    _get_module_from_class,
    get_classlist_of_type_clazz_from_modulelist,
    get_package_dir_for_subclasses_of,
    get_subclasses_for_clazz,
    get_subclasses_for_clazz_in_cwd,
)
from ...util.reflection_fs import search_dirs_in_path

logger = logging.getLogger(__name__)


class ExtensionManager:
    """Loads support for all Extensions it auto-discovers."""

    def __init__(self, specter, devstatus_threshold):
        self.specter = specter
        specter.ext = {}
        self.devstatus_threshold = devstatus_threshold

        # Each Extension class is stored here, keyed on its Extension.id str
        self._services: Dict[str, Extension] = {}
        logger.info("----> starting service discovery Static")
        # How do we discover services? Two configs are relevant:
        # * SERVICES_LOAD_FROM_CWD (boolean, CWD is current working directory)
        # * EXTENSION_LIST (array of Fully Qualified module strings like ["cryptoadvance.specterext.devhelp.service"])
        # Ensuring security (especially for the CWD) is NOT done here but
        # in the corresponding (Production)Config
        logger.debug(f"EXTENSION_LIST = {app.config.get('EXTENSION_LIST')}")
        class_list = []
        configured = {}
        self._extension_modules = {}
        self._catalog_only = {}
        compare_map = {"alpha": 1, "beta": 2, "prod": 3}
        declared = {}
        for module in dict.fromkeys(app.config.get("EXTENSION_LIST", [])):
            if module not in INTERNAL:
                card = read_card(module)
                if not card or classify_extension(module, card.id) != "non-internal":
                    logger.warning(
                        "No safe catalog declaration for %s; skipping", module
                    )
                    continue
                if card.id in declared:
                    raise ExtensionException(f"Duplicate extension ID: {card.id}")
                declared[card.id] = module
                if compare_map[self.devstatus_threshold] > compare_map[card.devstatus]:
                    continue
                if not specter.extension_enabled(module, card.id):
                    self._extension_modules[card.id] = module
                    self._catalog_only[card.id] = card
                    continue
            for clazz in get_classlist_of_type_clazz_from_modulelist(
                Extension, [module], skip_missing=True
            ):
                if module not in INTERNAL and declared.get(clazz.id) != module:
                    raise ExtensionException(f"Catalog identity mismatch: {module}")
                class_list.append(clazz)
                # Reflection accepts prefix matches. Only bind exact origins.
                if clazz.__module__ == module:
                    configured[clazz] = module

        # CWD discovery imports every matching module before its identity or
        # opt-in state can be checked. Never invoke it from the instance-policy
        # manager, even in development. Explicit EXTENSION_LIST origins support
        # editable local extension installs without pre-consent imports.
        if app.config.get("SERVICES_LOAD_FROM_CWD", False):
            logger.warning(
                "SERVICES_LOAD_FROM_CWD ignored for extension activation; "
                "configure trusted modules in EXTENSION_LIST instead"
            )
        logger.info("----> starting service loading")
        # Validate before constructing anything or registering blueprints.
        discovered = {}
        for clazz in dict.fromkeys(class_list):
            if clazz.id in discovered or clazz.id in self._catalog_only:
                raise ExtensionException(f"Duplicate extension ID: {clazz.id}")
            discovered[clazz.id] = clazz
            module = configured.get(clazz)

            if classify_extension(module, clazz.id) == "unknown":
                logger.warning(
                    "Unclassified extension %s (%s); inactive pending review",
                    clazz.id,
                    clazz.__module__,
                )

        for clazz in discovered.values():
            # Unknown origins/identities are invalid, not a catalog policy tier.
            # In particular, never construct them or import their controllers.
            if classify_extension(configured.get(clazz), clazz.id) == "unknown":
                continue
            if compare_map[self.devstatus_threshold] <= compare_map[clazz.devstatus]:
                self._extension_modules[clazz.id] = configured[clazz]
                if not self.extension_enabled(clazz.id):
                    # Selection changed while importing; never start the runtime.
                    continue
                logger.info(
                    f"Loading Extension {clazz.__name__} from {clazz.__module__}"
                )
                # First configure the service
                self.configure_service_for_module(clazz)
                self._services[clazz.id] = clazz(
                    active=True,
                    specter=self.specter,
                )
                self.specter.ext[clazz.id] = self._services[clazz.id]
                # maybe register the blueprint
                self.register_blueprint_for_ext(clazz, self._services[clazz.id])

                logger.info(f"Extension {clazz.__name__} loaded ({clazz.devstatus})")
            else:
                logger.info(
                    f"Extension {clazz.__name__} not activated due to devstatus ( {self.devstatus_threshold} > {clazz.devstatus} )"
                )
        logger.info("----> finished service processing")
        self.callback_executor = CallbackExecutor(
            self.services, enforce_opt_in=True, extension_enabled=self.extension_enabled
        )
        self.execute_ext_callbacks(callbacks.afterExtensionManagerInit)

    def register_selected_devices(self):
        """Register globally enabled devices before per-user managers initialize."""
        for ext in self._services.values():
            if self.extension_enabled(ext.id):
                self.register_devices_from_ext(ext)

    @classmethod
    def register_blueprint_for_ext(cls, clazz, ext):
        if not clazz.has_blueprint:
            return
        if hasattr(clazz, "blueprint_modules"):
            controller_modules = clazz.blueprint_modules
            setattr(clazz, "blueprints", {})
        elif hasattr(clazz, "blueprint_module"):
            controller_modules = {"default": clazz.blueprint_module}
        else:
            import_name = f"cryptoadvance.specter.services.{clazz.id}.service"
            controller_modules = controller_modules = {
                "default": f"cryptoadvance.specter.services.{clazz.id}.controller"
            }

        only_one_blueprint = len(controller_modules.items()) == 1

        def inject_stuff():
            """Can be used in all jinja2 templates"""
            return dict(specter=app.specter, service=ext)

        if "default" not in controller_modules.keys():
            raise SpecterError(
                "You need at least one Blueprint, with the key 'default'. It will be used to link to your UI"
            )

        for bp_key, bp_value in controller_modules.items():
            if bp_key == "":
                raise SpecterError("Empty keys are not allowed in the blueprints map")
            middple_part = "" if bp_key == "default" else f"{bp_key}_"
            bp_name = f"{clazz.id}_{middple_part}endpoint"
            logger.debug(
                f"  Creating blueprint with name {bp_name} (middle_part:{middple_part}:"
            )
            bp = Blueprint(
                f"{clazz.id}_{middple_part}endpoint",
                bp_value,
                template_folder=get_template_static_folder("templates"),
                static_folder=get_template_static_folder("static"),
            )
            if only_one_blueprint:
                setattr(clazz, "blueprint", bp)
            else:
                clazz.blueprints[bp_key] = bp
            bp.context_processor(inject_stuff)

            # Import the controller for this service
            logger.info(f"  Loading Controller {bp_value}")

            try:
                controller_module = import_module(bp_value)
            except ModuleNotFoundError as e:
                raise Exception(
                    f"""
                    There was an issue finding a controller module:
                    {e}
                    That module was specified in the Extension class of service {clazz.id}
                    check that specification in {clazz.__module__}
                """
                )

            # finally register the blueprint
            if clazz.isolated_client:
                ext_prefix = app.config["ISOLATED_CLIENT_EXT_URL_PREFIX"]
            else:
                ext_prefix = app.config["EXT_URL_PREFIX"]

            try:
                bp_postfix = "" if only_one_blueprint else f"/{bp_key}"
                if (
                    app.testing
                    and len(
                        [vf for vf in app.view_functions if vf.startswith(clazz.id)]
                    )
                    <= 1
                ):  # only the static endpoint is registered
                    # Yet again that nasty workaround which has been described in the archblog.
                    # The easy variant can be found in server.py
                    # The good news is, that we'll only do that for testing
                    import importlib

                    logger.info("Reloading Extension controller")
                    importlib.reload(controller_module)
                    app.register_blueprint(
                        bp, url_prefix=f"{ext_prefix}/{clazz.id}{bp_postfix}"
                    )
                else:
                    app.register_blueprint(
                        bp, url_prefix=f"{ext_prefix}/{clazz.id}{bp_postfix}"
                    )
                # Blueprint names, not URL prefixes, identify extension endpoints.
                # In particular isolated-client extensions use another prefix.
                app.extensions.setdefault("specter_extension_blueprints", {})[
                    bp.name
                ] = clazz.id
                logger.info(f"  Mounted {bp} to {ext_prefix}/{clazz.id}{bp_postfix}")
            except AssertionError as e:
                if str(e).startswith("A name collision"):
                    raise SpecterError(
                        f"""
                    There is a name collision for the {clazz.blueprint.name}. \n
                    This is probably because you're running in DevelopementConfig and configured
                    the extension at the same time in the EXTENSION_LIST which currently loks like this:
                    {app.config['EXTENSION_LIST']})
                    """
                    )

    def register_devices_from_ext(self, ext):
        """Register only devices belonging to a currently enabled discovery entry."""
        if self._services.get(ext.id) is not ext or not self.extension_enabled(ext.id):
            return
        classes = self.extract_thing_classes_from_extension("devices", Device, ext)
        if not classes:
            return
        from cryptoadvance.specter.devices import __all__ as all_devices

        for device_class in classes:
            if device_class not in all_devices:
                device_class.required_extension_id = ext.id
                all_devices.append(device_class)
                logger.debug(f"  Loaded Device {device_class}")

    @classmethod
    def register_callbacks_from_ext(cls, ext):
        """extract all callbacks from the extension and import them so that they are
        discoverable as subclass of Callback.
        """
        # importing it is the main job here. If it's imported, it'll also be discovered
        # as a subclass of Callback.
        classes = cls.extract_thing_classes_from_extension(
            "callbacks", callbacks.Callback, ext
        )
        for callback_class in classes:
            logger.debug(f"  Loaded Callback {callback_class}")

    @classmethod
    def extract_thing_classes_from_extension(
        cls, things: str, thing_class: type, ext
    ) -> List[type]:
        """If an extension has a definition like that:
        class SomeExtension(Extension)
            things = ["someNym.specterext.some_extensions.things"]
        then this method will return a list of all the thing_class classes
        which can be found in that module:
        extract_thing_classes_from_extension("things",Thing, someExtension)
        """
        if hasattr(ext.__class__, things):
            thing_modules: List[str] = getattr(ext.__class__, things)
        else:
            return []
        classes = []
        for module in thing_modules:
            try:
                classes.extend(
                    get_classlist_of_type_clazz_from_modulelist(thing_class, [module])
                )
            except ModuleNotFoundError:
                raise SpecterError(
                    f"""
                    The extension {ext.id} declared devices and a module called {module}
                    But that module is not existing.
                """
                )
        if len(classes) == 0:
            raise SpecterError(
                f"""
                    The extension {ext.id} declared devices and a module called {module}
                    But that module doesn't contain any devices.
            """
            )
        return classes

    @classmethod
    def configure_service_for_module(cls, clazz):
        """searches for ConfigClasses in the module-Directory and merges its config in the global config"""
        try:
            module = import_module(f"cryptoadvance.specter.services.{clazz.id}.config")
        except ModuleNotFoundError:
            # maybe the other style:
            org = clazz.__module__.split(".")[0]
            try:
                module = import_module(f"{org}.specterext.{clazz.id}.config")
            except ModuleNotFoundError:
                logger.warning(
                    f"  Extension {clazz.id} does not have a service Configuration! Skipping!"
                )
                return
        main_config_clazz_name = app.config.get("SPECTER_CONFIGURATION_CLASS_FULLNAME")
        main_config_clazz_slug = main_config_clazz_name.split(".")[-1]
        potential_config_classes = []
        for attribute_name in dir(module):
            attribute = getattr(module, attribute_name)
            if isclass(attribute):
                clazz = attribute
                potential_config_classes.append(clazz)
                if (
                    clazz.__name__.split(".")[-1] == main_config_clazz_slug
                ):  # e.g. BaseConfig or DevelopmentConfig
                    cls.import_config(clazz)
                    return

        config_module = import_module(".".join(main_config_clazz_name.split(".")[0:-1]))

        config_clazz = getattr(config_module, main_config_clazz_slug)
        config_candidate_class = config_clazz.__bases__[0]
        while config_candidate_class != object:
            for clazz in potential_config_classes:
                if clazz.__name__.split(".")[-1] == config_candidate_class.__name__:
                    cls.import_config(clazz)
                    return
            config_candidate_class = config_candidate_class.__bases__[0]
        logger.warning(
            f"Could not find a configuration for Extension {module}. Skipping configuration."
        )

    @classmethod
    def import_config(cls, clazz):
        logger.info(f"  Loading Extension-specific configuration from {clazz}")
        for key in dir(clazz):
            if key.isupper():
                if app.config.get(key):
                    raise Exception(
                        f"Config {clazz} tries to override existing key {key}"
                    )
                app.config[key] = getattr(clazz, key)
                logger.debug(f"    setting {key} = {app.config[key]}")

    def execute_ext_callbacks(self, callback_id, *args, **kwargs):
        """will execute the callback function for each extension which has defined that method
        the callback_id needs to be passed and specify why the callback has been called.
        It needs to be one of the constants defined in cryptoadvance.specter.services.callbacks
        """
        return self.callback_executor.execute_ext_callbacks(
            callback_id, *args, **kwargs
        )

    @property
    def services(self) -> Dict[str, Extension]:
        return self._services or {}

    @property
    def catalog_sorted(self):
        return sorted(
            [*self._services.values(), *self._catalog_only.values()],
            key=lambda entry: getattr(entry, "sort_priority", 0),
        )

    @property
    def services_sorted(self):
        service_names = sorted(
            self._services, key=lambda s: getattr(self._services[s], "sort_priority", 0)
        )
        return [self._services[s] for s in service_names]

    def is_class_from_loaded_extension(self, claz):
        """Returns Ture if that class is from a module which belongs to an extension
        which is loaded, False otherwise
        """
        print("")
        ext_module = ".".join(claz.__module__.split(".")[0:3])
        for ext in self.services_sorted:
            if ext.__class__.__module__.startswith(ext_module):
                return True
        return False

    def user_has_encrypted_storage(self, user: User) -> bool:
        """Looks for any data for any service in the User's ServiceEncryptedStorage.
        This check works even if the user doesn't have their plaintext_user_secret
        available."""
        encrypted_data = (
            self.specter.service_encrypted_storage_manager.get_raw_encrypted_data(user)
        )
        return encrypted_data != {}

    def extension_enabled(self, extension_id):
        module = self._extension_modules.get(extension_id)
        return self.specter.extension_enabled(module, extension_id)

    @staticmethod
    def menu_toggleable(ext):
        """Whether a user may show/hide this extension in their sidebar."""
        return getattr(ext, "visible_in_sidebar", False) and (
            getattr(ext, "optionality", None) != ServiceOptionality.mandatory
        )

    def shown_in_menu(self, user, ext):
        """Sidebar visibility of a loaded extension for this user.

        The user's explicit choice wins; otherwise the extension's optionality
        is its default (opt_out: shown, opt_in: hidden, mandatory: always).
        """
        if ext.id not in self._services or not self.extension_enabled(ext.id):
            return False
        if not getattr(ext, "visible_in_sidebar", False):
            return False
        optionality = getattr(ext, "optionality", ServiceOptionality.opt_in)
        if optionality == ServiceOptionality.mandatory:
            return True
        if ext.id in (getattr(user, "services", None) or []):
            return True
        if ext.id in (getattr(user, "hidden_services", None) or []):
            return False
        return optionality == ServiceOptionality.opt_out

    def set_active_services(self, service_names_active):
        logger.debug(f"Setting these services active: {service_names_active}")
        for extension_id in self._services:
            if (
                classify_extension(
                    self._extension_modules.get(extension_id), extension_id
                )
                == "non-internal"
                and self.extension_enabled(extension_id)
                and extension_id not in service_names_active
                and self.has_saved_extension_devices(extension_id)
            ):
                raise SpecterError(
                    f"Cannot disable {extension_id}: saved devices use this extension. "
                    "Back up and remove dependent wallets/devices first."
                )
        self.specter.update_services(service_names_active)
        for extension_id, ext in self.services.items():
            ext.active = self.extension_enabled(extension_id)
        self.register_selected_devices()

    def has_saved_extension_devices(self, extension_id):
        """Check every user's persisted devices before accepting a disable.

        A live DeviceManager may not have reloaded a newly written device yet.
        Use the already-registered class identities without importing add-ons.
        """
        from cryptoadvance.specter.devices import __all__ as all_devices
        from cryptoadvance.specter.helpers import load_jsons

        device_types = {
            clazz.device_type
            for clazz in all_devices
            if getattr(clazz, "required_extension_id", None) == extension_id
        }
        if not device_types:
            return False
        if not hasattr(self.specter, "user_manager"):
            # Service-manager-only tests use a specter stub without user data.
            return False
        for user in self.specter.user_manager.users:
            saved = load_jsons(user.device_manager.data_folder, key="name")
            if any(device.get("type") in device_types for device in saved.values()):
                return True
        return False

    def get_service(self, plugin_id: str) -> Extension:
        """get an extension-instance by ID. Raises an ExtensionException if it doesn't find it."""
        if plugin_id not in self._services:
            raise ExtensionException(f"No such plugin: '{plugin_id}'")
        return self._services[plugin_id]

    def delete_service_from_user(self, user: User, service_id: str, autosave=True):
        "Removes the service for the user and deletes the stored data in the ServiceEncryptedStorage"
        # remove the service from the sidebar
        user.remove_service(service_id, autosave=autosave)
        # delete the data if it was encrypted
        if (
            self.user_has_encrypted_storage(user=user)
            and self.get_service(service_id).encrypt_data
        ):
            self.specter.service_encrypted_storage_manager.remove_service_data(
                user, service_id, autosave=autosave
            )
        # here we do not need to delete the data if it was unencrypted

    def delete_services_with_encrypted_storage(self, user: User):
        services_with_encrypted_storage = [
            service_id
            for service_id in self.services
            if self.get_service(service_id).encrypt_data
        ]
        for service_id in services_with_encrypted_storage:
            self.delete_service_from_user(user, service_id, autosave=True)

        user.delete_user_secret(autosave=True)
        # Encrypted Service data is now orphaned since there is no
        # password. So wipe it from the disk.
        self.specter.service_encrypted_storage_manager.delete_all_service_data(user)
        logger.debug(
            f"Deleted encrypted services {services_with_encrypted_storage} and user secret"
        )

    def delete_services_with_unencrypted_storage(self, user: User):
        services_with_unencrypted_storage = [
            service_id
            for service_id in self.services
            if not self.get_service(service_id).encrypt_data
        ]
        for service_id in services_with_unencrypted_storage:
            self.delete_service_from_user(user, service_id, autosave=True)

        self.specter.service_unencrypted_storage_manager.delete_all_service_data(user)
        logger.debug(f"Deleted unencrypted services")

    def add_required_services_to_users(self, users, force_opt_out=False):
        "Adds the mandatory and opt_out (only if no services activated for user) services to users"
        for service in self.services.values():
            for user in users:
                if service.optionality == ServiceOptionality.mandatory or (
                    service.optionality == ServiceOptionality.opt_out
                    and ((service.id not in user.services) or force_opt_out)
                ):
                    user.add_service(service.id)

    @classmethod
    def get_service_x_dirs(cls, x):
        """returns a list of package-directories which each represents a specific service.
        This is used EXCLUSIVELY by the pyinstaller-hook packaging specter to add templates/static
        When this gets called, CWD is ./pyinstaller
        """

        arr = [
            Path(Path(_get_module_from_class(clazz).__file__).parent, x)
            for clazz in get_subclasses_for_clazz(Extension)
        ]
        logger.info(f"Initial arr:")
        for element in arr:
            logger.debug(element)
        # /home/kim/src/specter-desktop/.buildenv/lib/python3.8/site-packages/cryptoadvance/specter/services/swan/templates

        # filter only directories
        arr = [path for path in arr if path.is_dir()]
        # Those pathes are absolute. Let's make them relative:
        arr = [cls._make_path_relative(path) for path in arr]

        # result:
        # site-package/cryptoadvance/specterext/devhelp/templates
        logger.info(f"After making the pathes relative, example: {arr[0]}")

        virtuelenv_path = os.path.relpath(os.environ["VIRTUAL_ENV"], ".")

        logger.info(f"virtuelenv_path: {virtuelenv_path}")

        if os.name == "nt":
            virtualenv_search_path = Path(virtuelenv_path, "Lib")
        else:
            # let's calcultate so that we get something like:
            # virtualenv_search_path = Path("..", ".buildenv", "lib", "python3.8")
            site_package = [path for path in sys.path if "site-packages" in path][0]
            site_package = Path(virtuelenv_path, *(Path(site_package).parts[-3:-1]))
            virtualenv_search_path = site_package

        # ... and as the classes are in the .buildenv let's add ..
        arr = [Path(virtualenv_search_path, path) for path in arr]

        # Non internal-repo extensions sitting in org/specterext/... need to be added, too
        src_org_specterext_exts = search_dirs_in_path(
            virtualenv_search_path, return_without_extid=False
        )
        logger.info(f"src_org_specterext_exts[0]: {src_org_specterext_exts[0]}")

        src_org_specterext_exts = [Path(path, x) for path in src_org_specterext_exts]

        arr.extend(src_org_specterext_exts)

        logger.debug(f"Returning example: {arr[0]}")
        return arr

    @classmethod
    def get_service_packages(cls):
        """returns a list of strings containing the service-classes (+ controller +config-classes +devices +migrations)
        This is used for hiddenimports in pyinstaller
        """
        arr = get_subclasses_for_clazz(Extension)
        logger.debug(f"Found {len(arr)} Extensions")
        arr.extend(
            get_classlist_of_type_clazz_from_modulelist(
                Extension, ProductionConfig.EXTENSION_LIST, skip_missing=True
            )
        )
        arr = list(set(arr))
        logger.info(f"Found {len(arr)} Extensions + Extensions = {arr}")

        arr.extend(get_subclasses_for_clazz(SpecterMigration))
        logger.info(f"Found {len(arr)} Extensions + Extensions + SpecterMigration")

        # Before we transform the arr into an array of strings, we iterate through all services to discover
        # the devices which might be specified in there
        devices_arr = []
        for clazz in arr:
            if hasattr(clazz, "devices"):
                logger.debug(f"class {clazz.__name__} has devices: {clazz.devices}")
                for device in clazz.devices:
                    try:
                        import_module(device)
                        devices_arr.append(device)
                    except ModuleNotFoundError as e:
                        pass
        logger.info(f"Found {len(devices_arr)} Devices")

        # Same for callbacks
        callbacks_arr = []
        for clazz in arr:
            if hasattr(clazz, "callbacks"):
                logger.debug(f"class {clazz.__name__} has callbacks: {clazz.callbacks}")
                for device in clazz.callbacks:
                    try:
                        import_module(device)
                        callbacks_arr.append(device)
                    except ModuleNotFoundError as e:
                        pass
        logger.info(f"Found {len(callbacks_arr)} Callbacks")

        # Transform into array of strings
        arr = [clazz.__module__ for clazz in arr]

        arr.extend(devices_arr)
        arr.extend(callbacks_arr)
        logger.info(
            f"Found {len(arr)} Extensions + SpecterMigration + Extensions + Devices + Callbacks"
        )

        # Controller-Packagages from the services are not imported via the service but via the baseclass
        # Therefore hiddenimport don't find them. We have to do it here.
        cont_arr = [
            ".".join(package.split(".")[:-1]) + ".controller" for package in arr
        ]
        for controller_package in cont_arr:
            try:
                import_module(controller_package)
                arr.append(controller_package)
            except ImportError:
                pass
            except TypeError as e:
                if str(e).startswith(
                    "the 'package' argument is required to perform a relative import for"
                ):
                    pass
                else:
                    raise e
            except AttributeError:
                # something like:
                # AttributeError: type object 'BitcoinReserveService' has no attribute 'blueprint'
                # shows that the package is existing
                arr.append(controller_package)
            except RuntimeError:
                # something like
                # RuntimeError: Working outside of application context.
                # shows that the package is existing
                arr.append(controller_package)
        logger.info(
            f"Found {len(arr)} Extensions + SpecterMigration + Extensions + Devices + Callbacks + Controller"
        )

        config_arr = [".".join(package.split(".")[:-1]) + ".config" for package in arr]
        for config_package in config_arr:
            try:
                import_module(config_package)
                arr.append(config_package)
            except ModuleNotFoundError as e:
                pass
            except TypeError as e:
                if str(e).startswith(
                    "the 'package' argument is required to perform a relative import for"
                ):
                    pass
                else:
                    raise e
        arr = list(dict.fromkeys(arr))
        logger.info(
            f"Found {len(arr)} Extensions + SpecterMigration + Extensions + Devices + Callbacks + Controller + Configs"
        )
        return arr

    @classmethod
    def _make_path_relative(cls, path: Path) -> Path:
        """make out of something like '# /home/kim/src/specter-desktop/.buildenv/lib/python3.8/site-packages/cryptoadvance/specter/services/swan/templates
        somethink like:                                                                                   cryptoadvance/specter/services/swan/templates
        The first part might be completely random. The marker is something like .*env
        """
        index = 0
        sep_index = 0
        for part in path.parts:
            if part.endswith("site-packages"):
                sep_index = index
            index += 1
        if sep_index == 0:
            raise SpecterInternalException(
                f"Path {path} does not contain an environment directory!"
            )

        return Path(*path.parts[sep_index:index])
