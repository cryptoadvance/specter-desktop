"""Provides an API abstracting writes (and reads) on anything
happening on the ~/.specter-folder. Useful as we can then
call the call-back-method.
"""

import csv
import json
import logging
import os
import shutil
import tempfile
import threading


from flask import current_app as app

from cryptoadvance.specter.util.reflection import get_class

from .specter_error import SpecterError, SpecterInternalException
from .services.callbacks import specter_persistence_callback
from .util.shell import run_shell

logger = logging.getLogger(__name__)

fslock = threading.Lock()
pclock = threading.Lock()


def ensure_private_directory(path):
    """Restrict the configured Specter data directory when we own it."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    _restrict_owned_path(path, 0o700)


def _restrict_owned_path(path, mode):
    """Avoid chmod on shared volumes owned by another user at startup."""
    if hasattr(os, "getuid") and os.stat(path).st_uid != os.getuid():
        logger.warning(
            "Cannot restrict permissions on %s: not owned by this user", path
        )
        return
    try:
        os.chmod(path, mode)
    except PermissionError:
        logger.warning("Cannot restrict permissions on %s: permission denied", path)


def secure_json_files(data_folder):
    """Restrict existing Specter JSON, without traversing node data or logs."""
    # Only Specter's own JSON locations, never an internal node's datadir or
    # arbitrary extension storage under this folder.
    folders = [data_folder]
    for name in os.listdir(data_folder):
        # Non-admin users store data in devices<folder_id>/wallets<folder_id>.
        if not (
            name in ("devices", "nodes", "wallets")
            or name.startswith("devices_")
            or name.startswith("wallets_")
        ):
            continue
        path = os.path.join(data_folder, name)
        if os.path.isdir(path) and not os.path.islink(path):
            folders.append(path)
    for wallets in [
        folder for folder in folders if os.path.basename(folder).startswith("wallets")
    ]:
        for node_id in os.listdir(wallets):
            path = os.path.join(wallets, node_id)
            if os.path.isdir(path) and not os.path.islink(path):
                folders.append(path)
                for chain in os.listdir(path):
                    chain_path = os.path.join(path, chain)
                    if os.path.isdir(chain_path) and not os.path.islink(chain_path):
                        folders.append(chain_path)
    for folder in folders:
        _restrict_owned_path(folder, 0o700)
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if (
                (name.endswith(".json") or name.endswith(".json.bkp"))
                and os.path.isfile(path)
                and not os.path.islink(path)
            ):
                _restrict_owned_path(path, 0o600)


class PersistentObject:
    """An object which contains reasonable infrastructure to get un-/persisted (in json)
    As such, other than the name implies, it doesn't contain any business specific attributes
    Its usage is not (yet?!) supported in this persistence module but let's see
    """

    @property
    def fqcn(self):
        """the fully qualified class Name, e.g. "cryptoadvance.specter.node.Node"""
        return f"{self.__class__.__module__}.{self.__class__.__name__}"

    @property
    def json(self):
        """A property to easily transform your BO to a dict. Use it like:
        mybo_json = super().json
        return deep_update(
            mybo_json,
            {
                "name": self.name,
                "alias": self.alias,
                [...]
            },
        )

        """
        self_json = {}
        self_json["python_class"] = self.fqcn
        if hasattr(self, "fullpath"):
            self_json["fullpath"] = self.fullpath
        return self_json

    @property
    def is_specter_core_object(self):
        """Whether the class is defined in cryptoadvance.specter"""
        return self.fqcn.startswith("cryptoadvance.specter.")

    @property
    def ext_id(self):
        """returns the third part of yourorg.specterext.ext_id"""
        if self.is_specter_core_object:
            return None
        else:
            return self.fqcn.split(".")[2]

    @property
    def blueprint(self):
        """returns the blueprint of the extension (assuming there is only a default one)"""
        if self.is_specter_core_object:
            return ""
        else:
            return f"{self.ext_id}_endpoint"

    @classmethod
    def from_json(cls, a_dict, *args, **kwargs):
        """Creates a PersistentObject of the right class
        Might throw a SpecterInternalException
        """
        try:
            clazz = get_class(a_dict["python_class"])
        except KeyError:
            raise SpecterInternalException("dict does not have a python_class")
        return clazz.from_json(a_dict, *args, **kwargs)


def read_json_file(path):
    """read_json_file from the .specter-directory. Don't use it for
    something else"""
    with fslock:
        bkp = path + ".bkp"
        # try reading file
        try:
            with open(path, "r") as f:
                content = json.load(f)

        # if failed - try reading from the backup
        except Exception as e:
            logger.exception(
                "Exception while reading file %s. Reading from backup", path
            )
            # if no backup exists - raise
            if not os.path.isfile(bkp):
                logger.error(
                    f"{path} is missing or damaged and has no backup. Restore it from "
                    "your own copy. Deleting it resets everything stored in it."
                )
                raise e
            # try loading from backup
            try:
                with open(bkp, "r") as f:
                    content = json.load(f)
            except Exception:
                logger.error(
                    f"Neither {path} nor {bkp} could be read. Restore the file from "
                    "your own copy. Deleting both resets everything stored in them."
                )
                raise
            # recover from backup
            os.replace(bkp, path)
            logger.error(f"failed to open {path}, recovered from backup.")
        return content


def _delete_folder(path):
    """Internal method which won't trigger the callback"""
    with fslock:
        shutil.rmtree(path, ignore_errors=True)  # might not exist


def _is_valid_json_file(path):
    try:
        with open(path, "r") as f:
            json.load(f)
        return True
    except (OSError, ValueError):
        return False


def _backup_json_file(path, bkp):
    """Make the current version of path the backup, without ever removing either"""
    folder = os.path.dirname(os.path.abspath(path))
    with tempfile.TemporaryDirectory(prefix=".specter-backup-", dir=folder) as tmp:
        tmp_bkp = os.path.join(tmp, "backup")
        try:
            os.link(path, tmp_bkp)
        except OSError:
            # Not every filesystem has hard links, or allows them on files owned
            # by another user
            shutil.copyfile(path, tmp_bkp)
            _restrict_owned_path(tmp_bkp, 0o600)
        os.replace(tmp_bkp, bkp)


def _write_json_file(content, path, lock=None):
    """Internal method which won't trigger the callback"""
    if lock is None:
        lock = fslock
    with lock:
        folder = os.path.dirname(os.path.abspath(path))
        # This writer is also used outside Specter's data tree. Make *new*
        # parent directories private, but do not chmod an existing shared one.
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.path.islink(path):
            raise ValueError(
                f"Refusing to write JSON at {path}: symbolic links are not supported; "
                "use a regular file in a private data directory"
            )
        bkp = path + ".bkp"
        tmp_path = None
        try:
            if os.path.isfile(path):
                _restrict_owned_path(path, 0o600)
                # Don't replace a good backup with a damaged file
                if _is_valid_json_file(path) or not _is_valid_json_file(bkp):
                    _backup_json_file(path, bkp)
            # Write to a temporary file (which mkstemp makes private) and only move
            # it in place once it's complete, so that an interrupted write can't
            # leave a truncated file at path.
            fd, tmp_path = tempfile.mkstemp(prefix=".specter-write-", dir=folder)
            with os.fdopen(fd, "w") as f:
                json.dump(content, f, indent=4)
                f.flush()
                os.fsync(f.fileno())

            # check if write was successful
            with open(tmp_path, "r") as f:
                json.load(f)
            os.replace(tmp_path, path)

        except Exception as e:
            logger.exception(e)
            # The write didn't touch path, but it may have been damaged before
            if not _is_valid_json_file(path):
                if os.path.islink(bkp) or not _is_valid_json_file(bkp):
                    raise SpecterError(
                        f"Error:{path} could not be saved; no usable backup exists"
                    ) from e
                os.replace(bkp, path)
            raise SpecterError(
                f"Error:{path} could not be saved. The old version has been restored. Check the logs for details. This is probably a bug."
            )
        finally:
            if tmp_path is not None and os.path.exists(tmp_path):
                os.remove(tmp_path)


def write_json_file_without_callback(content, path, lock=None):
    """Write and verify JSON without running post-persistence callbacks."""
    _write_json_file(content, path, lock)


def write_json_file(content, path, lock=None):
    write_json_file_without_callback(content, path, lock)
    storage_callback(path=path)


def delete_files(paths):
    """deletes multiple files and calls storage callback once"""
    for path in paths:
        try:
            os.remove(path)
            storage_callback(mode="delete", path=path)
        except FileNotFoundError:
            pass


def delete_file(path):
    delete_files([path])


def write_devices(devices_json):
    """interpret a json as a list of devices and write them in the devices subfolder inside the specter-folder"""
    for device_json in devices_json:
        path = os.path.join(
            app.specter.device_manager.data_folder, "%s.json" % device_json["alias"]
        )
        _write_json_file(device_json, path)
        storage_callback(path=path)


def write_wallet(wallet_json):
    """interpret a json as wallet and writes it in the wallets subfolder inside the specter-folder.
    overwrites it if existing.
    """
    fpath = os.path.join(
        app.specter.wallet_manager.working_folder, "%s.json" % wallet_json["alias"]
    )
    _write_json_file(wallet_json, fpath)
    storage_callback(path=fpath)


def write_device(device, fullpath):
    _write_json_file(device.json, fullpath)
    storage_callback(path=fullpath)


def write_node(node, fullpath):
    _write_json_file(node.json, fullpath)
    storage_callback(path=fullpath)


def delete_folder(path):
    _delete_folder(path)
    storage_callback(mode="delete", path=path)


def delete_folders(paths):
    for path in paths:
        _delete_folder(path)
        storage_callback(mode="delete", path=path)


def _write_csv(fname, objs, cls=dict):
    columns = []
    # if it's a custom class
    if hasattr(cls, "columns"):
        columns = cls.columns
    # if it's just a dict
    elif len(objs) > 0:
        columns = objs[0].keys()
    with fslock:
        with open(fname, mode="w") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for obj in objs:
                writer.writerow(obj)


def write_csv(fname, objs, cls=dict):
    _write_csv(fname, objs, cls)
    storage_callback(path=fname)


def read_csv(fname, cls=dict, *args):
    with fslock:
        with open(fname, mode="r") as csv_file:
            csv_reader = csv.DictReader(csv_file)
            return [cls(*args, **row) for row in csv_reader]


def storage_callback_function(cmd_list):
    """This is executing the callback-script, either directly or via threading"""
    with pclock:
        logger.debug(f"Executing {cmd_list}")
        result = run_shell(cmd_list)
        if result["code"] != 0:
            logger.error("callback failed ")
            logger.error("stderr: {}".format(result["err"]))
            logger.error("stdout: {}".format(result["out"]))
        else:
            logger.info("Successfully executed {}".format(" ".join(cmd_list)))
            logger.debug("result: {}".format(result))


def storage_callback(mode="write", path=None):
    """Call this whenever anything in the .specter directory changes. Be aware that we might store node-data in the specter-folder"""
    # Might be usefull to figure out why the callback has been triggered:
    # traceback.print_stack()
    # logger.debug(f"Storage Callback called mode {mode} with path {path}")

    # First, call extensions which want to get informed.
    # This is working synchronously!
    try:
        app.specter.service_manager.execute_ext_callbacks(
            specter_persistence_callback, path=path, mode=mode
        )
    except AttributeError as e:
        # chicken-egg poroblem:
        if str(e).endswith("object has no attribute 'specter'"):
            pass
        else:
            raise e
    except RuntimeError as e:
        if str(e).startswith("Working outside of application context"):
            # not yet (?!) supported
            pass
        else:
            raise e

    # Now maybe we have async scripts?
    if os.getenv("SPECTER_PERSISTENCE_CALLBACK_ASYNC"):
        cmd_list = os.getenv("SPECTER_PERSISTENCE_CALLBACK_ASYNC").split(" ")
        cmd_list.append(mode)
        cmd_list.append(path)
        t = threading.Thread(
            target=storage_callback_function,
            args=(cmd_list,),
        )
        t.start()
    # Or maybe even synchronous scripts?
    elif os.getenv("SPECTER_PERSISTENCE_CALLBACK"):
        cmd_list = os.getenv("SPECTER_PERSISTENCE_CALLBACK").split(" ")
        cmd_list.append(mode)
        cmd_list.append(path)
        storage_callback_function(cmd_list)
