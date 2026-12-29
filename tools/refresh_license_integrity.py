#!/usr/bin/env python3
"""Refresh embedded license bytecode fingerprints using the active build Python.

Run immediately before validation and packaging. This keeps fingerprints aligned
with the exact Python interpreter used to build the frozen Windows executable.
"""
from pathlib import Path
import ast
import hashlib
import re

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "miloneg_visuals.pyw"
text = SOURCE.read_text(encoding="utf-8")
code = compile(text, str(SOURCE), "exec")

wanted_functions = {
    "validate_license_key", "_license_verify_signature", "_license_b64decode",
    "_license_device_code", "_license_expiry_text", "_license_dpapi",
    "_license_save_state", "_license_load_state", "_license_used_ids",
    "_license_mark_used", "_license_write_expired_flag", "_license_is_expiry_error",
}
wanted_methods = {
    "__init__", "active", "clear", "_mark_expired", "acknowledge_expiration",
    "refresh", "activate", "check_periodic", "page_allowed",
}
hashes = {}

def walk(obj, prefix=""):
    for child in obj.co_consts:
        if isinstance(child, type(obj)):
            name = prefix + child.co_name
            if name in wanted_functions or name in {"LicenseManager." + n for n in wanted_methods}:
                hashes[name] = hashlib.sha256(child.co_code).hexdigest()
            walk(child, name + ".")

walk(code)
expected = wanted_functions | {"LicenseManager." + n for n in wanted_methods}
missing = sorted(expected - hashes.keys())
if missing:
    raise SystemExit("Missing license code objects: " + ", ".join(missing))

ns = {}
tree = ast.parse(text, filename=str(SOURCE))
meta_names = {"LICENSE_PAGE_INDEX", "PROCESSES_PAGE_INDEX", "LICENSE_PUBLIC_N", "LICENSE_PUBLIC_E", "_LICENSE_SHA256_DER", "LICENSE_FEATURES", "LICENSE_FREE_PAGES", "LICENSE_PREMIUM_PAGES"}
for node in tree.body:
    if isinstance(node, ast.Assign):
        names = {t.id for t in node.targets if isinstance(t, ast.Name)}
        if names & meta_names:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), "exec"), ns)
meta = repr((ns["LICENSE_PUBLIC_N"], ns["LICENSE_PUBLIC_E"], ns["_LICENSE_SHA256_DER"].hex(), tuple(ns.get("LICENSE_FEATURES") or ()), sorted(ns.get("LICENSE_FREE_PAGES") or ()), sorted(ns.get("LICENSE_PREMIUM_PAGES") or ()))).encode("ascii")
meta_hash = hashlib.sha256(meta).hexdigest()

# Replace the exact AST assignment line range; avoid a multiline regex that
# could consume the following trusted-function dictionaries on reruns.
lines = text.splitlines(keepends=True)
current_tree = ast.parse(text, filename=str(SOURCE))
for node in current_tree.body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_LICENSE_CORE_SHA256" for t in node.targets):
        lines[node.lineno - 1:node.end_lineno] = ["_LICENSE_CORE_SHA256 = {\n"] + [f"    {name!r}: {digest!r},\n" for name, digest in sorted(hashes.items())] + ["}\n"]
        break
else:
    raise SystemExit("Could not locate _LICENSE_CORE_SHA256 assignment")
text = "".join(lines)
text, count = re.subn(r"_LICENSE_CORE_META_SHA256\s*=\s*['\"][0-9a-f]{64}['\"]", "_LICENSE_CORE_META_SHA256 = " + repr(meta_hash), text, count=1)
if count != 1:
    raise SystemExit("Could not locate _LICENSE_CORE_META_SHA256 value")
compile(text, str(SOURCE), "exec")
SOURCE.write_text(text, encoding="utf-8")
print(f"License integrity fingerprints refreshed for Python {__import__('sys').version_info.major}.{__import__('sys').version_info.minor} ({len(hashes)} code objects).")
