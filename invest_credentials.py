"""Store an Invest API token under the current Windows user via DPAPI."""

import ctypes
import os
import sys
from contextlib import suppress
from ctypes import wintypes
from pathlib import Path
from tempfile import NamedTemporaryFile

from invest_client import InvestClient, InvestError, read_only_accounts

TOKEN_FILENAME = "t-invest-readonly.dpapi"


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def dpapi(data, *, decrypt=False):
    if sys.platform != "win32":
        raise InvestError("windows_required")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    transform = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    blob_pointer = ctypes.POINTER(DataBlob)
    transform.argtypes = [blob_pointer, ctypes.c_void_p, blob_pointer, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, blob_pointer]
    transform.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    result = DataBlob()
    try:
        if not transform(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise InvestError("token_storage_failed")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buffer, 0, len(buffer))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            kernel32.LocalFree(result.data)


def configure_token(path, token, *, client_factory=InvestClient, protect=dpapi):
    if path.exists() and not load_token(path):
        raise InvestError("token_storage_failed")
    read_only_accounts(client_factory(token).get_accounts())
    write_encrypted_token(path, token, protect=protect)


def write_encrypted_token(path, token, *, protect=dpapi):
    encrypted = protect(token.encode("ascii"))
    temporary_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, prefix=".invest-", delete=False) as output:
            temporary_path = Path(output.name)
            output.write(encrypted)
            output.flush()
            os.fsync(output.fileno())
        temporary_path.replace(path)
    except OSError:
        raise InvestError("token_storage_failed") from None
    finally:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)


def load_token(path):
    try:
        with path.open("rb") as source:
            encrypted = source.read(65537)
        if not 0 < len(encrypted) <= 65536:
            raise InvestError("token_storage_failed")
        return dpapi(encrypted, decrypt=True).decode("ascii")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise InvestError("token_storage_failed") from None


def load_runtime_token(path):
    """Read an ASCII token delivered by the app service's credential mount."""
    try:
        with path.open("rb") as source:
            data = source.read(8193)
        token = data.decode("ascii").rstrip("\r\n")
        if not 0 < len(data) <= 8192 or not token or any(not 33 <= ord(char) <= 126 for char in token):
            raise InvestError("token_storage_failed")
        return token
    except (OSError, UnicodeError):
        raise InvestError("token_storage_failed") from None
