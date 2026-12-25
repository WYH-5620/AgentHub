# -*- coding: utf-8 -*-
"""桌面版路径与设置管理。所有数据默认落在 %LOCALAPPDATA%\\AgentHub（可用环境变量覆盖）。"""
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

APP_NAME = "AgentHub"
LEGACY_APP_NAME = "SigninHub"
APP_TITLE = "AgentHub · 每日签到中心"
APP_VERSION = "3.2.4-agenthub.7"
MAX_VERSION_CODE_NOTE = "基于公开协议整理并适配 Windows 桌面端"
VALID_CARD_LAYOUTS = ("A", "C", "D", "E")
MIGRATION_MARKER = ".migrated_from_signinhub.json"

_LOCK = threading.RLock()
_MIGRATION_LOCK = threading.Lock()
_MIGRATION_ATTEMPTED = False


def _default_base_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home()))


def _ignore_profile_locks(_directory, names):
    ignored = set()
    for n in names:
        if n.startswith("Singleton") or n in ("lockfile", "LOCK", "CrashpadMetrics.pma"):
            ignored.add(n)
    return ignored


_EXTERNAL_STATE_FILENAME = ".agenthub_init_state.json"
_REGISTRY_SUBKEY = r"Software\AgentHub"


def _same_path(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _real_shell_local_appdata():
    """获取当前登录用户真实的 Local AppData（不受测试进程覆盖 LOCALAPPDATA 环境变量影响）。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        hr = ctypes.windll.shell32.SHGetFolderPathW(None, 0x001C, None, 0, buf)  # CSIDL_LOCAL_APPDATA
        if hr == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return None


def _external_state_file(base: Path) -> Path:
    # 存放在 AgentHub 目录的同级位置（LOCALAPPDATA 下），用户删除 AgentHub 文件夹时不会被一起删掉
    return Path(base) / _EXTERNAL_STATE_FILENAME


def _use_registry_for_base(base: Path) -> bool:
    if os.name != "nt":
        return False
    real = _real_shell_local_appdata()
    if real is None:
        return False
    return _same_path(Path(base), real)


def _read_external_init_state(base: Path) -> dict:
    base = Path(base)
    merged = {}
    # 1) 沙箱/非默认路径：读 LOCALAPPDATA 下、AgentHub 外的兄弟状态文件（绝不动真实注册表）
    # 2) 真实默认路径：同时兼容注册表 HKCU\Software\AgentHub 与同级回退文件
    fp = _external_state_file(base)
    try:
        if fp.is_file():
            d = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                merged.update(d)
    except Exception:
        pass
    if _use_registry_for_base(base):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REGISTRY_SUBKEY, 0, winreg.KEY_READ) as k:
                val, _ = winreg.QueryValueEx(k, "Initialized")
                if int(val) == 1:
                    merged["initialized"] = True
                    try:
                        lmd, _ = winreg.QueryValueEx(k, "LegacyMigrationDone")
                        merged["legacy_migration_done"] = bool(int(lmd) == 1)
                    except Exception:
                        pass
        except Exception:
            pass
    return merged


def mark_external_initialized(migrated: bool = False, base_dir=None) -> None:
    """在 AgentHub 数据目录之外记录「本机已完成初始化」标记，防删除目录后从旧目录重新导入复活。"""
    try:
        if (os.environ.get("AGENTHUB_DATA") or "").strip() or (os.environ.get("SIGNINHUB_DATA") or "").strip():
            return
        if (os.environ.get("SIGNINHUB_DISABLE_MIGRATION") or "").strip() == "1":
            return
        base = Path(base_dir) if base_dir is not None else _default_base_dir()
        prev = _read_external_init_state(base)
        legacy_done = bool(prev.get("legacy_migration_done")) or bool(migrated)
        wrote_registry = False
        if _use_registry_for_base(base):
            try:
                import winreg
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _REGISTRY_SUBKEY) as k:
                    winreg.SetValueEx(k, "Initialized", 0, winreg.REG_DWORD, 1)
                    winreg.SetValueEx(k, "LegacyMigrationDone", 0, winreg.REG_DWORD, 1 if legacy_done else 0)
                    winreg.SetValueEx(k, "Version", 0, winreg.REG_SZ, APP_VERSION)
                    winreg.SetValueEx(k, "UpdatedAt", 0, winreg.REG_SZ, str(int(time.time())))
                wrote_registry = True
            except Exception:
                wrote_registry = False
        # 非注册表路径（测试沙箱）或注册表写入失败回退时，写到 AgentHub 同级的外部状态文件
        if not wrote_registry or not _use_registry_for_base(base):
            base.mkdir(parents=True, exist_ok=True)
            payload = {
                "initialized": True,
                "legacy_migration_done": legacy_done,
                "app_version": APP_VERSION,
                "updated_at": int(time.time()),
            }
            _external_state_file(base).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _copy_file_if_absent(src: Path, dst: Path, stats: dict) -> None:
    if dst.exists():
        return
    # 直接以最终文件名写入，不生成 .json.migrating 再 rename/replace（减少敏感后缀改名行为特征）
    shutil.copyfile(src, dst)
    stats["files"] += 1


def migrate_legacy_data_dir(legacy_dir=None, target_dir=None) -> dict:
    """将旧版 %LOCALAPPDATA%\\SigninHub 的账号、设置与历史库一次性复制到新数据目录（纯函数，幂等且不覆盖）。

    安全与工程原则：
    - 只复制不删除、不移动旧目录（旧目录原样保留作备份）；
    - 绝不覆盖目标目录已存在的同名文件（accounts.json / settings.json / history.db 等）；
    - 直接写入最终文件名，不使用 .migrating 后缀改名替换；
    - 不批量复制 browser_profiles（上千个浏览器缓存/IndexedDB 文件）：豆包会话每次启动由 accounts.json
      中的 Cookie 自动注入恢复，无需复制缓存，避免启动瞬间海量小文件写入触发杀软行为模型误报；
    - 单文件异常只记入 warnings，绝不阻断程序启动。
    """
    legacy = Path(legacy_dir) if legacy_dir is not None else (_default_base_dir() / LEGACY_APP_NAME)
    target = Path(target_dir) if target_dir is not None else (_default_base_dir() / APP_NAME)
    stats = {"ran": False, "skipped": "", "source": str(legacy), "target": str(target), "files": 0, "dirs": 0, "warnings": []}
    try:
        if legacy.resolve() == target.resolve():
            stats["skipped"] = "same_dir"
            return stats
    except OSError:
        pass
    marker = target / MIGRATION_MARKER
    if marker.is_file():
        stats["skipped"] = "already_migrated"
        return stats
    if not legacy.is_dir():
        stats["skipped"] = "no_legacy_dir"
        return stats
    # 仅以真实用户数据文件判断是否有内容（浏览器缓存目录本身不算有效迁移载荷）
    has_payload = any((legacy / n).is_file() for n in ("accounts.json", "settings.json", "history.db"))
    if not has_payload:
        stats["skipped"] = "legacy_no_payload"
        return stats

    target.mkdir(parents=True, exist_ok=True)
    stats["ran"] = True

    for f in sorted(legacy.iterdir(), key=lambda p: p.name.lower()):
        try:
            if not f.is_file():
                continue
            name = f.name
            low = name.lower()
            if name.startswith(".migrated") or low.endswith((".migrating", ".tmp")):
                continue
            if not (low.endswith(".json") or low.endswith(".db") or low.endswith(".db-wal") or low.endswith(".db-shm")):
                continue
            _copy_file_if_absent(f, target / name, stats)
        except Exception as e:
            stats["warnings"].append(f"{name}: {type(e).__name__}: {e}")

    try:
        payload = {
            "app_version": APP_VERSION,
            "migrated_at": int(time.time()),
            "source_dir": str(legacy),
            "files_copied": stats["files"],
            "warnings": stats["warnings"][:20],
        }
        marker.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        stats["warnings"].append(f"marker: {type(e).__name__}: {e}")
    return stats


def _maybe_migrate_legacy_default() -> None:
    global _MIGRATION_ATTEMPTED
    if _MIGRATION_ATTEMPTED:
        return
    with _MIGRATION_LOCK:
        if _MIGRATION_ATTEMPTED:
            return
        _MIGRATION_ATTEMPTED = True
        # 设置了自定义数据目录（测试/隔离环境）或显式禁用迁移时，绝不触碰真实用户目录与注册表
        if (os.environ.get("AGENTHUB_DATA") or "").strip() or (os.environ.get("SIGNINHUB_DATA") or "").strip():
            return
        if (os.environ.get("SIGNINHUB_DISABLE_MIGRATION") or "").strip() == "1":
            return
        base = _default_base_dir()
        target = base / APP_NAME
        try:
            # 外部「已初始化」标记存在：本机已经跑过 AgentHub。用户后续清空/删除 AgentHub 属于主动重置，绝不再从 SigninHub 复活数据
            ext = _read_external_init_state(base)
            if ext.get("initialized"):
                return
            # 外部标记尚未建立（例如从 .6 首次升级到 .7）：若 AgentHub 目录已存在，说明此前已运行/初始化过，同样只做标记不再导入
            if target.exists():
                mark_external_initialized(migrated=(target / MIGRATION_MARKER).is_file(), base_dir=base)
                return
            # 全新机器首次初始化：从旧 SigninHub 一次性继承账号、设置和历史库，然后在外部落「已初始化」标记
            stats = migrate_legacy_data_dir(legacy_dir=base / LEGACY_APP_NAME, target_dir=target)
            mark_external_initialized(migrated=bool(stats.get("ran")), base_dir=base)
        except Exception:
            # 即使迁移自身异常，也尽力登记外部已初始化标记，防止下次启动反复执行导入
            mark_external_initialized(migrated=False, base_dir=base)


def data_dir() -> Path:
    _maybe_migrate_legacy_default()
    custom = (os.environ.get("AGENTHUB_DATA") or os.environ.get("SIGNINHUB_DATA") or "").strip()
    if custom:
        p = Path(custom)
    else:
        p = _default_base_dir() / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    for sub in ("browser_profiles", "login_profiles", "logs"):
        (p / sub).mkdir(parents=True, exist_ok=True)
    return p


def static_dir() -> Path:
    # PyInstaller onefile 解压目录
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "static"
        if p.is_dir():
            return p
    return Path(__file__).resolve().parent / "static"


DEFAULT_SETTINGS = {
    "auto_signin": False,
    "daily_time": "08:30",
    "catchup_on_start": True,
    "close_to_tray": True,
    "notify_toast": True,
    "proxy": "",
    "parallel": 3,
    "doubao_show_browser": False,
    "theme": "dark",
    "card_layout": "A",
    "auto_start": False,
}


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> dict:
    with _LOCK:
        doc = dict(DEFAULT_SETTINGS)
        fp = settings_path()
        if fp.is_file():
            try:
                raw = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k in DEFAULT_SETTINGS:
                        if k in raw:
                            doc[k] = raw[k]
            except Exception:
                pass
        # 规范化类型与范围
        doc["auto_signin"] = bool(doc["auto_signin"])
        t = str(doc.get("daily_time") or "08:30")
        parts = t.split(":")
        try:
            hh = max(0, min(23, int(parts[0])))
            mm = max(0, min(59, int(parts[1])))
            doc["daily_time"] = f"{hh:02d}:{mm:02d}"
        except Exception:
            doc["daily_time"] = "08:30"
        doc["catchup_on_start"] = bool(doc["catchup_on_start"])
        doc["close_to_tray"] = bool(doc["close_to_tray"])
        doc["notify_toast"] = bool(doc["notify_toast"])
        doc["doubao_show_browser"] = bool(doc["doubao_show_browser"])
        doc["proxy"] = str(doc.get("proxy") or "").strip()
        try:
            doc["parallel"] = max(1, min(5, int(doc["parallel"])))
        except Exception:
            doc["parallel"] = 3
        doc["theme"] = "light" if doc.get("theme") == "light" else "dark"
        doc["card_layout"] = doc.get("card_layout") if doc.get("card_layout") in VALID_CARD_LAYOUTS else "A"
        doc["auto_start"] = bool(doc.get("auto_start"))
        return doc


def save_settings(patch: dict) -> dict:
    with _LOCK:
        merged = load_settings()
        if isinstance(patch, dict):
            for k in DEFAULT_SETTINGS:
                if k in patch:
                    merged[k] = (patch[k] if patch[k] in VALID_CARD_LAYOUTS else "A") if k == "card_layout" else patch[k]
        fp = settings_path()
        tmp = fp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(fp)
        return load_settings()


def state_file_path() -> Path:
    return data_dir() / "state.json"


def load_runtime_state() -> dict:
    fp = state_file_path()
    if fp.is_file():
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def save_runtime_state(patch: dict) -> dict:
    with _LOCK:
        cur = load_runtime_state()
        cur.update(patch or {})
        tmp = state_file_path().with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(state_file_path())
        return cur
