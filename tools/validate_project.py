#!/usr/bin/env python3
"""Static release checks for MILONEG VISUALS. No third-party packages required."""
from pathlib import Path
import ast
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
errors = []
source_path = ROOT / "miloneg_visuals.pyw"
try:
    source = source_path.read_text(encoding="utf-8")
    compile(source, str(source_path), "exec")
    tree = ast.parse(source, filename=str(source_path))
except Exception as exc:
    errors.append(f"Python source cannot compile/parse: {exc}")
    source = ""
    tree = None

version = None
if tree:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "APP_VERSION" for t in node.targets):
            try:
                version = ast.literal_eval(node.value)
            except Exception:
                pass
            break
if not version:
    errors.append("APP_VERSION assignment was not found or is not a literal string.")
expected = sys.argv[1] if len(sys.argv) > 1 else version
if version and expected and version != expected:
    errors.append(f"Source APP_VERSION={version}, but release tag expects {expected}.")

required = [
    "assets/miloneg_star.ico",
    "assets/miloneg_star.png",
    "assets/fonts/Comfortaa-Regular.ttf",
    "assets/fonts/Comfortaa-Bold.ttf",
    "assets/fonts/OFL-LICENSE.txt",
    "requirements.txt",
    "requirements-build.txt",
    "process_affinity.py",
    "version_info.txt",
    "tests/test_process_affinity.py",
    "tools/windows_affinity_smoke.py",
    "tools/windows_gui_smoke.py",
    "Setup_MILONEG_VISUALS.iss.template",
    ".github/workflows/build-release.yml",
]
for rel in required:
    p = ROOT / rel
    if not p.is_file() or p.stat().st_size == 0:
        errors.append(f"Required project file is missing or empty: {rel}")

for rel in ("assets/fonts/Comfortaa-Regular.ttf", "assets/fonts/Comfortaa-Bold.ttf"):
    p = ROOT / rel
    if p.exists() and p.stat().st_size < 20000:
        errors.append(f"Font file looks unexpectedly small: {rel}")

try:
    affinity_source = (ROOT / "process_affinity.py").read_text(encoding="utf-8")
    if "def _read_cpu_set_ids(kernel, handle):" not in affinity_source:
        errors.append("CPU Sets read-back helper is missing from process_affinity.py.")
    if "PROCESS_SET_LIMITED_INFORMATION = 0x2000" not in affinity_source:
        errors.append("OpenProcess is missing the access right required by SetProcessDefaultCpuSets.")
    if "GetProcessDefaultCpuSets" not in affinity_source:
        errors.append("The real Windows CPU Sets read-back API is not referenced.")
except Exception as exc:
    errors.append(f"Could not inspect process affinity module: {exc}")

try:
    template = (ROOT / "Setup_MILONEG_VISUALS.iss.template").read_text(encoding="utf-8-sig")
    if not re.search(r"(?im)^ArchiveExtraction\s*=\s*full\s*$", template):
        errors.append("Inno Setup must use ArchiveExtraction=full for the GitHub ZIP payload.")
    for token in ("__APP_VERSION__", "__APP_VERSION_4PART__", "__RELEASE_URL__", "__ZIP_SHA256__", "__ZIP_FILE_NAME__"):
        if token not in template:
            errors.append(f"Missing Setup template token: {token}")
    if "{app}\\milonegvisuals.exe" not in template:
        errors.append("Setup launch path does not match the PyInstaller executable name.")
except Exception as exc:
    errors.append(f"Could not inspect Setup template: {exc}")

try:
    workflow = (ROOT / ".github/workflows/build-release.yml").read_text(encoding="utf-8")
    for marker in (
        "python -m unittest discover -s tests -v",
        "python tools/windows_affinity_smoke.py",
        "python tools/windows_gui_smoke.py",
        "--hidden-import','process_affinity'",
        "--contents-directory','_internal'",
    ):
        if marker not in workflow:
            errors.append(f"GitHub Actions is missing required build/test marker: {marker}")
except Exception as exc:
    errors.append(f"Could not inspect GitHub Actions workflow: {exc}")

if source and tree:
    expected_structure = {
        "GAMESET page": "def build_processes_page(self):",
        "GAMESET navigation entry": "\"Процессы\"",
        "visible add-game button": 'self.proc_add_game_btn = Btn("＋  ДОБАВИТЬ ИГРУ (.EXE)", "primary"',
        "add-game button dedicated action row": "games_actions.addWidget(self.proc_add_game_btn, 1)",
        "add-game dialog handler": "def _process_add_game(self):",
        "per-game process profile": "PROCESS_PROFILES_PATH",
        "process affinity helper": "import process_affinity",
        "ROB RUN file picker": "getOpenFileName(\n            self, \"Выбери файл настроек ROB RUN\"",
        "asynchronous USB discovery": "task = ObjectTask(list_usb_host_controllers)",
        "stable license page index": "LICENSE_PAGE_INDEX = 10",
    }
    for label, marker in expected_structure.items():
        if marker not in source:
            errors.append(f"Required feature is missing from source: {label}.")
    gui_smoke = (ROOT / "tools/windows_gui_smoke.py").read_text(encoding="utf-8")
    if "usb_test_pool = module.QThreadPool(window)" not in gui_smoke or "waitForDone(10000)" not in gui_smoke:
        errors.append("USB GUI smoke test must use an isolated worker pool and a 10-second CI-safe timeout.")
    if "window.other_pool.waitForDone(3000)" in gui_smoke:
        errors.append("USB GUI smoke test must not wait on the shared application worker pool.")
    page_builders = re.findall(r"self\.pages\.addWidget\(self\.build_[a-zA-Z0-9_]+\(\)\)", source)
    if len(page_builders) != 12:
        errors.append(f"Expected 12 stacked pages, found {len(page_builders)}.")
    if "LICENSE_PREMIUM_PAGES = {3, 4, 6, 7, 8, 9, PROCESSES_PAGE_INDEX}" not in source:
        errors.append("The Processes page must remain a premium page at index 11.")
    if "key_index = LICENSE_PAGE_INDEX" not in source:
        errors.append("Locked pages must redirect to Account (page index 10), not Processes.")
    if 'LICENSE_FEATURES = ["home", "rob_run", "pc_opt", "resolution", "other", "devices", "bios", "audio"]' not in source:
        errors.append("The existing license feature contract changed; this could invalidate previously issued keys.")

try:
    version_info = (ROOT / "version_info.txt").read_text(encoding="utf-8-sig")
    if version and f"'{version}'" not in version_info:
        errors.append("Windows version_info.txt does not match APP_VERSION.")
except Exception as exc:
    errors.append(f"Could not inspect Windows version metadata: {exc}")

if errors:
    print("MILONEG validation FAILED:")
    for item in errors:
        print(" -", item)
    raise SystemExit(1)
print(f"MILONEG validation OK — APP_VERSION {version}")
print("Python compilation, 12-page structure, GAMESET hooks, assets, fonts, requirements and Setup template verified.")
