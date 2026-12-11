"""Local at-rest protection using Windows DPAPI (CryptProtectData / CryptUnprotectData)."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import sys


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def protect_local_bytes(raw: bytes) -> str:
    """Encrypt bytes with current Windows user DPAPI credentials; returns base64 string."""
    if sys.platform != "win32":
        return "plain:" + base64.b64encode(raw).decode("ascii")

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), buf)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "Continuum",
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("CryptProtectData failed")
    try:
        encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    finally:
        kernel32.LocalFree(out_blob.pbData)


def unprotect_local_bytes(token: str) -> bytes:
    """Decrypt a string produced by protect_local_bytes."""
    if token.startswith("plain:"):
        return base64.b64decode(token[6:].encode("ascii"))
    if not token.startswith("dpapi:"):
        raise ValueError("Unsupported protected payload format")

    raw = base64.b64decode(token[6:].encode("ascii"))
    if sys.platform != "win32":
        raise OSError("DPAPI payload cannot be decrypted on non-Windows platform")

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), buf)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)
