# -*- coding: utf-8 -*-
"""
MILONEG VISUALS — центр управления игровыми настройками
F7 — сбросить цвета, F8 — показать/скрыть окно, F9 — показать/скрыть прицел,
F11 — вернуть исходное разрешение, F10 — выход.
"""

APP_VERSION = "2.0"
import ctypes
import base64
import hashlib
import secrets
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import tempfile
import threading
import traceback
from datetime import datetime
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None

IS_WIN = os.name == "nt"

# Пути пользователя определяются динамически. Никаких привязок к имени учётной
# записи, диску C: или каталогу, из которого запущен EXE/скрипт.
def _user_known_folder(env_name, suffix):
    value = os.environ.get(env_name)
    if value and os.path.isdir(value):
        return Path(value)
    return Path.home() / suffix

USER_HOME_PATH = Path.home()
APPDATA_PATH = _user_known_folder("APPDATA", Path("AppData") / "Roaming")
LOCAL_APPDATA_PATH = _user_known_folder("LOCALAPPDATA", Path("AppData") / "Local")
PROGRAM_DATA_DIR = LOCAL_APPDATA_PATH / "MILONEG VISUALS"
try:
    PROGRAM_DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    # Roaming AppData обычно доступен; если профиль перенаправлен/ограничен,
    # используем домашний каталог пользователя, а не каталог установки.
    PROGRAM_DATA_DIR = USER_HOME_PATH / ".miloneg_visuals"
    PROGRAM_DATA_DIR.mkdir(parents=True, exist_ok=True)

APPDATA = str(APPDATA_PATH)
ORIGINAL_BACKUP_DIR = str(APPDATA_PATH / "miloneg")
ORIGINAL_BACKUP_PATH = str(Path(ORIGINAL_BACKUP_DIR) / "backup.json")
USER_HOME = str(USER_HOME_PATH)
ROB_DIR = str(LOCAL_APPDATA_PATH.parent / "LocalLow" / "Kefir" / "ROB RUN" / "settings")
ROB_LEGACY_DIR = str(USER_HOME_PATH / "RobRunBooster_backup")

# --- Встроенный модуль безопасного резервирования и полного отката ---
"""MILONEG VISUALS — безопасная единая резервная копия и откат настроек Windows.

Снимок создаётся один раз, непосредственно перед первым изменением через приложение.
Повторные вызовы не перезаписывают исходные значения.
"""
import os, sys, json, base64, shutil, tempfile, subprocess, re
from pathlib import Path

IS_WIN = os.name == "nt"

REGISTRY_TARGETS = {
    r"Control Panel\Mouse": ["MouseSpeed", "MouseThreshold1", "MouseThreshold2", "MouseSensitivity"],
    r"Control Panel\Keyboard": ["KeyboardDelay", "KeyboardSpeed"],
    r"Control Panel\Accessibility\StickyKeys": ["Flags"],
    r"Control Panel\Accessibility\Keyboard Response": ["Flags", "AutoRepeatDelay", "AutoRepeatRate", "DelayBeforeAcceptance", "BounceTime"],
    r"Control Panel\Accessibility\ToggleKeys": ["Flags"],
    r"Software\Microsoft\GameBar": ["AutoGameModeEnabled", "AllowAutoGameMode"],
    r"System\GameConfigStore": ["GameDVR_Enabled"],
    r"SOFTWARE\Policies\Microsoft\Windows\GameDVR": ["AllowGameDVR"],
    r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers": ["HwSchMode"],
    r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile": ["SystemResponsiveness", "NetworkThrottlingIndex"],
    r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Games": ["GPU Priority", "Priority", "Scheduling Category", "SFIO Priority"],
    r"SOFTWARE\Policies\Microsoft\Windows\DataCollection": ["AllowTelemetry"],
    r"SYSTEM\CurrentControlSet\Control\Session Manager\Power": ["HiberbootEnabled"],
    r"Software\Valve\Steam": ["EnableGameOverlay"],
    r"Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications": ["GlobalUserDisabled"],
    r"Software\Microsoft\Windows\CurrentVersion\Search": ["BackgroundAppGlobalToggle"],
    r"Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo": ["Enabled"],
    r"Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager": ["SubscribedContent-338389Enabled", "SystemPaneSuggestionsEnabled"],
}
SERVICES = ["DiagTrack", "dmwappushservice", "MapsBroker", "Fax", "RetailDemo", "RemoteRegistry", "WMPNetworkSvc"]


def _json_value(value):
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, list):
        return [_json_value(x) for x in value]
    return value


def _from_json_value(value):
    if isinstance(value, dict) and set(value) == {"__bytes__"}:
        return bytes.fromhex(value["__bytes__"])
    return value


def _read_registry():
    if not IS_WIN:
        return []
    import winreg
    result = []
    roots = [("HKCU", winreg.HKEY_CURRENT_USER), ("HKLM", winreg.HKEY_LOCAL_MACHINE)]
    for hive_name, hive in roots:
        for subkey, names in REGISTRY_TARGETS.items():
            # User profile settings live in HKCU; system settings in HKLM.
            if subkey.startswith(("SYSTEM\\", "SOFTWARE\\")):
                if hive_name != "HKLM":
                    continue
            elif hive_name != "HKCU":
                continue
            for name in names:
                item = {"hive": hive_name, "key": subkey, "name": name, "exists": False}
                try:
                    with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                        value, kind = winreg.QueryValueEx(key, name)
                        item.update(exists=True, value=_json_value(value), type=int(kind))
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    item["read_error"] = str(exc)
                result.append(item)
    # TCP interface tweaks are created dynamically; capture their original presence too.
    try:
        path = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as root:
            i = 0
            while True:
                try:
                    iface = winreg.EnumKey(root, i); i += 1
                except OSError:
                    break
                sub = path + "\\" + iface
                for name in ("TcpAckFrequency", "TCPNoDelay"):
                    item = {"hive":"HKLM", "key":sub, "name":name, "exists":False}
                    try:
                        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0, winreg.KEY_READ) as key:
                            value, kind = winreg.QueryValueEx(key, name)
                            item.update(exists=True, value=_json_value(value), type=int(kind))
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        item["read_error"] = str(exc)
                    result.append(item)
    except OSError:
        pass
    # USB controller interrupt-affinity values: capture both existing and absent values.
    try:
        ps = "Get-CimInstance Win32_USBController -ErrorAction SilentlyContinue | Where-Object {$_.PNPDeviceID} | Select-Object -ExpandProperty PNPDeviceID | ConvertTo-Json -Compress"
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, errors="replace", creationflags=0x08000000, timeout=15)
        ids = json.loads(p.stdout) if p.stdout.strip() else []
        if isinstance(ids, str): ids = [ids]
        for instance_id in ids:
            if not re.fullmatch(r"[A-Za-z0-9_&\\.#{}-]{3,300}", str(instance_id)): continue
            sub = "SYSTEM\\CurrentControlSet\\Enum\\" + str(instance_id) + "\\Device Parameters\\Interrupt Management\\Affinity Policy"
            for name in ("DevicePolicy", "AssignmentSetOverride"):
                item={"hive":"HKLM","key":sub,"name":name,"exists":False}
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0, winreg.KEY_READ) as key:
                        value, kind=winreg.QueryValueEx(key,name); item.update(exists=True,value=_json_value(value),type=int(kind))
                except FileNotFoundError: pass
                except OSError as exc: item["read_error"]=str(exc)
                result.append(item)
    except Exception:
        pass
    # Audio enhancement settings are stored per active render endpoint.
    try:
        base=r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ) as root:
            count=winreg.QueryInfoKey(root)[0]
            for i in range(count):
                guid=winreg.EnumKey(root,i); sub=base+"\\"+guid+"\\FxProperties"
                for name in ("{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5", "{fc52a749-4be9-4510-896e-966ba6525980},3"):
                    item={"hive":"HKLM","key":sub,"name":name,"exists":False}
                    try:
                        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,sub,0,winreg.KEY_READ) as key:
                            value,kind=winreg.QueryValueEx(key,name); item.update(exists=True,value=_json_value(value),type=int(kind))
                    except FileNotFoundError: pass
                    except OSError as exc: item["read_error"]=str(exc)
                    result.append(item)
    except Exception:
        pass
    return result


def _read_spi():
    if not IS_WIN:
        return {}
    import ctypes
    u = ctypes.windll.user32
    mouse = (ctypes.c_int * 3)()
    speed = ctypes.c_int()
    delay = ctypes.c_int()
    key_speed = ctypes.c_int()
    data = {}
    try:
        data["mouse"] = bool(u.SystemParametersInfoW(3, 0, ctypes.byref(mouse), 0)) and list(mouse)
        data["mouse_speed"] = bool(u.SystemParametersInfoW(0x70, 0, ctypes.byref(speed), 0)) and speed.value
        data["keyboard_delay"] = bool(u.SystemParametersInfoW(0x16, 0, ctypes.byref(delay), 0)) and delay.value
        data["keyboard_speed"] = bool(u.SystemParametersInfoW(0x0A, 0, ctypes.byref(key_speed), 0)) and key_speed.value
    except Exception as exc:
        data["error"] = str(exc)
    return data


def _read_gamma():
    if not IS_WIN:
        return None
    import ctypes
    ramp = (ctypes.c_ushort * 768)()
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    u.GetDC.restype = ctypes.c_void_p
    u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g.GetDeviceGammaRamp.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g.GetDeviceGammaRamp.restype = ctypes.c_int
    hdc = u.GetDC(None)
    if not hdc:
        return None
    try:
        if g.GetDeviceGammaRamp(hdc, ctypes.byref(ramp)):
            return list(ramp)
    finally:
        u.ReleaseDC(None, hdc)
    return None


def _read_resolution():
    if not IS_WIN:
        return None
    import ctypes
    class DEVMODE(ctypes.Structure):
        _fields_ = [("dmDeviceName", ctypes.c_wchar*32), ("dmSpecVersion",ctypes.c_ushort), ("dmDriverVersion",ctypes.c_ushort), ("dmSize",ctypes.c_ushort), ("dmDriverExtra",ctypes.c_ushort), ("dmFields",ctypes.c_ulong), ("dmPositionX",ctypes.c_long), ("dmPositionY",ctypes.c_long), ("dmDisplayOrientation",ctypes.c_ulong), ("dmDisplayFixedOutput",ctypes.c_ulong), ("dmColor",ctypes.c_short), ("dmDuplex",ctypes.c_short), ("dmYResolution",ctypes.c_short), ("dmTTOption",ctypes.c_short), ("dmCollate",ctypes.c_short), ("dmFormName",ctypes.c_wchar*32), ("dmLogPixels",ctypes.c_ushort), ("dmBitsPerPel",ctypes.c_ulong), ("dmPelsWidth",ctypes.c_ulong), ("dmPelsHeight",ctypes.c_ulong), ("dmDisplayFlags",ctypes.c_ulong), ("dmDisplayFrequency",ctypes.c_ulong), ("dmICMMethod",ctypes.c_ulong), ("dmICMIntent",ctypes.c_ulong), ("dmMediaType",ctypes.c_ulong), ("dmDitherType",ctypes.c_ulong), ("dmReserved1",ctypes.c_ulong), ("dmReserved2",ctypes.c_ulong), ("dmPanningWidth",ctypes.c_ulong), ("dmPanningHeight",ctypes.c_ulong)]
    dm = DEVMODE(); dm.dmSize = ctypes.sizeof(dm)
    if ctypes.windll.user32.EnumDisplaySettingsW(None, 0xFFFFFFFF, ctypes.byref(dm)):
        return {"width":int(dm.dmPelsWidth), "height":int(dm.dmPelsHeight), "bpp":int(dm.dmBitsPerPel), "hz":int(dm.dmDisplayFrequency)}
    return None


def _read_power_and_services():
    if not IS_WIN:
        return {}, []
    flags = 0x08000000
    try:
        p = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, errors="replace", creationflags=flags)
        m = re.search(r"([0-9a-fA-F-]{36})", p.stdout or "")
        scheme = m.group(1) if m else None
    except Exception:
        scheme = None
    power = {"active_scheme": scheme}
    # Export the complete active plan, not just its GUID: PCIe/CPU subsettings can be changed.
    if scheme:
        tmp_pow = None
        try:
            fd, tmp_pow = tempfile.mkstemp(prefix="miloneg_power_", suffix=".pow")
            os.close(fd)
            os.unlink(tmp_pow)
            exported = subprocess.run(["powercfg", "/export", tmp_pow, scheme], capture_output=True, text=True, errors="replace", creationflags=flags, timeout=30)
            if exported.returncode == 0 and os.path.isfile(tmp_pow):
                with open(tmp_pow, "rb") as pf: power["export_base64"] = base64.b64encode(pf.read()).decode("ascii")
        except Exception as exc:
            power["export_error"] = str(exc)
        finally:
            try:
                if tmp_pow and os.path.exists(tmp_pow): os.remove(tmp_pow)
            except OSError: pass
    services = []
    ps = "$names=@(" + ",".join("'"+x+"'" for x in SERVICES) + "); $out=@(); foreach($n in $names){$s=Get-CimInstance Win32_Service -Filter (\"Name='\"+$n+\"'\") -ErrorAction SilentlyContinue; if($s){$out += [pscustomobject]@{Name=$s.Name;StartMode=$s.StartMode;State=$s.State}}}; ConvertTo-Json -InputObject $out -Compress"
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, errors="replace", creationflags=flags, timeout=20)
        services = json.loads(p.stdout) if p.stdout.strip() else []
        if isinstance(services, dict): services = [services]
    except Exception:
        services = []
    return power, services


def _read_robrun():
    files = []
    try:
        for path in sorted(Path(ROB_DIR).glob("settings_steam_*.dat")):
            raw = path.read_bytes()
            files.append({"name":path.name, "data":base64.b64encode(raw).decode("ascii")})
    except Exception:
        pass
    return files



def _merge_legacy_baselines(snapshot):
    """Use older first-run backups as the true baseline for categories they contain."""
    imports = []
    reg = {(x.get("hive"), x.get("key"), x.get("name")): x for x in snapshot.get("registry", [])}
    # Previous PC optimizer backup: registry values, power scheme and service states.
    old_pc = os.path.join(str(LOCAL_APPDATA_PATH), "MILONEG VISUALS", "pc_optimization_backup.json")
    if os.path.isfile(old_pc):
        try:
            with open(old_pc, "r", encoding="utf-8-sig") as f: legacy = json.load(f)
            for v in legacy.get("Values", []):
                m = re.match(r"^HK(CU|LM):\\(.*)$", str(v.get("Path", "")), re.I)
                if not m: continue
                hive = "HK" + m.group(1).upper(); key = m.group(2).replace("/", "\\"); name = str(v.get("Name", ""))
                kind_names = {"String":1,"ExpandString":2,"Binary":3,"DWord":4,"MultiString":7,"QWord":11}
                item = {"hive":hive,"key":key,"name":name,"exists":bool(v.get("Present"))}
                if item["exists"]:
                    value=v.get("Value")
                    if str(v.get("Kind"))=="Binary" and isinstance(value,list): value={"__bytes__":bytes(value).hex()}
                    item.update(value=_json_value(value), type=kind_names.get(str(v.get("Kind")),1))
                reg[(hive,key,name)] = item
            if legacy.get("ActiveScheme"):
                m = re.search(r"([0-9a-fA-F-]{36})", str(legacy["ActiveScheme"]))
                if m:
                    snapshot.setdefault("power", {})["active_scheme"] = m.group(1)
                    # Legacy backups kept only the scheme GUID; do not overwrite that baseline with a fresh export.
                    snapshot.setdefault("power", {}).pop("export_base64", None)
            if legacy.get("Services"):
                by_name={x.get("Name"):x for x in snapshot.get("services", [])}
                for svc in legacy["Services"]:
                    if svc.get("Name"): by_name[svc["Name"]] = svc
                snapshot["services"] = list(by_name.values())
            imports.append("старая копия оптимизации ПК (реестр, службы и схема питания)")
        except Exception as exc:
            snapshot.setdefault("notes", []).append("Старую копию оптимизации ПК не удалось прочитать: " + str(exc))
    # Previous input-lag backup: exact HKCU values, including values that were absent.
    old_input_candidates = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "input_lag_backup.json"), os.path.join(str(PROGRAM_DATA_DIR), "input_lag_backup.json")]
    old_input = next((x for x in old_input_candidates if os.path.isfile(x)), old_input_candidates[0])
    if os.path.isfile(old_input):
        try:
            with open(old_input, "r", encoding="utf-8") as f: legacy = json.load(f)
            for key, values in legacy.items():
                for name, saved in values.items():
                    item={"hive":"HKCU","key":key,"name":name,"exists":bool(saved.get("exists"))}
                    if item["exists"]: item.update(value=_json_value(saved.get("value")),type=int(saved.get("type",1)))
                    reg[("HKCU",key,name)] = item
            imports.append("старая копия мыши и клавиатуры")
        except Exception as exc:
            snapshot.setdefault("notes", []).append("Старую копию мыши/клавиатуры не удалось прочитать: " + str(exc))
    snapshot["registry"] = list(reg.values())
    # Earlier device-optimization release stored USB affinity values in a separate JSON file.
    old_usb_candidates = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "usb_affinity_backup.json"), os.path.join(str(PROGRAM_DATA_DIR), "usb_affinity_backup.json")]
    old_usb = next((x for x in old_usb_candidates if os.path.isfile(x)), old_usb_candidates[0])
    if os.path.isfile(old_usb):
        try:
            with open(old_usb, "r", encoding="utf-8") as f: legacy_usb = json.load(f)
            for instance_id, saved in legacy_usb.items():
                key = str(saved.get("key", ""))
                if not key.startswith("SYSTEM\\CurrentControlSet\\Enum\\"): continue
                for name in ("DevicePolicy", "AssignmentSetOverride"):
                    value = saved.get(name, {"exists":False})
                    item={"hive":"HKLM","key":key,"name":name,"exists":bool(value.get("exists"))}
                    if item["exists"]: item.update(value=_json_value(value.get("value")),type=int(value.get("type",4)))
                    reg[("HKLM",key,name)] = item
            snapshot["registry"] = list(reg.values())
            imports.append("старая копия USB affinity")
        except Exception as exc:
            snapshot.setdefault("notes", []).append("Старую копию USB affinity не удалось прочитать: " + str(exc))
    # ROB RUN old backup contains complete settings files and takes precedence over current config.
    if os.path.isdir(ROB_LEGACY_DIR):
        try:
            legacy_files=[]
            for path in sorted(Path(ROB_LEGACY_DIR).glob("settings_steam_*.dat")):
                legacy_files.append({"name":path.name,"data":base64.b64encode(path.read_bytes()).decode("ascii")})
            if legacy_files:
                snapshot["robrun"] = legacy_files
                imports.append("старая копия конфига ROB RUN")
        except Exception as exc:
            snapshot.setdefault("notes", []).append("Старую копию ROB RUN не удалось прочитать: " + str(exc))
    snapshot["legacy_imports"] = imports
    if imports:
        snapshot.setdefault("notes", []).append("При создании backup.json использованы старые резервные копии: " + "; ".join(imports) + ". В них нет цветов экрана и некоторых других параметров, если старая версия их не сохраняла.")
    return snapshot

def capture_before_change():
    """Создать единственный исходный снимок до первого изменения через приложение."""
    if not IS_WIN:
        return False, "Единый откат доступен только в Windows."
    if os.path.exists(ORIGINAL_BACKUP_PATH):
        try:
            with open(ORIGINAL_BACKUP_PATH, "r", encoding="utf-8-sig") as f:
                existing = json.load(f)
            if isinstance(existing, dict) and existing.get("format") == 1:
                return True, "Исходная резервная копия уже существует и не перезаписывается."
            # Keep an unknown-format file intact; do not silently replace a user's backup.
            return False, "backup.json имеет неизвестный формат. Файл сохранён без изменений: " + ORIGINAL_BACKUP_PATH
        except Exception as exc:
            # A truncated/invalid file must not disable every optimization forever.
            # Preserve it under a unique diagnostic name, then create a fresh baseline.
            stamp = __import__("datetime").datetime.now().strftime("%Y%m%d_%H%M%S")
            damaged = ORIGINAL_BACKUP_PATH + ".unreadable_" + stamp
            try:
                os.replace(ORIGINAL_BACKUP_PATH, damaged)
            except Exception as move_exc:
                return False, ("backup.json не читается и его нельзя безопасно переместить; "
                               "изменения отменены. Ошибка чтения: " + str(exc) +
                               "; ошибка сохранения копии: " + str(move_exc))
    try:
        import winreg  # noqa: F401
        # Read each subsystem independently. An unavailable optional API (gamma,
        # display mode, PowerShell/CIM, etc.) must not disable unrelated optimizations.
        notes = [
            "Временные файлы, удалённые оптимизацией, восстановить нельзя.",
            "Цветовая матрица Magnification API не имеет публичного getter: фильтр MILONEG сбрасывается к нейтральному; стороннюю нестандартную матрицу нельзя восстановить точно.",
            "Снимок гамма-таблицы не включает сторонние ICC-профили и калибровочные файлы монитора."
        ]
        def read_part(label, func, fallback):
            try:
                return func()
            except Exception as read_exc:
                notes.append("Не удалось прочитать " + label + ": " + str(read_exc))
                return fallback

        registry = read_part("часть параметров реестра", _read_registry, [])
        spi = read_part("системные параметры мыши/клавиатуры", _read_spi, {})
        gamma = read_part("гамма-таблицу экрана", _read_gamma, None)
        resolution = read_part("текущий режим экрана", _read_resolution, None)
        power, services = read_part("схему питания и службы", _read_power_and_services, ({}, []))
        robrun = read_part("конфигурацию ROB RUN", _read_robrun, [])
        snapshot = {
            "format": 1,
            "created": __import__("datetime").datetime.now().astimezone().isoformat(),
            "registry": registry,
            "spi": spi,
            "gamma_ramp": gamma,
            "resolution": resolution,
            "power": power,
            "services": services,
            "robrun": robrun,
            "notes": notes
        }
        snapshot = _merge_legacy_baselines(snapshot)
        os.makedirs(ORIGINAL_BACKUP_DIR, exist_ok=True)
        # The temporary file MUST live beside backup.json. The legacy ROB RUN
        # module reuses BACKUP_DIR for another folder, so never use that name here.
        fd, tmp = tempfile.mkstemp(prefix="backup_", suffix=".tmp", dir=ORIGINAL_BACKUP_DIR)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)
                f.flush(); os.fsync(f.fileno())
            # Exclusive create semantics: never replace an existing first snapshot.
            try:
                os.link(tmp, ORIGINAL_BACKUP_PATH)
                os.unlink(tmp)
            except FileExistsError:
                os.unlink(tmp)
            except OSError:
                if not os.path.exists(ORIGINAL_BACKUP_PATH):
                    os.replace(tmp, ORIGINAL_BACKUP_PATH)
                else:
                    os.unlink(tmp)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        warning_count = sum(1 for n in snapshot.get("notes", []) if n.startswith("Не удалось прочитать"))
        message = "Исходная резервная копия сохранена: " + ORIGINAL_BACKUP_PATH
        if warning_count:
            message += f" (предупреждений чтения: {warning_count}; подробности записаны в backup.json)"
        return True, message
    except Exception as exc:
        return False, "Не удалось сохранить исходные параметры; изменение отменено: " + str(exc)


def _restore_registry(items, report):
    import winreg
    roots = {"HKCU":winreg.HKEY_CURRENT_USER, "HKLM":winreg.HKEY_LOCAL_MACHINE}
    for item in items:
        if item.get("read_error"):
            report.append("Не прочитано: " + item["key"] + "\\" + item["name"] + " — " + item["read_error"])
            continue
        try:
            root = roots[item["hive"]]; sub = item["key"]; name = item["name"]
            if item.get("exists"):
                with winreg.CreateKeyEx(root, sub, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.SetValueEx(key, name, 0, int(item["type"]), _from_json_value(item["value"]))
            else:
                try:
                    with winreg.OpenKey(root, sub, 0, winreg.KEY_SET_VALUE) as key:
                        try: winreg.DeleteValue(key, name)
                        except FileNotFoundError: pass
                except FileNotFoundError:
                    pass
            report.append("Реестр: восстановлено " + sub + "\\" + name)
        except PermissionError:
            report.append("Нет прав администратора: " + item["key"] + "\\" + item["name"])
        except Exception as exc:
            report.append("Не удалось вернуть " + item["key"] + "\\" + item["name"] + ": " + str(exc))


def _restore_spi(data, report):
    if not IS_WIN: return
    import ctypes
    u = ctypes.windll.user32
    flags = 0x01 | 0x02
    try:
        if isinstance(data.get("mouse"), list):
            a = (ctypes.c_int*3)(*data["mouse"]); u.SystemParametersInfoW(0x0004,0,ctypes.byref(a),flags)
        if isinstance(data.get("mouse_speed"), int):
            v=ctypes.c_int(data["mouse_speed"]); u.SystemParametersInfoW(0x0071,0,ctypes.byref(v),flags)
        if isinstance(data.get("keyboard_delay"), int):
            v=ctypes.c_int(data["keyboard_delay"]); u.SystemParametersInfoW(0x0017,0,ctypes.byref(v),flags)
        if isinstance(data.get("keyboard_speed"), int):
            v=ctypes.c_int(data["keyboard_speed"]); u.SystemParametersInfoW(0x000B,0,ctypes.byref(v),flags)
        report.append("Мышь и клавиатура: параметры SystemParametersInfo восстановлены")
    except Exception as exc: report.append("Мышь/клавиатура: " + str(exc))


def restore_everything():
    """Восстановить сохранённое. Возвращает список результатов, не скрывая частичные ошибки."""
    if not IS_WIN:
        return ["Откат доступен только в Windows."]
    if not os.path.isfile(ORIGINAL_BACKUP_PATH):
        return _restore_legacy_only()
    report = []
    try:
        with open(ORIGINAL_BACKUP_PATH, "r", encoding="utf-8") as f: state = json.load(f)
    except Exception as exc:
        return ["Не удалось прочитать backup.json: " + str(exc)]
    if state.get("format") != 1:
        return ["Формат backup.json неизвестен; файл не изменён."]
    try:
        _restore_registry(state.get("registry", []), report)
    except Exception as exc: report.append("Реестр: ошибка восстановления — " + str(exc))
    _restore_spi(state.get("spi", {}), report)
    if state.get("gamma_ramp"):
        try:
            import ctypes
            ramp = (ctypes.c_ushort*768)(*state["gamma_ramp"])
            u,g=ctypes.windll.user32,ctypes.windll.gdi32; u.GetDC.restype=ctypes.c_void_p; h=u.GetDC(None)
            ok=bool(g.SetDeviceGammaRamp(h,ctypes.byref(ramp))); u.ReleaseDC(None,h)
            report.append("Цвета экрана (гамма): " + ("восстановлены" if ok else "драйвер не принял исходную гамму"))
        except Exception as exc: report.append("Цвета экрана: " + str(exc))
    # Restore the exact previous Magnification matrix if this process captured it.
    # If no original matrix was available, use the neutral identity only when MILONEG
    # had actually changed the effect; otherwise leave a third-party filter untouched.
    try:
        mag_obj = globals().get("mag")
        if mag_obj is not None and getattr(mag_obj, "changed", False):
            ok = bool(mag_obj.reset(uninitialize=True))
            report.append("Цветовой фильтр MILONEG: " + ("исходное состояние восстановлено" if ok else "не удалось восстановить"))
        else:
            report.append("Цветовой фильтр Magnification: MILONEG не оставил активных изменений; внешнее состояние не тронуто.")
    except Exception as exc:
        report.append("Цветовой фильтр MILONEG: " + str(exc))
    mode = state.get("resolution")
    if mode:
        try:
            import ctypes
            class DM(ctypes.Structure):
                _fields_=[("dmDeviceName",ctypes.c_wchar*32),("dmSpecVersion",ctypes.c_ushort),("dmDriverVersion",ctypes.c_ushort),("dmSize",ctypes.c_ushort),("dmDriverExtra",ctypes.c_ushort),("dmFields",ctypes.c_ulong),("dmPositionX",ctypes.c_long),("dmPositionY",ctypes.c_long),("dmDisplayOrientation",ctypes.c_ulong),("dmDisplayFixedOutput",ctypes.c_ulong),("dmColor",ctypes.c_short),("dmDuplex",ctypes.c_short),("dmYResolution",ctypes.c_short),("dmTTOption",ctypes.c_short),("dmCollate",ctypes.c_short),("dmFormName",ctypes.c_wchar*32),("dmLogPixels",ctypes.c_ushort),("dmBitsPerPel",ctypes.c_ulong),("dmPelsWidth",ctypes.c_ulong),("dmPelsHeight",ctypes.c_ulong),("dmDisplayFlags",ctypes.c_ulong),("dmDisplayFrequency",ctypes.c_ulong),("dmICMMethod",ctypes.c_ulong),("dmICMIntent",ctypes.c_ulong),("dmMediaType",ctypes.c_ulong),("dmDitherType",ctypes.c_ulong),("dmReserved1",ctypes.c_ulong),("dmReserved2",ctypes.c_ulong),("dmPanningWidth",ctypes.c_ulong),("dmPanningHeight",ctypes.c_ulong)]
            dm=DM(); dm.dmSize=ctypes.sizeof(dm); u=ctypes.windll.user32
            if u.EnumDisplaySettingsW(None,0xFFFFFFFF,ctypes.byref(dm)):
                dm.dmPelsWidth=mode["width"]; dm.dmPelsHeight=mode["height"]; dm.dmDisplayFrequency=mode["hz"]; dm.dmBitsPerPel=mode["bpp"]; dm.dmFields=0x80000|0x100000|0x400000|0x40000
                result=u.ChangeDisplaySettingsExW(None,ctypes.byref(dm),None,0x01,None)
                report.append("Разрешение/герцовка: " + ("восстановлены" if result==0 else "драйвер отказал, код " + str(result)))
        except Exception as exc: report.append("Разрешение: " + str(exc))
    if state.get("power", {}).get("export_error"):
        report.append("Не удалось экспортировать полные параметры схемы питания при создании копии: " + str(state["power"]["export_error"]))
    scheme = state.get("power", {}).get("active_scheme")
    if scheme:
        try:
            imported = None
            encoded = state.get("power", {}).get("export_base64")
            if encoded:
                fd, temp_pow = tempfile.mkstemp(prefix="miloneg_restore_power_", suffix=".pow")
                try:
                    with os.fdopen(fd, "wb") as pf: pf.write(base64.b64decode(encoded, validate=True))
                    imported = subprocess.run(["powercfg", "/import", temp_pow, scheme], capture_output=True, text=True, errors="replace", creationflags=0x08000000, timeout=45)
                finally:
                    try: os.remove(temp_pow)
                    except OSError: pass
            p=subprocess.run(["powercfg","/setactive",scheme],capture_output=True,text=True,creationflags=0x08000000,timeout=30)
            ok = p.returncode == 0 and (imported is None or imported.returncode == 0)
            report.append("Схема питания и её параметры: " + ("восстановлены" if ok else "частично/не удалось применить"))
            if imported is not None and imported.returncode != 0:
                report.append("Импорт параметров схемы питания: " + (imported.stderr or imported.stdout or "ошибка powercfg /import")[-500:])
        except Exception as exc: report.append("Схема питания: " + str(exc))
    for svc in state.get("services", []):
        try:
            mode={"Auto":"auto","Manual":"demand","Disabled":"disabled"}.get(svc.get("StartMode"),"demand")
            p=subprocess.run(["sc.exe","config",svc["Name"],"start=",mode],capture_output=True,creationflags=0x08000000)
            if svc.get("State")=="Running": subprocess.run(["sc.exe","start",svc["Name"]],capture_output=True,creationflags=0x08000000)
            elif svc.get("State")=="Stopped": subprocess.run(["sc.exe","stop",svc["Name"]],capture_output=True,creationflags=0x08000000)
            report.append("Служба " + svc["Name"] + ": " + ("восстановлена" if p.returncode==0 else "ошибка/нужны права администратора"))
        except Exception as exc: report.append("Служба " + svc.get("Name","?") + ": " + str(exc))
    restored = 0
    for item in state.get("robrun", []):
        try:
            target=os.path.join(ROB_DIR,item["name"]); os.makedirs(ROB_DIR,exist_ok=True)
            raw=base64.b64decode(item["data"],validate=True)
            fd,tmp=tempfile.mkstemp(prefix="rob_",suffix=".tmp",dir=ROB_DIR)
            with os.fdopen(fd,"wb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,target); restored += 1
        except Exception as exc: report.append("ROB RUN " + item.get("name","config") + ": " + str(exc))
    if restored: report.append(f"ROB RUN: восстановлено файлов настроек — {restored}")
    report.extend(state.get("notes", []))
    # Existing backups from older app versions are reported, not silently claimed as complete.
    legacy = []
    if os.path.isdir(ROB_LEGACY_DIR): legacy.append("найдены старые копии ROB RUN")
    old_pc=os.path.join(str(LOCAL_APPDATA_PATH), "MILONEG VISUALS", "pc_optimization_backup.json")
    if os.path.isfile(old_pc): legacy.append("найдена старая копия оптимизации ПК (реестр/службы/питание)")
    old_input=os.path.join(os.path.dirname(os.path.abspath(__file__)),"input_lag_backup.json")
    if os.path.isfile(old_input): legacy.append("найдена старая копия мыши/клавиатуры")
    if legacy:
        report.append("Старые резервные копии: " + "; ".join(legacy) + ". Они не гарантируют возврат цветов экрана, герцовки, всех служб и параметров, которые не сохранялись прежней версией.")
    report.append("Невозможно вернуть удалённые временные файлы и кэш: они не входили в резервную копию.")
    report.append("Если отдельные пункты требуют прав администратора — перезапусти приложение от имени администратора и повтори откат.")
    return report


def _restore_legacy_only():
    """Best-effort restore from files written by previous MILONEG VISUALS releases."""
    report = []
    # ROB RUN: old booster saved full settings_steam_*.dat files before first preset.
    if os.path.isdir(ROB_LEGACY_DIR):
        try:
            os.makedirs(ROB_DIR, exist_ok=True)
            count = 0
            for src in Path(ROB_LEGACY_DIR).glob("settings_steam_*.dat"):
                shutil.copy2(str(src), os.path.join(ROB_DIR, src.name)); count += 1
            report.append(f"Старая копия ROB RUN: восстановлено файлов — {count}." if count else "Старая папка ROB RUN найдена, но файлов настроек в ней нет.")
        except Exception as exc: report.append("Старая копия ROB RUN: " + str(exc))
    # Input-lag profile legacy backup (the old app stored it beside its source file).
    old_input = next((x for x in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "input_lag_backup.json"), os.path.join(str(PROGRAM_DATA_DIR), "input_lag_backup.json")) if os.path.isfile(x)), os.path.join(os.path.dirname(os.path.abspath(__file__)), "input_lag_backup.json"))
    if os.path.isfile(old_input):
        try:
            import winreg
            with open(old_input, "r", encoding="utf-8") as f: data = json.load(f)
            for subkey, values in data.items():
                for name, saved in values.items():
                    try:
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as key:
                            if saved.get("exists"):
                                winreg.SetValueEx(key, name, 0, int(saved["type"]), saved["value"])
                            else:
                                try: winreg.DeleteValue(key, name)
                                except FileNotFoundError: pass
                    except Exception as exc: report.append(f"Старая копия мыши/клавиатуры: {name} — {exc}")
            try:
                import ctypes
                for section in ("Control Panel\\Mouse", "Control Panel\\Keyboard", "Accessibility"):
                    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, section, 0x0002, 3000, None)
            except Exception: pass
            report.append("Старая копия мыши/клавиатуры: значения реестра обработаны.")
        except Exception as exc: report.append("Старая копия мыши/клавиатуры: " + str(exc))
    # PC optimizer legacy backup contains registry values, service states and active power scheme.
    old_pc = os.path.join(str(LOCAL_APPDATA_PATH), "MILONEG VISUALS", "pc_optimization_backup.json")
    if os.path.isfile(old_pc):
        try:
            import winreg
            roots = {"HKCU":winreg.HKEY_CURRENT_USER,"HKLM":winreg.HKEY_LOCAL_MACHINE}
            with open(old_pc, "r", encoding="utf-8-sig") as f: state = json.load(f)
            for v in state.get("Values", []):
                try:
                    m = re.match(r"^HK(CU|LM):\\(.*)$", str(v.get("Path", "")), re.I)
                    if not m: continue
                    hive = roots["HK"+m.group(1).upper()]; keypath=m.group(2).replace("/","\\"); name=str(v.get("Name", ""))
                    if v.get("Present"):
                        kind_name=str(v.get("Kind") or "String")
                        kinds={"String":winreg.REG_SZ,"ExpandString":winreg.REG_EXPAND_SZ,"DWord":winreg.REG_DWORD,"QWord":winreg.REG_QWORD,"Binary":winreg.REG_BINARY,"MultiString":winreg.REG_MULTI_SZ}
                        value=v.get("Value")
                        if kind_name=="Binary" and isinstance(value,list): value=bytes(value)
                        with winreg.CreateKeyEx(hive,keypath,0,winreg.KEY_SET_VALUE) as key: winreg.SetValueEx(key,name,0,kinds.get(kind_name,winreg.REG_SZ),value)
                    else:
                        try:
                            with winreg.OpenKey(hive,keypath,0,winreg.KEY_SET_VALUE) as key: winreg.DeleteValue(key,name)
                        except FileNotFoundError: pass
                except PermissionError: report.append("Старая оптимизация ПК: для части HKLM-ключей нужны права администратора.")
                except Exception as exc: report.append("Старая оптимизация ПК: " + str(exc))
            active = state.get("ActiveScheme", "")
            m = re.search(r"([0-9a-fA-F-]{36})", str(active))
            if m:
                p=subprocess.run(["powercfg","/setactive",m.group(1)],capture_output=True,creationflags=0x08000000)
                report.append("Старая схема питания: " + ("восстановлена" if p.returncode==0 else "не удалось восстановить"))
            for svc in state.get("Services", []):
                try:
                    mode={"Auto":"auto","Manual":"demand","Disabled":"disabled"}.get(svc.get("StartMode"),"demand")
                    p=subprocess.run(["sc.exe","config",svc["Name"],"start=",mode],capture_output=True,creationflags=0x08000000)
                    if svc.get("State")=="Running": subprocess.run(["sc.exe","start",svc["Name"]],capture_output=True,creationflags=0x08000000)
                    report.append("Старая служба " + svc["Name"] + ": " + ("обработана" if p.returncode==0 else "ошибка/нужны права администратора"))
                except Exception as exc: report.append("Старая служба: " + str(exc))
            report.append("Старая копия оптимизации ПК применена. В ней нет цветов экрана, герцовки и параметров, которые старая версия не сохраняла.")
        except Exception as exc: report.append("Старая копия оптимизации ПК: " + str(exc))
    if not report:
        report.append("Старые резервные копии не найдены. Настройки, изменённые до этой версии, восстановить автоматически не из чего.")
    report.append("Старые копии неполные: не гарантируют возврат цветов экрана, разрешения/герцовки, всех служб и других несохранённых параметров.")
    report.append("Удалённые временные файлы и кэш восстановить нельзя.")
    return report

# --- Конец встроенного модуля отката ---


def _require_original_backup():
    """Refuse a system change if the one-time baseline could not be saved."""
    if not IS_WIN:
        return True, ""
    ok, message = capture_before_change()
    return bool(ok), str(message)

def _install_qt():
    """Install PySide6 into the exact interpreter running this file and restart once."""
    import tkinter as tk
    from tkinter import messagebox
    import site

    log_path = os.path.join(str(PROGRAM_DATA_DIR), "miloneg_startup_error.txt")
    attempted = os.environ.get("MILONEG_QT_INSTALL_ATTEMPTED") == "1"

    if attempted:
        details = "После установки PySide6 приложение всё ещё не может импортировать библиотеку.\n"
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                details += "\nПоследний журнал запуска:\n" + f.read()[-5000:]
        except Exception:
            pass
        try:
            root = tk.Tk(); root.withdraw()
            messagebox.showerror("MILONEG VISUALS — ошибка запуска", details)
            root.destroy()
        except Exception:
            pass
        return False

    root = tk.Tk()
    root.withdraw()
    try:
        if not messagebox.askyesno(
            "MILONEG VISUALS",
            "Для работы интерфейса нужна библиотека PySide6.\nУстановить её сейчас?"
        ):
            return False

        flags = 0x08000000 if os.name == "nt" else 0
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "PySide6"]
        install = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                                 creationflags=flags, timeout=600)
        check = subprocess.run(
            [sys.executable, "-c", "import sys, PySide6; print(sys.executable); print(PySide6.__file__); print(PySide6.__version__)"],
            capture_output=True, text=True, errors="replace", creationflags=flags, timeout=60)

        log = (
            "Python: " + sys.executable + "\n"
            "Python version: " + sys.version + "\n"
            "Install exit code: " + str(install.returncode) + "\n"
            "--- pip stdout ---\n" + (install.stdout or "") + "\n"
            "--- pip stderr ---\n" + (install.stderr or "") + "\n"
            "Import check exit code: " + str(check.returncode) + "\n"
            "--- import stdout ---\n" + (check.stdout or "") + "\n"
            "--- import stderr ---\n" + (check.stderr or "") + "\n"
        )
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(log)

        if install.returncode != 0 or check.returncode != 0:
            messagebox.showerror(
                "Не удалось установить PySide6",
                "Установка или проверка завершилась ошибкой.\n"
                "Подробности сохранены в miloneg_startup_error.txt рядом с программой.\n\n"
                + (install.stderr or check.stderr or install.stdout or "Нет подробностей")[-2500:]
            )
            return False

        # Mark this attempt so a failed restart can never create an endless prompt loop.
        os.environ["MILONEG_QT_INSTALL_ATTEMPTED"] = "1"
        root.destroy()
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])
        return True
    except Exception as exc:
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write("\nInstaller exception: " + repr(exc) + "\n")
            messagebox.showerror(
                "Ошибка запуска MILONEG VISUALS",
                f"Не удалось установить или запустить PySide6: {exc}\n"
                "Подробности: miloneg_startup_error.txt"
            )
        except Exception:
            pass
        return False
    finally:
        try:
            root.destroy()
        except Exception:
            pass


try:
    from PySide6.QtCore import (Qt, QEvent, QRectF, QPointF, QTimer, Signal, QObject,
                                QVariantAnimation, QEasingCurve, QPropertyAnimation,
                                QRunnable, QThreadPool, QUrl)
    from PySide6.QtGui import (QPainter, QColor, QPen, QBrush, QFont, QLinearGradient,
                               QRadialGradient, QPolygonF, QPainterPath, QFontMetricsF,
                               QGuiApplication, QAction, QDesktopServices, QPixmap, QIcon)
    from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                                   QGridLayout, QLabel, QLineEdit, QAbstractButton,
                                   QStackedWidget, QGraphicsOpacityEffect, QGraphicsDropShadowEffect, QColorDialog,
                                   QSizePolicy, QMessageBox, QMenu, QPushButton, QScrollArea,
                                   QFrame, QDialog, QTextBrowser, QComboBox, QFileDialog, QInputDialog, QSlider, QCheckBox, QSpinBox)
except Exception as qt_error:
    # PySide6 уже установлен: не запускаем повторную установку по кругу.
    _qt_error_text = traceback.format_exc()
    _qt_log = os.path.join(str(PROGRAM_DATA_DIR), "miloneg_startup_error.txt")
    try:
        with open(_qt_log, "w", encoding="utf-8") as _f:
            _f.write("Ошибка импорта модулей Qt:\n" + _qt_error_text)
    except Exception:
        pass
    try:
        import tkinter as _tk
        from tkinter import messagebox as _mb
        _r = _tk.Tk(); _r.withdraw()
        _mb.showerror("MILONEG VISUALS — ошибка запуска", "PySide6 установлен, но один из модулей Qt не загрузился.\n\n" + str(qt_error) + "\n\nПодробности сохранены в miloneg_startup_error.txt рядом с программой.")
        _r.destroy()
    except Exception:
        pass
    sys.exit(1)

APP_DIR = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
RESOURCE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
APP_DATA_DIR = str(PROGRAM_DATA_DIR)

# ---------- MILONEG licensing (signed offline keys) ----------
LICENSE_STATE_PATH = os.path.join(APP_DATA_DIR, "license_state.bin")
LICENSE_USED_PATH = os.path.join(APP_DATA_DIR, "license_used.bin")
LICENSE_EXPIRED_FLAG_PATH = os.path.join(APP_DATA_DIR, "license_expired_pending.json")
LICENSE_PUBLIC_N = 27815568536375420901562711819739100429335890694030213167315889252105250539303936101456455315679861432934638909690703918847411794632232870145585219025216489946459395523379599045212326434093069284927617542435088119341761209457494084945184088991835039195515447138638673441506570058244122745285862472656364283677415608999412602579983284182407117205554460391575295451444750430904966384047006123537525659015193954854237603686027007458511569765678119206601037174638541637849849412127550657118445606100909933350341567086034172135864083384159089565089277433540870579640611630327086269380455411688182871673806118057950539460607
LICENSE_PUBLIC_E = 65537
LICENSE_FREE_PAGES = {0, 1, 2, 10}  # Главная, Прицелы, Графика, ВВОД КЛЮЧА
LICENSE_PREMIUM_PAGES = {3, 4, 5, 6, 7, 8, 9}
LICENSE_FEATURES = ["home", "rob_run", "pc_opt", "resolution", "other", "devices", "bios", "audio"]
_LICENSE_SHA256_DER = bytes.fromhex("3031300d060960864801650304020105000420")


def _license_expiry_text(timestamp):
    """Show seconds for short licenses/test keys; minutes for long subscriptions."""
    remaining = int(timestamp) - int(time.time())
    fmt = "%d.%m.%Y %H:%M:%S" if remaining <= 86400 else "%d.%m.%Y %H:%M"
    return datetime.fromtimestamp(int(timestamp)).strftime(fmt)


def _license_b64decode(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Некорректная кодировка ключа.")
    return base64.urlsafe_b64decode(value + "=" * ((4 - len(value) % 4) % 4))


def _license_verify_signature(payload_bytes, signature):
    key_size = (LICENSE_PUBLIC_N.bit_length() + 7) // 8
    if len(signature) != key_size:
        return False
    sig_int = int.from_bytes(signature, "big")
    if sig_int >= LICENSE_PUBLIC_N:
        return False
    decoded = pow(sig_int, LICENSE_PUBLIC_E, LICENSE_PUBLIC_N).to_bytes(key_size, "big")
    digest_info = _LICENSE_SHA256_DER + hashlib.sha256(payload_bytes).digest()
    padding_len = key_size - len(digest_info) - 3
    if padding_len < 8:
        return False
    expected = b"\x00\x01" + (b"\xff" * padding_len) + b"\x00" + digest_info
    return decoded == expected


def _license_device_code():
    """Return a privacy-preserving device code derived from Windows MachineGuid."""
    raw = ""
    if IS_WIN and winreg is not None:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Cryptography", 0,
                                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as key:
                raw, _kind = winreg.QueryValueEx(key, "MachineGuid")
        except Exception as exc:
            raise RuntimeError("Не удалось прочитать ID устройства Windows (MachineGuid): " + str(exc))
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeError("Не удалось определить ID этого ПК. Запусти приложение в обычной Windows-сессии.")
    return hashlib.sha256(("MILONEG-VISUALS-DEVICE-V2|" + raw.strip().upper()).encode("utf-8")).hexdigest()[:20].upper()


def validate_license_key(code, now=None):
    # Keys are often copied from chat/email with line breaks or zero-width characters.
    code = str(code or "").replace("\ufeff", "").replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    code = re.sub(r"\s+", "", code)
    if len(code) > 4096:
        raise ValueError("Ключ слишком длинный.")
    parts = code.split(".")
    if len(parts) != 3 or parts[0] != "MVK1":
        raise ValueError("Неверный формат. Ожидается ключ MVK1.")
    payload_bytes = _license_b64decode(parts[1])
    signature = _license_b64decode(parts[2])
    if len(payload_bytes) > 2048:
        raise ValueError("Данные ключа превышают допустимый размер.")
    if not _license_verify_signature(payload_bytes, signature):
        raise ValueError("Подпись ключа недействительна. Проверьте код.")
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        raise ValueError("Не удалось прочитать данные ключа.")
    if not isinstance(payload, dict) or payload.get("v") != 2:
        raise ValueError("Ключ старого формата или неподдерживаемой версии. Создай новый ключ с привязкой к ID устройства.")
    license_device = payload.get("device")
    if not isinstance(license_device, str) or not re.fullmatch(r"[A-F0-9]{20}", license_device):
        raise ValueError("В ключе отсутствует корректная привязка к устройству.")
    current_device = _license_device_code()
    if not secrets.compare_digest(license_device, current_device):
        raise ValueError("Этот ключ выпущен для другого компьютера. Скопируй ID своего ПК и запроси новый ключ.")
    license_id = payload.get("id")
    issued = payload.get("issued")
    expires = payload.get("expires")
    features = payload.get("features")
    if not isinstance(license_id, str) or not re.fullmatch(r"[A-F0-9]{8}", license_id):
        raise ValueError("Некорректный ID лицензии.")
    if isinstance(issued, bool) or not isinstance(issued, int) or isinstance(expires, bool) or not isinstance(expires, int):
        raise ValueError("Некорректные даты лицензии.")
    if expires <= issued or expires - issued > 3650 * 86400:
        raise ValueError("Срок лицензии указан некорректно.")
    if not isinstance(features, list) or set(features) != set(LICENSE_FEATURES) or len(features) != len(LICENSE_FEATURES):
        raise ValueError("Ключ не содержит полный набор разрешённых функций.")
    now = int(time.time()) if now is None else int(now)
    if issued > now + 300:
        raise ValueError("Дата выпуска ключа находится в будущем. Проверьте часы Windows.")
    if now >= expires:
        raise ValueError("Срок действия ключа истёк.")
    return payload


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _license_dpapi(data, protect=True):
    if not IS_WIN:
        return data
    from ctypes import wintypes
    crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    blob_ptr = ctypes.POINTER(_DATA_BLOB)
    crypt32.CryptProtectData.argtypes = [blob_ptr, wintypes.LPCWSTR, blob_ptr, ctypes.c_void_p,
                                         ctypes.c_void_p, wintypes.DWORD, blob_ptr]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [blob_ptr, ctypes.POINTER(wintypes.LPWSTR), blob_ptr,
                                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob_ptr]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(data)
    in_blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    description = wintypes.LPWSTR()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    ctypes.set_last_error(0)
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(in_blob), "MILONEG VISUALS license", None, None, None, flags, ctypes.byref(out_blob))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), ctypes.byref(description), None, None, None, flags, ctypes.byref(out_blob))
    if not ok:
        raise OSError(f"Windows DPAPI error: {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
        if description:
            kernel32.LocalFree(ctypes.cast(description, ctypes.c_void_p))


def _license_save_state(code, last_seen):
    os.makedirs(APP_DATA_DIR, exist_ok=True)
    data = json.dumps({"code": code, "last_seen": int(last_seen)}, separators=(",", ":")).encode("utf-8")
    if IS_WIN:
        blob = b"MVL1" + _license_dpapi(data, True)
    else:
        blob = b"MVL0" + data
    temp = LICENSE_STATE_PATH + ".tmp"
    with open(temp, "wb") as f:
        f.write(blob)
    os.replace(temp, LICENSE_STATE_PATH)


def _license_load_state():
    with open(LICENSE_STATE_PATH, "rb") as f:
        blob = f.read(16384)
    if blob.startswith(b"MVL1"):
        data = _license_dpapi(blob[4:], False)
    elif blob.startswith(b"MVL0"):
        data = blob[4:]
    else:
        raise ValueError("Файл состояния лицензии повреждён.")
    value = json.loads(data.decode("utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("code"), str) or not isinstance(value.get("last_seen"), int):
        raise ValueError("Состояние лицензии имеет неверный формат.")
    return value


def _license_used_ids():
    """Read consumed license IDs from DPAPI-protected file and HKCU registry."""
    used = set()
    if os.path.isfile(LICENSE_USED_PATH):
        try:
            with open(LICENSE_USED_PATH, "rb") as f:
                blob = f.read(65536)
            if blob.startswith(b"MVU1"):
                raw = _license_dpapi(blob[4:], False)
            elif blob.startswith(b"MVU0"):
                raw = blob[4:]
            else:
                raise ValueError("Реестр использованных лицензий повреждён.")
            value = json.loads(raw.decode("utf-8"))
            if isinstance(value, list):
                used.update(x for x in value if isinstance(x, str) and re.fullmatch(r"[A-F0-9]{8}", x))
        except Exception:
            # Registry mirror below remains an independent recovery source.
            pass
    if IS_WIN and winreg is not None:
        try:
            path = r"Software\MILONEG\VISUALS\LicenseUsed"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as key:
                index = 0
                while True:
                    try:
                        name, value, _kind = winreg.EnumValue(key, index)
                        index += 1
                        if value == 1 and re.fullmatch(r"[A-F0-9]{8}", name):
                            used.add(name)
                    except OSError:
                        break
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return used


def _license_mark_used(license_id):
    license_id = str(license_id).upper()
    if not re.fullmatch(r"[A-F0-9]{8}", license_id):
        raise ValueError("Некорректный ID лицензии.")
    used = _license_used_ids()
    if license_id in used:
        raise ValueError("Этот ключ уже был активирован один раз и повторно использовать его нельзя.")
    used.add(license_id)
    os.makedirs(APP_DATA_DIR, exist_ok=True)
    raw = json.dumps(sorted(used), separators=(",", ":")).encode("utf-8")
    blob = (b"MVU1" + _license_dpapi(raw, True)) if IS_WIN else (b"MVU0" + raw)
    temp = LICENSE_USED_PATH + ".tmp"
    with open(temp, "wb") as f:
        f.write(blob)
    os.replace(temp, LICENSE_USED_PATH)
    if IS_WIN and winreg is not None:
        # HKCU is a secondary recovery mirror. A policy-restricted registry must
        # not burn a key after the protected one-use file has already been saved.
        try:
            path = r"Software\MILONEG\VISUALS\LicenseUsed"
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, license_id, 0, winreg.REG_DWORD, 1)
        except OSError:
            pass


def _license_write_expired_flag(reason):
    os.makedirs(APP_DATA_DIR, exist_ok=True)
    payload = {"detected_at": int(time.time()), "reason": str(reason)[:500]}
    temp = LICENSE_EXPIRED_FLAG_PATH + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, LICENSE_EXPIRED_FLAG_PATH)


def _license_is_expiry_error(message):
    value = str(message or "").casefold().replace("ё", "е")
    return "срок действия ключа истек" in value


class LicenseManager:
    def __init__(self):
        self.payload = None
        self.code = ""
        self.status = "Бесплатная версия · доступны Главная, Графика и Прицелы"
        self.last_checked = 0
        self.expiration_pending = os.path.isfile(LICENSE_EXPIRED_FLAG_PATH)
        self.expiration_reason = "Срок действия ключа истёк." if self.expiration_pending else ""
        self.refresh()

    @property
    def active(self):
        return self.payload is not None

    def clear(self, reason="Лицензия не активна."):
        self.payload = None
        self.code = ""
        self.status = reason
        try:
            os.remove(LICENSE_STATE_PATH)
        except OSError:
            pass

    def _mark_expired(self, reason):
        self.expiration_pending = True
        self.expiration_reason = str(reason or "Срок действия ключа истёк.")
        try:
            _license_write_expired_flag(self.expiration_reason)
        except Exception as exc:
            self.status = self.expiration_reason + " Не удалось записать маркер отката: " + str(exc)

    def acknowledge_expiration(self):
        try:
            os.remove(LICENSE_EXPIRED_FLAG_PATH)
        except OSError:
            pass
        self.expiration_pending = False
        self.expiration_reason = ""

    def refresh(self):
        if not os.path.isfile(LICENSE_STATE_PATH):
            self.payload = None
            if not self.expiration_pending:
                self.status = "Бесплатная версия · доступны Главная, Графика и Прицелы"
            return False
        try:
            saved = _license_load_state()
            now = int(time.time())
            if now < int(saved["last_seen"]) - 120:
                self.clear("Обнаружен перевод системных часов назад. Введите действующий ключ повторно.")
                return False
            payload = validate_license_key(saved["code"], now)
            self.payload = payload
            self.code = saved["code"]
            _license_save_state(self.code, max(now, int(saved["last_seen"])))
            self.status = "Лицензия активна до " + _license_expiry_text(payload["expires"])
            self.last_checked = now
            return True
        except ValueError as exc:
            message = str(exc)
            if _license_is_expiry_error(message):
                self._mark_expired(message)
            self.clear(message)
        except Exception as exc:
            self.clear("Не удалось проверить сохранённую лицензию: " + str(exc))
        return False

    def activate(self, code):
        if self.expiration_pending:
            raise ValueError("Сначала завершится автоматическое восстановление после истечения предыдущей лицензии. Повтори активацию через несколько секунд.")
        payload = validate_license_key(code)
        if payload["id"] in _license_used_ids():
            raise ValueError("Этот ключ уже использован. Один ключ можно активировать только один раз на привязанном ПК.")
        now = int(time.time())
        normalized_code = re.sub(r"\s+", "", str(code or ""))
        # Save the current license, then durably consume the key. If the one-use
        # ledger cannot be saved, remove the state so activation is not reported.
        _license_save_state(normalized_code, now)
        try:
            _license_mark_used(payload["id"])
        except Exception:
            try:
                os.remove(LICENSE_STATE_PATH)
            except OSError:
                pass
            raise
        self.payload = payload
        self.code = normalized_code
        self.status = "Лицензия активна до " + _license_expiry_text(payload["expires"])
        self.last_checked = now
        return payload

    def check_periodic(self):
        if not self.active:
            return False
        now = int(time.time())
        if now < self.last_checked - 120:
            self.clear("Обнаружен перевод системных часов назад. Требуется повторная активация.")
            return False
        try:
            payload = validate_license_key(self.code, now)
        except Exception as exc:
            message = str(exc)
            if _license_is_expiry_error(message):
                self._mark_expired(message)
            self.clear(message)
            return False
        if now - self.last_checked >= 60:
            try:
                _license_save_state(self.code, now)
                self.last_checked = now
            except Exception:
                pass
        self.payload = payload
        self.status = "Лицензия активна до " + _license_expiry_text(payload["expires"])
        return True

    def page_allowed(self, index):
        return index in LICENSE_FREE_PAGES or self.active


# One-time, non-destructive migration from older builds that stored user data
# beside the .pyw/EXE (which may now be read-only or moved to another folder).
for _state_name in ("crosshair_config.json", "other_tools_config.json", "rob_run_affinity_backup.json", "bios_checklist_progress.json", "input_lag_backup.json", "usb_affinity_backup.json"):
    _old_state = os.path.join(APP_DIR, _state_name)
    _new_state = os.path.join(APP_DATA_DIR, _state_name)
    try:
        if os.path.isfile(_old_state) and not os.path.exists(_new_state):
            shutil.copy2(_old_state, _new_state)
    except OSError:
        pass
CONFIG = os.path.join(APP_DATA_DIR, "crosshair_config.json")

# ---------- палитра ----------
BG = "#090909"
SURF = "#111111"
SURF2 = "#191919"
SURF3 = "#242424"
LINE = "#353535"
TEXT = "#EAEAEA"
MUTED = "#A0A0A0"
ACCENT = "#E5E5E5"
ACCENT2 = "#FFFFFF"
HEAD = "#FFFFFF"
TRACK = "#454545"
OKC = "#C8C8C8"
ACTIVE_THEME = "Monochrome"
CUSTOM_THEME_COLOR = None


def _mix_hex(a, b, amount):
    ca, cb = QColor(a), QColor(b)
    return QColor(*(round(ca.red() * (1-amount) + cb.red() * amount),
                    round(ca.green() * (1-amount) + cb.green() * amount),
                    round(ca.blue() * (1-amount) + cb.blue() * amount))).name()


def _make_palette(accent=None, bg=None):
    """Unified deep-graphite palette with a restrained electric-cyan accent."""
    return {"BG":"#090909", "SURF":"#111111", "SURF2":"#191919", "SURF3":"#242424",
            "LINE":"#353535", "TEXT":"#EAEAEA", "MUTED":"#A0A0A0", "ACCENT":"#E5E5E5",
            "ACCENT2":"#FFFFFF", "HEAD":"#FFFFFF", "TRACK":"#454545", "OKC":"#C8C8C8"}


def _theme_config_read():
    try:
        with open(THEME_CONFIG, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _theme_app_stylesheet():
    return f"""
        /* Нейтральная база: ни один вложенный контейнер или текстовый виджет
           не получает собственную рамку/заливку по умолчанию. */
        QWidget {{ color: {TEXT}; background: transparent; border: none;
                 selection-background-color: {ACCENT2}; outline: none; }}
        QLabel {{ color: {TEXT}; background: transparent; border: none; padding: 0px; }}
        QFrame {{ background: transparent; border: none; }}
        QAbstractButton {{ background: transparent; border: none; }}
        /* Рамки разрешены только интерактивным кнопкам и полям ввода. */
        QPushButton {{ color: {TEXT}; background: {SURF2}; border: 1px solid {LINE};
                       border-radius: 10px; padding: 7px 14px; }}
        QPushButton:hover {{ background: {_mix_hex(SURF2, SURF3, .72)}; border-color: {_mix_hex(LINE, ACCENT2, .38)}; }}
        QPushButton:checked, QComboBox QAbstractItemView::item:selected {{ background: #D8D8D8; color: #111111; }}
        QLineEdit {{ background: {SURF2}; color: {TEXT}; border: 1px solid {LINE};
                     border-radius: 10px; padding: 8px 12px; selection-background-color: {ACCENT2}; }}
        QLineEdit:focus {{ border: 1px solid {ACCENT}; background: {SURF3}; }}
        QToolTip {{ background: {SURF2}; color: {TEXT}; border: 1px solid {LINE}; border-radius: 6px; padding: 6px 8px; }}
        QMenu {{ background: transparent; color: {TEXT}; border: none; padding: 6px; }}
        QMenu::item {{ padding: 8px 22px 8px 12px; border: none; }}
        QMenu::item:selected {{ background: {SURF3}; color: {TEXT}; border: none; }}
        QScrollBar:vertical {{ background: transparent; border: none; width: 7px; margin: 3px 1px; }}
        QScrollBar::handle:vertical {{ background: transparent; border: none; border-radius: 3px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: transparent; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; border: none; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; border: none; }}
        QMessageBox {{ background: transparent; border: none; }}
        QMessageBox QLabel {{ color: {TEXT}; background: transparent; border: none; min-width: 360px; }}
        QMessageBox QPushButton {{ background: {SURF2}; color: {TEXT}; border: 1px solid {LINE};
                                   border-radius: 8px; padding: 7px 18px; min-width: 76px; }}
        QMessageBox QPushButton:hover {{ background: {SURF3}; border-color: {_mix_hex(LINE, ACCENT2, .38)}; }}
    """


def apply_theme(theme_name="Monochrome"):
    """Apply the only supported black-and-white interface palette."""
    global BG, SURF, SURF2, SURF3, LINE, TEXT, MUTED, ACCENT, ACCENT2, HEAD, TRACK, OKC
    global ACTIVE_THEME, CUSTOM_THEME_COLOR
    palette=_make_palette()
    old={k:globals()[k] for k in ("BG","SURF","SURF2","SURF3","LINE","TEXT","MUTED","ACCENT","ACCENT2","HEAD","TRACK","OKC")}
    globals().update(palette); ACTIVE_THEME="Monochrome"; CUSTOM_THEME_COLOR=None
    app=QApplication.instance()
    if app:
        app.setStyleSheet(_theme_app_stylesheet())
        win=getattr(app,"_miloneg_window",None)
        if win:
            for widget in [win]+win.findChildren(QWidget):
                css=widget.styleSheet()
                if css:
                    for key,before in old.items():
                        css=re.sub(re.escape(before),palette[key],css,flags=re.IGNORECASE)
                    widget.setStyleSheet(css)
                widget.update()
            win.update()


COLORS = ["#55e98a", "#ff526d", "#55d9e8", "#ffe16b", "#d66bff",
          "#f4f5ff", "#ff9b4a", "#a58bff", "#f28bc7", "#70dfc2",
          "#303849", "#9aa5ba", "#80b5ff", "#7775ff", "#b8a2ff",
          "#ff7d72", "#ffc39c", "#b5e85b", "#35d0bd", "#ffffff"]

SHAPES = [
    ("Классика", "cross"), ("Точка", "dot"), ("Круг", "circle"),
    ("Круг + точка", "circle_dot"), ("Тонкий крест", "thin"),
    ("Короткий крест", "short"), ("Открытый", "open"),
    ("Углы", "corners"), ("Точка + линии", "dot_lines"),
    ("Плюс", "plus"), ("Диагональ", "diag"), ("X", "x"),
    ("Квадрат", "square"), ("Ромб", "diamond"),
    ("Малый круг", "small_circle"), ("Три линии", "three"),
    ("T-форма", "t"), ("Вертикаль", "vertical"),
    ("Горизонталь", "horizontal"), ("Мини", "mini"),
]

RESOLUTIONS = [
    (1920, 1080), (1768, 992), (1680, 1050), (1600, 900),
    (1440, 1080), (1440, 900), (1366, 768), (1360, 768),
    (1280, 1024), (1280, 960), (1280, 800), (1280, 720),
    (1176, 664), (1152, 864), (1024, 768), (800, 600),
    (720, 480), (640, 480),
]

FAMILIES = ["Segoe UI", "Inter", "Helvetica Neue", "DejaVu Sans"]
FAMILIES_DISP = ["Bahnschrift", "Segoe UI Semibold", "Segoe UI", "Inter", "DejaVu Sans"]

GFX_PRESETS = [
    ("Красиво и насыщенно", 165, 112, 104),
    ("Тёмный", 105, 118, 76),
    ("Обычный", 100, 100, 100),
    ("Яркий", 130, 104, 135),
    ("Золотая середина", 125, 106, 102),
]


def font(size, weight=QFont.Normal, disp=False):
    f = QFont()
    f.setFamilies(FAMILIES_DISP if disp else FAMILIES)
    f.setPointSizeF(size + (0.5 if disp else 0))
    if disp:
        f.setLetterSpacing(QFont.AbsoluteSpacing, 0.3)
    f.setWeight(weight)
    f.setStyleStrategy(QFont.PreferAntialias)
    f.setHintingPreference(QFont.PreferNoHinting)
    return f


def lerp(a, b, t):
    a, b = QColor(a), QColor(b)
    return QColor(int(a.red() + (b.red() - a.red()) * t),
                  int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t),
                  int(a.alpha() + (b.alpha() - a.alpha()) * t))


def alpha(c, a):
    c = QColor(c)
    c.setAlpha(a)
    return c


def _contrast_text(color):
    c = QColor(color)
    # Relative luminance approximation is sufficient for UI foreground selection.
    lum = (0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF())
    return QColor("#0A0B0D" if lum > 0.58 else "#FFFFFF")


# ---------- состояние ----------
class State(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        d = dict(confirm_res=True, gfx_sat=100, gfx_con=100, gfx_bri=100, gfx_custom=[],
                 shape=0, color=COLORS[0], size=18, thickness=2, gap=5, outline=True, visible=False,
                 damage_color="#F2F2F2", damage_size=22,
                 hud_hp_color="#FFFFFF", hud_shield_color="#6EA6E8",
                 hud_loss_color="#E75B5B", hud_gain_color="#63C98A")
        try:
            with open(CONFIG, "r", encoding="utf-8") as f:
                d.update(json.load(f))
        except Exception:
            pass
        self.confirm = bool(d["confirm_res"])
        try:
            self.custom_pattern = d.get("custom_pattern") if isinstance(d.get("custom_pattern"), list) else None
            if self.custom_pattern is not None:
                if len(self.custom_pattern) != 31 or any(not isinstance(r, str) or len(r) != 31 or set(r) - {"0", "1"} for r in self.custom_pattern):
                    self.custom_pattern = None
            self.shape = -1 if self.custom_pattern else max(0, min(int(d["shape"]), len(SHAPES) - 1))
            self.opacity = max(10, min(100, int(d.get("opacity", 100))))
            self.offset_x = max(-100, min(100, int(d.get("offset_x", 0))))
            self.offset_y = max(-100, min(100, int(d.get("offset_y", 0))))
            self.size = max(5, min(36, int(d["size"])))
            self.thickness = max(1, min(6, int(d["thickness"])))
            self.gap = max(0, min(18, int(d["gap"])))
            self.color = QColor(str(d["color"])).name() if QColor(str(d["color"])).isValid() else COLORS[0]
        except Exception:
            self.shape, self.size, self.thickness, self.gap, self.color = 0, 18, 2, 5, COLORS[0]
            self.custom_pattern = None
            self.opacity, self.offset_x, self.offset_y = 100, 0, 0
        self.outline = bool(d["outline"])
        def _valid_hud_color(value, fallback):
            try:
                color = QColor(str(value))
                return color.name() if color.isValid() else fallback
            except Exception:
                return fallback
        self.damage_color = _valid_hud_color(d.get("damage_color", "#F2F2F2"), "#F2F2F2")
        try:
            self.damage_size = max(12, min(48, int(d.get("damage_size", 22))))
        except Exception:
            self.damage_size = 22
        # HP bar defaults to pure white for ROB RUN. Migrate the previous
        # bundled pale-green default, while preserving any user-selected color.
        saved_hp_color = str(d.get("hud_hp_color", "#FFFFFF")).strip().upper()
        if saved_hp_color in ("#D9E7D7", "D9E7D7"):
            saved_hp_color = "#FFFFFF"
        self.hud_hp_color = _valid_hud_color(saved_hp_color, "#FFFFFF")
        self.hud_shield_color = _valid_hud_color(d.get("hud_shield_color", "#6EA6E8"), "#6EA6E8")
        self.hud_loss_color = _valid_hud_color(d.get("hud_loss_color", "#E75B5B"), "#E75B5B")
        self.hud_gain_color = _valid_hud_color(d.get("hud_gain_color", "#63C98A"), "#63C98A")
        # Overlay is intentionally disabled on every application launch.
        # The user can enable it explicitly with the F9 key or the UI button.
        self.visible = False
        self.gfx_sat = max(0, min(300, int(d["gfx_sat"])))
        self.gfx_con = max(0, min(300, int(d["gfx_con"])))
        self.gfx_bri = max(0, min(300, int(d["gfx_bri"])))
        self.gfx_custom = []
        for it in d.get("gfx_custom", []):
            try:
                self.gfx_custom.append([str(it[0])[:24], int(it[1]), int(it[2]), int(it[3])])
            except Exception:
                pass
        self._t = QTimer(self)
        self._t.setSingleShot(True)
        self._t.setInterval(400)
        self._t.timeout.connect(self.save)

    def touch(self, persist=True):
        self.changed.emit()
        if persist:
            self._t.start()

    def save(self):
        d = dict(confirm_res=self.confirm, gfx_sat=self.gfx_sat, gfx_con=self.gfx_con,
                 gfx_bri=self.gfx_bri, gfx_custom=self.gfx_custom, shape=self.shape,
                 color=self.color, size=self.size, thickness=self.thickness, gap=self.gap,
                 outline=self.outline, visible=self.visible, custom_pattern=self.custom_pattern,
                 opacity=self.opacity, offset_x=self.offset_x, offset_y=self.offset_y,
                 damage_color=self.damage_color, damage_size=self.damage_size,
                 hud_hp_color=self.hud_hp_color, hud_shield_color=self.hud_shield_color,
                 hud_loss_color=self.hud_loss_color, hud_gain_color=self.hud_gain_color)
        try:
            with open(CONFIG, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


# ---------- отрисовка прицела (со сглаживанием) ----------
def paint_reticle(p, cx, cy, scale, st):
    kind = SHAPES[max(0, min(len(SHAPES) - 1, st.shape))][1]
    s = st.size * scale
    t = max(1.0, st.thickness * scale)
    g = st.gap * scale
    col = QColor(st.color)
    black = QColor("#05060b")
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setOpacity(max(0.10, min(1.0, float(getattr(st, "opacity", 100)) / 100.0)))
    p.translate(cx + getattr(st, "offset_x", 0) * scale, cy + getattr(st, "offset_y", 0) * scale)
    custom = getattr(st, "custom_pattern", None)
    if custom and len(custom) == 31:
        cell = max(1.0, (st.size * 2.0 * scale) / 31.0)
        for yy, row in enumerate(custom):
            if not isinstance(row, str) or len(row) != 31:
                continue
            for xx, bit in enumerate(row):
                if bit != "1":
                    continue
                x = (xx - 15) * cell - cell * .43
                y = (yy - 15) * cell - cell * .43
                rect = QRectF(x, y, cell * .86, cell * .86)
                if st.outline:
                    p.fillRect(rect.adjusted(-max(1.0, scale), -max(1.0, scale), max(1.0, scale), max(1.0, scale)), QColor("#050505"))
                p.fillRect(rect, QColor(st.color))
        p.restore()
        return

    def pen(c, w):
        pn = QPen(c, w)
        pn.setCapStyle(Qt.RoundCap)
        pn.setJoinStyle(Qt.RoundJoin)
        return pn

    def line(x1, y1, x2, y2, c, w):
        p.setPen(pen(c, w))
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def sline(x1, y1, x2, y2):
        if st.outline:
            line(x1, y1, x2, y2, black, t + 2)
        line(x1, y1, x2, y2, col, t)

    def stroke_shape(draw):
        p.setBrush(Qt.NoBrush)
        if st.outline:
            p.setPen(pen(black, t + 2))
            draw()
        p.setPen(pen(col, t))
        draw()

    if kind in ("cross", "thin", "short", "open", "dot_lines", "plus", "three",
                "t", "vertical", "horizontal", "mini"):
        length = s
        if kind == "short":
            length *= .55
        if kind == "mini":
            length *= .35
        if kind == "thin":
            t = max(1.0, scale)
        if kind in ("cross", "thin", "short", "open", "dot_lines", "three", "t", "mini"):
            sline(-g - length, 0, -g, 0)
            sline(g, 0, g + length, 0)
            if kind != "t":
                sline(0, -g - length, 0, -g)
                sline(0, g, 0, g + length)
        if kind == "plus":
            sline(-length, 0, length, 0)
            sline(0, -length, 0, length)
        if kind == "three":
            sline(-length, -g - length, -length, -g)
        if kind == "t":
            sline(-length, -g - length, length, -g - length)
        if kind == "vertical":
            sline(0, -length, 0, length)
        if kind == "horizontal":
            sline(-length, 0, length, 0)
        if kind == "dot_lines":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRect(QRectF(-t, -t, 2 * t, 2 * t))
    elif kind == "corners":
        q = s * .55
        for sx in (-1, 1):
            for sy in (-1, 1):
                sline(sx * g, sy * g, sx * (g + q), sy * g)
                sline(sx * g, sy * g, sx * g, sy * (g + q))
    elif kind in ("circle", "circle_dot", "small_circle"):
        r = s * .65 if kind != "small_circle" else s * .35
        stroke_shape(lambda: p.drawEllipse(QPointF(0, 0), r, r))
        if kind == "circle_dot":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRect(QRectF(-t, -t, 2 * t, 2 * t))
    elif kind == "dot":
        r = max(2.0, t * 1.5)
        p.setPen(Qt.NoPen)
        if st.outline:
            p.setBrush(black)
            p.drawEllipse(QPointF(0, 0), r + 1, r + 1)
        p.setBrush(col)
        p.drawEllipse(QPointF(0, 0), r, r)
    elif kind == "x":
        sline(-s, -s, s, s)
        sline(-s, s, s, -s)
    elif kind == "diag":
        sline(-s, -s, -g, -g)
        sline(g, g, s, s)
        sline(-s, s, -g, g)
        sline(g, -g, s, -s)
    elif kind == "square":
        q = s * .65
        stroke_shape(lambda: p.drawRect(QRectF(-q, -q, 2 * q, 2 * q)))
    elif kind == "diamond":
        q = s * .8
        poly = QPolygonF([QPointF(0, -q), QPointF(q, 0), QPointF(0, q), QPointF(-q, 0)])
        stroke_shape(lambda: p.drawPolygon(poly))
    p.restore()


# ---------- виджеты ----------
class Card(QWidget):
    """Surface de contenu. Statique par défaut; interaction uniquement sur demande."""
    clicked = Signal()
    def __init__(self, parent=None, accent=False, interactive=False):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.accent = accent
        self.interactive = bool(interactive)
        self._hover = False
        self._hover_t = 0.0
        self.banner_pixmap = None
        self.banner_art = False
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(170)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._set_hover_t)
        self.setMouseTracking(self.interactive)
        self.setCursor(Qt.PointingHandCursor if self.interactive else Qt.ArrowCursor)

    def _set_hover_t(self, value):
        self._hover_t = float(value)
        self.update()

    def _animate_hover(self, value):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(float(value))
        self._hover_anim.start()

    def set_interactive(self, enabled=True):
        self.interactive = bool(enabled)
        self.setMouseTracking(self.interactive)
        self.setCursor(Qt.PointingHandCursor if self.interactive else Qt.ArrowCursor)
        if not self.interactive:
            self._hover = False
            self._animate_hover(0.0)
        self.update()

    def enterEvent(self, e):
        if self.interactive:
            self._hover = True
            self._animate_hover(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        if self.interactive:
            self._hover = False
            self._animate_hover(0.0)
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.interactive and e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        radius = 12.0
        p.setPen(Qt.NoPen)
        if self.banner_pixmap and not self.banner_pixmap.isNull():
            clip = QPainterPath(); clip.addRoundedRect(r, radius, radius)
            p.save(); p.setClipPath(clip)
            p.drawPixmap(r.toRect(), self.banner_pixmap)
            p.fillRect(r, QColor(0, 0, 0, 105))
            if self.banner_art:
                _draw_miloneg_mark(p, QRectF(r.right()-300, r.top()+12, 280, 220), 1.0, orbit=True)
                shade = QLinearGradient(r.left(), r.top()+r.height()*.38, r.left(), r.bottom())
                shade.setColorAt(0.0, QColor(0, 0, 0, 0))
                shade.setColorAt(.42, QColor(0, 0, 0, 90))
                shade.setColorAt(1.0, QColor(0, 0, 0, 235))
                p.fillRect(r, shade)
            p.restore()
        else:
            base = QColor(SURF2 if self.accent else SURF)
            if self.interactive and self._hover_t > 0.001:
                base = lerp(base, _mix_hex(base.name(), SURF3, .48), self._hover_t)
            p.setBrush(base)
            p.drawRoundedRect(r, radius, radius)
        p.setBrush(Qt.NoBrush)
        if self.interactive and self._hover_t > 0.001:
            border = QColor(ACCENT2)
            border.setAlpha(int(105 * self._hover_t))
            p.setPen(QPen(border, 1.0))
        else:
            p.setPen(QPen(QColor(LINE), 1.0))
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), radius, radius)
        # No top sheen/stripe: the card surface stays evenly matte.
        p.restore()



class Btn(QAbstractButton):
    """Скруглённая кнопка с плавным наведением и активным состоянием."""

    def __init__(self, text, kind="ghost", h=40, size=10, weight=QFont.Medium, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.kind = kind
        self.fsize = size
        self.fweight = weight
        self.dim = False
        self._h = 0.0
        self._act = 0.0
        self.setFixedHeight(h)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._ah = QVariantAnimation(self)
        self._ah.setDuration(150)
        self._ah.valueChanged.connect(self._seth)
        self._aa = QVariantAnimation(self)
        self._aa.setDuration(220)
        self._aa.setEasingCurve(QEasingCurve.OutCubic)
        self._aa.valueChanged.connect(self._seta)
        self._active = False

    def _seth(self, v):
        self._h = v
        self.update()

    def _seta(self, v):
        self._act = v
        self.update()

    def _go(self, anim, cur, to):
        anim.stop()
        anim.setStartValue(cur)
        anim.setEndValue(to)
        anim.start()

    def set_active(self, v):
        if v == self._active:
            return
        self._active = v
        if not self.isVisible():
            self._act = 1.0 if v else 0.0
            return
        self._go(self._aa, self._act, 1.0 if v else 0.0)

    def set_dim(self, v):
        self.dim = v
        self.update()

    def enterEvent(self, e):
        self._go(self._ah, self._h, 1.0)

    def leaveEvent(self, e):
        self._go(self._ah, self._h, 0.0)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        rad = min(10.0, r.height() / 2)
        if self.kind == "primary":
            # Avoid oversized pale fills: primary actions use a graphite surface and cyan edge.
            base = lerp(SURF3, _mix_hex(SURF3, ACCENT, .16), self._h)
            p.setBrush(base)
            fg = QColor(ACCENT)
            text_weight = QFont.Bold
        else:
            base = lerp(SURF2, SURF3, self._h)
            if self._act > 0:
                g = QLinearGradient(r.topLeft(), r.bottomRight())
                g.setColorAt(0, lerp(base, ACCENT2, self._act))
                g.setColorAt(1, lerp(base, ACCENT2, self._act))
                p.setBrush(QBrush(g))
            else:
                p.setBrush(base)
            fg = (_contrast_text(ACCENT2) if self._act > .15 else QColor(MUTED if self.dim else TEXT))
        p.setPen(Qt.NoPen)
        if self.isDown():
            base = lerp(base, "#080507", .20)
        p.drawRoundedRect(r, rad, rad)
        border = alpha(ACCENT, 190 if self.kind == "primary" else 125 if self._act > .15 else 78 if self._h > .1 else 36)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), rad, rad)
        p.setPen(fg)
        p.setFont(font(self.fsize, text_weight if self.kind == "primary" else self.fweight))
        p.drawText(r, Qt.AlignCenter, self.text())


class Switch(QWidget):
    toggled = Signal(bool)

    def __init__(self, label, on, parent=None):
        super().__init__(parent)
        self.label, self.on = label, on
        self._t = 1.0 if on else 0.0
        self.setFixedHeight(36)
        text_width = QFontMetricsF(font(10)).horizontalAdvance(label) if label else 0
        self.setFixedWidth(max(62, int(text_width + 62)))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self._a = QVariantAnimation(self)
        self._a.setDuration(200)
        self._a.setEasingCurve(QEasingCurve.OutCubic)
        self._a.valueChanged.connect(self._sett)

    def _sett(self, v):
        self._t = v
        self.update()

    def set_on(self, on):
        if on != self.on:
            self.on = on
            if not self.isVisible():
                self._t = 1.0 if on else 0.0
                return
            self._a.stop()
            self._a.setStartValue(self._t)
            self._a.setEndValue(1.0 if on else 0.0)
            self._a.start()

    def mouseReleaseEvent(self, e):
        if self.rect().contains(e.position().toPoint()):
            self.set_on(not self.on)
            self.toggled.emit(self.on)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        pw, ph = 42.0, 24.0
        y = (h - ph) / 2
        p.setPen(Qt.NoPen)
        # Выключенное состояние — спокойный графит; включенное — акцент темы.
        p.setBrush(lerp("#343943", ACCENT, self._t))
        p.drawRoundedRect(QRectF(4, y, pw, ph), ph / 2, ph / 2)
        kx = 4 + 12 + self._t * (pw - 24)
        p.setBrush(lerp("#737985", "#FFFFFF", self._t))
        p.drawEllipse(QPointF(kx, y + ph / 2), 9, 9)
        p.setPen(QColor(TEXT))
        p.setFont(font(10))
        p.drawText(QRectF(4 + pw + 12, 0, self.width(), h), Qt.AlignLeft | Qt.AlignVCenter, self.label)


class Slider(QWidget):
    valueChanged = Signal(int)

    def __init__(self, label, lo, hi, val, parent=None):
        super().__init__(parent)
        self.label, self.lo, self.hi, self.v = label, lo, hi, val
        self._k = 0.0
        self.drag = False
        self.setFixedHeight(54)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._a = QVariantAnimation(self)
        self._a.setDuration(150)
        self._a.valueChanged.connect(self._setk)

    def _setk(self, v):
        self._k = v
        self.update()

    def _grow(self, to):
        self._a.stop()
        self._a.setStartValue(self._k)
        self._a.setEndValue(to)
        self._a.start()

    def enterEvent(self, e):
        self._grow(1.0)

    def leaveEvent(self, e):
        if not self.drag:
            self._grow(0.0)

    def _set(self, x):
        x0, x1 = 6.0, max(7.0, float(self.width() - 6))
        f = min(1.0, max(0.0, (float(x) - x0) / max(1.0, x1 - x0)))
        v = int(round(self.lo + f * (self.hi - self.lo)))
        if v != self.v:
            self.v = v
            self.valueChanged.emit(v)
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = True
            self.grabMouse()
            self._grow(1.0)
            self._set(e.position().x())
            e.accept()

    def mouseMoveEvent(self, e):
        if self.drag:
            self._set(e.position().x())

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = False
            self.releaseMouse()
            if not self.underMouse():
                self._grow(0.0)
            e.accept()

    def setValue(self, v):
        if v != self.v:
            self.v = v
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        p.setFont(font(10))
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(4, 0, w, 22), Qt.AlignLeft | Qt.AlignVCenter, self.label)
        p.setFont(font(10, QFont.DemiBold, True))
        p.setPen(QColor(HEAD))
        p.drawText(QRectF(0, 0, w - 4, 22), Qt.AlignRight | Qt.AlignVCenter, str(self.v))
        x0, x1, y = 6.0, w - 6.0, 38.0
        f = (self.v - self.lo) / float(self.hi - self.lo)
        xk = x0 + f * (x1 - x0)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TRACK))
        p.drawRoundedRect(QRectF(x0, y - 3, x1 - x0, 6), 3, 3)
        g = QLinearGradient(x0, 0, max(x0 + 1, xk), 0)
        g.setColorAt(0, QColor(ACCENT2))
        g.setColorAt(1, QColor(ACCENT))
        p.setBrush(QBrush(g))
        p.drawRoundedRect(QRectF(x0, y - 3, max(0.0, xk - x0), 6), 3, 3)
        r = 7 + 2 * self._k
        p.setBrush(alpha(ACCENT, int(70 * self._k)))
        p.drawEllipse(QPointF(xk, y), r + 6 * self._k, r + 6 * self._k)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(xk, y), r, r)


class Swatches(QWidget):
    picked = Signal(str)

    def __init__(self, st, cols=10, d=26, gap=9, parent=None):
        super().__init__(parent)
        self.st, self.cols, self.d, self.gap = st, cols, d, gap
        rows = (len(COLORS) + cols - 1) // cols
        self.setFixedSize(cols * (d + gap) + 8, rows * (d + gap) + 8)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.hov = -1

    def _idx(self, pt):
        cx = int((pt.x() - 4) // (self.d + self.gap))
        cy = int((pt.y() - 4) // (self.d + self.gap))
        i = cy * self.cols + cx
        return i if 0 <= cx < self.cols and 0 <= i < len(COLORS) else -1

    def mouseMoveEvent(self, e):
        i = self._idx(e.position())
        if i != self.hov:
            self.hov = i
            self.update()

    def leaveEvent(self, e):
        self.hov = -1
        self.update()

    def mouseReleaseEvent(self, e):
        i = self._idx(e.position())
        if i >= 0:
            self.picked.emit(COLORS[i])

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cur = self.st.color.lower()
        for i, c in enumerate(COLORS):
            x = 4 + (i % self.cols) * (self.d + self.gap) + self.d / 2
            y = 4 + (i // self.cols) * (self.d + self.gap) + self.d / 2
            r = self.d / 2 + (2 if i == self.hov else 0)
            if c.lower() == cur:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor("#ffffff"), 2))
                p.drawEllipse(QPointF(x, y), r + 4, r + 4)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c))
            p.drawEllipse(QPointF(x, y), r, r)


class Preview(QWidget):
    """Панель предпросмотра прицела с мягким красным свечением."""

    def __init__(self, st, scale=2.0):
        super().__init__()
        self.st, self.scale = st, scale
        st.changed.connect(self.update)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        clip = QPainterPath()
        clip.addRoundedRect(r, 16, 16)
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor("#080808"))
        c = r.center()
        g = QRadialGradient(c, max(r.width(), r.height()) * .62)
        g.setColorAt(0, alpha(ACCENT, 58))
        g.setColorAt(1, alpha(ACCENT, 0))
        p.fillRect(self.rect(), QBrush(g))
        p.setBrush(Qt.NoBrush)
        for k, a in ((.30, 34), (.52, 24), (.76, 16)):
            p.setPen(QPen(alpha(HEAD, a), 1))
            rr = min(r.width(), r.height()) * k
            p.drawEllipse(c, rr, rr)
        # Тонкая координатная сетка и центральные оси.
        p.setPen(QPen(alpha(HEAD, 8), 1, Qt.DotLine))
        step = 20
        x = c.x() - step * 12
        while x <= c.x() + step * 12:
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            x += step
        y = c.y() - step * 7
        while y <= c.y() + step * 7:
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            y += step
        p.setPen(QPen(alpha(HEAD, 34), 1))
        p.drawLine(QPointF(r.left(), c.y()), QPointF(r.right(), c.y()))
        p.drawLine(QPointF(c.x(), r.top()), QPointF(c.x(), r.bottom()))
        paint_reticle(p, c.x(), c.y(), self.scale, self.st)
        p.setClipping(False)
        p.setPen(QPen(alpha("#FFFFFF", 14), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, 14, 14)


class Overlay(QWidget):
    """Прицел поверх экрана: прозрачное окно, клики проходят сквозь него."""

    def __init__(self, st):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.st = st
        self.extent = 20
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        st.changed.connect(self.relayout)
        try:
            QGuiApplication.primaryScreen().geometryChanged.connect(lambda *_: self.relayout())
        except Exception:
            pass
        self.relayout()
        if IS_WIN:
            try:
                u = ctypes.windll.user32
                hwnd = int(self.winId())
                style = u.GetWindowLongW(hwnd, -20)
                u.SetWindowLongW(hwnd, -20, style | 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000)
            except Exception:
                pass
            # раз в 2 секунды возвращаем окно поверх игры, если оно «провалилось» вниз
            self._top = QTimer(self)
            self._top.timeout.connect(self._keep_on_top)
            self._top.start(2000)

    def _keep_on_top(self):
        if self.isVisible():
            try:
                ctypes.windll.user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            except Exception:
                pass

    def relayout(self):
        st = self.st
        ex = st.size + st.gap + st.thickness + max(abs(getattr(st, "offset_x", 0)), abs(getattr(st, "offset_y", 0))) + 8
        self.extent = ex
        self.setFixedSize(ex * 2 + 1, ex * 2 + 1)
        g = QGuiApplication.primaryScreen().geometry()
        self.move(g.x() + g.width() // 2 - ex, g.y() + g.height() // 2 - ex)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        paint_reticle(p, self.extent + .5, self.extent + .5, 1, self.st)


# ---------- разрешение экрана ----------
class DEVMODE(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32), ("dmSpecVersion", ctypes.c_uint16),
        ("dmDriverVersion", ctypes.c_uint16), ("dmSize", ctypes.c_uint16),
        ("dmDriverExtra", ctypes.c_uint16), ("dmFields", ctypes.c_uint32),
        ("dmPositionX", ctypes.c_int32), ("dmPositionY", ctypes.c_int32),
        ("dmDisplayOrientation", ctypes.c_uint32), ("dmDisplayFixedOutput", ctypes.c_uint32),
        ("dmColor", ctypes.c_int16), ("dmDuplex", ctypes.c_int16),
        ("dmYResolution", ctypes.c_int16), ("dmTTOption", ctypes.c_int16),
        ("dmCollate", ctypes.c_int16), ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.c_uint16), ("dmBitsPerPel", ctypes.c_uint32),
        ("dmPelsWidth", ctypes.c_uint32), ("dmPelsHeight", ctypes.c_uint32),
        ("dmDisplayFlags", ctypes.c_uint32), ("dmDisplayFrequency", ctypes.c_uint32),
        ("dmICMMethod", ctypes.c_uint32), ("dmICMIntent", ctypes.c_uint32),
        ("dmMediaType", ctypes.c_uint32), ("dmDitherType", ctypes.c_uint32),
        ("dmReserved1", ctypes.c_uint32), ("dmReserved2", ctypes.c_uint32),
        ("dmPanningWidth", ctypes.c_uint32), ("dmPanningHeight", ctypes.c_uint32),
    ]


ENUM_CURRENT = 0xFFFFFFFF
DM_BITSPERPEL, DM_PELSWIDTH, DM_PELSHEIGHT, DM_DISPLAYFREQUENCY = 0x40000, 0x80000, 0x100000, 0x400000
CDS_UPDATEREGISTRY, CDS_TEST = 0x1, 0x2
CDS_ERRORS = {
    1: "нужна перезагрузка компьютера",
    -1: "драйвер не смог применить режим",
    -2: "драйвер NVIDIA не знает такое разрешение — создай его в панели NVIDIA",
    -3: "не удалось сохранить режим в настройках",
    -4: "неверные флаги", -5: "неверные параметры",
    -6: "конфликт нескольких мониторов",
}

if IS_WIN:
    _u = ctypes.windll.user32
    _u.EnumDisplaySettingsW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(DEVMODE)]
    _u.EnumDisplaySettingsW.restype = ctypes.c_int
    _u.ChangeDisplaySettingsExW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(DEVMODE),
                                            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    _u.ChangeDisplaySettingsExW.restype = ctypes.c_long


def get_mode(index):
    if not IS_WIN:
        return None
    dm = DEVMODE()
    dm.dmSize = ctypes.sizeof(DEVMODE)
    return dm if _u.EnumDisplaySettingsW(None, index, ctypes.byref(dm)) else None


def list_modes():
    modes, i = [], 0
    while True:
        dm = get_mode(i)
        if dm is None:
            break
        modes.append((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmBitsPerPel, dm.dmDisplayFrequency))
        i += 1
    return modes


def current_res():
    dm = get_mode(ENUM_CURRENT)
    if dm is None:
        g = QGuiApplication.primaryScreen().geometry()
        return (g.width(), g.height(), 0)
    return (dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency)


def set_resolution(w, h, prefer_freq=None):
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, "Изменение отменено: " + _backup_message

    """Ставит режим через драйвер дисплея — тот же список, что в панели NVIDIA."""
    if not IS_WIN:
        return False, "Смена разрешения работает только в Windows"
    cur = get_mode(ENUM_CURRENT)
    if cur is None:
        return False, "Не удалось прочитать текущий режим экрана"
    want = prefer_freq or cur.dmDisplayFrequency
    cands = [m for m in list_modes() if m[0] == w and m[1] == h and m[2] == cur.dmBitsPerPel]
    cands.sort(key=lambda m: (abs(m[3] - want), -m[3]))
    freqs = [m[3] for m in cands] or [want, 0]
    last = -2
    for f in freqs:
        dm = get_mode(ENUM_CURRENT)
        dm.dmPelsWidth, dm.dmPelsHeight = w, h
        dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_BITSPERPEL
        if f:
            dm.dmDisplayFrequency = f
            dm.dmFields |= DM_DISPLAYFREQUENCY
        last = _u.ChangeDisplaySettingsExW(None, ctypes.byref(dm), None, CDS_TEST, None)
        if last != 0:
            continue
        last = _u.ChangeDisplaySettingsExW(None, ctypes.byref(dm), None, CDS_UPDATEREGISTRY, None)
        if last == 0:
            now = current_res()
            return True, f"Установлено {now[0]} × {now[1]} · {now[2]} Гц"
    return False, f"Не получилось: {CDS_ERRORS.get(last, 'код ' + str(last))}"


def aspect(w, h):
    r = w / float(h)
    for name, v in (("16:9", 16 / 9.), ("16:10", 1.6), ("4:3", 4 / 3.), ("5:4", 1.25), ("3:2", 1.5)):
        if abs(r - v) < 0.015:
            return name
    return ""


class AskKeep(QWidget):
    """Окно «Оставить разрешение?» с отсчётом и автоматическим откатом."""

    def __init__(self, on_done):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.on_done = on_done
        self.left = 10
        self.done = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 28, 32, 24)
        lay.setSpacing(18)
        self.lbl = QLabel()
        self.lbl.setAlignment(Qt.AlignCenter)
        self.lbl.setFont(font(12))
        self.lbl.setStyleSheet(f"color:{TEXT};background:transparent")
        lay.addWidget(self.lbl)
        row = QHBoxLayout()
        row.setSpacing(10)
        keep = Btn("Оставить", "primary", 42, 11)
        back = Btn("Вернуть", "ghost", 42, 11)
        keep.clicked.connect(lambda: self.finish(True))
        back.clicked.connect(lambda: self.finish(False))
        row.addWidget(keep)
        row.addWidget(back)
        lay.addLayout(row)
        self._text()
        self.setFixedWidth(360)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

    def _text(self):
        self.lbl.setText(f"Оставить это разрешение?\nВернётся через {self.left} с")

    def tick(self):
        self.left -= 1
        if self.left <= 0:
            self.finish(False)
        else:
            self._text()

    def finish(self, keep):
        if self.done:
            return
        self.done = True
        self.timer.stop()
        self.close()
        self.on_done(keep)

    def closeEvent(self, e):
        if not self.done:
            self.finish(False)
        e.accept()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(SURF))
        p.setPen(QPen(QColor(ACCENT2), 1.5))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 20, 20)

    def popup(self):
        self.adjustSize()
        g = QGuiApplication.primaryScreen().geometry()
        self.move(g.x() + (g.width() - self.width()) // 2, g.y() + (g.height() - self.height()) // 2)
        self.show()


# ---------- графика: яркость / контраст / насыщенность ----------
def gfx_matrix(sat, con, bri):
    """Build MAGCOLOREFFECT using GDI+ ordering: input rows R, B, G; translation row last."""
    s = max(0.0, min(2.0, float(sat) / 100.0))
    c = max(0.0, min(2.0, float(con) / 100.0))
    b = max(0.0, min(2.0, float(bri) / 100.0))
    luminance = (0.2126, 0.0722, 0.7152)
    matrix = [[0.0] * 5 for _ in range(5)]
    for source in range(3):
        for destination in range(3):
            gray = luminance[source] * (1.0 - s)
            identity = s if source == destination else 0.0
            matrix[source][destination] = (gray + identity) * c * b
    for destination in range(3):
        matrix[4][destination] = 0.5 * (1.0 - c) * b
    matrix[3][3] = 1.0
    matrix[4][4] = 1.0
    return [value for row in matrix for value in row]


def fx_color(col, sat, con, bri):
    matrix = gfx_matrix(sat, con, bri)
    color = QColor(col)
    source = (color.redF(), color.blueF(), color.greenF())
    transformed = []
    for destination in range(3):
        value = sum(source[i] * matrix[i * 5 + destination] for i in range(3))
        value += matrix[20 + destination]
        transformed.append(max(0.0, min(1.0, value)))
    return QColor.fromRgbF(transformed[0], transformed[2], transformed[1])


class _MAGCOLOREFFECT(ctypes.Structure):
    _pack_ = 4
    _fields_ = [("transform", (ctypes.c_float * 5) * 5)]


class Mag:
    """Безопасная обёртка Magnification API с сохранением исходной матрицы."""

    def __init__(self):
        self.lib = None
        self.ok = False
        self.last_error = ""
        self.disabled = False
        self.original_effect = None
        self.changed = False

    def start(self):
        if self.ok:
            return True
        if self.disabled:
            return False
        if not IS_WIN:
            self.last_error = "Доступно только в Windows."
            return False
        try:
            self.lib = ctypes.WinDLL("Magnification.dll", use_last_error=True)
            self.lib.MagInitialize.argtypes = []
            self.lib.MagInitialize.restype = ctypes.c_int
            self.lib.MagSetFullscreenColorEffect.argtypes = [ctypes.POINTER(_MAGCOLOREFFECT)]
            self.lib.MagSetFullscreenColorEffect.restype = ctypes.c_int
            self.lib.MagGetFullscreenColorEffect.argtypes = [ctypes.POINTER(_MAGCOLOREFFECT)]
            self.lib.MagGetFullscreenColorEffect.restype = ctypes.c_int
            self.lib.MagUninitialize.argtypes = []
            self.lib.MagUninitialize.restype = ctypes.c_int

            ctypes.set_last_error(0)
            if not self.lib.MagInitialize():
                code = ctypes.get_last_error()
                self.last_error = f"Magnification API не инициализировался (код {code})."
                self.disabled = True
                return False

            self.ok = True
            original = _MAGCOLOREFFECT()
            ctypes.set_last_error(0)
            if self.lib.MagGetFullscreenColorEffect(ctypes.byref(original)):
                self.original_effect = original
            return True
        except Exception as exc:
            self.last_error = f"Magnification API недоступен: {exc}"
            self.disabled = True
            self.ok = False
            return False

    def apply(self, sat, con, bri):
        if int(sat) == 100 and int(con) == 100 and int(bri) == 100:
            return self.reset()
        _ok_backup, _backup_message = _require_original_backup()
        if not _ok_backup:
            self.last_error = "Изменение отменено: " + _backup_message
            return False
        if not self.start():
            return False
        try:
            values = gfx_matrix(sat, con, bri)
            effect = _MAGCOLOREFFECT()
            for row in range(5):
                for col in range(5):
                    value = float(values[row * 5 + col])
                    if not math.isfinite(value) or abs(value) > 8.0:
                        self.last_error = "Матрица цвета содержит недопустимое значение."
                        return False
                    effect.transform[row][col] = value

            ctypes.set_last_error(0)
            result = bool(self.lib.MagSetFullscreenColorEffect(ctypes.byref(effect)))
            if not result:
                code = ctypes.get_last_error()
                self.last_error = (
                    "Windows не поддерживает этот полноэкранный цветовой фильтр "
                    f"в текущей конфигурации (ошибка {code}). "
                    "Яркость и контраст остаются применёнными; насыщенность не изменена."
                )
                self.disabled = True
                self.reset(uninitialize=True)
                return False
            self.changed = True
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"Ошибка применения цветовой матрицы: {exc}"
            return False

    def reset(self, uninitialize=False):
        restored = True
        if self.ok and self.changed:
            try:
                target = self.original_effect or _MAGCOLOREFFECT()
                if self.original_effect is None:
                    for i in range(5):
                        target.transform[i][i] = 1.0
                ctypes.set_last_error(0)
                restored = bool(self.lib.MagSetFullscreenColorEffect(ctypes.byref(target)))
            except Exception:
                restored = False
            self.changed = False
        if uninitialize and self.ok:
            try:
                self.lib.MagUninitialize()
            except Exception:
                pass
            self.ok = False
        if not restored:
            self.last_error = "Не удалось восстановить исходный цветовой фильтр Magnification API."
        return restored

    def stop(self):
        self.reset(uninitialize=True)


mag = Mag()


class Gamma:
    """Яркость и контраст через гамма-таблицу видеокарты: действует на весь экран,
    в том числе в полноэкранной игре. Windows принимает не любые значения."""

    def _set(self, con, bri):
        if not IS_WIN:
            return False
        _ok_backup, _backup_message = _require_original_backup()
        if not _ok_backup:
            return False
        try:
            u, g = ctypes.windll.user32, ctypes.windll.gdi32
            u.GetDC.restype = ctypes.c_void_p
            u.GetDC.argtypes = [ctypes.c_void_p]
            u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            g.SetDeviceGammaRamp.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            g.SetDeviceGammaRamp.restype = ctypes.c_int
            c, b = con / 100.0, bri / 100.0
            ramp = (ctypes.c_ushort * 768)()
            for i in range(256):
                v = ((i / 255.0) * b - 0.5) * c + 0.5
                val = int(max(0.0, min(1.0, v)) * 65535)
                ramp[i] = ramp[256 + i] = ramp[512 + i] = val
            hdc = u.GetDC(None)
            ok = bool(g.SetDeviceGammaRamp(hdc, ctypes.byref(ramp)))
            u.ReleaseDC(None, hdc)
            return ok
        except Exception:
            return False

    def apply(self, con, bri):
        return self._set(con, bri)

    def reset(self):
        return self._set(100, 100)


gamma = Gamma()


class GfxPreview(QWidget):
    """Палитра «как было» и «как станет» с выбранными настройками."""
    COLS = ["#e84a5f", "#ff9b4a", "#ffe16b", "#55e98a", "#35d0bd", "#4a90d9", "#a58bff",
            "#f28bc7", "#d9a384", "#101010", "#505050", "#a0a0a0", "#f0f0f0"]

    def __init__(self, st):
        super().__init__()
        self.st = st
        st.changed.connect(self.update)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        n = len(self.COLS)
        gap = 5
        cw = (w - 132 - (n - 1) * gap) / float(n)
        for row, (title, fx) in enumerate((("Было", False), ("Стало", True))):
            y0 = row * 48
            capsule = QRectF(0, y0, w, 40)
            p.setPen(Qt.NoPen)
            p.setBrush(alpha("#FFFFFF", 7))
            p.drawRoundedRect(capsule, 12, 12)
            p.setFont(font(9.5, QFont.DemiBold, True))
            p.setPen(QColor(HEAD if fx else MUTED))
            p.drawText(QRectF(12, y0, 88, 40), Qt.AlignLeft | Qt.AlignVCenter, title)
            p.setPen(Qt.NoPen)
            for i, c in enumerate(self.COLS):
                col = fx_color(c, self.st.gfx_sat, self.st.gfx_con, self.st.gfx_bri) if fx else QColor(c)
                p.setBrush(col)
                p.drawRoundedRect(QRectF(112 + i * (cw + gap), y0 + 5, cw, 30), 9, 9)


class Dial(QWidget):
    """Круглый регулятор: тяни по кругу, колесо мыши — шаг 5, двойной клик — 100%."""
    valueChanged = Signal(int)

    def __init__(self, label, lo, hi, val):
        super().__init__()
        self.label, self.lo, self.hi, self.v = label, lo, hi, val
        self._k = 0.0
        self.drag = False
        self.setMinimumHeight(220)
        self.setMinimumWidth(150)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._a = QVariantAnimation(self)
        self._a.setDuration(160)
        self._a.valueChanged.connect(self._setk)

    def _setk(self, v):
        self._k = v
        self.update()

    def _grow(self, to):
        self._a.stop()
        self._a.setStartValue(self._k)
        self._a.setEndValue(to)
        self._a.start()

    def enterEvent(self, e):
        self._grow(1.0)

    def leaveEvent(self, e):
        if not self.drag:
            self._grow(0.0)

    def _geom(self):
        w, h = self.width(), self.height()
        d = max(76.0, min(w - 34.0, h - 78.0))
        return w / 2.0, (h - 34.0) / 2.0, d / 2.0

    def setValue(self, v):
        if v != self.v:
            self.v = v
            self.update()

    def _emit(self, v):
        v = max(self.lo, min(self.hi, int(v)))
        if abs(v - 100) <= 2 and self.lo <= 100 <= self.hi:
            v = 100
        if v != self.v:
            self.v = v
            self.valueChanged.emit(v)
        self.update()

    def _from_pos(self, pt):
        cx, cy, r = self._geom()
        ang = math.degrees(math.atan2(-(pt.y() - cy), pt.x() - cx))
        delta = (225 - ang) % 360
        if delta > 270:
            delta = 0 if delta > 315 else 270
        v = self.lo + (delta / 270.0) * (self.hi - self.lo)
        if self.drag and abs(v - self.v) > (self.hi - self.lo) * 0.6:
            v = self.hi if self.v > (self.lo + self.hi) / 2.0 else self.lo
        self._emit(round(v))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = True
            self.grabMouse()
            self._grow(1.0)
            self._from_pos(e.position())
            e.accept()

    def mouseMoveEvent(self, e):
        if self.drag:
            self._from_pos(e.position())

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = False
            self.releaseMouse()
            if not self.underMouse():
                self._grow(0.0)
            e.accept()

    def mouseDoubleClickEvent(self, e):
        self._emit(100)

    def wheelEvent(self, e):
        self._emit(self.v + (5 if e.angleDelta().y() > 0 else -5))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy, r = self._geom()
        rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        f = (self.v - self.lo) / float(self.hi - self.lo)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(alpha("#FFFFFF", 24), 10, Qt.SolidLine, Qt.RoundCap))
        # Полный фоновый трек 270° всегда остаётся видимым.
        p.drawArc(rect, 225 * 16, -270 * 16)
        inner_rect = rect.adjusted(8, 8, -8, -8)
        p.setPen(QPen(alpha(TEXT, 18), 1.0))
        p.drawArc(inner_rect, 0, 360 * 16)
        # No extra floating marker above the dial.
        if f > 0.001:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(alpha(ACCENT, int(34 + 42 * self._k)), 16, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(rect, 225 * 16, int(-270 * 16 * f))
            p.setPen(QPen(QColor(ACCENT), 10, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(rect, 225 * 16, int(-270 * 16 * f))
        ang = math.radians(225 - 270 * f)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(HEAD))
        p.drawEllipse(QPointF(cx + r * math.cos(ang), cy - r * math.sin(ang)), 7 + 2 * self._k, 7 + 2 * self._k)
        p.setPen(QColor(TEXT))
        p.setFont(font(22, QFont.Bold, True))
        p.drawText(QRectF(cx - r, cy - 40, 2 * r, 58), Qt.AlignCenter, f"{self.v}%")
        p.setPen(QColor(HEAD if self.drag else MUTED))
        p.setFont(font(11, QFont.DemiBold, True))
        p.drawText(QRectF(2, self.height() - 32, self.width() - 4, 24), Qt.AlignCenter, self.label)


class PresetTile(QAbstractButton):
    """Карточка шаблона с цветными точками «как будет выглядеть»."""
    DOTS = ["#e84a5f", "#ffe16b", "#55e98a", "#4a90d9", "#a58bff"]

    def __init__(self, name, vals, custom=False):
        super().__init__()
        self.name, self.vals, self.custom = name, vals, custom
        self._h = 0.0
        self._act = 0.0
        self._active = False
        self.setFixedHeight(86)
        self.setToolTip(f"{name}\nнасыщенность {vals[0]}% · контраст {vals[1]}% · яркость {vals[2]}%")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._ah = QVariantAnimation(self)
        self._ah.setDuration(150)
        self._ah.valueChanged.connect(self._seth)
        self._aa = QVariantAnimation(self)
        self._aa.setDuration(220)
        self._aa.setEasingCurve(QEasingCurve.OutCubic)
        self._aa.valueChanged.connect(self._seta)

    def _seth(self, v):
        self._h = v
        self.update()

    def _seta(self, v):
        self._act = v
        self.update()

    def _go(self, anim, cur, to):
        anim.stop()
        anim.setStartValue(cur)
        anim.setEndValue(to)
        anim.start()

    def set_active(self, v):
        if v == self._active:
            return
        self._active = v
        if not self.isVisible():
            self._act = 1.0 if v else 0.0
            return
        self._go(self._aa, self._act, 1.0 if v else 0.0)

    def enterEvent(self, e):
        self._go(self._ah, self._h, 1.0)

    def leaveEvent(self, e):
        self._go(self._ah, self._h, 0.0)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        base = lerp(lerp(SURF2, _mix_hex(SURF2, SURF3, .72), self._h), SURF3, self._act)
        p.setBrush(base)
        p.setPen(QPen(lerp(LINE, ACCENT2, self._act), 1 + 0.8 * self._act))
        p.drawRoundedRect(r, 15, 15)
        p.setPen(lerp(TEXT, "#ffffff", self._act))
        p.setFont(font(10, QFont.DemiBold, True))
        p.drawText(QRectF(r.left() + 14, r.top() + 14, r.width() - 24, 34),
                   Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap, self.name + ("  ★" if self.custom else ""))
        s_, c_, b_ = self.vals
        for i, c in enumerate(self.DOTS):
            p.setPen(Qt.NoPen)
            p.setBrush(fx_color(c, s_, c_, b_))
            p.drawEllipse(QPointF(r.left() + 21 + i * 19, r.bottom() - 13), 6.5, 6.5)


# ---------- оптимизация настроек ROB RUN ----------
USER_HOME = str(USER_HOME_PATH)
CONF_DIR = str(LOCAL_APPDATA_PATH.parent / "LocalLow" / "Kefir" / "ROB RUN" / "settings")
BACKUP_DIR = str(USER_HOME_PATH / "RobRunBooster_backup")

# Универсальные пресеты по актуальным ключам ROB RUN.
PRESETS = {
    "Баланс": {
        "setting_quality": "custom",
        "anti_aliasing_mode_id_setting": "fxaa",
        "render_scale_setting": 0.9,
        "cast_shadow_setting": "disabled",
        "lod_bias_setting": 0.9,
        "settings_grass": "medium",
        "grass_vibile_distance_factor_setting": "low",
        "settings_water": "low",
        "depth_of_field": False,
        "screen_space_reflections_setting": False,
        "auto_exposure_setting": False,
        "motion_blur_setting": False,
        "renderers_culling_preset_id_setting": "low",
        "anisotropic_filtering": 1,
    },
    "Макс FPS": {
        "setting_quality": "custom",
        # В реальном settings_steam_*.dat игры значение отключения — именно disabled.
        "anti_aliasing_mode_id_setting": "disabled",
        "render_scale_setting": 0.8,
        "cast_shadow_setting": "disabled",
        "lod_bias_setting": 0.8,
        "settings_grass": "low",
        "grass_vibile_distance_factor_setting": "low",
        "settings_water": "low",
        "depth_of_field": False,
        "screen_space_reflections_setting": False,
        "auto_exposure_setting": False,
        "motion_blur_setting": False,
        "renderers_culling_preset_id_setting": "low",
        "anisotropic_filtering": 0,
        "streaming_mipmaps_memory_budget_v2": 1024,
    },
}


def opt_find_files():
    """Возвращает все файлы настроек ROB RUN."""
    return sorted(glob.glob(os.path.join(CONF_DIR, "settings_steam_*.dat")))


def opt_game_running():
    if not IS_WIN:
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ROB RUN.exe"],
                             capture_output=True, text=True, creationflags=0x08000000).stdout
        return "ROB RUN.exe" in out
    except Exception:
        return False


def optimize(mode):
    if mode in (1, 2):
        _ok_backup, _backup_message = _require_original_backup()
        if not _ok_backup:
            return False, [("Изменение отменено: " + _backup_message, "error")]

    """Надёжно применяет пресет к JSON-файлам ROB RUN и проверяет результат."""
    files = opt_find_files()
    if not files:
        return False, ["Файл settings_steam_*.dat не найден.",
                       "Проверь папку: %s" % CONF_DIR,
                       "Запусти ROB RUN хотя бы один раз, чтобы игра создала файл настроек."]

    now = time.strftime("%H:%M:%S")
    logs = []
    if mode == 3:
        restored = 0
        for target in files:
            name = os.path.basename(target)
            backup_file = os.path.join(BACKUP_DIR, name)
            try:
                if not os.path.isfile(backup_file):
                    logs.append((f"✗ Резервная копия не найдена: {name}", "error"))
                    continue
                shutil.copy2(backup_file, target)
                with open(target, "r", encoding="utf-8-sig") as fh:
                    json.load(fh)
                logs.append((f"{now} · ✓ Исходные настройки восстановлены: {name}", "ok"))
                restored += 1
            except Exception as ex:
                logs.append((f"✗ Ошибка восстановления {name}: {ex}", "error"))
        if not restored:
            return False, logs or ["Резервные копии не найдены.", BACKUP_DIR]
        return True, logs

    mode_name = {1: "Баланс", 2: "Макс FPS"}.get(mode)
    if mode_name is None:
        return False, ["Неизвестный режим оптимизации."]

    preset = PRESETS[mode_name]
    os.makedirs(BACKUP_DIR, exist_ok=True)
    total_changed = 0
    total_verified = 0
    had_error = False

    for target in files:
        name = os.path.basename(target)
        backup_file = os.path.join(BACKUP_DIR, name)
        temp_file = target + ".tmp"
        try:
            if not os.path.isfile(target):
                logs.append((f"✗ Файл исчез: {name}", "error"))
                had_error = True
                continue
            with open(target, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("корень файла настроек не является JSON-объектом")

            # Резервная копия создаётся только после успешного чтения исходного JSON.
            if not os.path.exists(backup_file):
                shutil.copy2(target, backup_file)

            changed = {}
            missing = []
            for key, new_val in preset.items():
                if key not in data:
                    missing.append(key)
                    continue
                old_val = data[key]
                # Не меняем типы полей: значения пресета подобраны под формат файла игры.
                if type(old_val) is bool and type(new_val) is not bool:
                    raise ValueError(f"несовместимый тип параметра {key}")
                if isinstance(old_val, (int, float)) and not isinstance(old_val, bool) and isinstance(new_val, bool):
                    raise ValueError(f"несовместимый тип параметра {key}")
                if old_val != new_val:
                    changed[key] = old_val
                    data[key] = new_val

            logs.append((f"{now} · пресет «{mode_name}» · {name}", "header"))
            for key in missing:
                logs.append((f"• {key} — отсутствует в конфиге, пропущен", "muted"))

            # controls и прочие пользовательские поля оставляем нетронутыми.
            serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            with open(temp_file, "w", encoding="utf-8", newline="") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp_file, target)

            # Повторно читаем именно конечный файл и сверяем каждый параметр пресета.
            with open(target, "r", encoding="utf-8-sig") as fh:
                check = json.load(fh)
            verified = 0
            for key, expected in preset.items():
                if key in check and check[key] == expected and type(check[key]) is type(expected):
                    verified += 1
                elif key in check:
                    raise IOError(f"проверка не пройдена: {key} (ожидалось {expected!r}, получено {check[key]!r})")
            if verified == 0:
                raise IOError("ни один параметр пресета не найден и не проверен в файле")

            total_changed += len(changed)
            total_verified += verified
            for key, old_val in changed.items():
                logs.append((f"✓ {key}: {old_val!r} → {data[key]!r}", "ok"))
            if not changed:
                logs.append(("• Все найденные параметры уже соответствуют пресету.", "muted"))
            logs.append((f"✓ Проверка записи: {verified} параметров подтверждены повторным чтением", "ok"))
        except Exception as ex:
            had_error = True
            logs.append((f"✗ Не удалось применить к {name}: {ex}", "error"))
        finally:
            try:
                if os.path.exists(temp_file):
                    os.remove(temp_file)
            except OSError:
                pass

    if total_verified == 0 or had_error:
        logs.append(("Оптимизация завершена с ошибками. Проверь сообщения выше.", "error"))
        return False, logs
    logs.append((f"Готово: изменено {total_changed}, проверено {total_verified} параметров.", "ok"))
    logs.append((f"Резервная копия исходного конфига: {BACKUP_DIR}", "muted"))
    logs.append(("Важно: применяй пресет при полностью закрытой игре. Если Steam Cloud включён, он может вернуть облачную копию настроек.", "muted"))
    return True, logs


def restore_robrun_backup():
    """Восстанавливает все найденные файлы из резервных копий."""
    return optimize(3)


# ---------- дополнительные инструменты: звук, слоты, сеть, клавиатура ----------
OTHER_CONFIG = os.path.join(APP_DATA_DIR, "other_tools_config.json")
LOCAL_APPDATA = LOCAL_APPDATA_PATH
ROBRUN_CONF_DIR = LOCAL_APPDATA.parent / "LocalLow" / "Kefir" / "ROB RUN" / "settings"
PROFILES_DIR = Path(APP_DATA_DIR) / "profiles"


def read_other_config():
    try:
        with open(OTHER_CONFIG, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_other_config(data):
    try:
        with open(OTHER_CONFIG, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def toggle_loudness_equalization(enable: bool) -> tuple[bool, str]:
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    """Включает/выключает системную тонкомпенсацию для активных устройств."""
    if winreg is None:
        return False, "Эта функция доступна только в Windows."
    try:
        render_key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, render_key_path, 0, winreg.KEY_READ) as render_key:
            count = winreg.QueryInfoKey(render_key)[0]
            updated = 0
            for i in range(count):
                device_guid = winreg.EnumKey(render_key, i)
                dev_path = f"{render_key_path}\\{device_guid}"
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, dev_path, 0, winreg.KEY_READ) as dev_key:
                    try:
                        state, _ = winreg.QueryValueEx(dev_key, "DeviceState")
                    except OSError:
                        continue
                    if state != 1:
                        continue
                fx_path = f"{dev_path}\\FxProperties"
                try:
                    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, fx_path, 0, winreg.KEY_SET_VALUE) as fx_key:
                        winreg.SetValueEx(fx_key, "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5",
                                          0, winreg.REG_DWORD, 0)
                        winreg.SetValueEx(fx_key, "{fc52a749-4be9-4510-896e-966ba6525980},3",
                                          0, winreg.REG_DWORD, 1 if enable else 0)
                        updated += 1
                except PermissionError:
                    return False, "Нужен запуск программы от имени Администратора для изменения звука."
        if updated == 0:
            return False, "Активные аудиоустройства не найдены."
        flags = 0x08000000 if IS_WIN else 0
        subprocess.run(["net", "stop", "Audiosrv", "/y"], capture_output=True, creationflags=flags)
        subprocess.run(["net", "start", "Audiosrv"], capture_output=True, creationflags=flags)
        status = "включён (шаги могут стать громче)" if enable else "выключен"
        return True, f"Усилитель шагов {status} для {updated} устройств."
    except PermissionError:
        return False, "Недостаточно прав. Запусти программу от имени администратора."
    except Exception as e:
        return False, f"Ошибка настройки звука: {e}"


def save_config_slot(slot_name: str = "Основной") -> tuple[bool, str]:
    """Сохраняет найденные файлы settings_steam_*.dat в выбранный слот."""
    files = list(ROBRUN_CONF_DIR.glob("settings_steam_*.dat"))
    if not files:
        return False, "Файл настроек ROB RUN не найден."
    slot_name = re.sub(r'[<>:"/\\\\|?*]', "_", slot_name.strip())[:48] or "Основной"
    slot_dir = PROFILES_DIR / slot_name
    slot_dir.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, slot_dir / f.name)
    meta = {"saved_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "files": [f.name for f in files]}
    (slot_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return True, f"Слот «{slot_name}» сохранён ({meta['saved_at']})."


def load_config_slot(slot_name: str = "Основной") -> tuple[bool, str]:
    """Восстанавливает настройки ROB RUN из выбранного слота."""
    slot_name = re.sub(r'[<>:"/\\\\|?*]', "_", slot_name.strip())[:48] or "Основной"
    slot_dir = PROFILES_DIR / slot_name
    if not slot_dir.exists():
        return False, f"Слот «{slot_name}» ещё не создан."
    dat_files = list(slot_dir.glob("settings_steam_*.dat"))
    if not dat_files:
        return False, f"В слоте «{slot_name}» нет файлов настроек."
    ROBRUN_CONF_DIR.mkdir(parents=True, exist_ok=True)
    for f in dat_files:
        shutil.copy2(f, ROBRUN_CONF_DIR / f.name)
    return True, f"Конфиг из слота «{slot_name}» загружен. Перезапусти игру."


def get_saved_slots() -> list[dict]:
    """Возвращает список сохранённых слотов."""
    if not PROFILES_DIR.exists():
        return []
    result = []
    for folder in PROFILES_DIR.iterdir():
        if folder.is_dir():
            meta_file = folder / "meta.json"
            saved_at = "неизвестно"
            if meta_file.exists():
                try:
                    saved_at = json.loads(meta_file.read_text(encoding="utf-8")).get("saved_at", saved_at)
                except Exception:
                    pass
            result.append({"name": folder.name, "saved_at": saved_at})
    return result


def flush_dns_and_network() -> tuple[bool, str]:
    """Очищает DNS-кэш Windows."""
    if not IS_WIN:
        return False, "Очистка DNS доступна только в Windows."
    try:
        res = subprocess.run(["ipconfig", "/flushdns"], capture_output=True, text=True,
                             encoding="cp866", errors="ignore", creationflags=0x08000000)
        if res.returncode == 0:
            return True, "DNS-кэш успешно очищен."
        return False, (res.stdout or res.stderr or "Не удалось очистить DNS-кэш.").strip()
    except Exception as e:
        return False, f"Ошибка очистки сети: {e}"


def check_ping(host: str = "8.8.8.8", count: int = 4) -> dict:
    """Проверяет средний пинг и процент потерь."""
    if not IS_WIN:
        return {"ok": False, "avg_ms": 999, "loss_pct": 100, "text": "Проверка доступна только в Windows."}
    try:
        res = subprocess.run(["ping", "-n", str(count), "-w", "1000", host],
                             capture_output=True, text=True, encoding="cp866", errors="ignore",
                             creationflags=0x08000000, timeout=max(8, count * 2 + 2))
        output = res.stdout
        loss_match = re.search(r"\((\d+)%", output)
        if not loss_match:
            loss_match = re.search(r"потеряно\s+(\d+)", output, re.IGNORECASE)
        loss_pct = int(loss_match.group(1)) if loss_match else 0
        times = [int(t) for t in re.findall(r"[=<]\s*(\d+)\s*(?:мс|ms)", output)]
        avg_ms = round(sum(times) / len(times)) if times else 999
        if not times:
            return {"ok": False, "avg_ms": 999, "loss_pct": 100,
                    "text": "Нет ответа от узла или не удалось разобрать результат ping."}
        return {"ok": True, "avg_ms": avg_ms, "loss_pct": loss_pct,
                "text": f"Пинг: {avg_ms} мс · Потери: {loss_pct}%"}
    except Exception as e:
        return {"ok": False, "avg_ms": 999, "loss_pct": 100, "text": f"Ошибка пинга: {e}"}


def sticky_keys_enabled() -> bool:
    """Read the actual Sticky Keys feature state through SPI_GETSTICKYKEYS."""
    if not IS_WIN:
        return False
    try:
        class STICKYKEYS(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint)]
        state = STICKYKEYS(ctypes.sizeof(STICKYKEYS), 0)
        if ctypes.windll.user32.SystemParametersInfoW(0x003A, state.cbSize, ctypes.byref(state), 0):
            return bool(state.dwFlags & 0x00000001)  # SKF_STICKYKEYSON
    except Exception:
        pass
    if winreg is not None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Accessibility\StickyKeys", 0, winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, "Flags")
            return bool(int(str(value)) & 0x00000001)
        except Exception:
            pass
    return False


def set_sticky_keys(enabled: bool) -> tuple[bool, str]:
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    """Enable/disable the actual Sticky Keys feature without adding a second control."""
    if not IS_WIN:
        return False, "Эта функция доступна только в Windows."
    try:
        class STICKYKEYS(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint)]
        state = STICKYKEYS(ctypes.sizeof(STICKYKEYS), 0)
        if not ctypes.windll.user32.SystemParametersInfoW(0x003A, state.cbSize, ctypes.byref(state), 0):
            raise OSError("Не удалось прочитать состояние Sticky Keys.")
        if enabled:
            state.dwFlags |= 0x00000001
        else:
            state.dwFlags &= ~0x00000001
        if not ctypes.windll.user32.SystemParametersInfoW(0x003B, state.cbSize, ctypes.byref(state), 0x0001 | 0x0002):
            raise OSError("Windows не приняла новое состояние Sticky Keys.")
        return True, ("Залипание клавиш включено." if enabled else "Залипание клавиш выключено.")
    except Exception as e:
        return False, f"Ошибка изменения состояния залипания клавиш: {e}"

def disable_sticky_keys() -> tuple[bool, str]:
    return set_sticky_keys(False)


def enable_sticky_keys() -> tuple[bool, str]:
    return set_sticky_keys(True)


def clear_standby_memory() -> tuple[bool, str]:
    """Очищает Standby List Windows; требует доступной системной привилегии и прав администратора."""
    if not IS_WIN:
        return False, "Очистка Standby-кэша доступна только в Windows."
    try:
        from ctypes import wintypes
        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]
        class LUID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]
        class TOKEN_PRIVILEGES(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", LUID_AND_ATTRIBUTES * 1)]

        advapi32, kernel32, ntdll = ctypes.windll.advapi32, ctypes.windll.kernel32, ctypes.windll.ntdll
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0028, ctypes.byref(token)):
            return False, "Не удалось получить токен процесса. Запусти программу от администратора."
        try:
            luid = LUID()
            if not advapi32.LookupPrivilegeValueW(None, "SeProfileSingleProcessPrivilege", ctypes.byref(luid)):
                return False, "Windows не предоставила привилегию очистки памяти."
            tp = TOKEN_PRIVILEGES()
            tp.PrivilegeCount = 1
            tp.Privileges[0].Luid = luid
            tp.Privileges[0].Attributes = 0x00000002
            kernel32.SetLastError(0)
            if not advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None):
                return False, "Не удалось включить системную привилегию."
            if kernel32.GetLastError() == 1300:
                return False, "Для очистки Standby-кэша запусти программу от имени администратора."
        finally:
            kernel32.CloseHandle(token)
        command = ctypes.c_int(4)
        status = ntdll.NtSetSystemInformation(80, ctypes.byref(command), ctypes.sizeof(command))
        if status == 0:
            return True, "Standby-кэш ОЗУ очищен. Windows может снова заполнить его автоматически."
        return False, f"Windows отказала в очистке (NTSTATUS: 0x{status & 0xffffffff:08X})."
    except Exception as e:
        return False, f"Ошибка очистки ОЗУ: {e}"


def optimize_background_apps(close_browsers: bool = False) -> tuple[bool, str]:
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    """Выгружает Discord Overlay и снижает приоритет браузеров/Steam WebHelper."""
    if not IS_WIN:
        return False, "Оптимизация фоновых приложений доступна только в Windows."
    browsers = ["chrome.exe", "browser.exe", "msedge.exe", "opera.exe", "firefox.exe", "brave.exe"]
    low_apps = ["steamwebhelper.exe"]
    actions = []
    flags = 0x08000000
    try:
        overlay = subprocess.run(["taskkill", "/F", "/IM", "DiscordOverlay.exe"],
                                 capture_output=True, text=True, creationflags=flags)
        if overlay.returncode == 0:
            actions.append("Discord Overlay выгружен")
        if close_browsers:
            closed = 0
            for proc in browsers:
                r = subprocess.run(["taskkill", "/F", "/IM", proc], capture_output=True,
                                   text=True, creationflags=flags)
                closed += int(r.returncode == 0)
            if closed:
                actions.append(f"закрыто процессов браузеров: {closed}")
        else:
            low_apps.extend(browsers)
        changed = 0
        for proc in low_apps:
            name = Path(proc).stem
            cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                   f"Get-Process -Name '{name}' -ErrorAction SilentlyContinue | ForEach-Object {{ $_.PriorityClass = 'Idle' }}"]
            r = subprocess.run(cmd, capture_output=True, text=True, creationflags=flags, timeout=12)
            if r.returncode == 0:
                changed += 1
        if changed:
            actions.append(f"запрошено снижение приоритета для {changed} типов процессов")
        if not actions:
            return True, "Фоновые процессы не найдены или уже не требуют оптимизации."
        return True, "Готово: " + ", ".join(actions) + "."
    except Exception as e:
        return False, f"Ошибка оптимизации фоновых приложений: {e}"


def restore_background_apps_priority() -> tuple[bool, str]:
    """Возвращает обычный приоритет браузерам и Steam WebHelper; закрытые приложения не запускает."""
    if not IS_WIN:
        return False, "Восстановление приоритета доступно только в Windows."
    apps = ["chrome", "browser", "msedge", "opera", "firefox", "brave", "steamwebhelper"]
    errors = []
    flags = 0x08000000
    for name in apps:
        cmd = ["powershell", "-NoProfile", "-Command",
               f"Get-Process -Name '{name}' -ErrorAction SilentlyContinue | ForEach-Object {{ $_.PriorityClass = 'Normal' }}"]
        try:
            subprocess.run(cmd, capture_output=True, text=True, creationflags=flags, timeout=10)
        except Exception as e:
            errors.append(str(e))
    return (not errors, "Обычный приоритет восстановлен." if not errors else "Не удалось восстановить часть приоритетов.")


def disable_steam_overlay_globally(disable: bool = True) -> tuple[bool, str]:
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    """Включает/отключает глобальный оверлей Steam в реестре текущего пользователя."""
    if winreg is None:
        return False, "Эта функция доступна только в Windows."
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "EnableGameOverlay", 0, winreg.REG_DWORD, 0 if disable else 1)
        state = "отключён" if disable else "включён"
        return True, f"Оверлей Steam {state}. Изменение применится после перезапуска Steam."
    except Exception as e:
        return False, f"Ошибка настройки оверлея Steam: {e}"


class RobRunProcessWatcher:
    """Фоново отслеживает ROB RUN.exe и назначает процессу высокий приоритет."""
    def __init__(self, process_name: str = "ROB RUN.exe", on_status=None):
        self.process_name = process_name
        self.on_status = on_status
        self._running = False
        self._thread = None
        self._stop_event = threading.Event()
        self._boosted = False

    def start(self):
        if self._running:
            return
        if not IS_WIN:
            if self.on_status:
                self.on_status("Автоприоритет доступен только в Windows.")
            return
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()

    def _loop(self):
        while self._running and not self._stop_event.is_set():
            try:
                cmd = f'wmic process where name="{self.process_name}" call setpriority 128'
                res = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                                     creationflags=0x08000000, timeout=8)
                found = "ReturnValue = 0" in res.stdout
                if found and not self._boosted:
                    self._boosted = True
                    if self.on_status:
                        self.on_status("ROB RUN обнаружена: запрошен высокий приоритет CPU.")
                elif "No Instance(s) Available" in (res.stderr + res.stdout):
                    self._boosted = False
            except Exception:
                pass
            self._stop_event.wait(5)


USB_AFFINITY_BACKUP = os.path.join(APP_DATA_DIR, "usb_affinity_backup.json")
ROB_AFFINITY_BACKUP = os.path.join(APP_DATA_DIR, "rob_run_affinity_backup.json")


def _powershell_json(command: str, timeout: int = 25):
    if not IS_WIN:
        raise RuntimeError("Эта функция доступна только в Windows.")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            creationflags=flags, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "PowerShell завершился с ошибкой.").strip())
    raw = (result.stdout or "").strip()
    if not raw:
        return []
    return json.loads(raw)


def _collect_bios_diagnostics():
    """Read-only hardware/firmware diagnostics. PowerShell stdout is explicitly UTF-8."""
    if not IS_WIN:
        raise RuntimeError("Диагностика BIOS доступна только в Windows.")
    ps = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$board = Get-CimInstance Win32_BaseBoard | Select-Object -First 1
$gpu = Get-CimInstance Win32_VideoController | Select-Object -First 1
$mem = @(Get-CimInstance Win32_PhysicalMemory)
$freqs = @($mem | ForEach-Object { [int]$_.ConfiguredClockSpeed } | Where-Object { $_ -gt 0 })
$totalGB = 0
foreach ($m in $mem) { if ($m.Capacity) { $totalGB += [math]::Round(([double]$m.Capacity / 1GB), 1) } }
$maxMHz = $null
if ($freqs.Count) { $maxMHz = [int](($freqs | Measure-Object -Maximum).Maximum) }
$memoryText = 'Не определено'
if ($mem.Count -gt 0) {
  $capacityText = if ($totalGB -gt 0) { ('{0:0.#} ГБ' -f $totalGB) } else { 'объём не определён' }
  $speedText = if ($maxMHz) { "$maxMHz МГц" } else { 'частота не определена' }
  $memoryText = "$speedText · $($mem.Count) мод. · $capacityText"
}
# Firmware mode: registry first (read-only, no elevation), environment fallback.
$bootMode = 'Не определено'
try {
  $fw = (Get-ItemPropertyValue -Path 'HKLM:\SYSTEM\CurrentControlSet\Control' -Name 'PEFirmwareType' -ErrorAction Stop)
  if ([int]$fw -eq 2) { $bootMode = 'UEFI' } elseif ([int]$fw -eq 1) { $bootMode = 'Legacy' }
} catch {}
if ($bootMode -eq 'Не определено') {
  $envFw = [string]$env:firmware_type
  if ($envFw -match '(?i)^\s*(2|uefi)\s*$') { $bootMode = 'UEFI' }
  elseif ($envFw -match '(?i)^\s*(1|legacy|bios)\s*$') { $bootMode = 'Legacy' }
}
# Secure Boot state is exposed in the registry and can be read by a standard user.
$secure = 'Не определено'
try {
  $sb = Get-ItemPropertyValue -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\SecureBoot\State' -Name 'UEFISecureBootEnabled' -ErrorAction Stop
  if ([int]$sb -eq 1) { $secure = 'Включено' } elseif ([int]$sb -eq 0) { $secure = 'Отключено' }
} catch {
  if ($bootMode -eq 'UEFI') { $secure = 'Не поддерживается' }
  elseif ($bootMode -eq 'Legacy') { $secure = 'Не поддерживается (Legacy)' }
}
$fast = 'Не определено'
try { $v=(Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' -Name HiberbootEnabled -ErrorAction Stop).HiberbootEnabled; if ($v -eq 1) {$fast='Включено'} elseif ($v -eq 0) {$fast='Отключено'} } catch {}
$virt = 'Не определено'
try {
  $virtValue = $cpu.VirtualizationFirmwareEnabled
  if ($null -ne $virtValue) {
    if ([bool]$virtValue) { $virt = 'Включено' } else { $virt = 'Отключено' }
  }
} catch {}
[pscustomobject]@{
 memoryMHz=$maxMHz; memoryModules=$mem.Count; memoryGB=$totalGB; memoryText=$memoryText
 xmp='Не определено'; virtualization=$virt; bootMode=$bootMode; secureBoot=$secure; fastStartup=$fast
 cpuName=[string]$cpu.Name; gpuName=[string]$gpu.Name
 boardManufacturer=[string]$board.Manufacturer; boardProduct=[string]$board.Product; boardVersion=[string]$board.Version
} | ConvertTo-Json -Compress
"""
    encoded = base64.b64encode(ps.encode('utf-16le')).decode('ascii')
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            creationflags=flags, timeout=40)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "PowerShell завершился с ошибкой.").strip())
    raw = (result.stdout or "").strip().lstrip('\ufeff')
    if not raw:
        raise RuntimeError("Windows не вернула данные диагностики.")
    return json.dumps(json.loads(raw), ensure_ascii=False)


INPUT_LAG_BACKUP = os.path.join(APP_DATA_DIR, "input_lag_backup.json")


def _input_lag_targets():
    return {
        r"Control Panel\Mouse": ["MouseSpeed", "MouseThreshold1", "MouseThreshold2", "MouseSensitivity"],
        r"Control Panel\Keyboard": ["KeyboardDelay", "KeyboardSpeed"],
        r"Control Panel\Accessibility\StickyKeys": ["Flags"],
        r"Control Panel\Accessibility\Keyboard Response": ["Flags", "AutoRepeatDelay", "AutoRepeatRate", "DelayBeforeAcceptance", "BounceTime"],
        r"Control Panel\Accessibility\ToggleKeys": ["Flags"],
    }


def _read_hkcu_snapshot():
    snapshot = {}
    for subkey, names in _input_lag_targets().items():
        values = {}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
                for name in names:
                    try:
                        value, kind = winreg.QueryValueEx(key, name)
                        values[name] = {"exists": True, "value": value, "type": int(kind)}
                    except FileNotFoundError:
                        values[name] = {"exists": False}
        except FileNotFoundError:
            for name in names:
                values[name] = {"exists": False}
        snapshot[subkey] = values
    return snapshot


def _notify_input_settings_changed():
    """Tell Windows that mouse/keyboard/accessibility settings were updated."""
    if not IS_WIN:
        return
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send = user32.SendMessageTimeoutW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                         wintypes.LPCWSTR, wintypes.UINT, wintypes.UINT,
                         ctypes.POINTER(ctypes.c_size_t)]
        send.restype = wintypes.LPARAM
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        for section in ("Control Panel\\Mouse", "Control Panel\\Keyboard", "Accessibility"):
            result = ctypes.c_size_t()
            send(HWND_BROADCAST, WM_SETTINGCHANGE, 0, section,
                 SMTO_ABORTIFHUNG, 3000, ctypes.byref(result))
    except Exception:
        pass


def _apply_input_lag_system_parameters():
    """Apply mouse and keyboard values immediately through SystemParametersInfo."""
    if not IS_WIN:
        return
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    spi = user32.SystemParametersInfoW
    spi.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    spi.restype = wintypes.BOOL
    flags = 0x01 | 0x02  # SPIF_UPDATEINIFILE | SPIF_SENDCHANGE
    errors = []

    # SPI_SETMOUSE: thresholds 1/2 = 0 and acceleration = 0 (Enhance Pointer Precision off).
    mouse = (ctypes.c_int * 3)(0, 0, 0)
    if not spi(0x0004, 0, ctypes.byref(mouse), flags):
        errors.append("SPI_SETMOUSE")
    # SPI_SETMOUSESPEED uses the 1..20 range; 10 is the Windows 6/11 midpoint.
    speed = ctypes.c_int(10)
    if not spi(0x0071, 0, ctypes.byref(speed), flags):
        errors.append("SPI_SETMOUSESPEED")
    if not spi(0x0017, 0, ctypes.c_void_p(0), flags):  # SPI_SETKEYBOARDDELAY = 0
        errors.append("SPI_SETKEYBOARDDELAY")
    if not spi(0x000B, 31, ctypes.c_void_p(0), flags):  # SPI_SETKEYBOARDSPEED = max
        errors.append("SPI_SETKEYBOARDSPEED")
    if errors:
        raise RuntimeError("Windows не приняла параметры: " + ", ".join(errors))


def _verify_input_lag_values():
    expected = {
        r"Control Panel\Mouse": {"MouseSpeed": "0", "MouseThreshold1": "0", "MouseThreshold2": "0", "MouseSensitivity": "10"},
        r"Control Panel\Keyboard": {"KeyboardDelay": "0", "KeyboardSpeed": "31"},
        r"Control Panel\Accessibility\StickyKeys": {"Flags": "506"},
        r"Control Panel\Accessibility\Keyboard Response": {"Flags": "122", "AutoRepeatDelay": "200", "AutoRepeatRate": "15", "DelayBeforeAcceptance": "0", "BounceTime": "0"},
        r"Control Panel\Accessibility\ToggleKeys": {"Flags": "58"},
    }
    mismatches = []
    for subkey, values in expected.items():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as key:
            for name, wanted in values.items():
                actual, _kind = winreg.QueryValueEx(key, name)
                if str(actual) != wanted:
                    mismatches.append(f"{name}: {actual} (ожидалось {wanted})")
    return mismatches


def apply_input_lag_profile():
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    if not IS_WIN or winreg is None:
        return False, "Профиль доступен только в Windows."
    try:
        # Save original values once; repeated Apply must not overwrite the rollback point.
        if not os.path.exists(INPUT_LAG_BACKUP):
            os.makedirs(APP_DATA_DIR, exist_ok=True)
            temp_backup = INPUT_LAG_BACKUP + ".tmp"
            with open(temp_backup, "w", encoding="utf-8") as f:
                json.dump(_read_hkcu_snapshot(), f, ensure_ascii=False, indent=2)
            os.replace(temp_backup, INPUT_LAG_BACKUP)
        changes = {
            r"Control Panel\Mouse": {"MouseSpeed": ("0", winreg.REG_SZ), "MouseThreshold1": ("0", winreg.REG_SZ), "MouseThreshold2": ("0", winreg.REG_SZ), "MouseSensitivity": ("10", winreg.REG_SZ)},
            r"Control Panel\Keyboard": {"KeyboardDelay": ("0", winreg.REG_SZ), "KeyboardSpeed": ("31", winreg.REG_SZ)},
            r"Control Panel\Accessibility\StickyKeys": {"Flags": ("506", winreg.REG_SZ)},
            r"Control Panel\Accessibility\Keyboard Response": {
                "Flags": ("122", winreg.REG_SZ), "AutoRepeatDelay": ("200", winreg.REG_SZ),
                "AutoRepeatRate": ("15", winreg.REG_SZ), "DelayBeforeAcceptance": ("0", winreg.REG_SZ),
                "BounceTime": ("0", winreg.REG_SZ)},
            r"Control Panel\Accessibility\ToggleKeys": {"Flags": ("58", winreg.REG_SZ)},
        }
        for subkey, values in changes.items():
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as key:
                for name, (value, kind) in values.items():
                    winreg.SetValueEx(key, name, 0, kind, value)
        _apply_input_lag_system_parameters()
        _notify_input_settings_changed()
        mismatches = _verify_input_lag_values()
        if mismatches:
            return False, "Часть настроек не сохранилась: " + "; ".join(mismatches)
        return True, "Профиль применён и проверен: ускорение мыши отключено, скорость 6/11, повтор клавиш ускорен, Sticky/Filter/Toggle Keys и их горячие сочетания отключены. Перезагрузка обычно не требуется; отдельные приложения могут использовать собственный Raw Input."
    except Exception as e:
        return False, f"Не удалось применить профиль: {e}"


def restore_input_lag_profile():
    if not IS_WIN or winreg is None:
        return False, "Восстановление доступно только в Windows."
    if not os.path.exists(INPUT_LAG_BACKUP):
        return False, "Резервная копия не найдена. Сначала профиль должен быть применён этой программой."
    try:
        with open(INPUT_LAG_BACKUP, "r", encoding="utf-8") as f:
            snapshot = json.load(f)
        for subkey, values in snapshot.items():
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as key:
                for name, saved in values.items():
                    if saved.get("exists"):
                        winreg.SetValueEx(key, name, 0, int(saved["type"]), saved["value"])
                    else:
                        try:
                            winreg.DeleteValue(key, name)
                        except FileNotFoundError:
                            pass
        _notify_input_settings_changed()
        os.remove(INPUT_LAG_BACKUP)
        return True, "Исходные значения реестра восстановлены. Перезайди в Windows, если отдельная программа продолжает использовать старые параметры."
    except Exception as e:
        return False, f"Не удалось восстановить настройки: {e}"


def list_usb_host_controllers():
    """Return present USB host controllers (PCI/ACPI), deduplicated by PnP instance ID."""
    ps = r"""$ErrorActionPreference='Stop';
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$all = @()
try {
  $all += @(Get-CimInstance -ClassName Win32_USBController -ErrorAction Stop | ForEach-Object {
    if ($_.PNPDeviceID) { [pscustomobject]@{name=[string]$_.Name;instance_id=[string]$_.PNPDeviceID;status=[string]$_.Status} }
  })
} catch {}
try {
  $all += @(Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object {
    $_.InstanceId -match '^(PCI|ACPI)\\' -and
    ($_.FriendlyName -match '(?i)(USB|xHCI|eXtensible).*(Host Controller|Controller)|Host Controller.*USB')
  } | ForEach-Object {
    [pscustomobject]@{name=[string]$_.FriendlyName;instance_id=[string]$_.InstanceId;status=[string]$_.Status}
  })
} catch {}
$unique = @{}
foreach ($x in $all) {
  if ($x.instance_id -and -not $unique.ContainsKey([string]$x.instance_id)) { $unique[[string]$x.instance_id] = $x }
}
$d = @($unique.Values | Sort-Object name)
ConvertTo-Json -InputObject $d -Compress -Depth 3"""
    data = _powershell_json(ps, timeout=40)
    if isinstance(data, dict):
        data = [data]
    return [x for x in data if x.get("instance_id")]


def _usb_affinity_key(instance_id):
    # Instance IDs originate from Get-PnpDevice, but validate before using as a registry path.
    if not re.fullmatch(r"[A-Za-z0-9_&\\.#{}-]{3,300}", str(instance_id)):
        raise ValueError("Некорректный идентификатор устройства.")
    return "SYSTEM\\CurrentControlSet\\Enum\\" + str(instance_id) + "\\Device Parameters\\Interrupt Management\\Affinity Policy"


def _read_reg_value(key, name):
    try:
        value, typ = winreg.QueryValueEx(key, name)
        if typ == winreg.REG_BINARY:
            value = {"hex": bytes(value).hex()}
        return {"exists": True, "type": int(typ), "value": value}
    except FileNotFoundError:
        return {"exists": False}


def set_usb_controller_cpu0(instance_id):
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    if not IS_WIN or winreg is None:
        return False, "Настройка доступна только в Windows."
    if not ctypes.windll.shell32.IsUserAnAdmin():
        return False, "Запусти MILONEG VISUALS от имени администратора."
    try:
        key_path = _usb_affinity_key(instance_id)
        # Refuse stale/fabricated IDs: only configure a currently enumerated PnP device.
        device_path = "SYSTEM\\CurrentControlSet\\Enum\\" + str(instance_id)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, device_path, 0, winreg.KEY_READ):
            pass
        # Save original values once per selected controller; never overwrite the first backup.
        try:
            with open(USB_AFFINITY_BACKUP, "r", encoding="utf-8") as f:
                backups = json.load(f)
        except Exception:
            backups = {}
        if str(instance_id) not in backups:
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ) as k:
                    old_policy = _read_reg_value(k, "DevicePolicy")
                    old_mask = _read_reg_value(k, "AssignmentSetOverride")
            except FileNotFoundError:
                old_policy, old_mask = {"exists": False}, {"exists": False}
            backups[str(instance_id)] = {"key": key_path, "DevicePolicy": old_policy,
                                         "AssignmentSetOverride": old_mask}
            with open(USB_AFFINITY_BACKUP, "w", encoding="utf-8") as f:
                json.dump(backups, f, ensure_ascii=False, indent=2)
        # Microsoft IRQ_DEVICE_POLICY: 4 = SpecifiedProcessors; KAFFINITY bit 0 = CPU 0.
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "DevicePolicy", 0, winreg.REG_DWORD, 4)
            mask = (1).to_bytes(ctypes.sizeof(ctypes.c_void_p), byteorder="little")
            winreg.SetValueEx(k, "AssignmentSetOverride", 0, winreg.REG_BINARY, mask)
            # Read-back verification prevents reporting success when Windows refused the write.
            policy_check, policy_type = winreg.QueryValueEx(k, "DevicePolicy")
            mask_check, mask_type = winreg.QueryValueEx(k, "AssignmentSetOverride")
            if int(policy_check) != 4 or int(policy_type) != winreg.REG_DWORD or bytes(mask_check) != mask:
                raise RuntimeError("Windows не сохранила политику CPU 0 (проверка чтением не пройдена).")
        return True, "Политика выбранного USB Host Controller записана и проверена: логический CPU 0. Настройка относится ко всему контроллеру, а не отдельным USB-устройствам. Перезагрузи Windows. Драйвер может игнорировать переопределение."
    except Exception as e:
        return False, f"Не удалось настроить USB-контроллер: {e}"


def restore_usb_controller_affinity(instance_id):
    if not IS_WIN or winreg is None:
        return False, "Восстановление доступно только в Windows."
    if not ctypes.windll.shell32.IsUserAnAdmin():
        return False, "Запусти MILONEG VISUALS от имени администратора."
    try:
        with open(USB_AFFINITY_BACKUP, "r", encoding="utf-8") as f:
            backups = json.load(f)
        saved = backups.get(str(instance_id))
        if not saved:
            return False, "Для выбранного контроллера резервная копия не найдена."
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, saved["key"], 0, winreg.KEY_SET_VALUE) as k:
            for name in ("DevicePolicy", "AssignmentSetOverride"):
                item = saved[name]
                if item.get("exists"):
                    val = item["value"]
                    if isinstance(val, dict) and "hex" in val:
                        val = bytes.fromhex(val["hex"])
                    winreg.SetValueEx(k, name, 0, int(item["type"]), val)
                else:
                    try: winreg.DeleteValue(k, name)
                    except FileNotFoundError: pass
        del backups[str(instance_id)]
        with open(USB_AFFINITY_BACKUP, "w", encoding="utf-8") as f:
            json.dump(backups, f, ensure_ascii=False, indent=2)
        return True, "Исходная политика прерываний восстановлена. Перезагрузи Windows для применения."
    except Exception as e:
        return False, f"Не удалось восстановить USB-параметры: {e}"


def _rob_run_pids():
    data = _powershell_json("$ErrorActionPreference='SilentlyContinue'; $p=@(Get-Process -Name 'ROB RUN' | Select-Object -ExpandProperty Id); ConvertTo-Json -InputObject $p -Compress")
    if isinstance(data, int): return [data]
    return [int(x) for x in (data or [])]


def set_robrun_exclude_cpu0(exclude=True):
    _ok_backup, _backup_message = _require_original_backup()
    if not _ok_backup:
        return False, _backup_message

    if not IS_WIN:
        return False, "Доступно только в Windows."
    try:
        pids = _rob_run_pids()
        if not pids:
            return False, "ROB RUN.exe не запущена. Сначала открой игру."
        backups = {}
        if exclude:
            try:
                with open(ROB_AFFINITY_BACKUP, "r", encoding="utf-8") as f: backups = json.load(f)
            except Exception: backups = {}
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        kernel32.GetProcessAffinityMask.restype = wintypes.BOOL
        kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
        kernel32.SetProcessAffinityMask.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_SET_INFORMATION = 0x0200
        changed, errors = [], []
        for pid in pids:
            h = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_INFORMATION, False, pid)
            if not h:
                errors.append(f"PID {pid}: нет доступа (WinError {ctypes.get_last_error()})")
                continue
            try:
                proc_mask, sys_mask = ctypes.c_size_t(), ctypes.c_size_t()
                if not kernel32.GetProcessAffinityMask(h, ctypes.byref(proc_mask), ctypes.byref(sys_mask)):
                    errors.append(f"PID {pid}: GetProcessAffinityMask ошибка (WinError {ctypes.get_last_error()})")
                    continue
                if exclude:
                    backups.setdefault(str(pid), int(proc_mask.value))
                    new_mask = int(proc_mask.value) & ~1
                    if new_mask == 0:
                        errors.append(f"PID {pid}: нельзя оставить процесс без CPU")
                        continue
                else:
                    if str(pid) not in backups:
                        errors.append(f"PID {pid}: исходная маска не сохранена")
                        continue
                    new_mask = int(backups[str(pid)])
                if not kernel32.SetProcessAffinityMask(h, ctypes.c_size_t(new_mask)):
                    errors.append(f"PID {pid}: SetProcessAffinityMask ошибка (WinError {ctypes.get_last_error()})")
                else:
                    changed.append(pid)
            finally:
                kernel32.CloseHandle(h)
        if exclude and changed:
            with open(ROB_AFFINITY_BACKUP, "w", encoding="utf-8") as f:
                json.dump(backups, f, indent=2)
        if not exclude:
            for pid in changed: backups.pop(str(pid), None)
            with open(ROB_AFFINITY_BACKUP, "w", encoding="utf-8") as f: json.dump(backups, f, indent=2)
        action = "CPU 0 исключён" if exclude else "Исходная маска CPU восстановлена"
        msg = action + f" для PID: {', '.join(map(str, changed))}. Изменение действует до закрытия процесса."
        if errors: msg += " Ошибки: " + "; ".join(errors)
        return bool(changed) and not errors, msg
    except Exception as e:
        return False, f"Ошибка настройки ROB RUN: {e}"


class OtherToolsBridge(QObject):
    status = Signal(str)

class OtherTaskSignals(QObject):
    finished = Signal(bool, str)


class OtherTask(QRunnable):
    """Запускает системную операцию вне GUI-потока."""
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = OtherTaskSignals()

    def run(self):
        try:
            result = self.function()
            if isinstance(result, dict):
                ok = bool(result.get("ok", result.get("success", True)))
                message = str(result.get("text") or result.get("message") or "Готово.")
            elif isinstance(result, tuple) and len(result) >= 2:
                ok, message = bool(result[0]), str(result[1])
            else:
                ok, message = True, str(result) if result is not None else "Готово."
        except Exception as exc:
            ok, message = False, f"Ошибка: {exc}"
        self.signals.finished.emit(ok, message)



class Sidebar(QWidget):
    changed = Signal(int)
    ITEMS = ["Главная", "Прицелы", "Графика", "Оптимизация ROB RUN", "Оптимизация ПК", "Разрешение", "Прочее", "Оптимизация устройств", "Оптимизация BIOS", "Звук", "ВВОД КЛЮЧА"]
    TOP, IH, GAP = 91, 34, 2

    def __init__(self):
        super().__init__()
        self.setFixedWidth(252)
        self.setMouseTracking(True)
        self.cur = 0
        self.hov = -1
        self.locked_indices = set(LICENSE_PREMIUM_PAGES)
        self._y = float(self.TOP)
        self._a = QVariantAnimation(self)
        self._a.setDuration(300)
        self._a.setEasingCurve(QEasingCurve.OutBack)
        self._a.valueChanged.connect(self._sety)

    def _sety(self, v):
        self._y = v
        self.update()

    def item_y(self, i):
        return self.TOP + i * (self.IH + self.GAP)

    def select(self, i, emit=True):
        if i == self.cur:
            return
        self.cur = i
        self._a.stop()
        self._a.setStartValue(self._y)
        self._a.setEndValue(float(self.item_y(i)))
        self._a.start()
        if emit:
            self.changed.emit(i)

    def _idx(self, pt):
        for i in range(len(self.ITEMS)):
            if QRectF(14, self.item_y(i), self.width() - 28, self.IH).contains(pt):
                return i
        return -1

    def mouseMoveEvent(self, e):
        i = self._idx(e.position())
        if i != self.hov:
            self.hov = i
            self.setCursor(Qt.PointingHandCursor if i >= 0 else Qt.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        self.hov = -1
        self.update()

    def mouseReleaseEvent(self, e):
        i = self._idx(e.position())
        if i >= 0:
            self.select(i)

    def _icon(self, p, i, cx, cy, c):
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(c, 1.8, Qt.SolidLine, Qt.RoundCap))
        if i == 0:
            # Home: roof + doorway.
            p.drawLine(QPointF(cx-11,cy-1),QPointF(cx,cy-10)); p.drawLine(QPointF(cx,cy-10),QPointF(cx+11,cy-1))
            p.drawLine(QPointF(cx-8,cy-3),QPointF(cx-8,cy+9)); p.drawLine(QPointF(cx+8,cy-3),QPointF(cx+8,cy+9))
            p.drawLine(QPointF(cx-8,cy+9),QPointF(cx+8,cy+9)); p.drawRoundedRect(QRectF(cx-2.5,cy+2,5,7),1,1)
        elif i == 1:
            for k, yy in enumerate((-7, 0, 7)):
                p.drawLine(QPointF(cx - 10, cy + yy), QPointF(cx + 10, cy + yy))
                p.setBrush(QColor(BG))
                p.drawEllipse(QPointF(cx - 4 + k * 4, cy + yy), 2.6, 2.6)
                p.setBrush(Qt.NoBrush)
        elif i == 2:
            # Graphics: three tuning sliders.
            for yy, xx in ((-7,-3),(0,5),(7,-6)):
                p.drawLine(QPointF(cx-10,cy+yy),QPointF(cx+10,cy+yy))
                p.setBrush(QColor(BG)); p.drawEllipse(QPointF(cx+xx,cy+yy),3,3); p.setBrush(Qt.NoBrush)
        elif i == 3:
            p.drawEllipse(QPointF(cx, cy), 7.5, 7.5)
            p.drawEllipse(QPointF(cx, cy), 2.5, 2.5)
            for dx, dy in ((0, -12), (0, 12), (-12, 0), (12, 0),
                           (-8.5, -8.5), (8.5, -8.5), (-8.5, 8.5), (8.5, 8.5)):
                p.drawLine(QPointF(cx + dx * .72, cy + dy * .72), QPointF(cx + dx, cy + dy))
        elif i == 4:
            # CPU/system optimization: chip with pins, distinct from USB devices.
            p.drawRoundedRect(QRectF(cx - 7, cy - 7, 14, 14), 2.5, 2.5)
            for d in (-5, 0, 5):
                p.drawLine(QPointF(cx + d, cy - 11), QPointF(cx + d, cy - 7))
                p.drawLine(QPointF(cx + d, cy + 7), QPointF(cx + d, cy + 11))
                p.drawLine(QPointF(cx - 11, cy + d), QPointF(cx - 7, cy + d))
                p.drawLine(QPointF(cx + 7, cy + d), QPointF(cx + 11, cy + d))
        elif i == 7:
            # USB plug icon for device optimization.
            p.drawLine(QPointF(cx, cy + 9), QPointF(cx, cy - 5))
            p.drawLine(QPointF(cx, cy - 1), QPointF(cx - 7, cy - 7))
            p.drawLine(QPointF(cx, cy - 1), QPointF(cx + 7, cy - 7))
            p.drawLine(QPointF(cx, cy - 5), QPointF(cx, cy - 10))
            p.drawRect(QRectF(cx - 2, cy - 12, 4, 4))
            p.drawLine(QPointF(cx - 9, cy - 9), QPointF(cx - 5, cy - 5))
            p.drawLine(QPointF(cx + 9, cy - 9), QPointF(cx + 5, cy - 5))
            p.drawLine(QPointF(cx, cy + 4), QPointF(cx - 5, cy + 9))
        elif i == 5:
            # Resolution: monitor + stand.
            p.drawRoundedRect(QRectF(cx-11,cy-8,22,14),2,2)
            p.drawLine(QPointF(cx,cy+6),QPointF(cx,cy+10)); p.drawLine(QPointF(cx-6,cy+10),QPointF(cx+6,cy+10))
            p.drawLine(QPointF(cx-7,cy-4),QPointF(cx+7,cy-4))
        elif i == 6:
            # Other: toolbox.
            p.drawRoundedRect(QRectF(cx-10,cy-3,20,12),2.5,2.5)
            p.drawLine(QPointF(cx-4,cy-3),QPointF(cx-4,cy-7)); p.drawLine(QPointF(cx+4,cy-3),QPointF(cx+4,cy-7))
            p.drawLine(QPointF(cx-4,cy-7),QPointF(cx+4,cy-7)); p.drawLine(QPointF(cx-10,cy+2),QPointF(cx+10,cy+2))
        elif i == 8:
            # BIOS: motherboard / firmware chip.
            p.drawRoundedRect(QRectF(cx-7,cy-7,14,14),2,2)
            p.drawRect(QRectF(cx-3,cy-3,6,6))
            for d in (-5,0,5):
                p.drawLine(QPointF(cx+d,cy-11),QPointF(cx+d,cy-7)); p.drawLine(QPointF(cx+d,cy+7),QPointF(cx+d,cy+11))
                p.drawLine(QPointF(cx-11,cy+d),QPointF(cx-7,cy+d)); p.drawLine(QPointF(cx+7,cy+d),QPointF(cx+11,cy+d))
        elif i == 9:
            # Audio: compact speaker body with clean, correctly oriented sound waves.
            speaker = QPolygonF([
                QPointF(cx - 11, cy - 4), QPointF(cx - 5, cy - 4),
                QPointF(cx + 2, cy - 10), QPointF(cx + 2, cy + 10),
                QPointF(cx - 5, cy + 4), QPointF(cx - 11, cy + 4)
            ])
            p.setBrush(alpha(c, 35))
            p.drawPolygon(speaker)
            p.setBrush(Qt.NoBrush)
            wave1 = QPainterPath()
            wave1.moveTo(cx + 5, cy - 6)
            wave1.cubicTo(cx + 11, cy - 2, cx + 11, cy + 2, cx + 5, cy + 6)
            p.drawPath(wave1)
            wave2 = QPainterPath()
            wave2.moveTo(cx + 8, cy - 10)
            wave2.cubicTo(cx + 18, cy - 4, cx + 18, cy + 4, cx + 8, cy + 10)
            p.drawPath(wave2)
        elif i == 10:
            # License entry: key silhouette.
            p.drawEllipse(QPointF(cx - 5, cy), 5, 5)
            p.drawEllipse(QPointF(cx - 5, cy), 1.8, 1.8)
            p.drawLine(QPointF(cx, cy), QPointF(cx + 10, cy))
            p.drawLine(QPointF(cx + 6, cy), QPointF(cx + 6, cy + 4))
            p.drawLine(QPointF(cx + 9, cy), QPointF(cx + 9, cy + 3))
        else:
            p.drawRoundedRect(QRectF(cx-10,cy-8,20,13),2.5,2.5)
            p.drawLine(QPointF(cx-5,cy+9),QPointF(cx+5,cy+9)); p.drawLine(QPointF(cx,cy+5),QPointF(cx,cy+9))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        # логотип
        _draw_miloneg_mark(p, QRectF(25, 29, 42, 42), 1.0, False)
        p.setPen(QColor(TEXT))
        p.setFont(font(15, QFont.Bold, True))
        p.drawText(QPointF(78, 49), "miloneg")
        p.setPen(QColor(HEAD))
        p.setFont(font(11, QFont.Normal))
        p.drawText(QPointF(79, 66), "visuals")
        # активная «таблетка»
        r = QRectF(14, self._y, self.width() - 28, self.IH)
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(ACCENT, 30))
        p.drawRoundedRect(r, 12, 12)
        p.setPen(QPen(alpha(ACCENT, 48), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), 12, 12)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ACCENT))
        p.drawRoundedRect(QRectF(r.left(), r.top() + 10, 3, r.height() - 20), 1.5, 1.5)
        for i, name in enumerate(self.ITEMS):
            ir = QRectF(14, self.item_y(i), self.width() - 28, self.IH)
            dist = abs((self._y - self.item_y(i)) / (self.IH + self.GAP))
            act = max(0.0, 1.0 - dist)
            if i == self.hov and act < .5:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(SURF2))
                p.drawRoundedRect(ir, 15, 15)
            c = lerp(MUTED if i != self.hov else TEXT, TEXT, act)
            self._icon(p, i, ir.left() + 28, ir.center().y(), c)
            p.setPen(c)
            p.setFont(font(10.0, QFont.DemiBold if act > .5 else QFont.Medium, True))
            text_width = ir.width() - (82 if i in self.locked_indices else 56)
            p.drawText(QRectF(ir.left() + 49, ir.top(), text_width, ir.height()),
                       Qt.AlignLeft | Qt.AlignVCenter, name)
            if i in self.locked_indices:
                # Small monochrome lock glyph.
                lock_cx = ir.right() - 17
                lock_cy = ir.center().y() + 1
                p.setPen(QPen(QColor("#777777"), 1.35, Qt.SolidLine, Qt.RoundCap))
                p.setBrush(Qt.NoBrush)
                p.drawArc(QRectF(lock_cx - 4.2, lock_cy - 7.5, 8.4, 9), 0, 180 * 16)
                p.drawRoundedRect(QRectF(lock_cx - 6, lock_cy - 2.5, 12, 9), 2, 2)
        # Командная карточка горячих клавиш внизу сайдбара.
        card = QRectF(12, self.height() - 176, self.width() - 24, 164)
        p.setPen(QPen(alpha("#FFFFFF", 12), 1))
        p.setBrush(QColor(SURF))
        p.drawRoundedRect(card, 12, 12)
        p.setPen(QColor(MUTED))
        p.setFont(font(8, QFont.DemiBold, True))
        p.drawText(QRectF(card.left()+12, card.top()+8, card.width()-24, 18),
                   Qt.AlignLeft | Qt.AlignVCenter, "ГОРЯЧИЕ КЛАВИШИ")
        y = card.top() + 32
        for key, title in (("F7", "Сбросить цвета"), ("F8", "Окно настроек"),
                           ("F9", "Показать прицел"), ("F10", "Выход"),
                           ("F11", "Исходное разрешение")):
            p.setPen(QColor(MUTED))
            p.setFont(font(8.2, QFont.Medium))
            p.drawText(QRectF(card.left()+12, y-9, card.width()-62, 18),
                       Qt.AlignLeft | Qt.AlignVCenter, title)
            key_rect = QRectF(card.right()-43, y-9, 31, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(SURF3))
            p.drawRoundedRect(key_rect, 5, 5)
            p.setPen(QColor(HEAD))
            p.setFont(font(7.8, QFont.DemiBold, True))
            p.drawText(key_rect, Qt.AlignCenter, key)
            y += 21


class WinBtn(QAbstractButton):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self._h = 0.0
        self.setFixedSize(38, 38)
        self.setCursor(Qt.PointingHandCursor)
        self._a = QVariantAnimation(self)
        self._a.setDuration(140)
        self._a.valueChanged.connect(self._set)

    def _set(self, v):
        self._h = v
        self.update()

    def _go(self, to):
        self._a.stop()
        self._a.setStartValue(self._h)
        self._a.setEndValue(to)
        self._a.start()

    def enterEvent(self, e):
        self._go(1.0)

    def leaveEvent(self, e):
        self._go(0.0)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        hover = QColor(ACCENT) if self.kind == "close" else QColor(SURF3)
        p.setPen(Qt.NoPen)
        p.setBrush(lerp(QColor(0, 0, 0, 0), hover, self._h))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 12, 12)
        p.setPen(QPen(lerp(MUTED, "#ffffff", self._h), 1.8, Qt.SolidLine, Qt.RoundCap))
        c = QPointF(self.width() / 2, self.height() / 2)
        if self.kind == "close":
            p.drawLine(c + QPointF(-5, -5), c + QPointF(5, 5))
            p.drawLine(c + QPointF(-5, 5), c + QPointF(5, -5))
        else:
            p.drawLine(c + QPointF(-6, 0), c + QPointF(6, 0))


class Pages(QStackedWidget):
    def go(self, i):
        if i == self.currentIndex():
            return
        self.setCurrentIndex(i)
        w = self.currentWidget()
        eff = QGraphicsOpacityEffect(w)
        w.setGraphicsEffect(eff)
        a = QPropertyAnimation(eff, b"opacity", self)
        a.setDuration(260)
        a.setStartValue(0.0)
        a.setEndValue(1.0)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.finished.connect(lambda: w.setGraphicsEffect(None))
        a.start()
        self._a = a


# ---------- главное окно ----------
def lbl(text, size=10, weight=QFont.Normal, color=TEXT, wrap=False):
    l = QLabel(text)
    l.setFont(font(size, weight, weight >= QFont.DemiBold))
    l.setStyleSheet(f"color:{color};background:transparent")
    l.setWordWrap(wrap)
    return l


class CrosshairPixelGrid(QWidget):
    changed = Signal()
    def __init__(self, pattern=None, parent=None):
        super().__init__(parent)
        self.pattern = [list(r) for r in pattern] if pattern else [["0"]*31 for _ in range(31)]
        self.setMinimumSize(434, 434); self.setMouseTracking(True); self.setFocusPolicy(Qt.StrongFocus)
        self.sym_h = False; self.sym_v = False; self.undo_stack=[]; self.redo_stack=[]

    def snapshot(self):
        return ["".join(r) for r in self.pattern]

    def load(self, pattern):
        self.pattern = [list(r) for r in pattern]; self.update(); self.changed.emit()

    def _cell(self, pos):
        side=min(self.width(),self.height()); ox=(self.width()-side)/2; oy=(self.height()-side)/2
        x=int((pos.x()-ox)/side*31); y=int((pos.y()-oy)/side*31)
        return (x,y) if 0<=x<31 and 0<=y<31 else None

    def set_pixel(self, x, y, value):
        points={(x,y)}
        if self.sym_h: points.add((30-x,y))
        if self.sym_v: points.add((x,30-y))
        if self.sym_h and self.sym_v: points.add((30-x,30-y))
        for xx,yy in points: self.pattern[yy][xx]=value
        self.update(); self.changed.emit()

    def _draw(self, event):
        cell=self._cell(event.position())
        if cell:
            value="1" if event.buttons() & Qt.LeftButton else "0"
            self.set_pixel(cell[0],cell[1],value)

    def mousePressEvent(self,event):
        if event.button() in (Qt.LeftButton,Qt.RightButton):
            self.undo_stack.append(self.snapshot()); self.redo_stack.clear()
            cell=self._cell(event.position())
            if cell: self.set_pixel(cell[0],cell[1],"1" if event.button()==Qt.LeftButton else "0")

    def mouseMoveEvent(self,event):
        if event.buttons() & (Qt.LeftButton|Qt.RightButton): self._draw(event)

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self.snapshot()); self.load(self.undo_stack.pop())

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self.snapshot()); self.load(self.redo_stack.pop())

    def clear(self):
        self.undo_stack.append(self.snapshot()); self.redo_stack.clear()
        self.pattern=[["0"]*31 for _ in range(31)]; self.update(); self.changed.emit()

    def paintEvent(self,event):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing,False)
        side=min(self.width(),self.height()); ox=(self.width()-side)/2; oy=(self.height()-side)/2; cell=side/31
        p.fillRect(self.rect(),QColor("#101010"))
        for y,row in enumerate(self.pattern):
            for x,bit in enumerate(row):
                if bit=="1": p.fillRect(QRectF(ox+x*cell+1,oy+y*cell+1,cell-2,cell-2),QColor("#FFFFFF"))
        p.setPen(QPen(QColor("#303030"),1))
        for i in range(32):
            p.drawLine(QPointF(ox+i*cell,oy),QPointF(ox+i*cell,oy+side))
            p.drawLine(QPointF(ox,oy+i*cell),QPointF(ox+side,oy+i*cell))
        p.setPen(QPen(QColor("#777777"),2)); p.drawRect(QRectF(ox,oy,side,side))


class CrosshairPixelPreview(QWidget):
    def __init__(self, grid, color="#FFFFFF", parent=None):
        super().__init__(parent); self.grid=grid; self.scale_factor=1; self.color=color
        self.setFixedSize(220,220); self.grid_parent=grid
        self.grid.changed.connect(self.update)

    def paintEvent(self,event):
        p=QPainter(self); p.fillRect(self.rect(),QColor("#090909"))
        pat=self.grid.snapshot(); cell=max(1,int(min(self.width(),self.height())/(31*4))*self.scale_factor)
        total=cell*31; ox=(self.width()-total)//2; oy=(self.height()-total)//2
        p.setOpacity(0.9)
        ink=QColor(self.color)
        for y,row in enumerate(pat):
            for x,bit in enumerate(row):
                if bit=="1":
                    if cell > 2: p.fillRect(ox+x*cell,oy+y*cell,cell,cell,QColor("#050505"))
                    p.fillRect(ox+x*cell+(1 if cell>2 else 0),oy+y*cell+(1 if cell>2 else 0),max(1,cell-(2 if cell>2 else 0)),max(1,cell-(2 if cell>2 else 0)),ink)
        p.setPen(QPen(QColor("#383838"),1)); p.drawRect(ox,oy,total,total)


class CustomCrosshairDialog(QDialog):
    def __init__(self, state, parent=None):
        super().__init__(parent); self.setWindowTitle("Редактор прицела · 31×31"); self.resize(900,650)
        self.result_data=None
        root=QVBoxLayout(self); top=QHBoxLayout(); root.addLayout(top,1)
        left=QVBoxLayout(); top.addLayout(left,0)
        left.addWidget(lbl("РИСУНОК · ЛКМ РИСОВАТЬ · ПКМ СТИРАТЬ",9,QFont.Bold,HEAD))
        self.grid=CrosshairPixelGrid(getattr(state,"custom_pattern",None)); left.addWidget(self.grid,1)
        controls=QVBoxLayout(); top.addLayout(controls,1)
        controls.addWidget(lbl("ПРЕДПРОСМОТР",9,QFont.Bold,MUTED))
        self.preview=CrosshairPixelPreview(self.grid, state.color); controls.addWidget(self.preview,0,Qt.AlignHCenter)
        scale_row=QHBoxLayout(); scale_row.addWidget(lbl("Масштаб",8,QFont.Normal,MUTED)); self.scale=QComboBox(); self.scale.addItems(["×1","×2","×3","×4"]); scale_row.addWidget(self.scale); controls.addLayout(scale_row)
        self.scale.currentIndexChanged.connect(lambda i:(setattr(self.preview,"scale_factor",i+1),self.preview.update()))
        self.sym_h=QCheckBox("Симметрия по горизонтали"); self.sym_v=QCheckBox("Симметрия по вертикали")
        self.sym_h.setStyleSheet("color:#EAEAEA"); self.sym_v.setStyleSheet("color:#EAEAEA")
        self.sym_h.toggled.connect(lambda v:setattr(self.grid,"sym_h",v)); self.sym_v.toggled.connect(lambda v:setattr(self.grid,"sym_v",v))
        controls.addWidget(self.sym_h); controls.addWidget(self.sym_v)
        for text,fn in (("↶ Отменить · Ctrl+Z",self.grid.undo),("↷ Повторить · Ctrl+Y",self.grid.redo),("Очистить",self.grid.clear)):
            b=QPushButton(text); b.clicked.connect(fn); controls.addWidget(b)
        controls.addWidget(lbl("Непрозрачность",8,QFont.Normal,MUTED))
        self.opacity=QSlider(Qt.Horizontal); self.opacity.setRange(10,100); self.opacity.setValue(getattr(state,"opacity",100)); controls.addWidget(self.opacity)
        controls.addWidget(lbl("Смещение X",8,QFont.Normal,MUTED))
        self.offx=QSlider(Qt.Horizontal); self.offx.setRange(-100,100); self.offx.setValue(getattr(state,"offset_x",0)); controls.addWidget(self.offx)
        controls.addWidget(lbl("Смещение Y",8,QFont.Normal,MUTED))
        self.offy=QSlider(Qt.Horizontal); self.offy.setRange(-100,100); self.offy.setValue(getattr(state,"offset_y",0)); controls.addWidget(self.offy)
        center=QPushButton("Центрировать X/Y"); center.clicked.connect(lambda:(self.offx.setValue(0),self.offy.setValue(0))); controls.addWidget(center)
        self.apply_all=QCheckBox("Применить смещения ко всем формам"); self.apply_all.setChecked(True); self.apply_all.setStyleSheet("color:#EAEAEA"); controls.addWidget(self.apply_all)
        controls.addStretch(1)
        controls.addWidget(lbl("СОХРАНЁННЫЕ ПРИЦЕЛЫ",8,QFont.DemiBold,MUTED))
        saved_row=QHBoxLayout(); self.saved_combo=QComboBox(); self.saved_combo.addItem("Выбрать сохранённый…")
        self.saved_items=[]
        try:
            with open(os.path.join(BACKUP_DIR,"crosshairs.json"),"r",encoding="utf-8") as f:
                _saved_raw=json.load(f)
            if isinstance(_saved_raw,list):
                for item in _saved_raw:
                    if isinstance(item,dict) and isinstance(item.get("pattern"),list) and len(item["pattern"])==31:
                        self.saved_items.append(item)
                        self.saved_combo.addItem(str(item.get("name","Без названия")))
        except Exception: self.saved_items=[]
        load_saved=QPushButton("Загрузить"); load_saved.clicked.connect(self.load_saved_pattern)
        saved_row.addWidget(self.saved_combo,1); saved_row.addWidget(load_saved); controls.addLayout(saved_row)
        self.name=QLineEdit(); self.name.setPlaceholderText("Название прицела"); controls.addWidget(self.name)
        bottom=QHBoxLayout(); root.addLayout(bottom)
        info=lbl("Оверлей остаётся прозрачным для кликов мыши.",8,QFont.Normal,MUTED,True); bottom.addWidget(info,1)
        cancel=QPushButton("Отмена"); cancel.clicked.connect(self.reject); save=QPushButton("Сохранить прицел"); save.clicked.connect(self.accept_data)
        bottom.addWidget(cancel); bottom.addWidget(save)
        self.grid.installEventFilter(self)

    def eventFilter(self,obj,event):
        if obj is self.grid and event.type()==QEvent.KeyPress:
            if event.key()==Qt.Key_Z and event.modifiers() & Qt.ControlModifier: self.grid.undo(); return True
            if event.key()==Qt.Key_Y and event.modifiers() & Qt.ControlModifier: self.grid.redo(); return True
        return super().eventFilter(obj,event)

    def load_saved_pattern(self):
        idx=self.saved_combo.currentIndex()-1
        if 0 <= idx < len(self.saved_items):
            item=self.saved_items[idx]
            pattern=item.get("pattern")
            if isinstance(pattern,list) and len(pattern)==31 and all(isinstance(r,str) and len(r)==31 and not(set(r)-{"0","1"}) for r in pattern):
                self.grid.load(pattern); self.name.setText(str(item.get("name","")))

    def accept_data(self):
        name=self.name.text().strip() or "Мой прицел"
        if len(name)>32: QMessageBox.warning(self,"Название слишком длинное","Максимум 32 символа."); return
        pattern=self.grid.snapshot()
        if not any("1" in row for row in pattern): QMessageBox.warning(self,"Пустой прицел","Нарисуй хотя бы один пиксель."); return
        self.result_data={"name":name,"pattern":pattern,"opacity":self.opacity.value(),"offset_x":self.offx.value(),"offset_y":self.offy.value(),"apply_offsets":self.apply_all.isChecked()}
        self.accept()




class ToastNotification(QWidget):
    """Неблокирующее уведомление внутри главного окна."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFixedSize(320, 88)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(0)
        self.card = QFrame(self)
        self.card.setObjectName("MilonegToastCard")
        self.card.setStyleSheet(
            "QFrame#MilonegToastCard { background: #222222; "
            "border: 1px solid #383838; border-radius: 8px; }"
        )
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 150))
        self.card.setGraphicsEffect(shadow)
        outer.addWidget(self.card)

        layout = QHBoxLayout(self.card)
        layout.setContentsMargins(12, 9, 14, 9)
        layout.setSpacing(11)

        self.check = QLabel("✓")
        self.check.setFixedSize(24, 24)
        self.check.setAlignment(Qt.AlignCenter)
        self.check.setStyleSheet(
            "QLabel { color: #FFFFFF; background: #353535; border-radius: 12px; "
            "font-size: 15px; font-weight: 700; }"
        )
        layout.addWidget(self.check, 0, Qt.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)
        self.heading = QLabel("Код прицела скопирован")
        self.heading.setStyleSheet(
            "QLabel { color: #F4F4F4; background: transparent; "
            "font-size: 12px; font-weight: 650; border: none; }"
        )
        self.subheading = QLabel("Смещения X/Y не включены")
        self.subheading.setStyleSheet(
            "QLabel { color: #A5A5A5; background: transparent; "
            "font-size: 10px; border: none; }"
        )
        text_col.addWidget(self.heading)
        text_col.addWidget(self.subheading)
        layout.addLayout(text_col, 1)

        self.opacity_effect = QGraphicsOpacityEffect(self)
        self.opacity_effect.setOpacity(0.0)
        self.setGraphicsEffect(self.opacity_effect)

        self.fade_in = QPropertyAnimation(self.opacity_effect, b"opacity", self)
        self.fade_in.setDuration(190)
        self.fade_in.setEasingCurve(QEasingCurve.OutCubic)
        self.fade_out = QPropertyAnimation(self.opacity_effect, b"opacity", self)
        self.fade_out.setDuration(260)
        self.fade_out.setEasingCurve(QEasingCurve.InCubic)
        self.fade_out.finished.connect(self.hide)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._fade_out)
        self.hide()

    def show_toast(self, title="Код прицела скопирован",
                   subtitle="Смещения X/Y не включены"):
        self.timer.stop()
        self.fade_out.stop()
        self.fade_in.stop()
        self.heading.setText(title)
        self.subheading.setText(subtitle)
        parent = self.parentWidget()
        if parent is not None:
            self.move(max(12, parent.width() - self.width() - 12),
                      max(12, parent.height() - self.height() - 12))
        self.show()
        self.raise_()
        self.fade_in.setStartValue(float(self.opacity_effect.opacity()))
        self.fade_in.setEndValue(1.0)
        self.fade_in.start()
        self.timer.start(2800)

    def _fade_out(self):
        self.fade_in.stop()
        self.fade_out.stop()
        self.fade_out.setStartValue(float(self.opacity_effect.opacity()))
        self.fade_out.setEndValue(0.0)
        self.fade_out.start()


# ---------- Модуль 1: компьютерное зрение и прозрачный HUD ----------
class DamageCaptureThread(threading.Thread):
    """Захват экрана в отдельном потоке; игра/память процесса не читаются."""
    def __init__(self, screen_geometry, hp_region, tesseract_path="", callback=None, scale_factor=1.0):
        super().__init__(name="MilonegDamageCapture", daemon=True)
        self.screen_geometry = tuple(screen_geometry)
        self.hp_region = dict(hp_region)
        self.scale_factor = max(0.5, min(4.0, float(scale_factor)))
        self.tesseract_path = str(tesseract_path or "").strip()
        self.callback = callback
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.state = {"damage": 0, "hp": None, "shield": None,
                      "hp_flash": 0, "shield_flash": 0,
                      "hp_flash_from": None, "hp_flash_to": None,
                      "shield_flash_from": None, "shield_flash_to": None,
                      "hp_flash_until": 0.0, "shield_flash_until": 0.0,
                      "status": "Подготовка захвата экрана…", "ocr": ""}
        self._seen = []

    def stop(self):
        self.stop_event.set()

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def _publish(self, **values):
        with self.lock:
            self.state.update(values)
        if self.callback:
            try:
                self.callback()
            except Exception:
                pass

    @staticmethod
    def _bar_percent(rgb, width, height, kind):
        """Estimate filled horizontal bar from green/white (HP) or blue (shield) pixels."""
        row_runs = []
        for y in range(height):
            best = 0
            run = 0
            base = y * width * 3
            for x in range(width):
                i = base + x * 3
                r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
                if kind == "hp":
                    colored = ((g > 75 and g > r * 1.16 and g > b * 1.08) or
                               (min(r, g, b) > 185 and max(r, g, b) - min(r, g, b) < 48))
                else:
                    colored = (b > 90 and b > r * 1.24 and b > g * 1.10 and (b - r) > 35)
                if colored:
                    run += 1
                    if run > best:
                        best = run
                else:
                    run = 0
            if best >= max(6, int(width * 0.035)):
                row_runs.append(best)
        if not row_runs:
            return None
        row_runs.sort(reverse=True)
        # Several adjacent rows belong to one bar. Median of the strongest rows
        # avoids a one-pixel highlight/edge becoming a false 100% reading.
        take = row_runs[:max(1, min(8, len(row_runs)))]
        filled = sorted(take)[len(take) // 2]
        return max(0, min(100, int(round(100.0 * filled / max(1, width)))))

    def _capture_hp(self, sct, origin_x, origin_y):
        x = max(0, int(round(self.hp_region.get("x", 24) * self.scale_factor)))
        bottom = max(0, int(round(self.hp_region.get("bottom", 110) * self.scale_factor)))
        width = max(80, min(900 * int(math.ceil(self.scale_factor)), int(round(self.hp_region.get("width", 320) * self.scale_factor))))
        height = max(24, min(240 * int(math.ceil(self.scale_factor)), int(round(self.hp_region.get("height", 72) * self.scale_factor))))
        screen_w, screen_h = self.screen_geometry[2], self.screen_geometry[3]
        left = origin_x + min(x, max(0, screen_w - 1))
        top = origin_y + max(0, screen_h - bottom - height)
        width = min(width, max(1, origin_x + screen_w - left))
        height = min(height, max(1, origin_y + screen_h - top))
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        rgb = shot.rgb
        hp = self._bar_percent(rgb, shot.width, shot.height, "hp")
        shield = self._bar_percent(rgb, shot.width, shot.height, "shield")
        now = time.monotonic()
        old = self.snapshot()
        changes = {}
        for key, old_key, flash_key, until_key in (
            ("hp", "hp", "hp_flash", "hp_flash_until"),
            ("shield", "shield", "shield_flash", "shield_flash_until"),
        ):
            value = hp if key == "hp" else shield
            previous = old.get(old_key)
            if value is not None and previous is not None and value != previous:
                changes[flash_key] = -1 if value < previous else 1
                changes[flash_key + "_from"] = previous
                changes[flash_key + "_to"] = value
                changes[until_key] = now + 0.5
            if value is not None:
                changes[key] = value
        if changes:
            self._publish(**changes)

    def _damage_ocr(self, sct, screen_x, screen_y, screen_w, screen_h, pytesseract, Image):
        cx = screen_x + screen_w // 2
        cy = screen_y + screen_h // 2
        width, height = 440, 320
        left = cx - width // 2
        top = cy - height // 2
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        image = Image.frombytes("RGB", (shot.width, shot.height), shot.rgb)
        src = image.load()
        mask = Image.new("L", image.size, 0)
        dst = mask.load()
        for y in range(image.height):
            for x in range(image.width):
                r, g, b = src[x, y]
                white = min(r, g, b) > 188 and max(r, g, b) - min(r, g, b) < 58
                red = r > 150 and r > g * 1.38 and r > b * 1.30
                blue = b > 130 and b > r * 1.22 and b > g * 1.14
                if white or red or blue:
                    dst[x, y] = 255
        # Slight enlargement improves small damage-number OCR without reading game files.
        try:
            from PIL import ImageFilter
            mask = mask.resize((width * 2, height * 2)).filter(ImageFilter.MedianFilter(3))
        except Exception:
            mask = mask.resize((width * 2, height * 2))
        data = pytesseract.image_to_data(
            mask, output_type=pytesseract.Output.DICT,
            config="--psm 11 -c tessedit_char_whitelist=0123456789",
            timeout=0.28
        )
        now = time.monotonic()
        additions = 0
        for i, raw in enumerate(data.get("text", [])):
            text = str(raw).strip()
            if not text.isdigit() or len(text) > 4:
                continue
            try:
                confidence = float(data.get("conf", ["-1"])[i])
                value = int(text)
                bx = (int(data["left"][i]) + int(data["width"][i]) / 2) / 2.0
                by = (int(data["top"][i]) + int(data["height"][i]) / 2) / 2.0
            except Exception:
                continue
            if confidence < 42 or not 1 <= value <= 9999:
                continue
            duplicate = any(v == value and now - t < 1.15 and
                            ((bx - px) ** 2 + (by - py) ** 2) ** 0.5 < 42
                            for v, px, py, t in self._seen)
            if not duplicate:
                additions += value
                self._seen.append((value, bx, by, now))
        self._seen = [(v, x, y, t) for v, x, y, t in self._seen if now - t < 1.4]
        if additions:
            self._publish(damage=self.snapshot().get("damage", 0) + additions)

    def run(self):
        if not IS_WIN:
            self._publish(status="Оверлей захвата доступен только в Windows.")
            return
        try:
            import mss
        except Exception as exc:
            self._publish(status=(f"Не установлен mss: {exc}. Установи пакет командой: "
                                  f'"{sys.executable}" -m pip install mss Pillow pytesseract'))
            return
        pytesseract = None
        Image = None
        try:
            import pytesseract as _pt
            from PIL import Image as _Image
            pytesseract, Image = _pt, _Image
            if self.tesseract_path:
                if os.path.isfile(self.tesseract_path):
                    pytesseract.pytesseract.tesseract_cmd = self.tesseract_path
                else:
                    pytesseract = None
                    self._publish(ocr="Путь к tesseract.exe не найден; HP/щит продолжают работать.")
            elif shutil.which("tesseract") is None:
                pytesseract = None
                self._publish(ocr="Для урона нужен Tesseract OCR; HP/щит продолжают работать.")
        except Exception:
            self._publish(ocr="Нет pytesseract/Pillow. Установи их для распознавания урона.")
        try:
            if pytesseract is not None:
                try:
                    version = pytesseract.get_tesseract_version()
                    self._publish(ocr=f"OCR готов: Tesseract {version}")
                except Exception as exc:
                    pytesseract = None
                    self._publish(ocr=f"Tesseract не запускается: {exc}. HP/щит продолжают работать.")
            if pytesseract is None:
                self._publish(ocr="OCR недоступен; активен только анализ HP/щита.")
            geom = self.screen_geometry
            sx, sy, sw, sh = geom
            user32 = ctypes.windll.user32
            left_down = False
            last_release = 0.0
            last_hp = 0.0
            last_ocr = 0.0
            self._publish(status="Захват активен. Игра и её память не читаются.")
            with mss.mss() as sct:
                while not self.stop_event.is_set():
                    now = time.monotonic()
                    down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
                    if down and not left_down:
                        self._publish(damage=0)
                        self._seen.clear()
                    if left_down and not down:
                        last_release = now
                    left_down = down
                    if not down and last_release and now - last_release >= 1.5:
                        if self.snapshot().get("damage", 0) != 0:
                            self._publish(damage=0)
                        last_release = 0.0
                        self._seen.clear()
                    if now - last_hp >= 0.16:
                        try:
                            self._capture_hp(sct, sx, sy)
                        except Exception as exc:
                            self._publish(status=f"Ошибка чтения области HP/щита: {exc}")
                        last_hp = now
                    if down and pytesseract is not None and now - last_ocr >= 0.12:
                        try:
                            self._damage_ocr(sct, sx, sy, sw, sh, pytesseract, Image)
                        except Exception as exc:
                            self._publish(ocr=f"OCR: {exc}")
                        last_ocr = now
                    self.stop_event.wait(0.025)
        except Exception as exc:
            self._publish(status=f"Ошибка захвата экрана: {exc}")


class DamageHUD(QWidget):
    """Always-on-top, click-through transparent overlay for damage and horizontal HP/shield bars."""
    def __init__(self, geometry, state=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.st = state
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setGeometry(*geometry)
        self.state = {"damage": 0, "hp": None, "shield": None,
                      "hp_flash": 0, "shield_flash": 0,
                      "hp_flash_from": None, "hp_flash_to": None,
                      "shield_flash_from": None, "shield_flash_to": None,
                      "hp_flash_until": 0.0, "shield_flash_until": 0.0}

    def showEvent(self, event):
        super().showEvent(event)
        if IS_WIN:
            try:
                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
                set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
                get_long.restype = ctypes.c_ssize_t
                get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
                set_long.restype = ctypes.c_ssize_t
                set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
                ex = get_long(hwnd, -20)
                ex |= 0x00000020 | 0x00080000 | 0x00000008 | 0x08000000
                set_long(hwnd, -20, ex)
                user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                user32.SetWindowPos.restype = ctypes.c_int
                user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0,
                                    0x0001 | 0x0002 | 0x0010 | 0x0040)
            except Exception:
                pass

    def set_state(self, state):
        self.state.update(state)
        self.update()

    def _setting(self, name, fallback):
        try:
            return getattr(self.st, name)
        except Exception:
            return fallback

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        now = time.monotonic()
        cx, cy = self.width() / 2, self.height() / 2

        # Damage number sits outside the OCR crop so the HUD cannot count itself.
        damage = int(self.state.get("damage", 0) or 0)
        if damage:
            damage_color = QColor(self._setting("damage_color", "#F2F2F2"))
            damage_size = max(12, min(48, int(self._setting("damage_size", 22))))
            rect = QRectF(cx + 226, cy - damage_size * 0.75, 220, damage_size * 2.0)
            p.setFont(font(damage_size, QFont.Bold, True))
            p.setPen(QPen(QColor(0, 0, 0, 220), max(2.0, damage_size / 7.0)))
            p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, str(damage))
            p.setPen(damage_color)
            p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, str(damage))

        hp = self.state.get("hp")
        shield = self.state.get("shield")
        hp_color = QColor(self._setting("hud_hp_color", "#FFFFFF"))
        shield_color = QColor(self._setting("hud_shield_color", "#6EA6E8"))
        loss_color = QColor(self._setting("hud_loss_color", "#E75B5B"))
        gain_color = QColor(self._setting("hud_gain_color", "#63C98A"))

        # Minimal horizontal HP/shield bars: no panel, no track fill and no HP/SH labels.
        # Percentages are painted directly over the colored bars.
        bar_width = 184
        bar_height = 13
        left = cx - bar_width / 2
        first_y = cy + 56
        rows = (
            (hp, hp_color, "hp_flash"),
            (shield, shield_color, "shield_flash"),
        )
        for index, (value, fill_color, flash_key) in enumerate(rows):
            y = first_y + index * 19
            track = QRectF(left, y, bar_width, bar_height)

            if value is not None:
                frac = max(0.0, min(1.0, float(value) / 100.0))
                fill_width = bar_width * frac
                if fill_width > 0:
                    p.setPen(Qt.NoPen)
                    p.setBrush(fill_color)
                    p.drawRect(QRectF(left, y, fill_width, bar_height))

                flash_until = float(self.state.get(flash_key + "_until", 0) or 0)
                flash = int(self.state.get(flash_key, 0) or 0)
                flash_from = self.state.get(flash_key + "_from")
                flash_to = self.state.get(flash_key + "_to")
                if flash and now < flash_until and flash_from is not None and flash_to is not None:
                    old_x = bar_width * max(0.0, min(1.0, float(flash_from) / 100.0))
                    new_x = bar_width * max(0.0, min(1.0, float(flash_to) / 100.0))
                    segment_x = left + min(old_x, new_x)
                    segment_w = abs(new_x - old_x)
                    if segment_w > 0:
                        p.setBrush(loss_color if flash < 0 else gain_color)
                        p.drawRect(QRectF(segment_x, y, segment_w, bar_height))

            # Transparent track: only a faint outline, no dark fill or surrounding panel.
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(235, 235, 235, 95), 0.8))
            p.drawRect(track)

            value_text = "--%" if value is None else f"{max(0, min(100, int(value)))}%"
            p.setFont(font(8, QFont.Bold, True))
            p.setPen(QPen(QColor(0, 0, 0, 210), 2.2))
            p.drawText(track.adjusted(1, 0, -1, 0), Qt.AlignCenter, value_text)
            p.setPen(QColor(255, 255, 255, 245))
            p.drawText(track.adjusted(1, 0, -1, 0), Qt.AlignCenter, value_text)



# ---------- Модуль 2: WASAPI Process Loopback + DSP ----------
class AudioDSP:
    """Low-latency biquad EQ and dynamics compressor for stereo float32 samples."""
    FREQUENCIES = (32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
    def __init__(self):
        self.lock = threading.Lock()
        self.gains = [0.0] * 10
        self.comp = {"threshold": -28.0, "ratio": 4.0, "attack": 10.0,
                     "release": 120.0, "makeup": 4.0}
        self.sample_rate = 48000.0
        self.states = [{"x1": [0.0, 0.0], "x2": [0.0, 0.0],
                        "y1": [0.0, 0.0], "y2": [0.0, 0.0]} for _ in self.FREQUENCIES]
        self.envelope = 0.0
        self._lfilter = None
        self._lfilter_checked = True
        try:
            from scipy.signal import lfilter as _scipy_lfilter
            self._lfilter = _scipy_lfilter
        except Exception:
            self._lfilter = None

    def set_gain(self, index, value):
        with self.lock:
            self.gains[int(index)] = max(-18.0, min(18.0, float(value)))

    def set_compressor(self, key, value):
        if key not in self.comp:
            return
        with self.lock:
            self.comp[key] = float(value)

    def process(self, samples, np):
        data = np.asarray(samples, dtype=np.float32).copy()
        if data.ndim != 2 or data.shape[1] != 2:
            raise ValueError("DSP ожидает stereo float32 PCM.")
        with self.lock:
            gains = list(self.gains)
            comp = dict(self.comp)
        fs = self.sample_rate
        for band, (freq, gain_db) in enumerate(zip(self.FREQUENCIES, gains)):
            if abs(gain_db) < 0.02 or freq >= fs * 0.49:
                continue
            A = 10.0 ** (gain_db / 40.0)
            omega = 2.0 * math.pi * freq / fs
            alpha = math.sin(omega) / (2.0 * 1.0)
            cosw = math.cos(omega)
            a0 = 1.0 + alpha / A
            b0 = (1.0 + alpha * A) / a0
            b1 = (-2.0 * cosw) / a0
            b2 = (1.0 - alpha * A) / a0
            a1 = (-2.0 * cosw) / a0
            a2 = (1.0 - alpha / A) / a0
            st = self.states[band]
            if self._lfilter is not None:
                coeff_b = [b0, b1, b2]
                coeff_a = [1.0, a1, a2]
                for ch in range(2):
                    zi = [st["x1"][ch], st["x2"][ch]]
                    # lfilter zi is output-state, so retain it separately from the fallback state.
                    if "zi" not in st:
                        st["zi"] = [[0.0, 0.0], [0.0, 0.0]]
                    filtered, zf = self._lfilter(coeff_b, coeff_a, data[:, ch], zi=st["zi"][ch])
                    data[:, ch] = filtered
                    st["zi"][ch] = zf
            else:
                for n in range(data.shape[0]):
                    for ch in range(2):
                        x = float(data[n, ch])
                        y = b0 * x + b1 * st["x1"][ch] + b2 * st["x2"][ch] - a1 * st["y1"][ch] - a2 * st["y2"][ch]
                        st["x2"][ch], st["x1"][ch] = st["x1"][ch], x
                        st["y2"][ch], st["y1"][ch] = st["y1"][ch], y
                        data[n, ch] = y
        threshold = max(-60.0, min(0.0, comp["threshold"]))
        ratio = max(1.0, min(12.0, comp["ratio"]))
        attack = max(1.0, min(100.0, comp["attack"]))
        release = max(10.0, min(1000.0, comp["release"]))
        makeup = 10.0 ** (max(0.0, min(24.0, comp["makeup"])) / 20.0)
        atk = math.exp(-1.0 / (attack * 0.001 * fs))
        rel = math.exp(-1.0 / (release * 0.001 * fs))
        for n in range(data.shape[0]):
            peak = max(abs(float(data[n, 0])), abs(float(data[n, 1])))
            coeff = atk if peak > self.envelope else rel
            self.envelope = coeff * self.envelope + (1.0 - coeff) * peak
            level_db = 20.0 * math.log10(max(self.envelope, 1e-8))
            if level_db > threshold:
                compressed_db = threshold + (level_db - threshold) / ratio
                gain = 10.0 ** ((compressed_db - level_db) / 20.0)
            else:
                gain = 1.0
            data[n, 0] *= gain * makeup
            data[n, 1] *= gain * makeup
        return np.clip(data, -1.0, 1.0)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_text(cls, value):
        raw = __import__("uuid").UUID(value).bytes_le
        return cls.from_buffer_copy(raw)


class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", ctypes.c_uint16), ("nChannels", ctypes.c_uint16),
                ("nSamplesPerSec", ctypes.c_uint32), ("nAvgBytesPerSec", ctypes.c_uint32),
                ("nBlockAlign", ctypes.c_uint16), ("wBitsPerSample", ctypes.c_uint16),
                ("cbSize", ctypes.c_uint16)]


class _PROCESS_LOOPBACK_PARAMS(ctypes.Structure):
    _fields_ = [("TargetProcessId", ctypes.c_uint32), ("ProcessLoopbackMode", ctypes.c_int32)]


class _AUDIOCLIENT_ACTIVATION_PARAMS(ctypes.Structure):
    _fields_ = [("ActivationType", ctypes.c_int32), ("ProcessLoopbackParams", _PROCESS_LOOPBACK_PARAMS)]


class _BLOB(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("pBlobData", ctypes.POINTER(ctypes.c_ubyte))]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_uint16), ("wReserved1", ctypes.c_uint16),
                ("wReserved2", ctypes.c_uint16), ("wReserved3", ctypes.c_uint16),
                ("blob", _BLOB)]


_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)


class _CompletionCallbackObject(ctypes.Structure):
    pass


class _CompletionCallbackVTable(ctypes.Structure):
    _fields_ = [("QueryInterface", _WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))),
                ("AddRef", _WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)),
                ("Release", _WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)),
                ("ActivateCompleted", _WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p))]

_CompletionCallbackObject._fields_ = [("lpVtbl", ctypes.POINTER(_CompletionCallbackVTable)), ("refs", ctypes.c_long)]


class NativeProcessLoopback:
    """Native ActivateAudioInterfaceAsync process-loopback capture (48 kHz stereo float)."""
    IID_IUNKNOWN = _GUID.from_text("00000000-0000-0000-C000-000000000046")
    IID_IAUDIOCLIENT = _GUID.from_text("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
    IID_CAPTURECLIENT = _GUID.from_text("C8ADBD64-E71E-48a0-A4DE-185C395CD317")
    IID_COMPLETION = _GUID.from_text("41D949AB-9862-444A-80F6-C261334DA5EB")

    def __init__(self, pid, stop_event, output_stream, dsp):
        self.pid = int(pid)
        self.stop_event = stop_event
        self.output_stream = output_stream
        self.dsp = dsp
        self.audio_client = ctypes.c_void_p()
        self.capture_client = ctypes.c_void_p()
        self.event_handle = None
        self.mmdevapi = None
        self._callbacks = []
        self._cb_object = None
        self._cb_vtable = None
        self._cb_event = threading.Event()
        self._cb_error = None

    @staticmethod
    def _com_method(pointer, index, restype, argtypes):
        vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proc = _WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])
        return proc

    @classmethod
    def _check_hr(cls, hr, operation):
        if int(hr) < 0:
            raise OSError(f"{operation}: HRESULT 0x{int(hr) & 0xFFFFFFFF:08X}")

    def _activate(self):
        hr_type = ctypes.c_int32
        def query_interface(this, riid, ppv):
            try:
                wanted = ctypes.string_at(riid, ctypes.sizeof(_GUID))
                if wanted not in (bytes(self.IID_IUNKNOWN), bytes(self.IID_COMPLETION)):
                    ppv[0] = None
                    return -2147467262  # E_NOINTERFACE
                ppv[0] = ctypes.cast(this, ctypes.c_void_p).value
                self._cb_object.refs += 1
                return 0
            except Exception:
                return -2147467259
        def add_ref(this):
            self._cb_object.refs += 1
            return int(self._cb_object.refs)
        def release(this):
            self._cb_object.refs = max(1, int(self._cb_object.refs) - 1)
            return int(self._cb_object.refs)
        def completed(this, operation):
            try:
                get_result = self._com_method(operation, 3, hr_type,
                                              [ctypes.POINTER(hr_type), ctypes.POINTER(ctypes.c_void_p)])
                activation_hr = hr_type(0)
                interface = ctypes.c_void_p()
                result_hr = get_result(operation, ctypes.byref(activation_hr), ctypes.byref(interface))
                self._check_hr(result_hr, "GetActivateResult")
                self._check_hr(activation_hr.value, "Активация IAudioClient")
                self.audio_client = interface
            except Exception as exc:
                self._cb_error = exc
            finally:
                self._cb_event.set()
            return 0
        self._callbacks = [
            _WINFUNCTYPE(hr_type, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(query_interface),
            _WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(add_ref),
            _WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(release),
            _WINFUNCTYPE(hr_type, ctypes.c_void_p, ctypes.c_void_p)(completed),
        ]
        self._cb_vtable = _CompletionCallbackVTable(*self._callbacks)
        self._cb_object = _CompletionCallbackObject(ctypes.pointer(self._cb_vtable), 1)
        self.mmdevapi = ctypes.WinDLL("Mmdevapi.dll")
        activate = self.mmdevapi.ActivateAudioInterfaceAsync
        activate.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_GUID), ctypes.POINTER(_PROPVARIANT),
                             ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        activate.restype = hr_type
        params = _AUDIOCLIENT_ACTIVATION_PARAMS(1, _PROCESS_LOOPBACK_PARAMS(self.pid, 0))
        prop = _PROPVARIANT()
        prop.vt = 65  # VT_BLOB
        prop.blob.cbSize = ctypes.sizeof(params)
        prop.blob.pBlobData = ctypes.cast(ctypes.byref(params), ctypes.POINTER(ctypes.c_ubyte))
        self._activation_params = params
        self._activation_prop = prop
        operation = ctypes.c_void_p()
        callback_ptr = ctypes.cast(ctypes.pointer(self._cb_object), ctypes.c_void_p)
        hr = activate("VAD\\Process_Loopback", ctypes.byref(self.IID_IAUDIOCLIENT),
                      ctypes.byref(prop), callback_ptr, ctypes.byref(operation))
        self._check_hr(hr, "ActivateAudioInterfaceAsync")
        if not self._cb_event.wait(10.0):
            raise TimeoutError("WASAPI Process Loopback: тайм-аут активации аудиоинтерфейса.")
        if operation:
            try:
                release_operation = self._com_method(operation, 2, ctypes.c_uint32, [])
                release_operation(operation)
            except Exception:
                pass
        if self._cb_error:
            raise RuntimeError(str(self._cb_error))
        if not self.audio_client:
            raise RuntimeError("Windows не вернула IAudioClient.")

    def start(self):
        if not IS_WIN:
            raise RuntimeError("WASAPI Process Loopback доступен только в Windows.")
        if sys.getwindowsversion().build < 19041:
            raise RuntimeError(f"Требуется Windows 10 20H1 (build 19041) или новее; обнаружена {sys.getwindowsversion().build}.")
        self._activate()
        # Shared-mode 48 kHz stereo IEEE float; AUTOCONVERTPCM lets Windows adapt source streams.
        fmt = _WAVEFORMATEX(3, 2, 48000, 48000 * 2 * 4, 2 * 4, 32, 0)
        flags = 0x00020000 | 0x00040000 | 0x80000000
        initialize = self._com_method(self.audio_client, 3, ctypes.c_int32,
            [ctypes.c_int32, ctypes.c_uint32, ctypes.c_int64, ctypes.c_int64,
             ctypes.POINTER(_WAVEFORMATEX), ctypes.POINTER(_GUID)])
        hr = initialize(self.audio_client, 0, flags, 0, 0, ctypes.byref(fmt), None)
        self._check_hr(hr, "IAudioClient.Initialize")
        kernel = ctypes.windll.kernel32
        kernel.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
        kernel.CreateEventW.restype = ctypes.c_void_p
        self.event_handle = kernel.CreateEventW(None, 0, 0, None)
        if not self.event_handle:
            raise ctypes.WinError()
        set_event = self._com_method(self.audio_client, 13, ctypes.c_int32, [ctypes.c_void_p])
        self._check_hr(set_event(self.audio_client, self.event_handle), "IAudioClient.SetEventHandle")
        get_service = self._com_method(self.audio_client, 14, ctypes.c_int32,
                                       [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)])
        self.capture_client = ctypes.c_void_p()
        self._check_hr(get_service(self.audio_client, ctypes.byref(self.IID_CAPTURECLIENT),
                                   ctypes.byref(self.capture_client)), "IAudioClient.GetService(IAudioCaptureClient)")
        start = self._com_method(self.audio_client, 10, ctypes.c_int32, [])
        self._check_hr(start(self.audio_client), "IAudioClient.Start")

    def capture_loop(self, np):
        kernel = ctypes.windll.kernel32
        wait = kernel.WaitForSingleObject
        wait.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        wait.restype = ctypes.c_uint32
        while not self.stop_event.is_set():
            result = wait(self.event_handle, 200)
            if result != 0:
                continue
            next_size = self._com_method(self.capture_client, 5, ctypes.c_int32, [ctypes.POINTER(ctypes.c_uint32)])
            get_buffer = self._com_method(self.capture_client, 3, ctypes.c_int32,
                [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                 ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64)])
            release_buffer = self._com_method(self.capture_client, 4, ctypes.c_int32, [ctypes.c_uint32])
            while True:
                available = ctypes.c_uint32(0)
                self._check_hr(next_size(self.capture_client, ctypes.byref(available)), "IAudioCaptureClient.GetNextPacketSize")
                if not available.value:
                    break
                data_ptr = ctypes.c_void_p()
                frames = ctypes.c_uint32(0)
                flags = ctypes.c_uint32(0)
                device_pos = ctypes.c_uint64(0)
                qpc_pos = ctypes.c_uint64(0)
                self._check_hr(get_buffer(self.capture_client, ctypes.byref(data_ptr), ctypes.byref(frames),
                    ctypes.byref(flags), ctypes.byref(device_pos), ctypes.byref(qpc_pos)), "IAudioCaptureClient.GetBuffer")
                try:
                    if flags.value & 0x2:
                        samples = np.zeros((frames.value, 2), dtype=np.float32)
                    else:
                        raw = ctypes.string_at(data_ptr, frames.value * 2 * 4)
                        samples = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()
                    processed = self.dsp.process(samples, np)
                    if processed.size:
                        self.output_stream.write(processed)
                finally:
                    self._check_hr(release_buffer(self.capture_client, frames.value), "IAudioCaptureClient.ReleaseBuffer")

    def close(self):
        try:
            if self.audio_client:
                stop = self._com_method(self.audio_client, 11, ctypes.c_int32, [])
                stop(self.audio_client)
        except Exception:
            pass
        for pointer in (self.capture_client, self.audio_client):
            try:
                if pointer:
                    release = self._com_method(pointer, 2, ctypes.c_uint32, [])
                    release(pointer)
            except Exception:
                pass
        if self.event_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self.event_handle)
            except Exception:
                pass
            self.event_handle = None


def _find_process_pid(exe_name):
    target = os.path.basename(str(exe_name).strip()).lower()
    if not target:
        raise ValueError("Укажи имя игрового процесса, например game.exe.")
    if not target.endswith(".exe"):
        target += ".exe"
    try:
        raw = subprocess.check_output(["tasklist", "/FO", "CSV", "/NH"],
                                      text=True, encoding="utf-8", errors="replace", timeout=8)
    except Exception as exc:
        raise RuntimeError(f"Не удалось получить список процессов: {exc}")
    import csv
    for row in csv.reader(raw.splitlines()):
        if len(row) >= 2 and row[0].strip().lower() == target:
            try:
                return int(row[1].replace(",", "").strip())
            except ValueError:
                continue
    raise ProcessLookupError(f"Процесс {target} не найден. Сначала запусти игру.")


class WASAPIProcessAudioEngine(threading.Thread):
    """Process Loopback -> DSP -> default WASAPI output; mutes and restores app session volume."""
    def __init__(self, process_name, dsp):
        super().__init__(name="MilonegWASAPIProcessAudio", daemon=True)
        self.process_name = process_name
        self.dsp = dsp
        self.stop_event = threading.Event()
        self.status = "Подготовка WASAPI…"
        self.error = ""
        self._saved_volumes = []
        self._native_capture = None
        self._output = None

    def stop(self):
        self.stop_event.set()

    def _mute_matching_sessions(self):
        try:
            from pycaw.pycaw import AudioUtilities
        except Exception as exc:
            raise RuntimeError(
                "Для безопасного приглушения/восстановления громкости не хватает pycaw/comtypes. "
                f'Выполни: "{sys.executable}" -m pip install pycaw comtypes. Детали: {exc}'
            )
        target = os.path.basename(self.process_name).lower()
        matches = []
        for session in AudioUtilities.GetAllSessions():
            try:
                proc = session.Process
                if proc is None or proc.name().lower() != target:
                    continue
                volume = session.SimpleAudioVolume
                old_volume = float(volume.GetMasterVolume())
                old_mute = bool(volume.GetMute())
                matches.append((volume, old_volume, old_mute))
            except Exception:
                continue
        if not matches:
            raise RuntimeError("Аудиосессия процесса не найдена. Запусти игру и дождись появления её звука.")
        self._saved_volumes = matches
        try:
            for volume, old_volume, old_mute in matches:
                volume.SetMute(1, None)
                volume.SetMasterVolume(0.0, None)
        except Exception:
            self._restore_volumes()
            raise RuntimeError("Windows не разрешила приглушить оригинальный звук процесса.")

    def _restore_volumes(self):
        errors = []
        for volume, old_volume, old_mute in self._saved_volumes:
            try:
                volume.SetMasterVolume(old_volume, None)
                volume.SetMute(1 if old_mute else 0, None)
            except Exception as exc:
                errors.append(str(exc))
        self._saved_volumes.clear()
        if errors:
            self.error = "Не удалось восстановить часть исходной громкости: " + "; ".join(errors[:3])

    @staticmethod
    def _wasapi_output_device(sd):
        hostapis = sd.query_hostapis()
        devices = sd.query_devices()
        preferred = None
        try:
            default_out = sd.default.device[1]
        except Exception:
            default_out = None
        for host_index, api in enumerate(hostapis):
            if "wasapi" not in str(api.get("name", "")).lower():
                continue
            if default_out is not None and default_out >= 0:
                try:
                    dev = devices[int(default_out)]
                    if int(dev["hostapi"]) == host_index and int(dev["max_output_channels"]) >= 2:
                        return int(default_out)
                except Exception:
                    pass
            for dev_index in api.get("devices", []):
                try:
                    dev = devices[int(dev_index)]
                    if int(dev["max_output_channels"]) >= 2:
                        preferred = int(dev_index)
                        if int(dev_index) == int(api.get("default_output_device", -2)):
                            return preferred
                except Exception:
                    continue
        if preferred is None:
            raise RuntimeError("В PortAudio не найден WASAPI-выход. Установи sounddevice/PortAudio с Windows WASAPI.")
        return preferred

    def run(self):
        capture = None
        co_initialized = False
        try:
            if not IS_WIN:
                raise RuntimeError("Аудиодвижок доступен только в Windows.")
            if sys.getwindowsversion().build < 19041:
                raise RuntimeError(f"WASAPI Process Loopback требует Windows 10 20H1 (build 19041)+; у тебя {sys.getwindowsversion().build}.")
            try:
                import numpy as np
                import sounddevice as sd
            except Exception as dep_exc:
                raise RuntimeError(f"Не хватает numpy/sounddevice. Выполни: \"{sys.executable}\" -m pip install numpy sounddevice. Детали: {dep_exc}")
            try:
                import comtypes
                comtypes.CoInitializeEx(0)  # COINIT_MULTITHREADED
                co_initialized = True
            except Exception:
                pass
            pid = _find_process_pid(self.process_name)
            output_device = self._wasapi_output_device(sd)
            self._output = sd.OutputStream(device=output_device, samplerate=48000,
                channels=2, dtype="float32", blocksize=480, latency="low")
            self._output.start()
            capture = NativeProcessLoopback(pid, self.stop_event, self._output, self.dsp)
            self._native_capture = capture
            capture.start()
            self._mute_matching_sessions()
            self.status = f"Активно: {os.path.basename(self.process_name)} · PID {pid} · WASAPI 48 kHz · DSP"
            capture.capture_loop(np)
        except Exception as exc:
            self.error = str(exc)
            self.status = "Ошибка аудиодвижка: " + self.error
        finally:
            self.stop_event.set()
            if capture:
                try:
                    capture.close()
                except Exception:
                    pass
            self._restore_volumes()
            if self._output:
                try:
                    self._output.stop()
                    self._output.close()
                except Exception:
                    pass
                self._output = None
            if co_initialized:
                try:
                    import comtypes
                    comtypes.CoUninitialize()
                except Exception:
                    pass
            if not self.error:
                self.status = "Остановлено. Исходная громкость процесса восстановлена."
            elif "восстановить" in self.error.lower():
                self.status += " · " + self.error


class Window(QWidget):
    def __init__(self, st, overlay=None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Window)
        self.st = st
        self.overlay = overlay
        self.license_manager = LicenseManager()
        self.orig_res = current_res()
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("MILONEG VISUALS")
        icon_path = os.path.join(RESOURCE_DIR, "assets", "miloneg_m.ico")
        if os.path.isfile(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        # Прямоугольное 16:9 окно; на небольших экранах масштабируется целиком.
        screen = QGuiApplication.primaryScreen()
        ag = screen.availableGeometry()
        scale = min(1.0, (ag.width() - 24) / 1280.0, (ag.height() - 24) / 720.0)
        win_w, win_h = int(1280 * scale), int(720 * scale)
        self.resize(win_w, win_h)
        self.move(
            ag.x() + (ag.width() - win_w) // 2,
            ag.y() + (ag.height() - win_h) // 2
        )
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.side = Sidebar()
        self.side.setObjectName("PrimarySidebar")
        outer.addWidget(self.side)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 20, 20)
        col.setSpacing(0)
        outer.addLayout(col, 1)

        bar = QHBoxLayout()
        # Воздух между заголовком, служебной инструкцией, темой и системными кнопками.
        bar.setContentsMargins(14, 16, 10, 14)
        bar.setSpacing(12)
        title_stack = QVBoxLayout()
        title_stack.setContentsMargins(0, 0, 0, 0)
        title_stack.setSpacing(2)
        self.title = lbl(Sidebar.ITEMS[0], 19, QFont.DemiBold)
        title_stack.addWidget(self.title)
        bar.addLayout(title_stack)
        bar.addStretch(1)
        mn, cl = WinBtn("min"), WinBtn("close")
        mn.clicked.connect(self.showMinimized)
        cl.clicked.connect(QApplication.instance().quit)
        bar.addWidget(mn)
        bar.addWidget(cl)
        col.addLayout(bar)

        self.other_pool = QThreadPool(self)
        self.other_pool.setMaxThreadCount(3)
        self._other_tasks = []
        self.pages = Pages()
        self.pages.setObjectName("WorkspacePages")
        col.addWidget(self.pages, 1)
        self.pages.addWidget(self.build_home_page())
        self.pages.addWidget(self.build_cross())
        self.pages.addWidget(self.build_gfx())
        self.pages.addWidget(self.build_opt_page())
        self.pages.addWidget(self.build_pc_opt_page())
        self.pages.addWidget(self.build_res())
        self.pages.addWidget(self.build_other_page())
        self.pages.addWidget(self.build_device_opt_page())
        self.pages.addWidget(self.build_bios_page())
        # The standalone "Урон и ХП" sidebar plaque/page is intentionally removed.
        # The audio page now follows BIOS directly and stays aligned with Sidebar.ITEMS.
        self.pages.addWidget(self.build_audio_page())
        self.pages.addWidget(self.build_license_page())
        self.bios_tasks = []
        self._bios_checked_once = False
        self.other_bridge = OtherToolsBridge(self)
        self.other_bridge.status.connect(self._set_other_status)
        self.other_config = read_other_config()
        self.rob_watcher = RobRunProcessWatcher(on_status=self.other_bridge.status.emit)
        self.side.changed.connect(self.on_tab)
        st.changed.connect(self.sync)
        self.side.locked_indices = set() if self.license_manager.active else set(LICENSE_PREMIUM_PAGES)
        # Бесплатная версия открывается сразу на вкладке «Графика».
        self.side.select(2, emit=False)
        self.pages.setCurrentIndex(2)
        self.title.setText("Графика")
        self.sync()
        self._license_expiration_handled = False
        self._license_timer = QTimer(self)
        self._license_timer.setInterval(1000)
        self._license_timer.timeout.connect(self._periodic_license_check)
        self._license_timer.start()
        self.copy_toast = ToastNotification(self)
        self.damage_worker = None
        self.damage_hud = None
        self.damage_state_timer = QTimer(self)
        self.damage_state_timer.setInterval(100)
        self.damage_state_timer.timeout.connect(self._poll_damage_state)
        self.audio_dsp = AudioDSP()
        self.audio_engine = None
        self.audio_status_timer = QTimer(self)
        self.audio_status_timer.setInterval(350)
        self.audio_status_timer.timeout.connect(self._poll_audio_status)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        p.setPen(QPen(QColor("#292929"), 1))
        p.setBrush(QColor("#080808"))
        p.drawRoundedRect(r, 18, 18)
        glow = QRadialGradient(QPointF(self.width() * .96, self.height() * .88), self.width() * .62)
        glow.setColorAt(0, QColor(255, 255, 255, 14))
        glow.setColorAt(1, QColor(255, 255, 255, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawRoundedRect(r, 18, 18)

    def _module_card(self, title, description=""):
        card = Card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(9)
        lay.addWidget(lbl(title, 12, QFont.DemiBold, HEAD))
        if description:
            lay.addWidget(lbl(description, 8, QFont.Normal, MUTED, True))
        return card, lay

    def build_damage_overlay_page(self):
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(2, 2, 0, 0)
        root.setSpacing(10)
        head, hl = self._module_card("ОВЕРЛЕЙ · УРОН И ХП",
            "Прозрачный click-through HUD. Анализируются только пиксели экрана; внедрения в игру и чтения памяти нет.")
        row = QHBoxLayout()
        self.damage_toggle = QCheckBox("Включить оверлей")
        self.damage_toggle.toggled.connect(self._toggle_damage_overlay)
        row.addWidget(self.damage_toggle)
        row.addStretch(1)
        self.damage_status = lbl("Отключено · захват не запущен", 8, QFont.Normal, MUTED, True)
        self.damage_status.setMinimumWidth(280)
        row.addWidget(self.damage_status, 1)
        hl.addLayout(row)
        root.addWidget(head)

        region, rl = self._module_card("ОБЛАСТЬ ПОЛОСКИ ЗДОРОВЬЯ",
            "Задай прямоугольник в левом нижнем углу: X от левого края, отступ снизу, ширина и высота. Область должна охватывать длину HP/щита.")
        self.hp_region_inputs = {}
        fields = [("x", "X", 24, 0, 3000), ("bottom", "Отступ снизу", 110, 0, 1200),
                  ("width", "Ширина", 320, 80, 1200), ("height", "Высота", 72, 24, 500)]
        regrow = QHBoxLayout()
        for key, title, value, low, high in fields:
            col = QVBoxLayout()
            col.addWidget(lbl(title, 8, QFont.Normal, MUTED))
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setValue(value)
            spin.setFixedWidth(96)
            self.hp_region_inputs[key] = spin
            col.addWidget(spin)
            regrow.addLayout(col)
        regrow.addStretch(1)
        rl.addLayout(regrow)
        root.addWidget(region)

        ocr, ol = self._module_card("РАСПОЗНАВАНИЕ УРОНА",
            "Во время удержания ЛКМ OCR ищет белые, красные и синие цифры в зоне вокруг прицела. Повторные совпадения рядом с той же точкой отбрасываются.")
        self.tesseract_path_edit = QLineEdit()
        self.tesseract_path_edit.setPlaceholderText("Путь к tesseract.exe (необязательно, если он в PATH)")
        browse = Btn("Обзор", "ghost", 36, 9)
        browse.setFixedWidth(82)
        browse.clicked.connect(self._browse_tesseract)
        pathrow = QHBoxLayout(); pathrow.addWidget(self.tesseract_path_edit, 1); pathrow.addWidget(browse)
        ol.addLayout(pathrow)
        self.damage_detail = lbl("OCR требует установленный Tesseract и пакеты mss, pytesseract, Pillow. HP/щит могут анализироваться без OCR.", 8, QFont.Normal, MUTED, True)
        ol.addWidget(self.damage_detail)

        appearance_title = lbl("ВНЕШНИЙ ВИД ОВЕРЛЕЯ", 9, QFont.DemiBold, HEAD)
        ol.addWidget(appearance_title)
        size_row = QHBoxLayout()
        size_row.addWidget(lbl("Размер цифр урона", 8, QFont.Normal, MUTED))
        self.damage_size_slider = QSlider(Qt.Horizontal)
        self.damage_size_slider.setRange(12, 48)
        self.damage_size_slider.setValue(int(getattr(self.st, "damage_size", 22)))
        self.damage_size_slider.setMinimumWidth(180)
        self.damage_size_slider.setStyleSheet("QSlider::groove:horizontal{height:4px;background:#383838;border-radius:2px;} QSlider::handle:horizontal{background:#EAEAEA;width:12px;margin:-5px 0;border-radius:6px;} QSlider::sub-page:horizontal{background:#AFAFAF;border-radius:2px;}")
        self.damage_size_value = lbl(f"{self.damage_size_slider.value()} px", 8, QFont.DemiBold, TEXT)
        self.damage_size_value.setFixedWidth(48)
        self.damage_size_slider.valueChanged.connect(self._set_damage_text_size)
        size_row.addWidget(self.damage_size_slider, 1)
        size_row.addWidget(self.damage_size_value)
        ol.addLayout(size_row)

        self.hud_color_buttons = {}
        color_row = QHBoxLayout()
        color_specs = [
            ("damage_color", "Цвет урона"),
            ("hud_hp_color", "Цвет HP"),
            ("hud_shield_color", "Цвет щита"),
            ("hud_loss_color", "Потеря"),
            ("hud_gain_color", "Восстановление"),
        ]
        for key, title in color_specs:
            color_row.addWidget(self._create_hud_color_button(key, title))
        ol.addLayout(color_row)
        root.addWidget(ocr)
        root.addStretch(1)
        return page

    def build_license_page(self):
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(2, 2, 8, 8)
        root.setSpacing(12)

        hero, hl = self._module_card(
            "АКТИВАЦИЯ MILONEG VISUALS",
            "Бесплатно доступны «Главная», «Прицелы» и «Графика». Для остальных разделов нужен персональный ключ."
        )
        self.license_state_label = lbl("", 9, QFont.DemiBold, TEXT, True)
        hl.addWidget(self.license_state_label)
        root.addWidget(hero)

        card, cl = self._module_card(
            "ВВОД КЛЮЧА",
            "Ключ выпускается под ID этого компьютера и может быть активирован только один раз."
        )
        device_row = QHBoxLayout()
        device_col = QVBoxLayout()
        device_col.setSpacing(4)
        device_col.addWidget(lbl("ID ЭТОГО УСТРОЙСТВА", 8, QFont.DemiBold, MUTED))
        try:
            device_code = _license_device_code()
            self.license_device_error = ""
        except Exception as exc:
            device_code = ""
            self.license_device_error = str(exc)
        self.license_device_input = QLineEdit(device_code)
        self.license_device_input.setPlaceholderText("ID устройства недоступен — проверь Windows MachineGuid")
        self.license_device_input.setReadOnly(True)
        self.license_device_input.setMinimumHeight(38)
        self.license_device_input.setStyleSheet(
            "QLineEdit{background:#111111;color:#EAEAEA;border:1px solid #444444;"
            "border-radius:8px;padding:8px;selection-background-color:#777777;}"
        )
        device_col.addWidget(self.license_device_input)
        device_row.addLayout(device_col, 1)
        self.license_copy_device_btn = QPushButton("Копировать ID")
        self.license_copy_device_btn.setMinimumHeight(38)
        self.license_copy_device_btn.setMinimumWidth(132)
        self.license_copy_device_btn.setCursor(Qt.PointingHandCursor)
        self.license_copy_device_btn.setStyleSheet(
            "QPushButton{background:#242424;color:#EAEAEA;border:1px solid #444444;"
            "border-radius:8px;padding:8px 12px;font-weight:600;}"
            "QPushButton:hover{background:#303030;border-color:#888888;}"
        )
        self.license_copy_device_btn.setEnabled(bool(device_code))
        self.license_copy_device_btn.clicked.connect(self._copy_license_device_code)
        device_row.addWidget(self.license_copy_device_btn, 0, Qt.AlignBottom)
        cl.addLayout(device_row)

        self.license_input = QLineEdit()
        self.license_input.setPlaceholderText("Вставь персональный ключ MVK1…")
        self.license_input.setMinimumHeight(44)
        self.license_input.setClearButtonEnabled(True)
        self.license_input.returnPressed.connect(self._activate_license)
        cl.addWidget(self.license_input)

        self.license_activate_btn = QPushButton("АКТИВИРОВАТЬ КЛЮЧ")
        self.license_activate_btn.setObjectName("licenseActivateButton")
        self.license_activate_btn.setCursor(Qt.PointingHandCursor)
        self.license_activate_btn.setMinimumHeight(48)
        self.license_activate_btn.setMinimumWidth(250)
        self.license_activate_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.license_activate_btn.setStyleSheet(
            "QPushButton#licenseActivateButton{background:#EAEAEA;color:#101010;"
            "border:1px solid #FFFFFF;border-radius:9px;padding:10px 18px;font-size:10pt;font-weight:800;}"
            "QPushButton#licenseActivateButton:hover{background:#FFFFFF;border-color:#BFBFBF;}"
            "QPushButton#licenseActivateButton:disabled{background:#383838;color:#AAAAAA;border-color:#555555;}"
        )
        self.license_activate_btn.clicked.connect(self._activate_license)
        cl.addWidget(self.license_activate_btn)

        self.license_clear_btn = QPushButton("Удалить активированную лицензию")
        self.license_clear_btn.setMinimumHeight(38)
        self.license_clear_btn.setCursor(Qt.PointingHandCursor)
        self.license_clear_btn.setStyleSheet(
            "QPushButton{background:#171717;color:#BBBBBB;border:1px solid #3A3A3A;"
            "border-radius:8px;padding:8px 12px;}"
            "QPushButton:hover{color:#FFFFFF;border-color:#888888;}"
        )
        self.license_clear_btn.clicked.connect(self._remove_license)
        cl.addWidget(self.license_clear_btn)

        self.license_message = lbl("", 8, QFont.Normal, MUTED, True)
        cl.addWidget(self.license_message)
        root.addWidget(card)

        details, dl = self._module_card(
            "КАК РАБОТАЕТ ДОСТУП",
            "Проверка подписи выполняется локально. Интернет не нужен."
        )
        for line in (
            "• Бесплатно: Главная, Прицелы и Графика.",
            "• Ключ открывает ROB RUN, Оптимизацию ПК, Разрешение, Прочее, Устройства, BIOS и Звук.",
            "• Один ключ привязан к одному ID устройства и учитывается как использованный после активации.",
            "• Удаление лицензии не возвращает ключ в свободное состояние.",
            "• Для нового компьютера нужен новый ключ, выпущенный под его ID устройства."
        ):
            dl.addWidget(lbl(line, 8, QFont.Normal, MUTED, True))
        root.addWidget(details)
        root.addStretch(1)
        self._refresh_license_page()
        return page

    def _copy_license_device_code(self):
        device_code = self.license_device_input.text().strip()
        if not device_code:
            self.license_message.setText(getattr(self, "license_device_error", "Не удалось определить ID устройства."))
            self.license_message.setStyleSheet("color:#E0A0A0;background:transparent;")
            return
        QApplication.clipboard().setText(device_code)
        self.license_message.setText("ID устройства скопирован. Отправь его для выпуска персонального ключа.")
        self.license_message.setStyleSheet("color:#EAEAEA;background:transparent;")

    def _refresh_license_page(self):
        if not hasattr(self, "license_state_label"):
            return
        if self.license_manager.active:
            payload = self.license_manager.payload or {}
            expires = _license_expiry_text(payload.get("expires", 0))
            self.license_state_label.setText("ЛИЦЕНЗИЯ АКТИВНА · до " + expires)
            self.license_state_label.setStyleSheet("color:#EAEAEA;background:transparent;")
            self.license_input.setPlaceholderText("Ключ уже активирован на этом ПК")
            self.license_input.setEnabled(False)
            self.license_activate_btn.setText("КЛЮЧ УЖЕ АКТИВИРОВАН")
            self.license_activate_btn.setEnabled(False)
            self.license_clear_btn.setVisible(True)
            self.license_message.setText("Все разделы приложения разблокированы. Повторная активация этого ключа запрещена.")
        else:
            self.license_state_label.setText("БЕСПЛАТНАЯ ВЕРСИЯ · доступны Главная, Прицелы и Графика")
            self.license_state_label.setStyleSheet("color:#AAAAAA;background:transparent;")
            self.license_input.setPlaceholderText("Вставь персональный ключ MVK1…")
            self.license_input.setEnabled(True)
            self.license_activate_btn.setText("АКТИВИРОВАТЬ КЛЮЧ")
            self.license_activate_btn.setEnabled(True)
            self.license_clear_btn.setVisible(False)
            self.license_message.setText(self.license_manager.status)
        self.side.locked_indices = set() if self.license_manager.active else set(LICENSE_PREMIUM_PAGES)
        self.side.update()

    def _activate_license(self):
        # Called both by the button and by Enter in the key field.
        try:
            code = self.license_input.text()
        except Exception:
            code = ""
        code = str(code or "").strip()
        if not code:
            self.license_message.setText("Вставь полный ключ MVK1 и нажми Enter или «Активировать ключ».")
            self.license_message.setStyleSheet("color:#E0B56A;background:transparent;")
            self.license_message.repaint()
            return
        self.license_activate_btn.setEnabled(False)
        self.license_activate_btn.setText("Проверка ключа…")
        QApplication.processEvents()
        try:
            payload = self.license_manager.activate(code)
            expires = _license_expiry_text(payload["expires"])
            # Refresh lock state only after signature validation and durable save succeeded.
            self.side.locked_indices.clear()
            self.side.update()
            self._refresh_license_page()
            self.license_input.clear()
            self.license_message.setText("✓ КЛЮЧ ПРИНЯТ · Все разделы разблокированы до " + expires)
            self.license_message.setStyleSheet("color:#EAEAEA;background:transparent;font-weight:600;")
            self.license_state_label.setText("ЛИЦЕНЗИЯ АКТИВНА · до " + expires)
            self.license_state_label.setStyleSheet("color:#EAEAEA;background:transparent;font-weight:600;")
            self.side.update()
            self.license_message.repaint()
            QMessageBox.information(self, "MILONEG VISUALS", "Ключ успешно активирован.\nВсе разделы приложения разблокированы до " + expires + ".")
        except Exception as exc:
            message = str(exc).strip() or exc.__class__.__name__
            self.license_message.setText("✕ Не удалось активировать: " + message)
            self.license_message.setStyleSheet("color:#E0A0A0;background:transparent;")
            self.license_message.repaint()
            QMessageBox.warning(self, "Ключ не активирован", message)
        finally:
            if not self.license_manager.active:
                self.license_activate_btn.setEnabled(True)
                self.license_activate_btn.setText("АКТИВИРОВАТЬ КЛЮЧ")

    def _remove_license(self):
        if not self.license_manager.active:
            self.license_message.setText("Активной лицензии нет.")
            return
        answer = QMessageBox.question(self, "Удалить лицензию", "Удалить этот ключ с компьютера? Платные разделы снова будут заблокированы.",
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self.license_manager.clear("Лицензия удалена пользователем. Доступна бесплатная версия.")
        self._refresh_license_page()
        if self.pages.currentIndex() in LICENSE_PREMIUM_PAGES:
            self._redirect_to_license("Лицензия удалена. Введите новый ключ для доступа к разделу.")

    def _redirect_to_license(self, message=None):
        key_index = len(Sidebar.ITEMS) - 1
        self.side.select(key_index, emit=False)
        self.pages.setCurrentIndex(key_index)
        self.title.setText("ВВОД КЛЮЧА")
        self._refresh_license_page()
        if message and hasattr(self, "license_message"):
            self.license_message.setText(message)

    def _periodic_license_check(self):
        was_active = self.license_manager.active
        is_active = self.license_manager.check_periodic() if was_active else False
        if was_active and not is_active:
            if hasattr(self, "license_input"):
                self.license_input.clear()
            self._refresh_license_page()
            if self.license_manager.expiration_pending:
                self._handle_license_expiration()
            elif self.pages.currentIndex() in LICENSE_PREMIUM_PAGES:
                self._redirect_to_license("Лицензия больше не активна. Платные разделы заблокированы.")
        elif hasattr(self, "license_state_label") and self.pages.currentIndex() == len(Sidebar.ITEMS) - 1:
            self._refresh_license_page()

    def _show_expiration_restore_report(self, report):
        dialog = QDialog(self)
        dialog.setWindowTitle("MILONEG VISUALS · откат после окончания лицензии")
        dialog.resize(760, 580)
        layout = QVBoxLayout(dialog)
        layout.addWidget(lbl("СРОК ЛИЦЕНЗИИ ИСТЁК", 13, QFont.Bold, HEAD))
        layout.addWidget(lbl("Платные разделы закрыты. Приложение вернуло сохранённые исходные системные параметры.", 8.5, QFont.Normal, MUTED, True))
        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setPlainText("\n".join("• " + str(item) for item in report))
        layout.addWidget(browser, 1)
        close_button = Btn("Закрыть", "primary", 40, 9)
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button)
        dialog.exec()

    def _handle_license_expiration(self):
        if self._license_expiration_handled or not self.license_manager.expiration_pending:
            return
        self._license_expiration_handled = True

        # Stop any live features first so that process audio volume and overlays
        # are restored before the OS-level baseline is applied.
        try:
            self.cleanup_runtime_modules()
        except Exception:
            pass
        try:
            if getattr(self, "rob_watcher", None):
                self.rob_watcher.stop()
        except Exception:
            pass
        try:
            self.st.visible = False
            # Do not let old color settings silently re-apply on the next launch.
            self.st.gfx_sat = 100
            self.st.gfx_con = 100
            self.st.gfx_bri = 100
            self.st.touch()
            self.st.save()
            if self.overlay is not None:
                self.overlay.hide()
        except Exception:
            pass

        try:
            report = restore_everything()
        except Exception as exc:
            report = ["Не удалось выполнить автоматический откат: " + str(exc)]

        # Archive the consumed baseline after attempting rollback. The next paid
        # session can then capture a new baseline reflecting the restored machine.
        try:
            if os.path.isfile(ORIGINAL_BACKUP_PATH):
                archive_path = ORIGINAL_BACKUP_PATH + ".expired_" + time.strftime("%Y%m%d_%H%M%S")
                os.replace(ORIGINAL_BACKUP_PATH, archive_path)
                report.append("Исходная копия перемещена в архив: " + archive_path)
        except Exception as exc:
            report.append("Не удалось архивировать исходную копию: " + str(exc))

        # The rollback is a one-time event. Keep the one-use license ledger intact.
        self.license_manager.acknowledge_expiration()
        self._refresh_license_page()
        if self.pages.currentIndex() in LICENSE_PREMIUM_PAGES:
            self._redirect_to_license("Срок действия ключа завершился. Сохранённые системные настройки восстановлены, платные разделы заблокированы.")
        else:
            self.side.locked_indices = set(LICENSE_PREMIUM_PAGES)
            self.side.update()
        self._show_expiration_restore_report(report)

    def build_audio_page(self):
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(2, 2, 8, 8)
        root.setSpacing(10)

        connection, cl = self._module_card("WASAPI · АУДИО ПРОЦЕССА",
            "Захватывает только выбранный процесс через ActivateAudioInterfaceAsync. Оригинальная громкость приглушается на время работы и восстанавливается при остановке.")
        row = QHBoxLayout()
        self.audio_process_edit = QLineEdit()
        self.audio_process_edit.setPlaceholderText("Имя игрового процесса, например game.exe")
        row.addWidget(self.audio_process_edit, 1)
        self.audio_start_button = Btn("Запустить обработку", "primary", 40, 9)
        self.audio_start_button.clicked.connect(self._start_audio_engine)
        self.audio_stop_button = Btn("Остановить", "ghost", 40, 9)
        self.audio_stop_button.clicked.connect(self._stop_audio_engine)
        row.addWidget(self.audio_start_button)
        row.addWidget(self.audio_stop_button)
        cl.addLayout(row)
        self.audio_status = lbl("Отключено · звук не перехватывается", 8, QFont.Normal, MUTED, True)
        cl.addWidget(self.audio_status)
        root.addWidget(connection)

        eq, el = self._module_card("10-ПОЛОСНЫЙ ЭКВАЛАЙЗЕР",
            "Peaking biquad filters · усиление каждой полосы от −18 до +18 дБ. Изменения применяются на лету.")
        self.audio_eq_sliders = []
        self.audio_eq_value_labels = []
        for index, freq in enumerate(AudioDSP.FREQUENCIES):
            bandrow = QHBoxLayout()
            bandrow.addWidget(lbl(f"{freq} Гц", 8, QFont.DemiBold, MUTED))
            slider = QSlider(Qt.Horizontal)
            slider.setRange(-18, 18)
            slider.setValue(0)
            slider.setMinimumWidth(130)
            slider.setStyleSheet("QSlider::groove:horizontal{height:4px;background:#383838;border-radius:2px;} QSlider::handle:horizontal{background:#EAEAEA;width:12px;margin:-5px 0;border-radius:6px;} QSlider::sub-page:horizontal{background:#AFAFAF;border-radius:2px;}")
            value = lbl("0 dB", 8, QFont.DemiBold, TEXT)
            value.setFixedWidth(48)
            slider.valueChanged.connect(lambda v, i=index, label=value: self._set_audio_eq_gain(i, v, label))
            self.audio_eq_sliders.append(slider)
            self.audio_eq_value_labels.append(value)
            bandrow.addWidget(slider, 1)
            bandrow.addWidget(value)
            el.addLayout(bandrow)
        preset_row = QHBoxLayout()
        preset = Btn("Пресет «Шаги»", "ghost", 36, 9)
        preset.clicked.connect(self._apply_steps_eq_preset)
        flat = Btn("Сбросить EQ", "ghost", 36, 9)
        flat.clicked.connect(self._reset_audio_eq)
        preset_row.addWidget(preset); preset_row.addWidget(flat)
        el.addLayout(preset_row)
        root.addWidget(eq)

        comp, cpl = self._module_card("ДИНАМИЧЕСКИЙ КОМПРЕССОР",
            "Параметры обновляются без перезапуска аудиопотока. Make-up компенсирует общую потерю уровня.")
        self.audio_comp_controls = {}
        comp_specs = [("threshold", "Threshold", -60, 0, -28, " dB"),
                      ("ratio", "Ratio", 1, 12, 4, ":1"),
                      ("attack", "Attack", 1, 100, 10, " ms"),
                      ("release", "Release", 10, 1000, 120, " ms"),
                      ("makeup", "Make-up Gain", 0, 24, 4, " dB")]
        for key, title, low, high, value, suffix in comp_specs:
            bandrow = QHBoxLayout()
            bandrow.addWidget(lbl(title, 8, QFont.Normal, MUTED))
            slider = QSlider(Qt.Horizontal)
            slider.setRange(low, high)
            slider.setValue(value)
            slider.setStyleSheet("QSlider::groove:horizontal{height:4px;background:#383838;border-radius:2px;} QSlider::handle:horizontal{background:#EAEAEA;width:12px;margin:-5px 0;border-radius:6px;} QSlider::sub-page:horizontal{background:#AFAFAF;border-radius:2px;}")
            value_label = lbl(f"{value}{suffix}", 8, QFont.DemiBold, TEXT)
            value_label.setFixedWidth(60)
            slider.valueChanged.connect(lambda v, k=key, s=suffix, label=value_label: self._set_audio_compressor(k, v, s, label))
            self.audio_comp_controls[key] = slider
            bandrow.addWidget(slider, 1); bandrow.addWidget(value_label)
            cpl.addLayout(bandrow)
        root.addWidget(comp)
        root.addWidget(lbl("Требуются Windows 10 20H1+, numpy, scipy (рекомендуется для низкой задержки), sounddevice (с WASAPI), pycaw и comtypes. Microsoft указывает build 20348 как официальный минимум для process-loopback; на build 19041–20347 приложение проверит поддержку фактическим вызовом API. При отказе покажет HRESULT.", 8, QFont.Normal, MUTED, True))
        root.addStretch(1)
        scroll.setWidget(content)
        outer = QVBoxLayout(page); outer.setContentsMargins(0, 0, 0, 0); outer.addWidget(scroll)
        return page

    def _hud_color_button_style(self, button, color):
        qcolor = QColor(color)
        foreground = "#101010" if (0.2126*qcolor.redF() + 0.7152*qcolor.greenF() + 0.0722*qcolor.blueF()) > 0.58 else "#FFFFFF"
        button.setStyleSheet(
            f"QPushButton{{background:{qcolor.name()};color:{foreground};border:1px solid #555555;"
            "border-radius:7px;padding:5px 9px;font-weight:600;}"
            f"QPushButton:hover{{border:1px solid #AAAAAA;}}"
        )

    def _create_hud_color_button(self, key, title):
        button = QPushButton(title)
        button.setCursor(Qt.PointingHandCursor)
        button.setMinimumWidth(94)
        button.setFixedHeight(32)
        color = getattr(self.st, key, "#FFFFFF")
        self._hud_color_button_style(button, color)
        button.clicked.connect(lambda _=False, k=key, t=title, b=button: self._choose_hud_color(k, t, b))
        self.hud_color_buttons[key] = button
        return button

    def _choose_hud_color(self, key, title, button):
        current = QColor(getattr(self.st, key, "#FFFFFF"))
        selected = QColorDialog.getColor(current, self, f"Выбери цвет: {title}")
        if not selected.isValid():
            return
        setattr(self.st, key, selected.name())
        self._hud_color_button_style(button, selected.name())
        self.st.touch()
        if self.damage_hud:
            self.damage_hud.update()

    def _set_damage_text_size(self, value):
        value = max(12, min(48, int(value)))
        self.st.damage_size = value
        self.damage_size_value.setText(f"{value} px")
        self.st.touch()
        if self.damage_hud:
            self.damage_hud.update()

    def _browse_tesseract(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выбери tesseract.exe", "", "Tesseract (tesseract.exe)")
        if path:
            self.tesseract_path_edit.setText(path)

    def _toggle_damage_overlay(self, enabled):
        if enabled:
            self._start_damage_overlay()
        else:
            self._stop_damage_overlay()

    def _start_damage_overlay(self):
        if self.damage_worker and self.damage_worker.is_alive():
            return
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.damage_status.setText("Не найден основной экран.")
            return
        geometry = screen.geometry()
        region = {key: widget.value() for key, widget in self.hp_region_inputs.items()}
        self.damage_hud = DamageHUD((geometry.x(), geometry.y(), geometry.width(), geometry.height()), self.st)
        self.damage_hud.show()
        scale_factor = float(screen.devicePixelRatio() or 1.0)
        physical_geometry = tuple(int(round(value * scale_factor)) for value in
                                  (geometry.x(), geometry.y(), geometry.width(), geometry.height()))
        self.damage_worker = DamageCaptureThread(
            physical_geometry, region, self.tesseract_path_edit.text(),
            scale_factor=scale_factor,
        )
        self.damage_worker.start()
        self.damage_state_timer.start()
        self.damage_status.setText("Запуск захвата…")

    def _stop_damage_overlay(self):
        self.damage_state_timer.stop()
        worker = self.damage_worker
        if worker:
            worker.stop()
            worker.join(timeout=1.5)
            if not worker.is_alive():
                self.damage_worker = None
        if self.damage_hud:
            self.damage_hud.close()
            self.damage_hud.deleteLater()
            self.damage_hud = None
        if hasattr(self, "damage_toggle"):
            self.damage_toggle.blockSignals(True)
            self.damage_toggle.setChecked(False)
            self.damage_toggle.blockSignals(False)
        if hasattr(self, "damage_status"):
            suffix = " · завершение потока" if worker and worker.is_alive() else " · захват остановлен"
            self.damage_status.setText("Отключено" + suffix)

    def _poll_damage_state(self):
        if not self.damage_worker:
            return
        state = self.damage_worker.snapshot()
        if self.damage_hud:
            self.damage_hud.set_state(state)
        ocr = state.get("ocr", "")
        self.damage_status.setText(state.get("status", "Работает"))
        self.damage_detail.setText(ocr or "OCR: ожидание диагностики")
        if not self.damage_worker.is_alive() and self.damage_worker.stop_event.is_set() is False:
            self.damage_state_timer.stop()
            if self.damage_toggle.isChecked():
                self.damage_toggle.blockSignals(True); self.damage_toggle.setChecked(False); self.damage_toggle.blockSignals(False)
            if self.damage_hud:
                self.damage_hud.close(); self.damage_hud.deleteLater(); self.damage_hud = None
            self.damage_worker = None

    def _set_audio_eq_gain(self, index, value, label):
        label.setText(f"{value:+d} dB")
        self.audio_dsp.set_gain(index, value)

    def _apply_steps_eq_preset(self):
        values = [0, -1, 4, 5, 4, 0, 3, 3, 0, -1]
        for slider, value in zip(self.audio_eq_sliders, values):
            slider.setValue(value)

    def _reset_audio_eq(self):
        for slider in self.audio_eq_sliders:
            slider.setValue(0)

    def _set_audio_compressor(self, key, value, suffix, label):
        label.setText(f"{value}{suffix}")
        self.audio_dsp.set_compressor(key, value)

    def _start_audio_engine(self):
        if self.audio_engine and self.audio_engine.is_alive():
            return
        process_name = self.audio_process_edit.text().strip()
        if not process_name:
            self.audio_status.setText("Укажи имя игрового .exe, например RobloxPlayerBeta.exe.")
            return
        self.audio_engine = WASAPIProcessAudioEngine(process_name, self.audio_dsp)
        self.audio_status.setText("Поиск процесса и запуск WASAPI Process Loopback…")
        self.audio_engine.start()
        self.audio_status_timer.start()

    def _stop_audio_engine(self):
        engine = self.audio_engine
        if engine:
            engine.stop()
            engine.join(timeout=5.0)
            self.audio_status.setText(engine.status if not engine.is_alive() else
                "Остановка потока… завершается WASAPI и восстанавливается исходная громкость.")
            if engine.is_alive():
                self.audio_status_timer.start()
            else:
                self.audio_status_timer.stop()
                self.audio_engine = None
        else:
            self.audio_status_timer.stop()
            self.audio_status.setText("Отключено · звуковой поток не запущен")

    def _poll_audio_status(self):
        if not self.audio_engine:
            self.audio_status_timer.stop()
            return
        self.audio_status.setText(self.audio_engine.status)
        if not self.audio_engine.is_alive():
            self.audio_status_timer.stop()
            self.audio_engine = None

    def cleanup_runtime_modules(self):
        try:
            self._stop_damage_overlay()
        except Exception:
            pass
        try:
            self._stop_audio_engine()
        except Exception:
            pass

    def build_home_page(self):
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(2, 2, 0, 0)
        root.setSpacing(12)

        hero = Card(accent=True, interactive=False)
        hero.setMinimumHeight(158)
        hero.banner_pixmap = QPixmap(os.path.join(RESOURCE_DIR, "assets", "home_banner.png"))
        hero.banner_art = True
        hb = QHBoxLayout(hero)
        hb.setContentsMargins(24, 19, 24, 18)
        hb.setSpacing(14)
        intro = QVBoxLayout(); intro.setSpacing(6)
        intro.addWidget(lbl("MILONEG VISUALS  /  CONTROL CENTER", 8.5, QFont.Bold, ACCENT))
        intro.addWidget(lbl("Игровая система под контролем.", 21, QFont.Bold, HEAD))
        intro.addWidget(lbl("Прицел, изображение и системные инструменты — в одном центре управления.", 9, QFont.Normal, MUTED, True))
        intro.addStretch(1)
        actions = QHBoxLayout(); actions.setSpacing(8)
        b1 = Btn("Открыть ROB RUN", "primary", 38, 9)
        b1.clicked.connect(lambda: self.side.changed.emit(3))
        b2 = Btn("Настроить прицел", "ghost", 38, 9)
        b2.clicked.connect(lambda: self.side.changed.emit(1))
        actions.addWidget(b1); actions.addWidget(b2); actions.addStretch(1)
        intro.addLayout(actions)
        hb.addLayout(intro, 1)
        root.addWidget(hero)

        try:
            rw, rh, _ = current_res(); resolution_text = f"{rw} × {rh}"
        except Exception:
            resolution_text = "Не определено"
        try:
            screen = QGuiApplication.primaryScreen()
            hz_text = f"{screen.refreshRate():.0f} Гц" if screen else "—"
        except Exception:
            hz_text = "—"
        current_gfx = (self.st.gfx_sat, self.st.gfx_con, self.st.gfx_bri)
        profile_name = next((name for name, sat, con, bri in GFX_PRESETS if (sat, con, bri) == current_gfx), "Пользовательский")
        try:
            cross_name = SHAPES[self.st.shape][0]
        except Exception:
            cross_name = "Не выбран"
        cards = [
            ("01", "ПРОФИЛЬ ПРИЦЕЛА", cross_name, "Настройки оверлея", OKC),
            ("02", "РЕЖИМ ЭКРАНА", resolution_text, hz_text, OKC),
            ("03", "ЦВЕТОВОЙ ПРОФИЛЬ", profile_name, f"S {self.st.gfx_sat}%  ·  C {self.st.gfx_con}%  ·  B {self.st.gfx_bri}%", OKC),
            ("04", "ОПТИМИЗАЦИЯ", "Ручной запуск", "Системные изменения не применяются сами", MUTED),
        ]
        grid = QGridLayout(); grid.setHorizontalSpacing(10); grid.setVerticalSpacing(10)
        for i, (num, heading, value, note, dot_color) in enumerate(cards):
            card = Card(); box = QVBoxLayout(card)
            box.setContentsMargins(14, 11, 14, 11); box.setSpacing(5)
            top = QHBoxLayout(); top.addWidget(lbl(num, 8, QFont.Bold, ACCENT)); top.addStretch(1)
            top.addWidget(lbl("●", 7, QFont.Bold, dot_color)); box.addLayout(top)
            box.addWidget(lbl(heading, 8, QFont.Bold, MUTED))
            box.addWidget(lbl(value, 14, QFont.Bold, HEAD))
            box.addWidget(lbl(note, 8, QFont.Normal, MUTED, True))
            grid.addWidget(card, i // 2, i % 2)
        root.addLayout(grid)

        bottom = QHBoxLayout(); bottom.setSpacing(10)
        quick_card = Card(); qv = QVBoxLayout(quick_card)
        qv.setContentsMargins(14, 12, 14, 12); qv.setSpacing(8)
        qv.addWidget(lbl("БЫСТРЫЙ ДОСТУП", 8.5, QFont.Bold, MUTED))
        qitems = [("Прицелы", "Форма, цвет и параметры", 1), ("Графика", "Пресеты и цвет изображения", 2),
                  ("Оптимизация ROB RUN", "Игровые профили", 3), ("Оптимизация ПК", "Системные настройки", 4)]
        qgrid = QGridLayout(); qgrid.setHorizontalSpacing(8); qgrid.setVerticalSpacing(8)
        for i, (name, desc, idx) in enumerate(qitems):
            tile = Card(interactive=True); tile.setMinimumHeight(62)
            tv = QVBoxLayout(tile); tv.setContentsMargins(11, 8, 10, 7); tv.setSpacing(3)
            tv.addWidget(lbl(name, 9, QFont.DemiBold, HEAD)); tv.addWidget(lbl(desc, 7.5, QFont.Normal, MUTED, True))
            tile.clicked.connect(lambda page_index=idx: self.side.changed.emit(page_index))
            qgrid.addWidget(tile, i // 2, i % 2)
        qv.addLayout(qgrid); bottom.addWidget(quick_card, 3)

        system = Card(); sv = QVBoxLayout(system)
        sv.setContentsMargins(14, 12, 14, 12); sv.setSpacing(7)
        sv.addWidget(lbl("СИСТЕМА", 8.5, QFont.Bold, MUTED))
        sv.addWidget(lbl("Частота обновления", 8, QFont.Normal, MUTED))
        sv.addWidget(lbl(hz_text, 15, QFont.Bold, HEAD))
        sv.addWidget(lbl("Точка восстановления", 8, QFont.Normal, MUTED))
        sv.addWidget(lbl("Проверь перед оптимизацией", 9, QFont.DemiBold, ACCENT))
        sv.addWidget(lbl("Рекомендуется создать точку восстановления перед изменениями Windows.", 8, QFont.Normal, MUTED, True))
        action_row = QHBoxLayout(); action_row.setSpacing(5)
        restore = Btn("Оптимизация ПК  →", "ghost", 34, 8)
        restore.clicked.connect(lambda: self.side.changed.emit(4))
        rollback_btn = Btn("ВЕРНУТЬ ВСЁ КАК БЫЛО", "ghost", 34, 8)
        rollback_btn.clicked.connect(self.confirm_restore_everything)
        action_row.addWidget(restore, 1); action_row.addWidget(rollback_btn, 1)
        sv.addLayout(action_row)
        bottom.addWidget(system, 2)
        root.addLayout(bottom, 1)
        return page

    def confirm_restore_everything(self):
        answer = QMessageBox.warning(
            self, "ВЕРНУТЬ ВСЁ КАК БЫЛО",
            "Будут восстановлены исходные параметры Windows, экрана, мыши/клавиатуры, схемы питания, служб, реестра и ROB RUN — если они были сохранены.\n\n"
            "Некоторые действия требуют запуска от имени администратора. Удалённые временные файлы и кэш вернуть нельзя. Продолжить?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        report = restore_everything()
        dlg = QDialog(self); dlg.setWindowTitle("Отчёт восстановления"); dlg.resize(720, 560)
        lay = QVBoxLayout(dlg)
        lay.addWidget(lbl("ОТЧЁТ · ВОССТАНОВЛЕНИЕ ИСХОДНЫХ ПАРАМЕТРОВ", 11, QFont.Bold, HEAD))
        view = QTextBrowser(); view.setOpenExternalLinks(False)
        view.setPlainText("\n".join("• " + str(x) for x in report))
        lay.addWidget(view, 1)
        close = Btn("Закрыть", "primary", 38, 9); close.clicked.connect(dlg.accept); lay.addWidget(close)
        dlg.exec()

    def open_crosshair_editor(self):
        dialog = CustomCrosshairDialog(self.st, self)
        if dialog.exec() == QDialog.Accepted:
            data = dialog.result_data
            if data:
                self.st.custom_pattern = data["pattern"]
                self.st.shape = -1
                self.st.opacity = data["opacity"]
                self.st.offset_x = data["offset_x"] if data["apply_offsets"] else 0
                self.st.offset_y = data["offset_y"] if data["apply_offsets"] else 0
                self.st.touch()
                try:
                    os.makedirs(BACKUP_DIR, exist_ok=True)
                    path = os.path.join(BACKUP_DIR, "crosshairs.json")
                    try:
                        with open(path, "r", encoding="utf-8") as f: saved = json.load(f)
                    except Exception: saved = []
                    name = data["name"][:32]
                    if not isinstance(saved, list): saved = []
                    saved = [x for x in saved if isinstance(x, dict) and x.get("name") != name]
                    saved.append({"name": name, "pattern": data["pattern"]})
                    with open(path, "w", encoding="utf-8") as f: json.dump(saved[-50:], f, ensure_ascii=False, indent=2)
                except Exception: pass

    def export_crosshair_code(self):
        payload = {"v": 1, "shape": "custom" if self.st.custom_pattern else SHAPES[self.st.shape][0],
                   "drawing": self.st.custom_pattern, "color": self.st.color, "size": self.st.size,
                   "thickness": self.st.thickness, "gap": self.st.gap, "outline": bool(self.st.outline),
                   "opacity": int(getattr(self.st, "opacity", 100))}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        code = "MV1-" + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        QApplication.clipboard().setText(code)
        self.copy_toast.show_toast("Код прицела скопирован", "Смещения X/Y не включены")

    def import_crosshair_code(self):
        code, ok = QInputDialog.getText(self, "Импорт прицела MV1", "Вставь код MV1-:")
        if not ok: return
        try:
            data = self._decode_crosshair_code(code.strip())
            self.st.color = data["color"]; self.st.size = data["size"]
            self.st.thickness = data["thickness"]; self.st.gap = data["gap"]
            self.st.outline = data["outline"]; self.st.opacity = data["opacity"]
            self.st.custom_pattern = data["drawing"]
            if self.st.custom_pattern:
                self.st.shape = -1
            else:
                self.st.shape = next(i for i, item in enumerate(SHAPES) if item[0] == data["shape"])
            self.st.offset_x = 0; self.st.offset_y = 0
            self.st.touch()
            QMessageBox.information(self, "Импорт завершён", "Прицел MV1 применён.")
        except Exception as exc:
            QMessageBox.warning(self, "Некорректный код", str(exc))

    @staticmethod
    def _decode_crosshair_code(code):
        if not isinstance(code, str) or len(code) > 4096 or not code.startswith("MV1-"):
            raise ValueError("Неверный префикс или длина кода (максимум 4096 символов).")
        token = code[4:]
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token): raise ValueError("Код содержит недопустимые символы.")
        raw = base64.urlsafe_b64decode(token + "=" * ((4-len(token)%4)%4))
        if len(raw) > 3072: raise ValueError("Данные прицела слишком большие.")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("v") != 1: raise ValueError("Неподдерживаемая версия кода.")
        shape = data.get("shape")
        drawing = data.get("drawing")
        if shape == "custom":
            if not isinstance(drawing, list) or len(drawing) != 31 or any(not isinstance(r, str) or len(r) != 31 or set(r)-{"0","1"} for r in drawing):
                raise ValueError("Рисунок должен быть сеткой 31×31 из нулей и единиц.")
        elif shape not in [x[0] for x in SHAPES] or drawing is not None:
            raise ValueError("Неизвестная форма прицела.")
        color = data.get("color")
        if not isinstance(color, str) or not QColor(color).isValid(): raise ValueError("Некорректный цвет.")
        def number(key, low, high):
            v = data.get(key)
            if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high: raise ValueError("Недопустимое значение " + key)
            return v
        if not isinstance(data.get("outline"), bool): raise ValueError("Некорректный параметр outline.")
        return {"shape":shape,"drawing":drawing,"color":QColor(color).name(),"size":number("size",5,36),
                "thickness":number("thickness",1,6),"gap":number("gap",0,18),"opacity":number("opacity",10,100),"outline":data["outline"]}

    def on_tab(self, i):
        if self.license_manager.active:
            was_active = self.license_manager.active
            now_active = self.license_manager.check_periodic()
            if was_active and not now_active and self.license_manager.expiration_pending:
                self._handle_license_expiration()
        if not self.license_manager.page_allowed(i):
            self._redirect_to_license("Этот раздел доступен после ввода действующего ключа.")
            return
        self.pages.go(i)
        self.title.setText(Sidebar.ITEMS[i])
        if i == 10:
            self._refresh_license_page()
        if i == 5:
            self.update_res_info()
        if i == 7:
            self.refresh_usb_controllers()
        if i == 8 and not self._bios_checked_once:
            self._bios_checked_once = True
            QTimer.singleShot(120, self.check_bios_parameters)

    def sync(self):
        st = self.st
        self.sl_sat.setValue(st.gfx_sat)
        self.sl_con.setValue(st.gfx_con)
        self.sl_bri.setValue(st.gfx_bri)
        if hasattr(self, "gfx_chips"):
            self.sync_gfx_chips()
        for i, b in enumerate(self.chips):
            b.set_active(i == st.shape and not getattr(st, "custom_pattern", None))
        self.sl_size.setValue(st.size)
        self.sl_thick.setValue(st.thickness)
        self.sl_gap.setValue(st.gap)
        self.sw_outline.set_on(st.outline)
        self.swatches.update()
        if self.overlay is not None:
            self.overlay.setVisible(st.visible)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        path = QPainterPath()
        path.addRoundedRect(r, 22, 22)
        p.setClipPath(path)
        p.fillRect(self.rect(), QColor(BG))
        g = QRadialGradient(QPointF(0, 0), 620)
        g.setColorAt(0, alpha(ACCENT, 22))
        g.setColorAt(1, alpha(ACCENT, 0))
        p.fillRect(self.rect(), QBrush(g))
        p.setClipping(False)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(LINE), 1))
        p.drawRoundedRect(r, 22, 22)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() < 64 and self.windowHandle():
            self.windowHandle().startSystemMove()

    def toggle_window(self):
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    def _set_other_status(self, message):
        if hasattr(self, "other_status"):
            self.other_status.setText(message)
            lowered = str(message).lower()
            tone = MUTED if any(k in lowered for k in ("ошиб", "не удалось", "не получилось", "отказ")) else OKC
            self.other_status.setStyleSheet(f"color:{HEAD};background:transparent")
            if hasattr(self, "other_status_dot"):
                self.other_status_dot.setStyleSheet(f"color:{tone};background:transparent;font-size:12px;")

    def _other_card(self, title, subtitle="", switch=None):
        card = Card()
        # Внешняя секционная карточка рисует единственную рамку в Card.paintEvent.
        card.setObjectName("Card")
        box = QVBoxLayout(card)
        box.setContentsMargins(20, 20, 20, 20)
        box.setSpacing(9)
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(lbl(title, 12, QFont.DemiBold, HEAD), 1)
        if switch is not None:
            header.addWidget(switch, 0, Qt.AlignRight | Qt.AlignVCenter)
        box.addLayout(header)
        if subtitle:
            sub = lbl(subtitle, 8.5, QFont.Normal, MUTED, True)
            sub.setWordWrap(False)
            box.addWidget(sub)
        return card, box

    def _persist_other_switches(self):
        # Свитчи не восстанавливаются при следующем запуске.
        save_other_config({
            "sound_enabled": False, "slots_enabled": False,
            "network_enabled": False, "sticky_enabled": False,
            "priority_enabled": False, "background_enabled": False,
            "close_browsers": bool(self.close_browsers_switch.on),
            "steam_overlay_disabled": False,
        })

    def _set_other_status(self, message, ok=None):
        if not hasattr(self, "other_status"):
            return
        message = str(message)
        self.other_status.setText(message)
        if ok is None:
            lowered = message.lower()
            if any(w in lowered for w in ("ошиб", "не удалось", "отказ", "не получилось")):
                ok = False
            elif any(w in lowered for w in ("провер", "выполня", "ожидан", "очищаю", "загружаю", "сохраняю")):
                ok = None
            else:
                ok = True
        tone = OKC if ok is True else MUTED
        self.other_status_dot.setStyleSheet(f"color:{tone};background:transparent;font-size:13px;")

    def _run_other_task(self, function, label="Выполняю действие…"):
        self._set_other_status(label, None)
        task = OtherTask(function)
        task.signals.finished.connect(self._other_task_finished)
        self._other_tasks.append(task)
        self.other_pool.start(task)

    def _other_task_finished(self, ok, message):
        self._set_other_status(message, ok)
        if hasattr(self, "slots_info"):
            self._refresh_slots_label()
        if hasattr(self, "usb_status") and self.pages.currentIndex() == 7:
            self.usb_status.setText(message)
        if hasattr(self, "sticky_switch") and "залипани" in str(message).casefold():
            self.sticky_switch.set_on(sticky_keys_enabled())

    def _sound_toggled(self, enabled):
        self._persist_other_switches()
        self._run_other_task(lambda: toggle_loudness_equalization(bool(enabled)),
                             "Включаю усилитель шагов…" if enabled else "Отключаю усилитель шагов…")

    def _priority_toggled(self, enabled):
        if enabled:
            self.rob_watcher.start()
            self._set_other_status("Автоприоритет ROB RUN включён.", True)
        else:
            self.rob_watcher.stop()
            self._set_other_status("Автоприоритет ROB RUN выключен.", True)
        self._persist_other_switches()

    def _save_slot_clicked(self):
        name = self.slot_name.text().strip() or "Основной"
        self._run_other_task(lambda: save_config_slot(name), "Сохраняю слот ROB RUN…")

    def _load_slot_clicked(self):
        name = self.slot_name.text().strip() or "Основной"
        self._run_other_task(lambda: load_config_slot(name), "Загружаю слот ROB RUN…")

    def _refresh_slots_label(self):
        slots = get_saved_slots()
        if slots:
            latest = max(slots, key=lambda item: str(item.get("saved_at", "")))
            self.slots_info.setText(f"Последнее сохранение: {latest.get('saved_at', 'дата неизвестна')}")
        else:
            self.slots_info.setText("Последнее сохранение: ещё нет")

    def _flush_dns_clicked(self):
        self._run_other_task(flush_dns_and_network, "Очищаю DNS-кэш Windows…")

    def _ping_clicked(self):
        self._run_other_task(check_ping, "Проверяю соединение с DNS-сервером…")

    def _sticky_toggled(self, enabled):
        self._run_other_task(lambda: set_sticky_keys(bool(enabled)),
                             "Включаю вызов залипания клавиш…" if enabled else "Отключаю вызов залипания клавиш…")

    def _memory_clear_clicked(self):
        self._run_other_task(clear_standby_memory, "Очищаю Standby-кэш ОЗУ…")

    def _background_toggled(self, enabled):
        self._persist_other_switches()
        if enabled:
            close_browsers = bool(self.close_browsers_switch.on)
            self._run_other_task(lambda: optimize_background_apps(close_browsers),
                                 "Оптимизирую фоновые приложения…")
        else:
            self._run_other_task(restore_background_apps_priority,
                                 "Возвращаю обычный приоритет фоновых приложений…")

    def _steam_overlay_toggled(self, enabled):
        self._persist_other_switches()
        self._run_other_task(lambda: disable_steam_overlay_globally(disable=bool(enabled)),
                             "Отключаю оверлей Steam…" if enabled else "Включаю оверлей Steam…")

    def _close_browsers_toggled(self, enabled):
        self._persist_other_switches()
        self._set_other_status(
            "Браузеры будут закрываться при включении оптимизации фона." if enabled
            else "Браузеры останутся открыты; их приоритет будет снижен.", True)

    def build_other_page(self):
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(4, 4, 4, 4)
        root_layout.setSpacing(10)

        columns_widget = QWidget()
        columns = QHBoxLayout(columns_widget)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(16)
        left_column, right_column = QVBoxLayout(), QVBoxLayout()
        left_column.setSpacing(12)
        right_column.setSpacing(12)
        columns.addLayout(left_column, 1)
        columns.addLayout(right_column, 1)

        # Все переключатели стартуют строго в False. Системные действия при запуске не вызываются.
        self.sound_switch = Switch("Усилитель шагов", False)
        self.sound_switch.toggled.connect(self._sound_toggled)
        card, box = self._other_card(
            "Звук и звук шагов",
            "Тонкомпенсация Windows для активного устройства воспроизведения.",
            self.sound_switch)
        left_column.addWidget(card)

        self.priority_switch = Switch("Высокий приоритет CPU", False)
        self.priority_switch.toggled.connect(self._priority_toggled)
        card, box = self._other_card(
            "Автоприоритет ROB RUN",
            "Наблюдатель ROB RUN.exe запускается только вручную.",
            self.priority_switch)
        left_column.addWidget(card)

        card, box = self._other_card("ROB RUN · CPU affinity", "Исключает логический CPU 0 из маски процесса игры; действует только пока процесс запущен.")
        cpu_row = QHBoxLayout(); cpu_row.setSpacing(8)
        cpu_exclude = Btn("Исключить CPU 0", "primary", 36, 8.8, QFont.DemiBold)
        cpu_restore = Btn("Вернуть CPU 0", "ghost", 36, 8.8, QFont.DemiBold)
        cpu_exclude.clicked.connect(lambda: self._run_other_task(lambda: set_robrun_exclude_cpu0(True), "Исключаю CPU 0 из ROB RUN…"))
        cpu_restore.clicked.connect(lambda: self._run_other_task(lambda: set_robrun_exclude_cpu0(False), "Восстанавливаю маску ROB RUN…"))
        cpu_row.addWidget(cpu_exclude, 1); cpu_row.addWidget(cpu_restore, 1)
        box.addLayout(cpu_row)
        left_column.addWidget(card)

        card, box = self._other_card("Сеть и память", "Разовые системные действия и проверка соединения.")
        action_grid = QGridLayout()
        action_grid.setContentsMargins(0, 2, 0, 0)
        action_grid.setHorizontalSpacing(8)
        action_grid.setVerticalSpacing(8)
        action_grid.setColumnStretch(0, 1)
        action_grid.setColumnStretch(1, 1)
        self.dns_btn = Btn("Очистить DNS", "ghost", 38, 9)
        self.ping_btn = Btn("Проверить пинг", "ghost", 38, 9)
        self.memory_clear_btn = Btn("Очистить кэш ОЗУ", "primary", 40, 9, QFont.DemiBold)
        self.memory_clear_btn.setMinimumWidth(0)
        self.dns_btn.clicked.connect(self._flush_dns_clicked)
        self.ping_btn.clicked.connect(self._ping_clicked)
        self.memory_clear_btn.clicked.connect(self._memory_clear_clicked)
        action_grid.addWidget(self.dns_btn, 0, 0)
        action_grid.addWidget(self.ping_btn, 0, 1)
        action_grid.addWidget(self.memory_clear_btn, 1, 0, 1, 2)
        box.addLayout(action_grid)
        box.addStretch(1)
        left_column.addWidget(card)
        left_column.addStretch(1)

        card, box = self._other_card("Слоты конфига ROB RUN", "Резервные копии файлов settings_steam_*.dat.")
        self.slot_name = QLineEdit("Основной")
        self.slot_name.setPlaceholderText("Название слота")
        self.slot_name.setFixedHeight(36)
        self.slot_name.setStyleSheet(
            f"QLineEdit{{color:{TEXT};background:{BG};border:1px solid {LINE};border-radius:9px;padding:0 11px;}}"
            f"QLineEdit:focus{{border-color:{ACCENT};}}")
        box.addWidget(self.slot_name)
        slot_row = QHBoxLayout()
        slot_row.setSpacing(8)
        self.slot_save_btn = Btn("Сохранить", "primary", 38, 9)
        self.slot_load_btn = Btn("Загрузить", "ghost", 38, 9)
        self.slot_save_btn.clicked.connect(self._save_slot_clicked)
        self.slot_load_btn.clicked.connect(self._load_slot_clicked)
        slot_row.addWidget(self.slot_save_btn, 1)
        slot_row.addWidget(self.slot_load_btn, 1)
        box.addLayout(slot_row)
        self.slots_info = lbl("Последнее сохранение: ещё нет", 8.5, QFont.Medium, HEAD, True)
        box.addWidget(self.slots_info)
        right_column.addWidget(card)

        card, box = self._other_card(
            "Игровой комфорт",
            "Управление фоновыми процессами и системными игровыми функциями.")
        self.background_switch = Switch("", False)
        self.background_switch.toggled.connect(self._background_toggled)
        self.close_browsers_switch = Switch("", False)
        self.close_browsers_switch.toggled.connect(self._close_browsers_toggled)
        self.steam_overlay_switch = Switch("", False)
        self.steam_overlay_switch.toggled.connect(self._steam_overlay_toggled)

        def setting_row(widget, text):
            row_widget = QWidget()
            row_widget.setStyleSheet("background:transparent;border:none;")
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 3, 0, 3)
            row.setSpacing(8)
            row.addWidget(lbl(text, 9.0, QFont.Medium, TEXT, True), 1)
            row.addWidget(widget, 0, Qt.AlignRight | Qt.AlignVCenter)
            return row_widget

        rows = [
            setting_row(self.background_switch, "Оптимизация фона (Discord Overlay + браузеры)"),
            setting_row(self.close_browsers_switch, "Закрывать браузеры полностью при оптимизации"),
            setting_row(self.steam_overlay_switch, "Отключить оверлей Steam"),
        ]
        for index, row_widget in enumerate(rows):
            if index:
                separator = QFrame()
                separator.setFrameShape(QFrame.HLine)
                separator.setStyleSheet(f"background:{alpha('#FFFFFF', 12).name()};border:none;max-height:1px;min-height:1px;")
                box.addWidget(separator)
            box.addWidget(row_widget)

        separator = QFrame()
        separator.setFrameShape(QFrame.HLine)
        separator.setStyleSheet(f"background:{alpha('#FFFFFF', 12).name()};border:none;max-height:1px;min-height:1px;")
        box.addWidget(separator)

        # Отдельная строка управления: кнопки — прямые элементы layout,
        # поэтому их ширина не схлопывается внутри вложенного QWidget.
        sticky_row_widget = QWidget()
        sticky_row_widget.setStyleSheet("background:transparent;border:none;")
        sticky_row = QHBoxLayout(sticky_row_widget)
        sticky_row.setContentsMargins(0, 3, 0, 3)
        sticky_row.setSpacing(7)
        self.sticky_switch = Switch("Залипание клавиш (5× Shift)", sticky_keys_enabled())
        self.sticky_switch.toggled.connect(self._sticky_toggled)
        sticky_row.addWidget(self.sticky_switch, 0, Qt.AlignLeft | Qt.AlignVCenter)
        sticky_row.addStretch(1)
        box.addWidget(sticky_row_widget)
        right_column.addWidget(card)
        right_column.addStretch(1)

        # Обе колонки растягиваются до общей высоты доступной области.
        columns.setStretch(0, 1)
        columns.setStretch(1, 1)
        status_shell = QWidget()
        status_shell.setFixedHeight(36)
        status_shell.setStyleSheet("background:transparent;border:none;")
        status_row = QHBoxLayout(status_shell)
        status_row.setContentsMargins(12, 0, 12, 0)
        status_row.setSpacing(9)
        self.other_status_dot = QLabel("●")
        self.other_status_dot.setFixedWidth(12)
        self.other_status_dot.setStyleSheet(f"color:{OKC};background:transparent;font-size:13px;")
        self.other_status = lbl("Готово. Все инструменты выключены.", 9, QFont.Medium, HEAD, True)
        status_row.addWidget(self.other_status_dot)
        status_row.addWidget(self.other_status, 1)
        root_layout.addWidget(columns_widget, 1)
        root_layout.addWidget(status_shell, 0)

        self._refresh_slots_label()
        return root

    def build_device_opt_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;} QScrollBar:vertical{background:transparent;width:7px;margin:3px;} QScrollBar::handle:vertical{background:#454545;border-radius:3px;min-height:24px;} QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0px;}")
        body = QWidget()
        body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body.setMinimumWidth(0)
        root = QVBoxLayout(body)
        root.setContentsMargins(20, 12, 20, 20)
        root.setSpacing(12)

        hero = Card(accent=True)
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(20, 18, 20, 18)
        hv.setSpacing(10)
        hv.addWidget(lbl("ОПТИМИЗАЦИЯ УСТРОЙСТВ", 9, QFont.Bold, ACCENT, True))
        hv.addWidget(lbl("Единый профиль мыши и клавиатуры", 16, QFont.Bold, HEAD))
        hv.addWidget(lbl("Одна кнопка применяет параметры указателя, повтора клавиш и отключает случайное включение специальных режимов. Перед изменением исходные значения сохраняются для отката.", 9, QFont.Normal, MUTED, True))
        self.input_lag_apply_btn = Btn("ПРИМЕНИТЬ ОПТИМИЗАЦИЮ", "primary", 46, 9.5, QFont.Bold)
        self.input_lag_apply_btn.clicked.connect(self.apply_input_lag)
        hv.addWidget(self.input_lag_apply_btn)
        row = QHBoxLayout()
        self.input_lag_restore_btn = Btn("Вернуть исходные настройки", "ghost", 36, 8.5, QFont.DemiBold)
        self.input_lag_restore_btn.clicked.connect(self.restore_input_lag)
        guide_btn = Btn("Горячие клавиши и инструкция", "ghost", 36, 8.5)
        guide_btn.clicked.connect(self.show_input_lag_guide)
        row.addWidget(self.input_lag_restore_btn, 1)
        row.addWidget(guide_btn, 1)
        hv.addLayout(row)
        root.addWidget(hero)

        grid_card = Card()
        gv = QVBoxLayout(grid_card)
        gv.setContentsMargins(18, 15, 18, 15)
        gv.setSpacing(10)
        gv.addWidget(lbl("ЧТО ВОЙДЁТ В ПРОФИЛЬ", 10, QFont.Bold, HEAD))
        items = [
            ("МЫШЬ", "Ускорение выключено · скорость Windows 6/11"),
            ("КЛАВИАТУРА", "Задержка повтора 0 · скорость повтора 31"),
            ("СПЕЦВОЗМОЖНОСТИ", "Sticky Keys · Filter Keys · Toggle Keys и горячие сочетания отключены"),
            ("ДОПОЛНИТЕЛЬНО", "Параметры DPI и частоты опроса остаются под управлением ПО производителя"),
        ]
        for title, desc in items:
            line = QHBoxLayout()
            mark = lbl("✓", 12, QFont.Bold, OKC)
            mark.setFixedWidth(20)
            line.addWidget(mark)
            col = QVBoxLayout(); col.setSpacing(1)
            col.addWidget(lbl(title, 8, QFont.Bold, HEAD))
            col.addWidget(lbl(desc, 8.5, QFont.Normal, MUTED, True))
            line.addLayout(col, 1)
            gv.addLayout(line)
        root.addWidget(grid_card)

        usb = Card()
        uv = QVBoxLayout(usb)
        uv.setContentsMargins(18, 15, 18, 15)
        uv.setSpacing(9)
        uv.addWidget(lbl("USB-КОНТРОЛЛЕР · CPU 0", 10, QFont.Bold, HEAD))
        uv.addWidget(lbl("Назначение IRQ-прерываний выполняется для USB Host Controller целиком. Это не закрепляет каждую мышь/клавиатуру отдельно; поддержка зависит от драйвера и Windows.", 8.5, QFont.Normal, MUTED, True))
        head = QHBoxLayout()
        self.usb_controller_combo = QComboBox()
        self.usb_controller_combo.setMinimumHeight(40)
        self.usb_controller_combo.setStyleSheet(f"QComboBox{{color:{TEXT};background:{BG};border:1px solid {LINE};border-radius:9px;padding:7px 10px;}} QComboBox QAbstractItemView{{color:{TEXT};background:{SURF2};selection-background-color:{ACCENT2};}}")
        head.addWidget(self.usb_controller_combo, 1)
        refresh = Btn("↻", "ghost", 40, 10, QFont.Bold)
        refresh.setToolTip("Найти USB Host Controller")
        refresh.clicked.connect(self.refresh_usb_controllers)
        head.addWidget(refresh)
        uv.addLayout(head)
        self.usb_controller_info = lbl("Нажми ↻ для поиска USB Host Controller.", 8.5, QFont.Normal, MUTED, True)
        uv.addWidget(self.usb_controller_info)
        actions = QHBoxLayout()
        apply_btn = Btn("Назначить CPU 0", "primary", 38, 8.5, QFont.DemiBold)
        restore_btn = Btn("Восстановить", "ghost", 38, 8.5)
        apply_btn.clicked.connect(self.apply_usb_cpu0)
        restore_btn.clicked.connect(self.restore_usb_cpu0)
        actions.addWidget(apply_btn, 1); actions.addWidget(restore_btn, 1)
        uv.addLayout(actions)
        self.usb_status = lbl("Нужны права администратора и перезагрузка. Исходная политика сохраняется.", 8.3, QFont.Medium, MUTED, True)
        uv.addWidget(self.usb_status)
        root.addWidget(usb)
        root.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        return page

    def build_bios_page(self):
        page = QWidget()
        outer = QVBoxLayout(page); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;} QScrollBar:vertical{background:transparent;width:7px;margin:3px;} QScrollBar::handle:vertical{background:#392027;border-radius:3px;min-height:24px;} QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0px;}")
        body = QWidget(); body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        body.setMinimumWidth(0); body.setMaximumWidth(16777215)
        root = QVBoxLayout(body); root.setContentsMargins(24, 12, 24, 20); root.setSpacing(11)
        root.setAlignment(Qt.AlignTop)
        diag = Card(accent=True); dv = QVBoxLayout(diag); dv.setContentsMargins(16, 14, 16, 14); dv.setSpacing(9)
        head = QHBoxLayout(); title_col = QVBoxLayout(); title_col.setSpacing(3)
        title_col.addWidget(lbl("Диагностика из Windows", 13, QFont.Bold, HEAD))
        title_col.addWidget(lbl("Только чтение. XMP/EXPO, канал памяти и TPM не всегда доступны через стандартный WMI.", 8.5, QFont.Normal, MUTED, True))
        head.addLayout(title_col, 1)
        self.bios_check_btn = Btn("↻  Проверить текущие параметры", "primary", 38, 8.5, QFont.DemiBold); self.bios_check_btn.setMinimumWidth(210)
        self.bios_check_btn.clicked.connect(self.check_bios_parameters); head.addWidget(self.bios_check_btn); dv.addLayout(head)
        grid = QGridLayout(); grid.setHorizontalSpacing(9); grid.setVerticalSpacing(8)
        grid.setContentsMargins(0, 0, 0, 0); grid.setColumnStretch(0, 1); grid.setColumnStretch(1, 1)
        self.bios_values = {}
        rows = [("board", "Материнская плата", "Производитель и модель платы"), ("memory", "Профиль ОЗУ / частота", "XMP / EXPO не определяется достоверно WMI"), ("virtualization", "Аппаратная виртуализация", "Intel VT-x / AMD-V в прошивке"), ("boot", "Режим загрузки", "UEFI или Legacy"), ("secure", "Secure Boot", "Состояние безопасной загрузки"), ("fast", "Быстрый запуск Windows", "Fast Startup / Hiberboot")]
        for n, (key, name, desc) in enumerate(rows):
            cell=QWidget(); cell.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred); cell.setMinimumWidth(0)
            cell.setStyleSheet("background:transparent;border:none;")
            cv=QVBoxLayout(cell); cv.setContentsMargins(8,7,8,7); cv.setSpacing(3); cv.addWidget(lbl(name,9,QFont.DemiBold,TEXT))
            value=lbl("Не проверено",10,QFont.Bold,MUTED); cv.addWidget(value); cv.addWidget(lbl(desc,7.5,QFont.Normal,MUTED,True)); self.bios_values[key]=value
            grid.addWidget(cell,n//2,n%2)
        dv.addLayout(grid)
        fast_row=QHBoxLayout(); self.bios_fast_note=lbl("Отключение Fast Startup требует прав администратора.",8,QFont.Normal,MUTED,True); fast_row.addWidget(self.bios_fast_note,1)
        self.bios_fast_btn=Btn("Отключить быстрый запуск","ghost",34,8,QFont.DemiBold); self.bios_fast_btn.clicked.connect(self.disable_fast_startup); fast_row.addWidget(self.bios_fast_btn); dv.addLayout(fast_row); root.addWidget(diag)

        filter_row=QHBoxLayout(); filter_row.addWidget(lbl("УРОВЕНЬ НАСТРОЕК",8.5,QFont.Bold,ACCENT2))
        self.bios_filter=QComboBox(); self.bios_filter.addItems(["Все советы","Безопасно","Продвинуто и Эксперт"])
        self.bios_filter.setStyleSheet(f"QComboBox{{background:{SURF};color:{TEXT};border:1px solid {LINE};border-radius:7px;padding:6px 10px;min-width:190px;}} QComboBox QAbstractItemView{{background:{SURF};color:{TEXT};selection-background-color:{ACCENT};}}")
        filter_row.addStretch(1); filter_row.addWidget(self.bios_filter); root.addLayout(filter_row)
        self.bios_sections=[]
        self.bios_path_labels=[]
        self.bios_guide_cards=[]
        safe=self._bios_make_section("БЕЗОПАСНО И ОБЯЗАТЕЛЬНО",[
          ("01  ПАМЯТЬ · XMP / EXPO / DOCP","Включи профиль памяти, если комплект и плата поддерживают его. Начни с паспортного профиля; после включения проверь стабильность.",["Проверь точную модель и паспортную частоту памяти.","Не выставляй напряжение вручную без спецификации."],"ASUS: Ai Tweaker → ASUS: Ai Overclock Tuner · MSI: OC → A-XMP · Gigabyte: Tweaker → EXPO/XMP · ASRock: OC Tweaker"),
          ("02  ЗАГРУЗКА · UEFI / SECURE BOOT / TPM 2.0","Для современных требований могут понадобиться UEFI, Secure Boot и TPM 2.0 (AMD fTPM / Intel PTT). Перед отключением CSM проверь GPT и загрузчик Windows.",["Проверь режим загрузки и разметку системного диска.","Не очищай TPM и не меняй Secure Boot keys без необходимости."],"ASUS: Boot / Advanced → MSI: Settings → Security / Boot → Gigabyte: Settings → Miscellaneous → ASRock: Security / Boot"),
          ("03  ОХЛАЖДЕНИЕ · FAN CONTROL (PWM / DC)","Настрой кривые оборотов вентиляторов (Smart Fan / Q-Fan) по температуре CPU, чтобы убрать лишний шум в простое и избежать перегрева под нагрузкой.",["Выбери режим PWM для 4-pin вентиляторов и DC для 3-pin.","Сделай плавный график без резких скачков оборотов на 50–60 °C."],"ASUS: Monitor → Q-Fan · MSI: Hardware Monitor · Gigabyte: Smart Fan 6 · ASRock: H/W Monitor → FAN-Tastic Tuning")],"safe")
        advanced=self._bios_make_section("ПРОДВИНУТО · ДЛЯ СНИЖЕНИЯ ЗАДЕРЖЕК И БУСТА FPS",[
          ("04  ПРОЦЕССОР · BOOST И АНДЕРВОЛЬТИНГ","Включи штатный Turbo Boost / Precision Boost. Curve Optimizer, CPU Lite Load и Adaptive Offset — экспериментальные настройки: эффект и безопасный диапазон зависят от конкретного CPU и охлаждения.",["Не начинай с универсального значения -10/-15: проверяй малые шаги и напряжения.","После каждой правки проверь стабильность OCCT / CoreCycler и журнал WHEA."],"ASUS: Ai Tweaker / AMD Overclocking · MSI: OC → CPU Lite Load / Kombo Strike · Gigabyte: Tweaker → PBO · ASRock: OC Tweaker"),
          ("05  ОЗУ · КОНТРОЛЛЕР И ТАЙМИНГИ","UCLK=MEMCLK 1:1 на AM5 или Gear 1 на поддерживаемой Intel DDR4 могут снизить задержку, но зависят от частоты и контроллера. Вторичные тайминги требуют тестирования.",["Power Down Mode меняй только после проверки совместимости и измерений.","После таймингов прогони TestMem5 / MemTest86; при ошибках верни профиль."],"ASUS: Ai Tweaker → DRAM Timing · MSI: OC → Advanced DRAM Configuration · Gigabyte: Tweaker → Advanced Memory Settings · ASRock: OC Tweaker"),
          ("06  PCIe / GPU · RESIZABLE BAR И СКОРОСТЬ ШИНЫ","Above 4G Decoding и Resizable BAR полезны только в поддерживаемой связке. Не фиксируй поколение PCIe и не отключай ASPM без диагностики: это может вызвать нестабильность или повысить энергопотребление.",["Для ReBAR обычно нужны UEFI и отключённый CSM; проверь поддержку GPU и драйвера.","Сравни 1% Low FPS до и после в одном сценарии; при проблемах верни Auto."],"ASUS: Advanced → PCI Subsystem · MSI: Settings → Advanced → PCIe/PCI Subsystem · Gigabyte: Settings → IO Ports · ASRock: Advanced → Chipset Configuration")],"advanced")
        expert=self._bios_make_section("ЭКСПЕРТ · ПЕРИФЕРИЯ И ЧИСТОТА СИСТЕМЫ",[
          ("07  КОНТРОЛЛЕРЫ И АВТОЗАГРУЗКА СОФТА ПЛАТЫ","Отключай только точно неиспользуемые контроллеры. iGPU может быть нужна для Quick Sync, дополнительных мониторов или диагностики; встроенный звук и SATA отключай только при понимании последствий.",["Отключай установку фирменного ПО из BIOS только если не пользуешься им.","Не переключай SATA AHCI на RAID на установленной Windows; не отключай неизвестные устройства."],"ASUS: Advanced → Onboard Devices · MSI: Settings → Advanced → Integrated Peripherals · Gigabyte: Settings → IO Ports · ASRock: Advanced → Onboard Devices"),
          ("08  USB / PERIPHERALS","XHCI Hand-off передаёт управление USB-контроллером между прошивкой и ОС. На современных системах Auto обычно корректен; меняй настройку только при конкретной проблеме.",["Не меняй USB Legacy Support без причины.","Если клавиатура или мышь перестали работать до загрузки ОС — верни прежнее значение."],"ASUS: Advanced → USB Configuration · MSI: Settings → Advanced → USB Configuration · Gigabyte: Settings → IO Ports → USB · ASRock: Advanced → USB Configuration")],"expert")
        self.bios_sections=[safe,advanced,expert]
        root.addWidget(safe); root.addWidget(advanced); root.addWidget(expert)
        self.bios_filter.currentIndexChanged.connect(self._bios_apply_filter)
        self._bios_apply_filter()
        bottom=Card(); bv=QVBoxLayout(bottom); bv.setContentsMargins(15,12,15,12); bv.setSpacing(7)
        bv.addWidget(lbl("ПЕРЕЗАГРУЗКА В UEFI",10,QFont.Bold,HEAD))
        bv.addWidget(lbl("Сохраните все открытые файлы. Компьютер перезагрузится сразу в BIOS, если прошивка поддерживает запрос Windows.",8.5,QFont.Normal,MUTED,True))
        action=QHBoxLayout(); action.addWidget(lbl("Требуются права администратора. Для Legacy режим не запускаем.",8,QFont.Normal,MUTED,True),1)
        self.bios_reboot_btn=Btn("↗  Перезагрузить сразу в BIOS (UEFI)","primary",40,8.5,QFont.DemiBold); self.bios_reboot_btn.setMinimumWidth(250); self.bios_reboot_btn.clicked.connect(self.reboot_to_uefi); action.addWidget(self.bios_reboot_btn); bv.addLayout(action); root.addWidget(bottom)
        root.addWidget(lbl("Настройки BIOS не переключаются автоматически. Делай по одной правке и записывай исходное значение.",7.8,QFont.Normal,MUTED,True))
        body.setMinimumWidth(0)
        scroll.setWidget(body); outer.addWidget(scroll)
        # Диагностика при первом открытии страницы.
        QTimer.singleShot(250, self.check_bios_parameters)
        return page

    @staticmethod
    def _bios_normalize_board_brand(manufacturer):
        value = (manufacturer or "").strip().casefold()
        if any(x in value for x in ("micro-star", "msi")):
            return "MSI"
        if any(x in value for x in ("asustek", "asus")):
            return "ASUS"
        if "gigabyte" in value:
            return "Gigabyte"
        if "asrock" in value:
            return "ASRock"
        return ""

    @staticmethod
    def _bios_preferred_menu_path(all_paths, brand):
        """Return only the current board vendor path when the vendor is known."""
        if not brand:
            return "Где искать: " + all_paths
        aliases = {"MSI": ("MSI",), "ASUS": ("ASUS",), "Gigabyte": ("Gigabyte",), "ASRock": ("ASRock",)}
        for part in (all_paths or "").split(" · "):
            vendor, sep, path = part.partition(":")
            if sep and vendor.strip().casefold() in {x.casefold() for x in aliases.get(brand, (brand,))}:
                return f"Где искать ({brand}): {path.strip()}"
        return "Где искать: раздел настроек BIOS/UEFI; точное название зависит от модели платы"

    def _bios_make_section(self, heading, cards, level):
        section=QWidget(); layout=QVBoxLayout(section); layout.setContentsMargins(0,0,0,0); layout.setSpacing(8)
        layout.addWidget(lbl(heading,9,QFont.Bold,ACCENT2))
        grid=QGridLayout(); grid.setHorizontalSpacing(9); grid.setVerticalSpacing(9)
        grid.setContentsMargins(0, 0, 0, 0); grid.setColumnStretch(0, 1); grid.setColumnStretch(1, 1)
        for i,(title,desc,checks,path) in enumerate(cards):
            self._bios_add_guide_card(grid,i//2,i%2,title,desc,checks,path,level)
        layout.addLayout(grid); return section

    def _bios_add_guide_card(self, grid, row, col, title, description, checks, menu_path, level):
        card=Card(); card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred); card.setMinimumWidth(0)
        layout=QVBoxLayout(card); layout.setContentsMargins(14,12,14,12); layout.setSpacing(7)
        title_label=lbl(title,9.5,QFont.Bold,HEAD,True); title_label.setWordWrap(True); title_label.setMinimumWidth(0)
        desc_label=lbl(description,8.5,QFont.Normal,MUTED,True); desc_label.setWordWrap(True); desc_label.setMinimumWidth(0)
        layout.addWidget(title_label); layout.addWidget(desc_label)
        brand = getattr(self, "bios_board_brand", "")
        preferred = self._bios_preferred_menu_path(menu_path, brand)
        path_label = lbl(preferred,8.0,QFont.DemiBold,ACCENT2,True)
        path_label.setWordWrap(True); path_label.setMinimumWidth(0)
        layout.addWidget(path_label)
        self.bios_path_labels.append((path_label, menu_path))
        card._bios_title=title; card._bios_desc=desc_label; card._bios_desc_original=description
        card._bios_path=path_label; card._bios_checks=checks
        self.bios_guide_cards.append(card)
        state_path=os.path.join(APP_DATA_DIR,"bios_checklist_progress.json")
        try:
            with open(state_path,"r",encoding="utf-8") as f: saved=json.load(f)
        except Exception: saved={}
        for index,item in enumerate(checks):
            key=level+"|"+title+"|"+str(index)
            tick=QPushButton(("✓  " if saved.get(key) else "○  ")+item); tick.setCheckable(True); tick.setChecked(bool(saved.get(key))); tick.setCursor(Qt.PointingHandCursor)
            tick.setStyleSheet(f"QPushButton{{text-align:left;color:{MUTED};background:transparent;border:none;padding:3px 1px;font-size:8pt;}} QPushButton:hover{{color:{TEXT};background:transparent;border:none;}} QPushButton:checked{{color:{OKC};background:transparent;border:none;}}")
            def persist(checked,b=tick,k=key,text=item,path=state_path):
                b.setText(("✓  " if checked else "○  ")+text)
                try:
                    try:
                        with open(path,"r",encoding="utf-8") as f: data=json.load(f)
                    except Exception: data={}
                    data[k]=bool(checked)
                    os.makedirs(os.path.dirname(path),exist_ok=True)
                    with open(path,"w",encoding="utf-8") as f: json.dump(data,f,ensure_ascii=False,indent=2)
                except Exception: pass
            tick.toggled.connect(persist); layout.addWidget(tick)
        grid.addWidget(card,row,col)

    def _bios_refresh_hardware_guidance(self, data=None):
        cpu = str(getattr(self, "bios_cpu_name", "")).casefold()
        gpu = str(getattr(self, "bios_gpu_name", "")).casefold()
        board = (str((data or {}).get("boardManufacturer", "")) + " " +
                 str((data or {}).get("boardProduct", ""))).casefold()
        intel_platform = ("intel" in cpu) or any(x in cpu for x in ("i5-", "i7-", "i9-", "xeon")) or any(
            x in board for x in ("b460", "z490", "h410", "h470", "b560", "z590", "h510", "h610", "b660", "z690", "b760", "z790"))
        intel_cpu = intel_platform
        gtx16 = any(x in gpu for x in ("gtx 16", "gtx1650", "gtx1660", "gtx 1630", "gtx 1650", "gtx 1660"))
        is_10400_b460 = ("10400f" in cpu and "b460" in board)
        for card in getattr(self, "bios_guide_cards", []):
            title = getattr(card, "_bios_title", "")
            desc = getattr(card, "_bios_desc_original", "")
            if intel_cpu and title.startswith("04"):
                desc = "Включи штатный Intel Turbo Boost. AMD Precision Boost и Curve Optimizer к этому процессору не относятся; андервольтинг зависит от конкретной платы и версии BIOS."
            elif intel_cpu and title.startswith("05"):
                desc = "Для Intel DDR4 режим Gear 1 может снизить задержку, если контроллер и частота это позволяют. Вторичные тайминги требуют отдельного тестирования."
            elif ("ryzen" in cpu or "amd" in cpu) and "am5" not in cpu and title.startswith("05"):
                desc = "На AMD AM4 настройки контроллера и соотношение частот зависят от поколения Ryzen и BIOS. Не используй рекомендации UCLK=MEMCLK для AM5; меняй тайминги только после проверки стабильности."
            if is_10400_b460 and title.startswith("05"):
                desc += " Для Core i5-10400F на B460 штатный предел памяти — до 2666 МГц; более высокую частоту не обещаем."
            card._bios_desc.setText(desc)
            card.setVisible(not (gtx16 and title.startswith("06")))
            path = getattr(card, "_bios_path", None)
            if path is not None:
                path_text = path.text()
                if intel_cpu:
                    path_text = path_text.replace("AMD Overclocking", "Intel CPU Configuration")
                    path_text = path_text.replace("Precision Boost", "Intel Turbo Boost")
                    path_text = path_text.replace("Kombo Strike", "CPU Lite Load (только поддерживаемые MSI)")
                path.setText(path_text)

    def _bios_apply_filter(self, *_):
        mode=self.bios_filter.currentIndex() if hasattr(self,"bios_filter") else 0
        for i,section in enumerate(getattr(self,"bios_sections",[])):
            section.setVisible(mode==0 or (mode==1 and i==0) or (mode==2 and i in (1,2)))

    def check_bios_parameters(self):
        if not hasattr(self, "bios_check_btn") or not self.bios_check_btn.isEnabled():
            return
        self.bios_check_btn.setText("Проверяю…")
        self.bios_check_btn.setEnabled(False)
        task = OtherTask(_collect_bios_diagnostics)
        task.signals.finished.connect(self._bios_diagnostics_finished)
        self.bios_tasks.append(task)
        self.other_pool.start(task)

    def _bios_diagnostics_finished(self, ok, message):
        # Всегда возвращаем кнопку в рабочее состояние, включая ошибки разбора ответа.
        if hasattr(self, "bios_check_btn"):
            self.bios_check_btn.setEnabled(True)
            self.bios_check_btn.setText("↻  Проверить текущие параметры")
        if not ok:
            for value in self.bios_values.values():
                value.setText("Не определено")
            self.bios_fast_note.setText("Не удалось выполнить диагностику: " + str(message)[:220])
            return
        try:
            data = json.loads(message)
            self.bios_board_brand = self._bios_normalize_board_brand(data.get("boardManufacturer", ""))
            self.bios_cpu_name = str(data.get("cpuName") or "")
            self.bios_gpu_name = str(data.get("gpuName") or "")
            for path_label, all_paths in getattr(self, "bios_path_labels", []):
                path_label.setText(self._bios_preferred_menu_path(all_paths, self.bios_board_brand))
            self._bios_refresh_hardware_guidance(data)
            memory = str(data.get("memoryText") or "Частота / объём не определены") + " · XMP/EXPO: не определено"
            self.bios_values["memory"].setText(memory)
            board = " ".join(x for x in [data.get("boardManufacturer"), data.get("boardProduct"), data.get("boardVersion")] if x and x != "To be filled by O.E.M.")
            self.bios_values["board"].setText(board or "Модель не определена")
            for key, field in (("virtualization", "virtualization"), ("boot", "bootMode"), ("secure", "secureBoot"), ("fast", "fastStartup")):
                value = str(data.get(field, "Не определено"))
                self.bios_values[key].setText(value)
                if key == "boot" and value.strip().casefold() == "uefi":
                    color = HEAD
                else:
                    color = OKC if value == "Включено" else ("#D6A84F" if value in ("Отключено", "Legacy") else MUTED)
                self.bios_values[key].setStyleSheet(f"color:{color};font-weight:700;")
            self.bios_fast_note.setText("Данные обновлены. Для изменения Fast Startup нужны права администратора.")
        except Exception as exc:
            self.bios_fast_note.setText("Не удалось разобрать ответ диагностики: " + str(exc))

    def disable_fast_startup(self):
        _ok_backup, _backup_message = _require_original_backup()
        if not _ok_backup:
            QMessageBox.critical(self, "Резервная копия не создана", _backup_message)
            return
        if not IS_WIN:
            QMessageBox.warning(self, "Fast Startup", "Эта функция доступна только в Windows.")
            return
        try:
            admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            admin = False
        if not admin:
            QMessageBox.warning(self, "Нужны права администратора", "Запусти MILONEG VISUALS от имени администратора и повтори действие. Автоматическое повышение прав не выполняется.")
            return
        answer = QMessageBox.question(self, "Отключить быстрый запуск?", "Будет изменён параметр HiberbootEnabled в реестре Windows (HKLM). Это не меняет BIOS. Продолжить?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Power", 0, winreg.KEY_SET_VALUE)
            try:
                winreg.SetValueEx(key, "HiberbootEnabled", 0, winreg.REG_DWORD, 0)
            finally:
                winreg.CloseKey(key)
            self.bios_values["fast"].setText("Выключено")
            self.bios_fast_note.setText("Fast Startup отключён. Для применения полностью выключи и включи ПК или перезагрузи его.")
            QMessageBox.information(self, "Готово", "Быстрый запуск Windows отключён.")
        except Exception as exc:
            QMessageBox.critical(self, "Не удалось изменить параметр", str(exc))

    def reboot_to_uefi(self):
        if not IS_WIN:
            QMessageBox.warning(self, "UEFI", "Команда доступна только в Windows.")
            return
        try:
            admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            admin = False
        if not admin:
            QMessageBox.warning(self, "Нужны права администратора", "Для команды перезагрузки в прошивку требуются права администратора. Запусти программу от имени администратора.")
            return
        try:
            result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "(Get-ItemProperty -Path 'HKLM:\\SYSTEM\\CurrentControlSet\\Control' -Name PEFirmwareType -ErrorAction Stop).PEFirmwareType"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000), timeout=10)
            mode = (result.stdout or "").strip()
        except Exception:
            mode = ""
        if mode == "1":
            QMessageBox.warning(self, "Обнаружен Legacy", "Windows загружена в Legacy-режиме. Команда /fw может не сработать. Не переключай CSM/UEFI без проверки GPT и загрузчика. Перезагрузка отменена.")
            return
        if mode != "2":
            answer = QMessageBox.question(self, "Режим не определён", "Не удалось подтвердить UEFI. Попробовать выполнить команду перезагрузки в прошивку?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        answer = QMessageBox.question(self, "Перезагрузить в BIOS/UEFI?", "Сохрани все документы. ПК немедленно перезагрузится и попробует открыть настройки прошивки. Продолжить?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            subprocess.Popen(["shutdown.exe", "/r", "/fw", "/t", "0"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        except Exception as exc:
            QMessageBox.critical(self, "Ошибка перезагрузки", str(exc))

    def apply_input_lag(self):
        self._run_other_task(apply_input_lag_profile, "Сохраняю текущие параметры и применяю Input Lag…")

    def restore_input_lag(self):
        answer = QMessageBox.question(self, "Откатить Input Lag?", "Вернуть сохранённые значения мыши и клавиатуры Windows?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            self._run_other_task(restore_input_lag_profile, "Восстанавливаю исходные параметры Input Lag…")

    def show_input_lag_guide(self):
        body = (
            "<h3>1. Мышь — одинаковое и предсказуемое движение</h3>"
            "<ol>"
            "<li><b>Отключи ускорение:</b> Win + R → <code>main.cpl</code> → вкладка «Параметры указателя» → снять «Включить повышенную точность установки указателя».</li>"
            "<li><b>Масштаб 1:1:</b> в той же вкладке установи скорость указателя на <b>6 из 11</b> делений (среднее положение). Это стандартная рекомендация для предсказуемого raw movement; отдельные игры используют Raw Input и могут игнорировать эту настройку.</li>"
            "<li><b>DPI:</b> выбери комфортное значение в фирменной программе мыши. Для старта попробуй 800 или 1600 DPI и настрой чувствительность уже в игре. Не существует универсального «лучшего» DPI; избегай случайного переключения профилей.</li>"
            "<li><b>Polling Rate:</b> настрой в ПО производителя или встроенной памяти мыши. Начни с 1000 Hz; 2000/4000/8000 Hz используй только если мышь, USB-порт и система работают стабильно. Очень высокая частота может увеличить нагрузку на CPU и не гарантирует меньшую задержку.</li>"
            "</ol>"
            "<h3>2. Клавиатура — без фильтрации нажатий</h3>"
            "<ol>"
            "<li><b>Windows 11:</b> Параметры → Специальные возможности → Клавиатура. <b>Windows 10:</b> Параметры → Специальные возможности → Клавиатура. Выключи «Залипание клавиш» и «Фильтрация клавиш»; также отключи их быстрые сочетания, если они случайно срабатывают.</li>"
            "<li><b>Повтор клавиш:</b> Win + R → <code>control keyboard</code> → вкладка «Скорость». Установи «Задержка перед началом повтора» ближе к «Короткая», а «Скорость повтора» — ближе к «Высокая». Проверь в поле теста и выбери комфортное значение.</li>"
            "</ol>"
            "<h3>3. Питание и USB</h3>"
            "<ol>"
            "<li><b>USB-концентраторы:</b> Win + X → Диспетчер устройств → Контроллеры USB → свойства «USB Root Hub» / «Generic USB Hub» → «Управление электропитанием». Сними «Разрешить отключение этого устройства для экономии энергии», если вкладка и флажок доступны. Делай это точечно и запиши исходные настройки для отката.</li>"
            "<li><b>Схема питания:</b> Панель управления → Электропитание. На настольном ПК можно выбрать «Высокая производительность», если она доступна. На ноутбуке учитывай нагрев и расход батареи; режим «Лучшая производительность» в Параметры → Система → Питание и батарея часто разумнее постоянного максимального режима.</li>"
            "<li><b>Оверлеи:</b> отключи ненужные Xbox Game Bar, Discord Overlay, NVIDIA/AMD overlay, Steam Overlay и фоновые программы записи/мониторинга. Оставь только те, которыми действительно пользуешься, и сравни задержку до/после.</li>"
            "</ol>"
            "<h3>4. Горячие клавиши и навигация</h3>"
            "<ul>"
            "<li><b>Ctrl + Backspace / Ctrl + Delete:</b> удалить слово слева / справа от курсора.</li>"
            "<li><b>Ctrl + ← / →:</b> перемещение по словам; добавь Shift для выделения.</li>"
            "<li><b>Win + ← / → / ↑ / ↓:</b> привязка, разворачивание и сворачивание окна.</li>"
            "<li><b>Win + V:</b> история буфера обмена (нужно один раз включить).</li>"
            "<li><b>Ctrl + Shift + Esc:</b> открыть Диспетчер задач.</li>"
            "</ul>"
            "<h3>5. Безопасность — чего не делать</h3>"
            "<ul>"
            "<li>Не применяй случайные .reg-файлы и твики вроде массового изменения <code>MouseDataQueueSize</code>, <code>KeyboardDataQueueSize</code>, <code>IRQ</code>, <code>Interrupt Management\\Affinity Policy</code> или таймеров Windows без точного понимания назначения и резервной копии. Такие изменения редко дают универсальный выигрыш.</li>"
            "<li>Избегай «input lag optimizer», debloat-скриптов, драйвер-паков и неизвестных программ, требующих отключить Defender, Secure Boot или античит.</li>"
            "<li>Не используй макросы, инжекторы, перехватчики ввода и драйверы-фильтры, запрещённые правилами игры. Они могут вызвать блокировку античитом. Проверяй правила конкретной игры и скачивай ПО только с сайта производителя.</li>"
            "<li>Перед изменением USB-питания или системных параметров создай точку восстановления. Меняй по одному параметру и проверяй результат в одной и той же игре/сценарии.</li>"
            "</ul>"
            "<p><b>Важно:</b> эти настройки не гарантируют снижение input lag на каждом ПК. На задержку также влияют частота кадров, дисплей, беспроводной канал, прошивка устройства и сама игра. Для USB HID Windows использует механизмы управления питанием; не отключай выборочное приостановление вслепую, если устройство работает нормально.</p>"
        )
        self._show_nvidia_text_dialog("Гайд по мыши и клавиатуре — Windows 10/11", body, 650)

    def refresh_usb_controllers(self):
        self.usb_controller_combo.clear()
        try:
            devices = list_usb_host_controllers()
            self._usb_devices = devices
            for d in devices:
                label = f"{d.get('name','USB Controller')}  ·  {d.get('status','Unknown')}"
                self.usb_controller_combo.addItem(label, d.get("instance_id"))
            if not devices:
                self.usb_controller_info.setText("USB Host Controller не найдены. Проверь диспетчер устройств или PowerShell.")
            else:
                self.usb_controller_info.setText(f"Найдено контроллеров: {len(devices)}. Настройка применяется к контроллеру целиком, не к отдельному USB-порту.")
        except Exception as e:
            self.usb_controller_info.setText(f"Не удалось получить список устройств: {e}")

    def apply_usb_cpu0(self):
        instance = self.usb_controller_combo.currentData()
        if not instance:
            self.usb_status.setText("Сначала обнови список и выбери USB-контроллер.")
            return
        answer = QMessageBox.warning(self, "Назначить USB-прерывания на CPU 0?",
            "Будет изменена политика прерываний выбранного USB Host Controller в реестре. Нужны права администратора и перезагрузка. Это может ухудшить производительность или временно нарушить работу USB-устройств. Продолжить?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes: return
        self._run_other_task(lambda: set_usb_controller_cpu0(instance), "Сохраняю исходную политику и назначаю CPU 0…")

    def restore_usb_cpu0(self):
        instance = self.usb_controller_combo.currentData()
        if not instance:
            self.usb_status.setText("Выбери USB-контроллер для восстановления.")
            return
        self._run_other_task(lambda: restore_usb_controller_affinity(instance), "Восстанавливаю исходную политику USB…")

    def build_cross(self):
        st = self.st
        page = QWidget()
        h = QHBoxLayout(page)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(16)

        left = Card()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(20, 20, 20, 20)
        lv.setSpacing(10)
        lv.addWidget(lbl("Форма прицела", 12, QFont.DemiBold))
        grid = QGridLayout()
        grid.setSpacing(14)
        self.chips = []
        for i, (name, _k) in enumerate(SHAPES):
            # Plain text labels: no decorative glyphs beside crosshair names.
            b = Btn(name, "ghost", 40, 10)
            b.clicked.connect(lambda _=False, n=i: self.pick_shape(n))
            grid.addWidget(b, i // 5, i % 5)
            self.chips.append(b)
        for c in range(5):
            grid.setColumnStretch(c, 1)
        lv.addLayout(grid)
        lv.addSpacing(6)
        lv.addWidget(lbl("Цвет", 12, QFont.DemiBold))
        self.swatches = Swatches(st, 10, 26, 14)
        self.swatches.picked.connect(self.pick_color)
        color_row = QHBoxLayout()
        color_row.setSpacing(12)
        color_row.addWidget(self.swatches, 0, Qt.AlignLeft | Qt.AlignVCenter)
        color_row.addStretch(1)
        cb = Btn("Свой цвет…", "ghost", 42, 10)
        cb.setFixedWidth(170)
        cb.clicked.connect(self.custom_color)
        color_row.addWidget(cb, 0, Qt.AlignRight | Qt.AlignVCenter)
        lv.addLayout(color_row)
        lv.addStretch(1)
        lv.addWidget(lbl("Прицел показывается поверх игры отдельным прозрачным окном. Игра должна быть "
                         "в режиме «окно» или «окно без рамки». В игру он не встроен и её не трогает.",
                         9, QFont.Normal, MUTED, True))
        tools_row = QHBoxLayout(); tools_row.setSpacing(8)
        editor_btn = Btn("Редактор 31×31", "primary", 38, 9)
        editor_btn.clicked.connect(self.open_crosshair_editor)
        export_btn = Btn("Экспорт MV1", "ghost", 38, 9)
        export_btn.clicked.connect(self.export_crosshair_code)
        import_btn = Btn("Импорт MV1", "ghost", 38, 9)
        import_btn.clicked.connect(self.import_crosshair_code)
        tools_row.addWidget(editor_btn, 2); tools_row.addWidget(export_btn, 1); tools_row.addWidget(import_btn, 1)
        lv.addLayout(tools_row)
        h.addWidget(left, 1)

        right = Card()
        right.setFixedWidth(330)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(20, 20, 20, 20)
        rv.setSpacing(6)
        self.preview = Preview(st, 2.0)
        self.preview.setFixedHeight(230)
        rv.addWidget(self.preview)
        self.cross_toggle_btn = Btn("Показать / скрыть прицел · F9", "primary", 44, 10)
        self.cross_toggle_btn.clicked.connect(self.toggle_overlay)
        rv.addWidget(self.cross_toggle_btn)
        rv.addSpacing(5)
        self.sl_size = Slider("Размер", 5, 36, st.size)
        self.sl_thick = Slider("Толщина", 1, 6, st.thickness)
        self.sl_gap = Slider("Зазор", 0, 18, st.gap)
        self.sl_size.valueChanged.connect(lambda v: self.set_attr("size", v))
        self.sl_thick.valueChanged.connect(lambda v: self.set_attr("thickness", v))
        self.sl_gap.valueChanged.connect(lambda v: self.set_attr("gap", v))
        for s_ in (self.sl_size, self.sl_thick, self.sl_gap):
            rv.addWidget(s_)
        self.sw_outline = Switch("Чёрная обводка", st.outline)
        self.sw_outline.toggled.connect(lambda v: self.set_attr("outline", v))
        rv.addWidget(self.sw_outline)
        rv.addStretch(1)
        h.addWidget(right)
        return page

    def pick_shape(self, i):
        self.st.custom_pattern = None
        self.st.shape = i
        self.st.touch()

    def pick_color(self, c):
        self.st.color = c
        self.st.touch()

    def custom_color(self):
        c = QColorDialog.getColor(QColor(self.st.color), self, "Цвет прицела")
        if c.isValid():
            self.pick_color(c.name())

    def toggle_overlay(self):
        self.st.visible = not self.st.visible
        self.st.touch()

    def build_gfx(self):
        st = self.st
        page = QWidget()
        h = QHBoxLayout(page)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(16)

        left = Card()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(20, 20, 20, 20)
        lv.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(lbl("Цвет экрана", 12, QFont.DemiBold))
        top.addStretch(1)
        top.addWidget(lbl("Правая кнопка по своему шаблону — удалить", 9, QFont.Normal, MUTED))
        lv.addLayout(top)
        self.gfx_grid = QGridLayout()
        self.gfx_grid.setSpacing(10)
        lv.addLayout(self.gfx_grid)
        lv.addSpacing(4)
        dials = QHBoxLayout()
        dials.setSpacing(8)
        self.sl_sat = Dial("Насыщенность", 0, 300, st.gfx_sat)
        self.sl_con = Dial("Контрастность", 0, 300, st.gfx_con)
        self.sl_bri = Dial("Яркость", 0, 300, st.gfx_bri)
        self.sl_sat.valueChanged.connect(lambda v: self.set_gfx("gfx_sat", v))
        self.sl_con.valueChanged.connect(lambda v: self.set_gfx("gfx_con", v))
        self.sl_bri.valueChanged.connect(lambda v: self.set_gfx("gfx_bri", v))
        for d_ in (self.sl_sat, self.sl_con, self.sl_bri):
            dials.addWidget(d_, 1)
        lv.addLayout(dials, 1)
        gp = GfxPreview(st)
        gp.setFixedHeight(96)
        lv.addWidget(gp)
        self.gfx_status = lbl("●  Ожидание применения", 9.5, QFont.DemiBold, OKC, True)
        self.gfx_status.setMinimumHeight(30)
        self.gfx_status.setContentsMargins(10, 5, 10, 5)
        self.gfx_status.setStyleSheet(
            f"color:{OKC};background:transparent;border:none;padding:5px 0px")
        lv.addWidget(self.gfx_status)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.gfx_name = QLineEdit()
        self.gfx_name.setPlaceholderText("Название своего шаблона")
        self.gfx_name.setFont(font(11))
        self.gfx_name.setFixedHeight(44)
        self.gfx_name.setMaxLength(24)
        self.gfx_name.setStyleSheet(
            f"QLineEdit{{background:{SURF2};color:{TEXT};border:1px solid {LINE};"
            f"border-radius:10px;padding:0 14px;selection-background-color:{ACCENT2}}}"
            f"QLineEdit:focus{{border:1px solid {ACCENT}}}")
        self.gfx_name.returnPressed.connect(self.save_custom_gfx)
        sv = Btn("Сохранить шаблон", "primary", 44, 10)
        sv.setFixedWidth(190)
        sv.clicked.connect(self.save_custom_gfx)
        rs = Btn("Сбросить · F7", "ghost", 44, 10)
        rs.setFixedWidth(160)
        rs.clicked.connect(self.reset_gfx)
        row.addWidget(self.gfx_name, 1)
        row.addWidget(sv)
        row.addWidget(rs)
        lv.addLayout(row)
        h.addWidget(left, 1)

        self.rebuild_gfx_presets()
        return page



    def build_opt_page(self):
        page = QWidget()
        h = QHBoxLayout(page)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(16)

        # Левая панель: режимы в виде цельных плиток + компактный журнал.
        plate = Card(accent=True)
        plate.setMinimumWidth(0)
        plate.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        pv = QVBoxLayout(plate)
        pv.setContentsMargins(20, 20, 20, 20)
        pv.setSpacing(9)
        hd = QHBoxLayout()
        hd.addWidget(lbl("Оптимизация конфига ROB RUN", 15, QFont.Bold))
        hd.addStretch(1)
        badge = QLabel("ROB RUN")
        badge.setFont(font(9, QFont.DemiBold, True))
        badge.setStyleSheet(f"color:{HEAD};background:transparent;border:none;padding:3px 0px")
        hd.addWidget(badge)
        pv.addLayout(hd)
        pv.addWidget(lbl("Выбери профиль графики. Исходный файл сохраняется в резервную копию.",
                         9.5, QFont.Normal, MUTED, True))
        pv.addSpacing(3)

        # Все плитки имеют одинаковое нейтральное состояние. Ни один режим не
        # подсвечивается как выбранный заранее: акцент используется только при hover.
        for mode, number, title, desc in (
                (1, "01", "Баланс", "Качество изображения и более стабильный FPS."),
                (2, "02", "Максимум FPS", "Минимум эффектов ради максимальной частоты кадров."),
                (3, "03", "Вернуть настройки", "Восстановить конфигурацию из резервной копии.")):
            tile = QPushButton()
            tile.setCursor(Qt.PointingHandCursor)
            tile.setMinimumHeight(66)
            tile.setMaximumHeight(70)
            tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            tile.setStyleSheet(
                f"QPushButton{{text-align:left;background:{SURF2};border:1px solid {LINE};"
                f"border-radius:12px;padding:0px;}}"
                f"QPushButton:hover{{background:{SURF3};border:1px solid {_mix_hex(LINE, ACCENT2, .38)};}}"
                f"QPushButton:pressed{{background:{BG};border:1px solid {_mix_hex(LINE, ACCENT2, .38)};}}"
                f"QPushButton:focus{{border:1px solid {_mix_hex(LINE, ACCENT2, .38)};}}")
            tl = QHBoxLayout(tile)
            tl.setContentsMargins(13, 8, 14, 8)
            tl.setSpacing(12)
            num = QLabel(number)
            num.setAlignment(Qt.AlignCenter)
            num.setFixedSize(38, 38)
            num.setFont(font(10, QFont.Bold, True))
            num.setStyleSheet(f"color:{HEAD};background:{SURF3};"
                              f"border:1px solid {LINE};border-radius:10px;")
            tl.addWidget(num)
            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(3)
            title_label = QLabel(title)
            title_label.setFont(font(10.5, QFont.Bold))
            title_label.setStyleSheet(f"color:{HEAD};background:transparent;border:none;")
            desc_label = QLabel(desc)
            desc_label.setFont(font(8.7))
            desc_label.setStyleSheet(f"color:{MUTED};background:transparent;border:none;")
            desc_label.setWordWrap(False)
            text_col.addWidget(title_label)
            text_col.addWidget(desc_label)
            tl.addLayout(text_col, 1)
            arrow = QLabel("›")
            arrow.setFont(font(20, QFont.Normal))
            arrow.setStyleSheet(f"color:{MUTED};background:transparent;border:none;")
            tl.addWidget(arrow)
            tile.clicked.connect(lambda _=False, m=mode: self.run_opt(m))
            pv.addWidget(tile)

        log_head = QHBoxLayout()
        log_head.addWidget(lbl("Журнал изменений", 9.5, QFont.DemiBold, HEAD))
        log_head.addStretch(1)
        log_head.addWidget(lbl("CONFIG / LOG", 8, QFont.Medium, MUTED))
        pv.addLayout(log_head)
        self.opt_log = QLabel("")
        self.opt_log.setTextFormat(Qt.RichText)
        self.opt_log.setWordWrap(True)
        self.opt_log.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.opt_log.setFont(font(9.2))
        self.opt_log.setMinimumHeight(95)
        self.opt_log.setStyleSheet(f"color:{TEXT};background:{BG};border:1px solid {LINE};border-radius:10px;padding:11px")
        pv.addWidget(self.opt_log, 1)
        bottom = QHBoxLayout()
        ob = Btn("Открыть папку настроек", "ghost", 38, 9.5)
        ob.clicked.connect(self.open_conf_dir)
        bottom.addWidget(ob)
        bottom.addWidget(lbl("Steam Cloud может вернуть старый конфиг — при откате временно отключи синхронизацию.",
                             8.2, QFont.Normal, MUTED, True), 1)
        pv.addLayout(bottom)
        h.addWidget(plate, 11)

        # Правая панель: две смысловые секции NVIDIA с одинаковыми парными действиями.
        nv = Card()
        nv.setMinimumWidth(0)
        nv.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        nvbox = QVBoxLayout(nv)
        nvbox.setContentsMargins(20, 20, 20, 20)
        nvbox.setSpacing(10)
        nvhead = QHBoxLayout()
        nvhead.addWidget(lbl("Настройки NVIDIA", 15, QFont.Bold))
        nvhead.addStretch(1)
        nbadge = QLabel("GPU / 3D")
        nbadge.setFont(font(9, QFont.DemiBold, True))
        nbadge.setStyleSheet(f"color:{HEAD};background:transparent;border:none;padding:3px 0px")
        nvhead.addWidget(nbadge)
        nvbox.addLayout(nvhead)

        nvbox.addWidget(lbl("ПАНЕЛЬ УПРАВЛЕНИЯ NVIDIA (3D)", 9, QFont.Bold, HEAD))
        nvbox.addWidget(lbl("Открой подсказки для глобальных параметров или отдельного профиля игры.",
                            8.8, QFont.Normal, MUTED, True))
        row_a = QHBoxLayout(); row_a.setSpacing(8)
        general_btn = Btn("Общие параметры", "ghost", 42, 9.2, QFont.DemiBold)
        general_btn.clicked.connect(lambda: self.show_nv_profile("general"))
        game_btn = Btn("Профиль ROB RUN", "primary", 42, 9.2, QFont.DemiBold)
        game_btn.clicked.connect(lambda: self.show_nv_profile("rob_run"))
        row_a.addWidget(general_btn, 1); row_a.addWidget(game_btn, 1)
        nvbox.addLayout(row_a)

        sep = QFrame(); sep.setFrameShape(QFrame.HLine); sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{LINE};border:none;")
        nvbox.addWidget(sep)
        nvbox.addWidget(lbl("NVIDIA PROFILE INSPECTOR", 9, QFont.Bold, HEAD))
        nvbox.addWidget(lbl("Расширенные параметры профиля RobRun: сглаживание и детализация текстур.",
                            8.8, QFont.Normal, MUTED, True))
        row_b = QHBoxLayout(); row_b.setSpacing(8)
        inspector_help = Btn("Пошаговый гайд", "ghost", 42, 9.2, QFont.DemiBold)
        inspector_help.clicked.connect(self.show_inspector_instructions)
        inspector_download = Btn("Скачать инспектор ↗", "primary", 42, 9.2, QFont.DemiBold)
        inspector_download.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(
            "https://github.com/Orbmu2k/nvidiaProfileInspector/releases/latest")))
        row_b.addWidget(inspector_help, 1); row_b.addWidget(inspector_download, 1)
        nvbox.addLayout(row_b)
        nvbox.addStretch(1)
        reminder = QLabel("ⓘ  ГП рендеринга — ваша основная видеокарта. Не меняй этот параметр без необходимости.")
        reminder.setWordWrap(True)
        reminder.setFont(font(8.7, QFont.Medium))
        reminder.setStyleSheet(f"color:{HEAD};background:{SURF2};border:1px solid {LINE};border-radius:10px;padding:10px;")
        nvbox.addWidget(reminder)
        h.addWidget(nv, 9)
        return page

    def _show_nvidia_text_dialog(self, title, body_html, min_height=430):
        """Theme-safe NVIDIA help dialog; avoids QMessageBox's broken rich-text layout."""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setModal(True)
        dialog.setMinimumSize(620, min_height)
        dialog.resize(700, min_height)
        dialog.setStyleSheet(
            f"QDialog{{background:{BG};color:{TEXT};}}"
            f"QLabel#dialogTitle{{color:{HEAD};background:transparent;font-size:16px;font-weight:700;padding:2px 0 8px 0;}}"
            f"QTextBrowser{{background:{SURF};color:{TEXT};border:1px solid {LINE};"
            f"border-radius:10px;padding:14px;font-size:12px;selection-background-color:{ACCENT};}}"
            f"QPushButton{{background:{SURF2};color:{TEXT};border:1px solid {LINE};"
            f"border-radius:8px;padding:9px 24px;min-width:90px;font-weight:600;}}"
            f"QPushButton:hover{{background:{SURF3};border-color:{_mix_hex(LINE, ACCENT2, .38)};}}"
        )
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("dialogTitle")
        layout.addWidget(heading)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setHtml(
            "<html><head><style>"
            f"body{{color:{TEXT};font-family:'Segoe UI';font-size:12px;line-height:1.45;}}"
            f"h3{{color:{HEAD};font-size:15px;margin:0 0 10px 0;}}"
            f"li{{margin:0 0 7px 0;}} p{{margin:10px 0 0 0;}}"
            f"b,code{{color:{HEAD};}} code{{background:{SURF2};padding:2px 4px;}}"
            "</style></head><body>" + body_html + "</body></html>"
        )
        layout.addWidget(browser, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton("Понятно")
        ok.clicked.connect(dialog.accept)
        buttons.addWidget(ok)
        layout.addLayout(buttons)
        dialog.exec()

    def show_inspector_instructions(self):
        body = (
            "<h3>Настройка профиля RobRun</h3>"
            "<ol>"
            "<li>Открой NVIDIA Profile Inspector.</li>"
            "<li>В списке профилей найди <b>RobRun</b>. Если его нет — создай профиль кнопкой <b>Create new profile</b> и назови его <b>RobRun</b>.</li>"
            "<li>Добавь исполняемый файл игры через <b>Add application to current profile</b> (если требуется).</li>"
            "<li>В разделе <b>Antialiasing</b> найди <b>Antialiasing - Transparency Supersampling</b> и выбери <code>0x00000008 AA_MODE_REPLAY_MODE_ALL</code>.</li>"
            "<li>В разделе <b>Texture Filtering</b> найди <b>Texture Filtering - LOD Bias (DX)</b> и установи <code>+3</code>.</li>"
            "<li>Нажми <b>Apply changes</b> в правом верхнем углу.</li>"
            "</ol>"
            "<p><b>Важно:</b> названия и доступность параметров могут отличаться в зависимости от версии драйвера. "
            "Не меняй остальные параметры, если не понимаешь их назначение.</p>"
        )
        self._show_nvidia_text_dialog("NVIDIA Profile Inspector — профиль RobRun", body, 410)

    def build_pc_opt_page(self):
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)

        control = Card(accent=True)
        control.setMinimumWidth(0)
        control.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        cv = QVBoxLayout(control)
        cv.setContentsMargins(20, 20, 20, 20)
        cv.setSpacing(10)
        cv.addWidget(lbl("Оптимизация Windows", 16, QFont.Bold))
        cv.addWidget(lbl("Настрой системные параметры Windows 10/11 для игр. Перед запуском рекомендуется создать точку восстановления.",
                         9.2, QFont.Normal, MUTED, True))

        actions = QHBoxLayout()
        actions.setSpacing(10)
        restore = Btn("1. Точка восстановления", "ghost", 48, 10, QFont.DemiBold)
        restore.clicked.connect(self.create_pc_restore_point)
        start = Btn("2. Запустить оптимизацию", "primary", 48, 10, QFont.Bold)
        start.clicked.connect(self.start_pc_optimization)
        actions.addWidget(restore, 1)
        actions.addWidget(start, 1)
        cv.addLayout(actions)
        rollback = Btn("↶  Вернуть параметры до оптимизации", "ghost", 36, 9, QFont.DemiBold)
        rollback.clicked.connect(self.restore_pc_optimization)
        cv.addWidget(rollback)

        terminal = QWidget()
        terminal.setObjectName("pcTerminal")
        terminal.setStyleSheet(f"QWidget#pcTerminal{{background:{BG};border:1px solid {LINE};border-radius:12px;}}")
        tv = QVBoxLayout(terminal)
        tv.setContentsMargins(13, 10, 13, 12)
        tv.setSpacing(8)
        terminal_head = QHBoxLayout()
        terminal_head.addWidget(lbl("Журнал выполнения PowerShell", 9.5, QFont.DemiBold, HEAD))
        terminal_head.addStretch(1)
        terminal_head.addWidget(lbl("● ЖУРНАЛ", 8, QFont.Bold, OKC))
        tv.addLayout(terminal_head)
        self.pc_log = QLabel("Ожидание запуска.\nВыбери действие выше — ход выполнения появится здесь.")
        self.pc_log.setWordWrap(True)
        self.pc_log.setTextFormat(Qt.PlainText)
        self.pc_log.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.pc_log.setFont(QFont("Cascadia Code", 9) if QFont("Cascadia Code").exactMatch() else QFont("Consolas", 9))
        self.pc_log.setMinimumHeight(180)
        self.pc_log.setStyleSheet(f"color:{TEXT};background:transparent;border:none;padding:2px;")
        tv.addWidget(self.pc_log, 1)
        cv.addWidget(terminal, 1)
        row.addWidget(control, 11)

        info = Card()
        info.setMinimumWidth(0)
        info.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        iv = QVBoxLayout(info)
        iv.setContentsMargins(20, 20, 20, 20)
        iv.setSpacing(9)
        iv.addWidget(lbl("ЧТО ИЗМЕНИТСЯ", 10, QFont.Bold, HEAD))
        descriptions = [
            ("Питание", "Включает схему «Максимальная производительность» и отключает энергосбережение PCIe для снижения риска микрофризов."),
            ("Игры и графика", "Включает Game Mode и HAGS, повышает приоритет игровых задач и отключает фоновую запись Game DVR."),
            ("Сеть и пинг", "Настраивает TCP-параметры для игровых пакетов и очищает кэш DNS."),
            ("Фоновая нагрузка", "Ограничивает телеметрию, фоновые приложения и системные рекламные подсказки."),
            ("Службы и мусор", "Переводит выбранные необязательные службы в ручной режим и очищает временные файлы, не затрагивая личные документы."),
        ]
        for title, body in descriptions:
            block = QVBoxLayout()
            block.setContentsMargins(10, 7, 10, 7)
            block.setSpacing(3)
            block.addWidget(lbl("•  " + title, 9.5, QFont.DemiBold, HEAD))
            block.addWidget(lbl(body, 8.8, QFont.Normal, MUTED, True))
            feature_shell = QWidget()
            feature_shell.setObjectName("InnerContainer")
            feature_shell.setStyleSheet("background:transparent;border:none;")
            feature_shell.setLayout(block)
            iv.addWidget(feature_shell)
        iv.addStretch(1)
        iv.addWidget(lbl("Изменения системные и могут требовать перезагрузки. Прирост FPS или снижение пинга не гарантируются.",
                         8.5, QFont.Normal, MUTED, True))
        row.addWidget(info, 9)
        return page

    def _launch_admin_ps(self, script_text, action_label):
        """Запускает PowerShell-скрипт с UAC-подтверждением и сохраняет transcript."""
        if not IS_WIN:
            self.pc_log.setText("Эта операция доступна только в Windows 10/11.")
            return
        if getattr(self, "_pc_process", None) is not None and self._pc_process.poll() is None:
            QMessageBox.information(self, "Оптимизация ПК", "Предыдущая операция ещё выполняется.")
            return
        work = tempfile.mkdtemp(prefix="miloneg_pc_opt_")
        ps_path = os.path.join(work, "task.ps1")
        log_path = os.path.join(work, "task.log")
        # Transcript создаётся уже в повышенном PowerShell-процессе.
        script = "$ErrorActionPreference = 'Continue'\nStart-Transcript -Path " + "'" + log_path.replace("'", "''") + "' -Force | Out-Null\n" + script_text + "\nStop-Transcript\n"
        with open(ps_path, "w", encoding="utf-8-sig", newline="\r\n") as fh:
            fh.write(script)
        ps_path_q = ps_path.replace("'", "''")
        command = "$argLine = '-NoProfile -ExecutionPolicy Bypass -File \"' + '" + ps_path_q + "' + '\"'; $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -PassThru -ArgumentList $argLine; exit $p.ExitCode"
        self.pc_log.setText(action_label + "\nОжидание подтверждения UAC...")
        try:
            self._pc_log_path = log_path
            self._pc_process = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-Command", command],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self._pc_timer = QTimer(self)
            self._pc_timer.timeout.connect(self._poll_pc_task)
            self._pc_timer.start(700)
        except Exception as ex:
            self.pc_log.setText("Не удалось запустить PowerShell: " + str(ex))

    def _poll_pc_task(self):
        log_path = getattr(self, "_pc_log_path", "")
        try:
            if log_path and os.path.isfile(log_path):
                with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                    content = fh.read()
                self.pc_log.setText(content[-7000:] if content else "Операция выполняется...")
        except Exception:
            pass
        proc = getattr(self, "_pc_process", None)
        if proc is not None and proc.poll() is not None:
            self._pc_timer.stop()
            if proc.returncode == 0:
                self.pc_log.setText(self.pc_log.text() + "\n\nОперация завершена. Если менялись HAGS и параметры питания, перезагрузите ПК.")
            else:
                self.pc_log.setText(self.pc_log.text() + "\n\nОперация завершилась или была отменена. Проверьте запрос UAC и журнал выше.")

    def create_pc_restore_point(self):
        script = r"""$ErrorActionPreference = "Stop"
Write-Host "=== Создание точки восстановления ===" -ForegroundColor Cyan
try {
    Checkpoint-Computer -Description "ДО ОПТИМИЗАЦИИ" -RestorePointType "MODIFY_SETTINGS"
    Write-Host "Точка восстановления «ДО ОПТИМИЗАЦИИ» создана." -ForegroundColor Green
} catch {
    Write-Host ("Не удалось создать точку восстановления: " + $_.Exception.Message) -ForegroundColor Red
    Write-Host "Проверь, включена ли защита системы для диска Windows и не создавалась ли точка недавно."
    exit 1
}"""
        self._launch_admin_ps(script, "Создание точки восстановления «ДО ОПТИМИЗАЦИИ»...")

    def start_pc_optimization(self):
        _ok_backup, _backup_message = _require_original_backup()
        if not _ok_backup:
            QMessageBox.critical(self, "Резервная копия не создана", _backup_message + "\n\nОптимизация отменена.")
            return

        restore_choice = QMessageBox.question(
            self, "Точка восстановления",
            "Перед изменением системных параметров создать точку восстановления Windows?\n\n"
            "Да — создать точку и затем повторно нажать «Запустить оптимизацию».\n"
            "Нет — продолжить без новой точки.",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
        if restore_choice == QMessageBox.Cancel:
            return
        if restore_choice == QMessageBox.Yes:
            self.create_pc_restore_point()
            return
        answer = QMessageBox.warning(
            self, "Подтверждение оптимизации",
            "Скрипт изменит системный реестр, сетевые параметры, схему питания и тип запуска служб, "
            "а также удалит временные файлы и кэш загрузок Windows Update. Визуальные настройки Windows не изменяются.\n\n"
            "Убедись, что точка восстановления создана. Продолжить?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        script = r"""$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Write-Host "=== Запуск безопасной оптимизации Windows 10/11 ===" -ForegroundColor Cyan

# 1. Электропитание
Write-Host "[1/5] Включение схемы максимальной производительности..." -ForegroundColor Yellow
$ultimateCheck = powercfg /list | Select-String "e9a42b02-d5df-448d-aa00-03f14749eb61"
if (-not $ultimateCheck) { powercfg -duplicatescheme e9a42b02-d5df-448d-aa00-03f14749eb61 | Out-Null }
$ultimateGuid = (powercfg /list | Select-String "e9a42b02-d5df-448d-aa00-03f14749eb61" | ForEach-Object { ($_ -split "\s+")[3] }) | Select-Object -First 1
if ($ultimateGuid) { powercfg /setactive $ultimateGuid } else { powercfg /setactive 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c }
powercfg /setacvalueindex SCHEME_CURRENT SUB_PCIEXPRESS ASPM 0
powercfg /setactive SCHEME_CURRENT

# 2. Игровой режим, HAGS и приоритет ресурсов
Write-Host "[2/5] Настройка игрового режима и Game DVR..." -ForegroundColor Yellow
function Ensure-RegistryKey($RegistryPath) {
    # Не вызываем New-Item для уже существующего ключа реестра:
    # на некоторых системах Registry provider выдаёт ошибку при повторном создании.
    if (-not (Test-Path -LiteralPath $RegistryPath)) {
        New-Item -Path $RegistryPath -Force -ErrorAction Stop | Out-Null
    }
}
function Set-Dword($Path, $Name, [uint32]$Value) {
    Ensure-RegistryKey $Path
    New-ItemProperty -LiteralPath $Path -Name $Name -Value $Value -PropertyType DWord -Force -ErrorAction Stop | Out-Null
}
function Set-StringValue($Path, $Name, [string]$Value) {
    Ensure-RegistryKey $Path
    New-ItemProperty -LiteralPath $Path -Name $Name -Value $Value -PropertyType String -Force -ErrorAction Stop | Out-Null
}
$gameBar = "HKCU:\Software\Microsoft\GameBar"
Set-Dword $gameBar "AutoGameModeEnabled" 1
Set-Dword $gameBar "AllowAutoGameMode" 1
$gameConfig = "HKCU:\System\GameConfigStore"
Set-Dword $gameConfig "GameDVR_Enabled" 0
$gameDvr = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\GameDVR"
Set-Dword $gameDvr "AllowGameDVR" 0
$graphics = "HKLM:\SYSTEM\CurrentControlSet\Control\GraphicsDrivers"
Set-Dword $graphics "HwSchMode" 2
$mmPath = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile"
Set-Dword $mmPath "SystemResponsiveness" 0
Set-Dword $mmPath "NetworkThrottlingIndex" ([uint32]::MaxValue)
$gamesTaskPath = "$mmPath\Tasks\Games"
Set-Dword $gamesTaskPath "GPU Priority" 8
Set-Dword $gamesTaskPath "Priority" 6
Set-StringValue $gamesTaskPath "Scheduling Category" "High"
Set-StringValue $gamesTaskPath "SFIO Priority" "High"

# 3. Сеть и DNS
Write-Host "[3/5] Оптимизация сетевых адаптеров и очистка DNS..." -ForegroundColor Yellow
$interfaces = Get-ChildItem "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
foreach ($iface in $interfaces) {
    $props = Get-ItemProperty -Path $iface.PSPath
    if ($props.DhcpIPAddress -or $props.IPAddress) {
        Set-Dword $iface.PSPath "TcpAckFrequency" 1
        Set-Dword $iface.PSPath "TCPNoDelay" 1
    }
}
netsh int tcp set global autotuninglevel=normal | Out-Null
Clear-DnsClientCache

# 4. Телеметрия и фоновые приложения
Write-Host "[4/5] Ограничение телеметрии и фоновых приложений..." -ForegroundColor Yellow
$dataCollection = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\DataCollection"
Set-Dword $dataCollection "AllowTelemetry" 1
$background = "HKCU:\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications"
Set-Dword $background "GlobalUserDisabled" 1
$search = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Search"
Set-Dword $search "BackgroundAppGlobalToggle" 0
$advertising = "HKCU:\Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo"
Set-Dword $advertising "Enabled" 0
$content = "HKCU:\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager"
Set-Dword $content "SubscribedContent-338389Enabled" 0
Set-Dword $content "SystemPaneSuggestionsEnabled" 0

# 6. Службы и временные файлы
Write-Host "[5/5] Оптимизация служб и очистка временных файлов..." -ForegroundColor Yellow
$safeManualServices = @("DiagTrack", "dmwappushservice", "MapsBroker", "Fax", "RetailDemo", "RemoteRegistry", "WMPNetworkSvc")
foreach ($svc in $safeManualServices) {
    if (Get-Service -Name $svc -ErrorAction SilentlyContinue) {
        Set-Service -Name $svc -StartupType Manual -ErrorAction SilentlyContinue
        Stop-Service -Name $svc -Force -ErrorAction SilentlyContinue
    }
}
$tempFolders = @("$env:TEMP\*", "$env:windir\Temp\*", "$env:windir\SoftwareDistribution\Download\*")
foreach ($folder in $tempFolders) {
    Remove-Item -Path $folder -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "=== Готово. Перезагрузите компьютер для применения всех настроек. ===" -ForegroundColor Green"""
        # Снимок точных значений реестра, схемы питания и типов запуска служб ДО изменений.
        backup_prefix = r'''
$backupDir = Join-Path $env:LOCALAPPDATA "MILONEG VISUALS"
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
$backupPath = Join-Path $backupDir "pc_optimization_backup.json"
$targets = @(
 @("HKCU:\Software\Microsoft\GameBar", @("AutoGameModeEnabled","AllowAutoGameMode")),
 @("HKCU:\System\GameConfigStore", @("GameDVR_Enabled")),
 @("HKLM:\SOFTWARE\Policies\Microsoft\Windows\GameDVR", @("AllowGameDVR")),
 @("HKLM:\SYSTEM\CurrentControlSet\Control\GraphicsDrivers", @("HwSchMode")),
 @("HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile", @("SystemResponsiveness","NetworkThrottlingIndex")),
 @("HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile\Tasks\Games", @("GPU Priority","Priority","Scheduling Category","SFIO Priority")),
 @("HKLM:\SOFTWARE\Policies\Microsoft\Windows\DataCollection", @("AllowTelemetry")),
 @("HKCU:\Software\Microsoft\Windows\CurrentVersion\BackgroundAccessApplications", @("GlobalUserDisabled")),
 @("HKCU:\Software\Microsoft\Windows\CurrentVersion\Search", @("BackgroundAppGlobalToggle")),
 @("HKCU:\Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo", @("Enabled")),
 @("HKCU:\Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager", @("SubscribedContent-338389Enabled","SystemPaneSuggestionsEnabled"))
)
foreach ($iface in Get-ChildItem "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces" -ErrorAction SilentlyContinue) { $targets += ,@($iface.PSPath, @("TcpAckFrequency","TCPNoDelay")) }
$values = @()
foreach ($t in $targets) { foreach ($n in $t[1]) {
 $exists = Test-Path -LiteralPath $t[0]; $present = $false; $val = $null; $kind = $null
 if ($exists) { try { $k = Get-Item -LiteralPath $t[0]; $present = $k.GetValueNames() -contains $n; if ($present) { $val = $k.GetValue($n,$null,[Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames); $kind = [string]$k.GetValueKind($n) } } catch {} }
 $values += [pscustomobject]@{Path=$t[0];Name=$n;Present=$present;Value=$val;Kind=$kind}
} }
$services = @("DiagTrack","dmwappushservice","MapsBroker","Fax","RetailDemo","RemoteRegistry","WMPNetworkSvc") | ForEach-Object { Get-CimInstance Win32_Service -Filter ("Name='" + $_ + "'") -ErrorAction SilentlyContinue | Select-Object Name,StartMode,State }
$active = (powercfg /getactivescheme | Out-String).Trim()
$state = [pscustomobject]@{Values=$values;Services=@($services);ActiveScheme=$active;Created=(Get-Date).ToString("o")}
$state | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $backupPath -Encoding UTF8
Write-Host "Резервная копия исходных параметров сохранена: $backupPath" -ForegroundColor Green

'''
        script = backup_prefix + "\n" + script
        self._launch_admin_ps(script, "Сохраняю исходные параметры и запускаю оптимизацию Windows 10/11...")

    def restore_pc_optimization(self):
        backup_path = os.path.join(str(LOCAL_APPDATA_PATH), "MILONEG VISUALS", "pc_optimization_backup.json")
        if not os.path.isfile(backup_path):
            QMessageBox.information(self, "Откат оптимизации",
                                    "Резервная копия не найдена. Сначала должна быть выполнена оптимизация в этой версии программы.")
            return
        answer = QMessageBox.warning(
            self, "Откат оптимизации Windows",
            "Будут восстановлены значения реестра, схема питания и типы запуска служб, сохранённые непосредственно перед оптимизацией. Продолжить?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        path_q = backup_path.replace("'", "''")
        script = r'''$ErrorActionPreference = "Continue"
$backupPath = 'BACKUP_PATH'
if (-not (Test-Path -LiteralPath $backupPath)) { Write-Host "Резервная копия не найдена." -ForegroundColor Red; exit 1 }
$state = Get-Content -LiteralPath $backupPath -Raw | ConvertFrom-Json
foreach ($v in $state.Values) {
 try {
  if (-not (Test-Path -LiteralPath $v.Path)) { New-Item -Path $v.Path -Force | Out-Null }
  $item = Get-Item -LiteralPath $v.Path
  if ($v.Present) {
   $kind = [Enum]::Parse([Microsoft.Win32.RegistryValueKind], [string]$v.Kind)
   $item.SetValue([string]$v.Name, $v.Value, $kind)
  } else { Remove-ItemProperty -LiteralPath $v.Path -Name $v.Name -ErrorAction SilentlyContinue }
 } catch { Write-Host ("Не удалось восстановить " + $v.Path + "\" + $v.Name + ": " + $_.Exception.Message) -ForegroundColor Yellow }
}
foreach ($svc in $state.Services) {
 try {
  $mode = switch ([string]$svc.StartMode) { "Auto" {"auto"} "Manual" {"demand"} "Disabled" {"disabled"} default {"demand"} }
  & sc.exe config $svc.Name start= $mode | Out-Null
  if ([string]$svc.State -eq "Running") { Start-Service -Name $svc.Name -ErrorAction SilentlyContinue }
 } catch { Write-Host ("Не удалось восстановить службу " + $svc.Name) -ForegroundColor Yellow }
}
if ($state.ActiveScheme -match '([0-9a-fA-F-]{36})') { powercfg /setactive $Matches[1] }
Write-Host "Откат сохранённых параметров завершён. Перезагрузите Windows." -ForegroundColor Green
'''.replace("BACKUP_PATH", path_q)
        self._launch_admin_ps(script, "Восстанавливаю параметры Windows из резервной копии...")

    def show_nv_profile(self, profile):
        """Показывает точные значения с присланных скриншотов и открывает NVIDIA Control Panel."""
        if profile == "general":
            title = "Настройки NVIDIA — Общие"
            details = """Установи в разделе «Управление параметрами 3D» (глобальные параметры):

• Масштабирование изображения — Выкл.
• CUDA — графические процессоры — Все
• CUDA: политика резерва системной памяти — По умолчанию для драйвера
• DSR — Плавность — Выкл.; DSR — Степень — Off
• Анизотропная фильтрация — Управление от приложения
• Вертикальный синхроимпульс — Выкл.
• Виртуальная реальность — сглаживание — Выкл.
• Заранее подготовленные кадры виртуальной реальности — 1
• Затенение фонового освещения — Выкл.
• Макс. частота кадров — Выкл.
• Метод представления Vulkan/OpenGL — Авто
• MFAA — Выкл.; Потоковая оптимизация — Вкл.
• Предпочтительная частота обновления — Управление от приложения
• Размер кэша шейдеров — Без ограничений
• Режим низкой задержки — Ультра
• Режим управления электропитанием — Предпочтителен режим максимальной производительности
• Сглаживание FXAA — Выкл.; гамма-коррекция — Вкл.
• Сглаживание: параметры — Нет; прозрачность — Выкл.; режим — Выкл.
• Совместимость с OpenGL GDI — Авто; тройная буферизация — Выкл.
• Фильтрация текстур: анизотропная оптимизация — Выкл.
• Фильтрация текстур: качество — Высокая производительность
• Фильтрация текстур: отрицательное отклонение LOD — Разрешить
• Фильтрация текстур: трилинейная оптимизация — Вкл.

«ГП рендеринга OpenGL» не трогай — это твоя видеокарта."""
        else:
            title = "Настройки NVIDIA — ROB RUN"
            details = """В разделе «Программные настройки» выбери ROB RUN и выставь:

• Масштабирование изображения — Использовать глобальный параметр
• CUDA — графические процессоры — Все
• CUDA: политика резерва системной памяти — По умолчанию для драйвера
• Анизотропная фильтрация — Управление от приложения
• Вертикальный синхроимпульс — Выкл.
• Заранее подготовленные кадры виртуальной реальности — Использовать глобальный параметр
• Макс. частота кадров — Выкл.
• MFAA — Использовать глобальный параметр
• Потоковая оптимизация — Выкл.
• Предпочтительная частота обновления — Использовать глобальный параметр
• Режим низкой задержки — Ультра
• Режим управления электропитанием — Предпочтителен режим максимальной производительности
• Сглаживание FXAA — Вкл.; гамма-коррекция — Выкл.
• Сглаживание: параметры — 2x
• Сглаживание: прозрачность — Использовать глобальный параметр
• Сглаживание: режим — Увеличение настройки приложения
• Совместимость с OpenGL GDI — Использовать глобальный параметр
• Тройная буферизация — Использовать глобальный параметр
• Фильтрация текстур: анизотропная оптимизация — Выкл.
• Фильтрация текстур: качество — Высокая производительность
• Фильтрация текстур: отрицательное отклонение LOD — Использовать глобальный параметр
• Фильтрация текстур: трилинейная оптимизация — Вкл.

«ГП рендеринга OpenGL» не трогай — это твоя видеокарта. Пункты, отмеченные в панели как «не поддерживается для этого приложения», пропусти."""
        import html as _html
        paragraphs = []
        for line in details.splitlines():
            line = line.strip()
            if not line:
                continue
            safe = _html.escape(line)
            if line.startswith("•"):
                paragraphs.append("<li>" + safe[1:].strip() + "</li>")
            else:
                paragraphs.append("<p>" + safe + "</p>")
        body = "<ul>" + "".join(x for x in paragraphs if x.startswith("<li>")) + "</ul>"
        body = "".join(x for x in paragraphs if x.startswith("<p>")) + body
        self._show_nvidia_text_dialog(title, body, 540)
        self.open_nvcp()

    def run_opt(self, mode):
        import html
        try:
            if opt_game_running():
                ok, lines = False, ["ROB RUN сейчас запущена.",
                                    "Полностью закрой игру и только потом применяй пресет или откат.",
                                    "Иначе игра может перезаписать файл настроек."]
            else:
                ok, lines = optimize(mode)
        except Exception as ex:
            ok, lines = False, ["Ошибка: %s" % ex]
        out = []
        for i, item in enumerate(lines):
            # Поддерживаются строки старого формата и пары (текст, тип_цвета).
            if isinstance(item, tuple):
                ln, kind = item
            else:
                ln, kind = item, ""
            t = html.escape(str(ln))
            if kind == "header" or (i == 0 and not kind):
                t = "<b style='color:%s'>%s</b>" % (OKC if ok else ACCENT, t)
            elif kind == "ok" or str(ln).startswith("✓"):
                t = "<span style='color:%s'>%s</span>" % (OKC, t)
            elif kind == "error" or str(ln).startswith("✗"):
                t = "<span style='color:%s'>%s</span>" % (ACCENT, t)
            elif kind == "muted":
                t = "<span style='color:%s'>%s</span>" % (MUTED, t)
            out.append(t)
        self.opt_log.setText("<br>".join(out))

    def open_conf_dir(self):
        try:
            if os.path.isdir(CONF_DIR):
                os.startfile(CONF_DIR) if IS_WIN else subprocess.Popen(["xdg-open", CONF_DIR])
            else:
                self.opt_log.setText("<span style='color:%s'>Папка не найдена: %s<br>Запусти игру "
                                     "один раз, чтобы она создалась.</span>" % (ACCENT, CONF_DIR))
        except Exception:
            pass

    def rebuild_gfx_presets(self):
        while self.gfx_grid.count():
            it = self.gfx_grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self.gfx_chips = []
        items = [(n, (s_, c_, b_), False) for n, s_, c_, b_ in GFX_PRESETS]
        items += [(n, (s_, c_, b_), True) for n, s_, c_, b_ in self.st.gfx_custom]
        for i, (n, vals, custom) in enumerate(items):
            t = PresetTile(n, vals, custom)
            t.clicked.connect(lambda _=False, v=vals: self.pick_gfx(*v))
            if custom:
                idx = i - len(GFX_PRESETS)
                t.setContextMenuPolicy(Qt.CustomContextMenu)
                t.customContextMenuRequested.connect(lambda _p, k=idx: self.del_custom_gfx(k))
            self.gfx_grid.addWidget(t, i // 5, i % 5)
            self.gfx_chips.append((t, vals))
        for c in range(5):
            self.gfx_grid.setColumnStretch(c, 1)
        self.sync_gfx_chips()

    def sync_gfx_chips(self):
        cur = (self.st.gfx_sat, self.st.gfx_con, self.st.gfx_bri)
        for b, vals in self.gfx_chips:
            b.set_active(vals == cur)

    def apply_gfx(self, startup=False):
        st = self.st
        s_, c_, b_ = st.gfx_sat, st.gfx_con, st.gfx_bri
        if startup and (c_ < 20 or b_ < 20):
            s_, c_, b_ = 100, 100, 100
            st.gfx_sat = st.gfx_con = st.gfx_bri = 100
            st.touch()
        if (s_, c_, b_) == (100, 100, 100):
            gamma.reset()
            mag.reset()
            self._gfx_msg("Цвета обычные", True)
            return

        # Gamma ramp can handle brightness/contrast, but not saturation.
        via_gpu = gamma.apply(c_, b_)
        if via_gpu:
            if s_ != 100:
                if mag.apply(s_, 100, 100):
                    self._gfx_msg("Применено: яркость и контраст через видеокарту, насыщенность через полноэкранный фильтр Windows.", True)
                else:
                    self._gfx_msg("Яркость/контраст применены. " + (mag.last_error or "Насыщенность недоступна в этой конфигурации Windows."), False)
            else:
                mag.reset()
                self._gfx_msg("Применено: яркость и контраст через видеокарту.", True)
            return

        gamma.reset()
        if mag.apply(s_, c_, b_):
            self._gfx_msg("Применено: все параметры через полноэкранный цветовой фильтр Windows.", True)
        else:
            self._gfx_msg("Не удалось применить цветовой фильтр Windows. " + (mag.last_error or "Проверь драйвер видеокарты и поддержку Magnification API."), False)

    def _gfx_msg(self, text, ok):
        if hasattr(self, "gfx_status"):
            self.gfx_status.setText(("✓  " if ok else "⚠  ") + text)
            tone = OKC if ok else MUTED
            self.gfx_status.setStyleSheet(
                f"color:{tone};background:transparent;border:none;padding:5px 0px")

    def set_gfx(self, name, v):
        setattr(self.st, name, v)
        self.st.touch()
        self.apply_gfx()

    def pick_gfx(self, s_, c_, b_):
        self.st.gfx_sat, self.st.gfx_con, self.st.gfx_bri = s_, c_, b_
        self.st.touch()
        self.apply_gfx()

    def reset_gfx(self):
        self.pick_gfx(100, 100, 100)

    def save_custom_gfx(self):
        name = self.gfx_name.text().strip() or f"Свой {len(self.st.gfx_custom) + 1}"
        if len(self.st.gfx_custom) >= 5:
            self.gfx_status.setText("Можно сохранить до 5 своих шаблонов — удали лишний правой кнопкой")
            self.gfx_status.setStyleSheet(f"color:{ACCENT};background:transparent")
            return
        self.st.gfx_custom.append([name, self.st.gfx_sat, self.st.gfx_con, self.st.gfx_bri])
        self.gfx_name.clear()
        self.st.touch()
        self.rebuild_gfx_presets()

    def del_custom_gfx(self, k):
        if 0 <= k < len(self.st.gfx_custom):
            del self.st.gfx_custom[k]
            self.st.touch()
            self.rebuild_gfx_presets()



    def build_res(self):
        st = self.st
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 20, 20, 20)
        cv.setSpacing(8)
        self.res_info = lbl("", 15, QFont.DemiBold)
        cv.addWidget(self.res_info)
        cv.addWidget(lbl("Выбери разрешение — оно применится сразу, частота обновления сохранится.",
                         9, QFont.Normal, MUTED))
        cv.addSpacing(4)
        grid = QGridLayout()
        grid.setSpacing(8)
        self.res_btns = []
        for i, (w, hh) in enumerate(RESOLUTIONS):
            ar = aspect(w, hh)
            b = Btn(f"{w} × {hh}" + (f"   {ar}" if ar else ""), "ghost", 46, 10)
            b.clicked.connect(lambda _=False, a=w, c=hh: self.change_res(a, c))
            grid.addWidget(b, i // 6, i % 6)
            self.res_btns.append((b, (w, hh)))
        cv.addLayout(grid)
        cv.addSpacing(6)
        cv.addWidget(lbl("Своё разрешение", 12, QFont.DemiBold))
        row = QHBoxLayout()
        row.setSpacing(10)
        self.res_edit = QLineEdit("1280x960")
        self.res_edit.setFont(font(13))
        self.res_edit.setFixedHeight(44)
        self.res_edit.setFixedWidth(220)
        self.res_edit.setStyleSheet(
            f"QLineEdit{{background:{SURF2};color:{TEXT};border:1px solid {LINE};"
            f"border-radius:10px;padding:0 14px;selection-background-color:{ACCENT2}}}"
            f"QLineEdit:focus{{border:1px solid {ACCENT}}}")
        self.res_edit.returnPressed.connect(self.apply_custom)
        ap = Btn("Применить", "primary", 44, 10)
        ap.setFixedWidth(140)
        ap.clicked.connect(self.apply_custom)
        row.addWidget(self.res_edit)
        row.addWidget(ap)
        row.addWidget(lbl("например 1280x960 или 1024 768", 9, QFont.Normal, MUTED))
        row.addStretch(1)
        cv.addLayout(row)
        self.sw_confirm = Switch("Спрашивать подтверждение (откат через 10 с)", st.confirm)
        self.sw_confirm.toggled.connect(lambda v_: self.set_attr("confirm", v_))
        cv.addWidget(self.sw_confirm)
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        b1 = Btn("Вернуть исходное · F11", "ghost", 42, 10)
        b2 = Btn("Открыть панель NVIDIA", "ghost", 42, 10)
        b1.setFixedWidth(240)
        b2.setFixedWidth(240)
        b1.clicked.connect(self.restore_original)
        b2.clicked.connect(self.open_nvcp)
        row2.addWidget(b1)
        row2.addWidget(b2)
        row2.addStretch(1)
        cv.addLayout(row2)
        self.status = lbl("", 10, QFont.Medium, OKC, True)
        self.status.setMinimumHeight(22)
        cv.addWidget(self.status)
        cv.addStretch(1)
        cv.addWidget(lbl(
            "Разрешение ставится через драйвер NVIDIA — как в «Изменение разрешения». "
            "Тусклые кнопки: такого режима нет в списке драйвера, создай его в панели NVIDIA "
            "(Настройка → Создать пользовательское разрешение). Чтобы картинка тянулась без чёрных "
            "полос: Регулировка размера и положения рабочего стола → Во весь экран, масштабирование на GPU.",
            9, QFont.Normal, MUTED, True))
        v.addWidget(card)
        return page



    def set_attr(self, name, v):
        setattr(self.st, name, v)
        self.st.touch()

    def set_status(self, text, ok=True):
        self.status.setText(text)
        self.status.setStyleSheet(f"color:{OKC if ok else ACCENT};background:transparent")

    def update_res_info(self):
        cw, ch, cf = current_res()
        self.res_info.setText(f"Сейчас  {cw} × {ch}  ·  {cf} Гц")
        avail = {(m[0], m[1]) for m in list_modes()}
        for b, (w, h) in self.res_btns:
            b.set_dim(bool(avail) and (w, h) not in avail)
            b.set_active((w, h) == (cw, ch))

    def after_res(self):
        QTimer.singleShot(700, lambda: (self.overlay.relayout() if self.overlay else None, self.update_res_info()))

    def change_res(self, w, h):
        prev = current_res()
        ok, msg = set_resolution(w, h)
        self.set_status(msg, ok)
        self.after_res()
        if ok and self.st.confirm and (w, h) != (prev[0], prev[1]):
            def done(keep):
                if keep:
                    self.set_status("Разрешение сохранено", True)
                else:
                    ok2, m2 = set_resolution(prev[0], prev[1], prev[2])
                    self.set_status("Вернул прежнее разрешение" if ok2 else m2, ok2)
                self.after_res()
            self._ask = AskKeep(done)
            self._ask.popup()

    def apply_custom(self):
        m = re.search(r"(\d{3,5})\D+(\d{3,5})", self.res_edit.text())
        if not m:
            self.set_status("Впиши разрешение, например 1280x960", False)
            return
        self.change_res(int(m.group(1)), int(m.group(2)))

    def restore_original(self):
        o = self.orig_res
        ok, msg = set_resolution(o[0], o[1], o[2])
        self.set_status(msg, ok)
        self.after_res()

    def open_nvcp(self):
        try:
            for p in (r"C:\Program Files\NVIDIA Corporation\Control Panel Client\nvcplui.exe",
                      r"C:\Windows\System32\nvcplui.exe"):
                if os.path.exists(p):
                    subprocess.Popen([p])
                    return
            subprocess.Popen(["explorer.exe",
                              r"shell:appsFolder\NVIDIACorp.NVIDIAControlPanel_56jybvy8sckqj!NVIDIACorp.NVIDIAControlPanel"])
        except Exception:
            self.set_status("Не удалось открыть панель NVIDIA — открой её вручную", False)


def _miloneg_m_path(bounds):
    """Proprietary geometric M mark; path is normalized and scales without a font."""
    x, y, w, h = bounds.x(), bounds.y(), bounds.width(), bounds.height()
    pts = [(0.08,.88),(.08,.12),(.31,.12),(.50,.47),(.69,.12),(.92,.12),(.92,.88),(.70,.88),(.70,.48),(.50,.76),(.30,.48),(.30,.88)]
    path = QPainterPath()
    path.moveTo(x + pts[0][0]*w, y + pts[0][1]*h)
    for px, py in pts[1:]: path.lineTo(x + px*w, y + py*h)
    path.closeSubpath()
    return path


def _draw_miloneg_mark(p, bounds, progress=1.0, orbit=False):
    """Transparent geometric M with a bottom-up fill clipped to the exact glyph."""
    p.save(); p.setRenderHint(QPainter.Antialiasing); p.setRenderHint(QPainter.SmoothPixmapTransform)
    path = _miloneg_m_path(bounds)
    # Soft dark outline/shadow keeps the mark legible on bright desktops.
    for width, a in ((12,18),(7,28),(3,45)):
        shadow = QColor(0,0,0,a)
        p.setPen(QPen(shadow,width,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin)); p.setBrush(Qt.NoBrush)
        p.drawPath(path.translated(0,2))
    p.setPen(Qt.NoPen); p.setBrush(QColor(235,238,242,46)); p.drawPath(path)
    p.save(); p.setClipPath(path)
    b = bounds
    base = QLinearGradient(b.left(),b.top(),b.left(),b.bottom())
    base.setColorAt(0,QColor("#FFFFFF")); base.setColorAt(.48,QColor("#D9DDE2")); base.setColorAt(1,QColor("#9299A2"))
    p.setBrush(base); p.drawRect(b)
    # The moving white surface rises from the bottom only inside the M silhouette.
    pr = max(0.0,min(1.0,float(progress)))
    fill_top = b.bottom() - b.height()*pr
    fill = QLinearGradient(0,fill_top,0,b.bottom())
    fill.setColorAt(0,QColor("#FFFFFF")); fill.setColorAt(1,QColor("#F4F5F7"))
    p.setBrush(fill); p.drawRect(QRectF(b.left(),fill_top,b.width(),b.bottom()-fill_top+1))
    if pr >= .995:
        glow = QRadialGradient(b.center(),b.width()*.55)
        glow.setColorAt(0,QColor(255,255,255,54)); glow.setColorAt(1,QColor(255,255,255,0))
        p.setBrush(glow); p.drawRect(b)
    p.restore(); p.restore()


class SplashScreen(QWidget):
    """Frameless transparent splash: only the geometric M and its true loading fill."""
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFixedSize(190,190)
        screen=QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x()-95,screen.center().y()-95)
        self.progress=0.0
        self._fade=None
        self._progress_anim=QVariantAnimation(self)
        self._progress_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._progress_anim.valueChanged.connect(self._set_progress_frame)
        self.setWindowOpacity(1.0)

    def _set_progress_frame(self,value):
        self.progress=float(value)
        self.update()

    def set_progress(self,value):
        target=max(self.progress,min(1.0,float(value)))
        if target <= self.progress + 0.0001:
            return
        self._progress_anim.stop()
        self._progress_anim.setStartValue(self.progress)
        self._progress_anim.setEndValue(target)
        self._progress_anim.setDuration(max(140,int((target-self.progress)*520)))
        self._progress_anim.start()
        QApplication.processEvents()

    def start(self):
        self.show(); self.raise_(); QApplication.processEvents()

    def finish(self, callback):
        def begin_fade():
            # Hold the fully illuminated M briefly, then dissolve it into the main window.
            self._fade=QPropertyAnimation(self,b"windowOpacity",self)
            self._fade.setDuration(260)
            self._fade.setStartValue(1.0); self._fade.setEndValue(0.0)
            self._fade.setEasingCurve(QEasingCurve.OutCubic)
            self._fade.finished.connect(lambda: (self.close(), callback()))
            self._fade.start()
        def glow_then_fade():
            QTimer.singleShot(100, begin_fade)
        if self.progress >= .999:
            glow_then_fade()
        else:
            self.set_progress(1.0)
            self._progress_anim.finished.connect(glow_then_fade)

    def paintEvent(self,event):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        _draw_miloneg_mark(p,QRectF(16,16,158,158),self.progress,False)


def _maybe_rescale():
    """Если экран маленький (например, 150% масштаб Windows) — перезапуск с уменьшенным масштабом,
    чтобы окно целиком помещалось и плашка справа была видна."""
    if not IS_WIN or "QT_SCALE_FACTOR" in os.environ or "--shots" in sys.argv:
        return False
    ag = QGuiApplication.primaryScreen().availableGeometry()
    f = min(1.0, (ag.width() - 30) / 1440.0, (ag.height() - 30) / 760.0)
    if f < 0.97:
        env = dict(os.environ)
        env["QT_SCALE_FACTOR"] = "%.2f" % max(0.6, f)
        subprocess.Popen([sys.executable] + sys.argv, env=env)
        return True
    return False


def main():
    global CUSTOM_THEME_COLOR
    if IS_WIN:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("miloneg.visuals")
        except Exception:
            pass
    app = QApplication(sys.argv)
    icon_path = os.path.join(RESOURCE_DIR, "assets", "miloneg_m.ico")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    if _maybe_rescale():
        sys.exit(0)
    app.setQuitOnLastWindowClosed(False)
    app.setFont(font(10))
    app.setStyleSheet(_theme_app_stylesheet())
    splash = SplashScreen()
    app._miloneg_splash = splash
    splash.start()
    st = State()
    splash.set_progress(0.18)
    overlay = None
    try:
        overlay = Overlay(st)
    except Exception:
        overlay = None
    splash.set_progress(0.38)
    apply_theme("Monochrome")
    win = Window(st, overlay)
    splash.set_progress(0.88)
    app._miloneg_window = win
    # Повторное применение обновляет QSS всех созданных страниц.
    apply_theme("Monochrome")
    splash.set_progress(0.96)
    g = QGuiApplication.primaryScreen().availableGeometry()
    win.move(g.x() + (g.width() - win.width()) // 2, g.y() + (g.height() - win.height()) // 2)
    def _finish_startup():
        win.show()
        if win.license_manager.expiration_pending:
            # Do not re-apply saved graphics values for an expired license.
            QTimer.singleShot(180, win._handle_license_expiration)
        else:
            win.apply_gfx(startup=True)
    splash.finish(_finish_startup)
    app.aboutToQuit.connect(st.save)
    app.aboutToQuit.connect(win.cleanup_runtime_modules)
    app.aboutToQuit.connect(mag.stop)
    app.aboutToQuit.connect(lambda: None if getattr(win, "_license_expiration_handled", False) else gamma.reset())
    if hasattr(win, "rob_watcher"):
        app.aboutToQuit.connect(win.rob_watcher.stop)

    if IS_WIN:
        down = {}
        keys = {0x77: win.toggle_window, 0x78: win.toggle_overlay, 0x7A: win.restore_original,
                0x76: win.reset_gfx}

        def poll():
            u = ctypes.windll.user32
            if u.GetAsyncKeyState(0x79) & 0x8000:
                app.quit()
                return
            for vk, fn in keys.items():
                d = bool(u.GetAsyncKeyState(vk) & 0x8000)
                if d and not down.get(vk):
                    fn()
                down[vk] = d
        t = QTimer()
        t.timeout.connect(poll)
        t.start(80)
        win._poll = t

    if len(sys.argv) > 1 and sys.argv[1] == "--shots":
        return app, win, st
    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        err = traceback.format_exc()
        try:
            with open(os.path.join(APP_DATA_DIR, "miloneg_error.log"), "w", encoding="utf-8") as f:
                f.write(err)
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("miloneg visuals",
                                 "Ошибка при запуске. Текст сохранён в miloneg_error.log рядом с программой.\n\n" + err[-600:])
        except Exception:
            pass
