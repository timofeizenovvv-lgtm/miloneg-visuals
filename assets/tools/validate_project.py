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

if errors:
    print("MILONEG validation FAILED:")
    for item in errors:
        print(" -", item)
    raise SystemExit(1)
print(f"MILONEG validation OK — APP_VERSION {version}")
print("Python compilation, required assets, fonts, requirements and Setup template verified.")
