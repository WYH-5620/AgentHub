# -*- coding: utf-8 -*-
"""Windows DPAPI（CryptProtectData / CryptUnprotectData）无外部依赖封装。
密文与当前 Windows 用户绑定，不落任何明文密钥文件。
"""
import base64
import ctypes
import ctypes.wintypes as wintypes

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob_from_bytes(data: bytes):
    buf = ctypes.create_string_buffer(data, max(1, len(data)))
    blob = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    return blob, buf


def protect_bytes(raw: bytes) -> bytes:
    if not isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw)
    in_blob, _keep = _blob_from_bytes(bytes(raw))
    out_blob = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob)
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def unprotect_bytes(blob_bytes: bytes) -> bytes:
    in_blob, _keep = _blob_from_bytes(bytes(blob_bytes))
    out_blob = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob)
    )
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def encrypt_text(text: str) -> str:
    b = (text or "").encode("utf-8")
    return base64.b64encode(protect_bytes(b)).decode("ascii")


def decrypt_text(b64_text: str) -> str:
    if not b64_text:
        return ""
    b = base64.b64decode(b64_text.encode("ascii"))
    return unprotect_bytes(b).decode("utf-8")
