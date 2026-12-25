# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（单文件、无控制台窗口、PerMonitorV2 DPI 自适应、内嵌 Edge 驱动 + WebView2 互操作库）。"""
import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules, collect_data_files

ROOT = Path(SPECPATH)
SRC = ROOT / "src"
STATIC_DIR = SRC / "static"
ASSETS_DIR = ROOT / "assets"


def _dedup(tuples):
    seen = set()
    out = []
    for src, dest in tuples:
        key = (str(src).lower(), str(dest).replace("/", "\\").lower())
        if key in seen:
            continue
        seen.add(key)
        out.append((src, dest))
    return out


datas = [
    (str(STATIC_DIR), "static"),
    (str(ASSETS_DIR / "icon.ico"), "assets"),
    (str(ASSETS_DIR / "icon.png"), "assets"),
]
binaries = []
hiddenimports = [
    "webview",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr",
    "pythonnet",
    "pystray",
    "pystray._win32",
    "PIL.Image",
    "playwright.sync_api",
    "playwright._impl._driver",
    "psutil",
]

# 1. pywebview：WebView2 互操作 DLL、WinForms 后端、JS 注入脚本
w_datas, w_bins, _ = collect_all("webview")
datas += w_datas
binaries += w_bins
hiddenimports += [
    m for m in collect_submodules("webview.platforms")
    if not any(bad in m for bad in ("android", "gtk", "cocoa", "qt", "cef"))
]

# 2. Playwright 自带 Node 驱动（node.exe + driver/package/**）
datas += collect_data_files("playwright", includes=["driver/**"])
hiddenimports += collect_submodules("playwright.sync_api")
hiddenimports += collect_submodules("greenlet")

# 3. Qoder 本机凭据 AES-GCM 解密改用 Windows 原生 CNG（bcrypt.dll），不再打包/释放 pycryptodome 加密库

datas = _dedup(datas)
binaries = _dedup(binaries)
hiddenimports = sorted(set(hiddenimports))

excludes = [
    "androguard", "matplotlib", "numpy", "pandas", "scipy",
    "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6",
    "IPython", "pytest", "_pytest", "jedi", "parso",
    "Crypto", "Cryptodome",
]

a = Analysis(
    [str(SRC / "app.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AgentHub",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ASSETS_DIR / "icon.ico"),
    manifest=str(ASSETS_DIR / "manifest.xml"),
)
