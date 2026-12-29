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
    "tools/refresh_license_integrity.py",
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
        "python tools/refresh_license_integrity.py",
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
        "license integrity verifier": "def _license_core_intact():",
        "license code digest snapshot": "_LICENSE_CORE_SHA256 = {",
        "license policy digest": "_LICENSE_CORE_META_SHA256 =",
        "startup license integrity guard": "def main():\n    if not _license_core_intact():",
    }
    for label, marker in expected_structure.items():
        if marker not in source:
            errors.append(f"Required feature is missing from source: {label}.")
    for label, marker in {
        "periodic license integrity guard": "def _periodic_license_check(self):\n        if not _license_core_intact():",
        "tab navigation license integrity guard": "def on_tab(self, i):\n        if not _license_core_intact():",
    }.items():
        if marker not in source:
            errors.append(f"Required license protection hook is missing: {label}.")
    # Verify that embedded bytecode snapshots match the actual compiled source.
    try:
        compiled = compile(source, str(source_path), "exec")
        code_objects = {}
        def collect_code_objects(code_obj, prefix=""):
            for child in code_obj.co_consts:
                if isinstance(child, type(code_obj)):
                    full_name = prefix + child.co_name
                    code_objects[full_name] = child
                    collect_code_objects(child, full_name + ".")
        collect_code_objects(compiled)
        hash_node = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "_LICENSE_CORE_SHA256" for target in node.targets)
        )
        embedded_hashes = ast.literal_eval(hash_node.value)
        for name, digest in embedded_hashes.items():
            if name not in code_objects:
                errors.append(f"License integrity snapshot references missing code: {name}.")
            elif __import__("hashlib").sha256(code_objects[name].co_code).hexdigest() != digest:
                errors.append(f"License integrity digest is stale for: {name}.")
        license_ns = {}
        license_names = {"LICENSE_PAGE_INDEX", "PROCESSES_PAGE_INDEX", "LICENSE_PUBLIC_N", "LICENSE_PUBLIC_E", "_LICENSE_SHA256_DER", "LICENSE_FEATURES", "LICENSE_FREE_PAGES", "LICENSE_PREMIUM_PAGES"}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = {target.id for target in node.targets if isinstance(target, ast.Name)}
                if names & license_names:
                    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source_path), "exec"), license_ns)
        import hashlib
        meta = repr((license_ns["LICENSE_PUBLIC_N"], license_ns["LICENSE_PUBLIC_E"], license_ns["_LICENSE_SHA256_DER"].hex(), tuple(license_ns.get("LICENSE_FEATURES") or ()), sorted(license_ns.get("LICENSE_FREE_PAGES") or ()), sorted(license_ns.get("LICENSE_PREMIUM_PAGES") or ()))).encode("ascii")
        expected_meta = hashlib.sha256(meta).hexdigest()
        meta_node = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "_LICENSE_CORE_META_SHA256" for target in node.targets))
        if ast.literal_eval(meta_node.value) != expected_meta:
            errors.append("License policy metadata digest is stale.")
    except Exception as exc:
        errors.append(f"Could not verify embedded license integrity digests: {exc}")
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
