import os
import json
import logging
import pathlib
from flask_babel import lazy_gettext as _
from ..specter_error import SpecterError

from cryptoadvance.specter.devices.bitcoin_core import BitcoinCore, BitcoinCoreWatchOnly

from ..helpers import create_unique_id, load_jsons
from ..rpc import get_default_datadir

from ..devices import __all__ as all_device_classes
from ..devices.generic import GenericDevice  # default device type
from ..persistence import write_device, delete_file, delete_folder

logger = logging.getLogger(__name__)


def get_device_class(device_type):
    """Look up device class by its type"""
    for cls in all_device_classes:
        if device_type == cls.device_type:
            return cls
    return GenericDevice


class DeviceManager:
    """A DeviceManager mainly manages the persistence of a device-json-structures
    compliant to helper.load_jsons
    """

    # of them via json-files in an empty data folder
    def __init__(self, data_folder, service_manager=None):
        self.service_manager = service_manager
        self.update(data_folder=data_folder)

    def __deepcopy__(self, memo):
        # Device clones must keep the live manager, not copy its RPC/Specter graph.
        memo[id(self)] = self
        return self

    def update(self, data_folder=None):
        if data_folder is not None:
            self.data_folder = data_folder
            if data_folder.startswith("~"):
                data_folder = os.path.expanduser(data_folder)
            # creating folders if they don't exist
            pathlib.Path(data_folder).mkdir(parents=True, exist_ok=True)
        devices = {}
        devices_files = load_jsons(self.data_folder, key="name")
        for device_alias in devices_files:
            device_type = devices_files[device_alias]["type"]
            device_class = get_device_class(device_type)
            if self.service_manager is not None and (
                device_class.device_type != device_type
                or device_class not in self.supported_devices
            ):
                # A disabled extension is not imported on a cold start. Keep
                # its JSON untouched for re-enabling, rather than loading it
                # as GenericDevice (or exposing a disabled class in this
                # process). The same rule rejects unrecognized device types.
                logger.warning(
                    "Device type %s unavailable; leaving %s on disk",
                    device_type,
                    device_alias,
                )
                continue
            fullpath = os.path.join(self.data_folder, "%s.json" % device_alias)
            devices[devices_files[device_alias]["name"]] = device_class.from_json(
                devices_files[device_alias],
                self,
                default_alias=device_alias,
                default_fullpath=fullpath,
            )
        self.devices = devices

    @property
    def devices_names(self):
        return sorted(self.devices.keys())

    def add_device(self, name, device_type, keys):
        device_class = get_device_class(device_type)
        if device_class not in self.supported_devices or (
            self.service_manager is not None and device_class.device_type != device_type
        ):
            raise SpecterError("Device type unavailable")
        device_alias = create_unique_id(name)
        fullpath = os.path.join(self.data_folder, "%s.json" % device_alias)
        i = 2
        while os.path.isfile(fullpath):
            device_alias = create_unique_id("%s %d" % (name, i))
            fullpath = os.path.join(self.data_folder, "%s.json" % device_alias)
            i += 1
        # remove duplicated keys if any exist
        non_dup_keys = []
        for key in keys:
            if key not in non_dup_keys:
                non_dup_keys.append(key)
        keys = non_dup_keys
        device = device_class(name, device_alias, keys, "", fullpath, self)
        write_device(device, fullpath)
        self.update()  # reload files
        return device

    def get_by_alias(self, device_alias):
        for device_name in self.devices:
            if self.devices[device_name].alias == device_alias:
                return self.devices[device_name]
        logger.error(_("Could not find Device {}").format(device_alias))

    def remove_device(
        self,
        device,
        wallet_manager=None,
        bitcoin_datadir=get_default_datadir(),
        chain="main",
    ):
        delete_file(device.fullpath)
        # if device can delete itself - call it
        if hasattr(device, "delete"):
            device.delete(wallet_manager, bitcoin_datadir=bitcoin_datadir, chain=chain)
        self.update()

    @property
    def supported_devices(self):
        # Keep registered classes for stored devices, but recheck every new use.
        return [
            cls
            for cls in all_device_classes
            if not getattr(cls, "required_extension_id", None)
            or (
                self.service_manager is not None
                and self.service_manager.extension_enabled(cls.required_extension_id)
            )
        ]

    def supported_devices_for_chain(self, specter):
        """Devices which you can create via the UI. BitcoinCoreWatchonly is not among them
        and if we have no node, hot-wallets neither. Liquid support is limited as well.
        """
        if not specter.chain:
            device_classes = [
                device_class
                for device_class in self.supported_devices
                if device_class.device_type not in ["bitcoincore", "elementscore"]
            ]
        elif specter.is_liquid:
            device_classes = [
                device_class
                for device_class in self.supported_devices
                if device_class.liquid_support
            ]
        else:
            device_classes = [
                device_class
                for device_class in self.supported_devices
                if device_class.bitcoin_core_support
            ]
        if BitcoinCoreWatchOnly in device_classes:
            device_classes.remove(BitcoinCoreWatchOnly)

        # The node might not like to have certain devices
        new_device_classes = []
        for device_class in device_classes:
            if specter.node.is_device_supported(device_class):
                new_device_classes.append(device_class)
        device_classes = new_device_classes
        return device_classes

    def delete(self, specter):
        """Deletes all the devices"""
        for d in self.devices:
            device = self.devices[d]
            self.remove_device(device)
        delete_folder(self.data_folder)
