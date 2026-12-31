"""The settings: one folder named by PLANEON_SETTINGS_DIR, in it settings.json, one flat object. No value is ever logged."""

import ipaddress
import json
import os
import re
import ssl
from pathlib import Path
from types import SimpleNamespace

VARIABLE = "PLANEON_SETTINGS_DIR"
LOOPBACK = "127.0.0.1"
_PORT, _HEX = (1024, 65535), re.compile(r"[0-9a-f]{64}")
_MODEL, _KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}"), re.compile(rb"[\x21-\x7e]{32,512}\n?")
# name: (form, default); without a default it must be there, "" = it may be left out
NAMES = {
    "engineFile": ("file", None), "engineSha256": (_HEX, None), "modelFile": ("file", None), "modelSha256": (_HEX, None),
    "modelName": (_MODEL, None), "callerKeyFile": ("file", None), "threads": ((1, 256), None),
    "callPort": (_PORT, 8468), "healthPort": (_PORT, 8469), "enginePort": ((0, 65535), 0),
    "contextTokens": ((512, 131072), 20480), "answersAtOnce": ((1, 16), 1),
    "listenAddress": ("address", LOOPBACK), "tlsCertificateFile": ("file", ""), "tlsKeyFile": ("file", ""),
}


class SettingRefused(Exception):
    """Reason and the setting's name."""


def _no_twins(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise SettingRefused("SETTING_TWICE", "")
    return out


def read(folder):
    if not folder or not _is(Path.is_dir, Path(folder)):
        raise SettingRefused("SETTINGS_FOLDER_UNREADABLE", "")
    folder = Path(folder).resolve()
    try:
        got = json.loads((folder / "settings.json").read_bytes().decode("utf-8"), object_pairs_hook=_no_twins)
    except FileNotFoundError:
        raise SettingRefused("SETTINGS_FILE_MISSING", "") from None
    except (OSError, ValueError, RecursionError):
        raise SettingRefused("SETTINGS_FILE_MALFORMED", "") from None
    if not isinstance(got, dict):
        raise SettingRefused("SETTINGS_FILE_MALFORMED", "")
    for place, name in enumerate(got, 1):
        if name not in NAMES:
            raise SettingRefused("SETTING_UNKNOWN", "number %d in the file" % place)     # the name itself could be a secret
    out = SimpleNamespace()
    for name, (form, default) in NAMES.items():
        value = got.get(name, default)
        if value is None:
            raise SettingRefused("SETTING_MISSING", name)
        if name not in got and default == "":
            setattr(out, name, None)
            continue
        if type(value) is not (int if isinstance(form, tuple) else str):
            raise SettingRefused("SETTING_WRONG_TYPE", name)
        if isinstance(form, tuple):
            good = form[0] <= value <= form[1]
        elif form == "address":
            good = _address(value)
        elif form == "file":
            good, value = bool(value) and "\0" not in value, folder / value
        else:
            good = form.fullmatch(value) is not None
        if not good:
            raise SettingRefused("SETTING_OUT_OF_RANGE", name)
        if form == "file" and not (there := _is(Path.is_file, value)):
            raise SettingRefused("SETTING_FILE_UNREADABLE" if there is None else "SETTING_FILE_MISSING", name)
        setattr(out, name, value)
    if not os.access(out.engineFile, os.X_OK):
        raise SettingRefused("SETTING_FILE_REFUSED", "engineFile")
    out.callerKey = _key(out.callerKeyFile)
    if (out.tlsCertificateFile is None) != (out.tlsKeyFile is None):
        raise SettingRefused("SETTING_MISSING", "tlsKeyFile" if out.tlsKeyFile is None else "tlsCertificateFile")
    if out.listenAddress != LOOPBACK and out.tlsKeyFile is None:
        raise SettingRefused("SETTING_NEEDS_TLS", "listenAddress")
    out.tls = _tls(out.tlsCertificateFile, out.tlsKeyFile) if out.tlsKeyFile else None
    return out


def _address(value):
    """An address in numbers. A name would first have to be looked up, and could lead to another place than was meant."""
    try:
        return "%" not in value and str(ipaddress.ip_address(value)) == value
    except ValueError:
        return False


def _tls(certificate, key):
    """TLS 1.3 and nothing older. The files are read once, at the start."""
    _secret(key, "tlsKeyFile")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.num_tickets = 0               # each call has a connection of its own, and none takes up an earlier one
    context.set_alpn_protocols(["http/1.1"])
    try:
        context.load_cert_chain(certificate, key, password=lambda: "")       # a key with a password is refused, not asked for
    except (OSError, ValueError):
        raise SettingRefused("SETTING_FILE_REFUSED", "tlsCertificateFile") from None
    return context


def _is(question, path):
    """The answer, or None if the system does not say (a folder that may not be read, a name that is too long)."""
    try:
        return question(path)
    except (OSError, ValueError):
        return None


def _secret(file, name):
    """The first bytes of a file of which others may do nothing and the group may read alone."""
    try:
        with open(file, "rb") as f:
            shut = not os.fstat(f.fileno()).st_mode & 0o037
            data = f.read(1024)
    except OSError:
        raise SettingRefused("SETTING_FILE_UNREADABLE", name) from None
    if not shut:
        raise SettingRefused("SETTING_FILE_REFUSED", name)
    return data


def _key(file):
    data = _secret(file, "callerKeyFile")
    if not _KEY.fullmatch(data):
        raise SettingRefused("SETTING_FILE_REFUSED", "callerKeyFile")
    return data.rstrip(b"\n")
