#!/usr/bin/env python3
"""Windows GUI construction smoke test for MILONEG VISUALS (headless Qt)."""
from __future__ import annotations

import os
import sys
import time
import tempfile
import traceback
from pathlib import Path
from importlib.machinery import SourceFileLoader
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if os.name != "nt":
        print("SKIP: full PySide6 GUI smoke test requires Windows.")
        return 0

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    previous_argv = list(sys.argv)
    app = None
    window = None
    module = None
    try:
        sys.path.insert(0, str(ROOT))
        sys.argv = [str(ROOT / "miloneg_visuals.pyw"), "--shots"]
        module = SourceFileLoader(
            "miloneg_visuals_runtime_smoke", str(ROOT / "miloneg_visuals.pyw")
        ).load_module()
        result = module.main()
        if not isinstance(result, tuple) or len(result) != 3:
            raise RuntimeError("Application main() did not return (app, window, state) in --shots mode.")
        app, window, _state = result
        app.processEvents()

        if window.pages.count() != 12:
            raise RuntimeError(f"Expected 12 pages, Qt created {window.pages.count()}.")
        if module.Sidebar.ITEMS[10] != "Аккаунт" or module.Sidebar.ITEMS[11] != "Процессы":
            raise RuntimeError("Account/Processes sidebar indices are not stable.")
        if module.LICENSE_PAGE_INDEX != 10 or module.PROCESSES_PAGE_INDEX != 11:
            raise RuntimeError("License/Processes page constants have shifted.")

        # A locked Processes page must redirect to Account, not back to itself.
        if not window.license_manager.active:
            window.on_tab(module.PROCESSES_PAGE_INDEX)
            if window.pages.currentIndex() != module.LICENSE_PAGE_INDEX:
                raise RuntimeError("Locked Processes tab did not redirect to Account page 10.")

        # Exercise the actual EXE-add UI path and per-game HT/SMT selection.
        with tempfile.TemporaryDirectory(prefix="miloneg_gui_smoke_") as temp_dir:
            temp = Path(temp_dir)
            fake_game = temp / "SmokeGame.exe"
            fake_game.write_bytes(b"not executed; UI profile test only")
            profile_path = temp / "process_profiles.json"
            backup_path = temp / "process_affinity_backup.json"
            old_profile_path = module.PROCESS_PROFILES_PATH
            old_backup_path = module.PROCESS_AFFINITY_BACKUP_PATH
            try:
                module.PROCESS_PROFILES_PATH = str(profile_path)
                module.PROCESS_AFFINITY_BACKUP_PATH = str(backup_path)
                window.process_config = {
                    "enabled": False, "strict": True, "reserve_windows_core": False,
                    "delay": 0, "smt_only": False, "games": []
                }
                with patch.object(module.QFileDialog, "getOpenFileName",
                                  return_value=(str(fake_game), "Игры Windows (*.exe)")):
                    window._process_add_game()
                game = window._process_current_game()
                if not game or Path(game["path"]) != fake_game:
                    raise RuntimeError("GAMESET did not persist the game selected through the EXE picker.")
                if module.process_affinity.get_cpu_topology():
                    if any(item.get("is_smt") for item in window._process_topology):
                        window._process_select_smt()
                        selected = set(window._process_current_game()["cpu_ids"])
                        topology = {int(item["cpu_id"]): item for item in window._process_topology}
                        if not selected or any(not topology[cpu_id]["is_smt"] for cpu_id in selected):
                            raise RuntimeError("HT/SMT-only mode included a primary logical processor.")
            finally:
                module.PROCESS_PROFILES_PATH = old_profile_path
                module.PROCESS_AFFINITY_BACKUP_PATH = old_backup_path

        # Exercise the file picker that fixes ROB RUN's settings-file visibility.
        with tempfile.TemporaryDirectory(prefix="miloneg_rob_picker_") as temp_dir:
            temp = Path(temp_dir)
            settings_file = temp / "settings_steam_smoke.dat"
            settings_file.write_bytes(b"settings picker smoke test")
            old_settings_path = module.ROB_SETTINGS_CONFIG_PATH
            old_rob_dir = module.ROB_DIR
            old_conf_dir = module.CONF_DIR
            old_selected = module.ROB_FOLDER_SELECTED
            try:
                module.ROB_SETTINGS_CONFIG_PATH = str(temp / "rob_settings_folder.json")
                with patch.object(module.QFileDialog, "getOpenFileName",
                                  return_value=(str(settings_file), "Файлы настроек ROB RUN")):
                    window.choose_rob_folder()
                if Path(module.ROB_DIR) != temp or Path(module.CONF_DIR) != temp:
                    raise RuntimeError("ROB RUN picker did not persist the parent folder of settings_steam_*.dat.")
                if not module.ROB_FOLDER_SELECTED:
                    raise RuntimeError("ROB RUN picker did not set its selected-folder state.")
            finally:
                module.ROB_SETTINGS_CONFIG_PATH = old_settings_path
                module.ROB_DIR = old_rob_dir
                module.CONF_DIR = old_conf_dir
                module.ROB_FOLDER_SELECTED = old_selected

        # Prove USB discovery is dispatched off the UI thread and returns immediately.
        def delayed_usb_discovery():
            time.sleep(0.35)
            return []

        # Isolate this assertion from unrelated startup/background tasks already queued
        # on the application's shared pool. The production method is still exercised;
        # only its test executor is isolated to avoid CI queue starvation.
        original_other_pool = window.other_pool
        usb_test_pool = module.QThreadPool(window)
        usb_test_pool.setMaxThreadCount(1)
        window.other_pool = usb_test_pool
        try:
            with patch.object(module, "list_usb_host_controllers", delayed_usb_discovery):
                started = time.perf_counter()
                window.refresh_usb_controllers()
                elapsed = time.perf_counter() - started
                if elapsed >= 0.20:
                    raise RuntimeError(f"USB discovery blocked the GUI caller for {elapsed:.3f}s.")
                if not window._usb_discovery_running:
                    raise RuntimeError("USB discovery did not enter its background-running state.")
                if not usb_test_pool.waitForDone(10000):
                    raise RuntimeError("Isolated USB background discovery did not finish within 10 seconds.")
                app.processEvents()
                if window._usb_discovery_running:
                    raise RuntimeError("USB discovery completion was not delivered back to the UI.")
        finally:
            window.other_pool = original_other_pool
            usb_test_pool.waitForDone(1000)

        print("WINDOWS GUI SMOKE TEST PASSED")
        print("12 pages created; license redirect; GAMESET EXE/SMT UI; ROB RUN file picker; async USB discovery verified.")
        return 0
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        try:
            if window is not None:
                window.cleanup_runtime_modules()
        except Exception:
            pass
        try:
            if app is not None:
                app.quit()
                app.processEvents()
        except Exception:
            pass
        sys.argv = previous_argv


if __name__ == "__main__":
    raise SystemExit(main())
