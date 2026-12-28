# -*- coding: utf-8 -*-
"""Windows process CPU affinity/CPU Sets helpers for MILONEG VISUALS.

This module changes the logical processors available to a *specific process*.
It does not power off physical CPU cores or change firmware/BIOS settings.
"""
from __future__ import annotations

import ctypes
import os
import struct
from ctypes import wintypes
from pathlib import Path


ERROR_INSUFFICIENT_BUFFER = 122
RELATION_PROCESSOR_CORE = 0
PROCESS_SET_INFORMATION = 0x0200
PROCESS_SET_LIMITED_INFORMATION = 0x2000
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class GROUP_AFFINITY(ctypes.Structure):
    _fields_ = [
        ("Mask", ctypes.c_size_t),
        ("Group", wintypes.WORD),
        ("Reserved", wintypes.WORD * 3),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def mask_from_cpu_ids(cpu_ids, group=0):
    """Return a 64-bit affinity mask for logical CPU IDs in one processor group.

    IDs used by the UI are global IDs: group * 64 + bit_index.
    """
    mask = 0
    group = int(group)
    for value in cpu_ids:
        cpu_id = int(value)
        cpu_group, bit = divmod(cpu_id, 64)
        if cpu_group != group:
            continue
        if bit < 0 or bit >= 64:
            raise ValueError(f"Invalid logical CPU index: {cpu_id}")
        mask |= 1 << bit
    if not mask:
        raise ValueError("Select at least one logical processor from this group.")
    return mask


def parse_processor_core_buffer(raw: bytes, used: int | None = None):
    """Parse SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX processor-core records."""
    data = memoryview(raw)
    limit = min(len(data), int(used) if used is not None else len(data))
    offset = 0
    core_index = 0
    cpus = []
    while offset + 8 <= limit:
        relationship, size = struct.unpack_from("<II", data, offset)
        if size < 8 or offset + size > limit:
            raise ValueError("Malformed Windows processor topology record.")
        if relationship == RELATION_PROCESSOR_CORE:
            # Header (8) + PROCESSOR_RELATIONSHIP fields (24) precede GROUP_AFFINITY.
            if size < 48:
                raise ValueError("Processor-core topology record is too short.")
            group_count = struct.unpack_from("<H", data, offset + 30)[0]
            mask_offset = offset + 32
            logical = []
            for group_pos in range(group_count):
                item_offset = mask_offset + group_pos * 16
                if item_offset + 10 > offset + size:
                    raise ValueError("Truncated GROUP_AFFINITY in processor topology.")
                mask = struct.unpack_from("<Q", data, item_offset)[0]
                group = struct.unpack_from("<H", data, item_offset + 8)[0]
                for bit in range(64):
                    if mask & (1 << bit):
                        logical.append((group, bit))
            logical.sort()
            for thread_index, (group, bit) in enumerate(logical):
                cpus.append({
                    "cpu_id": group * 64 + bit,
                    "group": group,
                    "bit": bit,
                    "core_id": core_index,
                    "thread_index": thread_index,
                    "is_smt": thread_index > 0,
                })
            if logical:
                core_index += 1
        offset += size
    if not cpus:
        raise RuntimeError("Windows did not report active processor cores.")
    cpus.sort(key=lambda item: (item["group"], item["bit"]))
    return cpus


def parse_cpu_set_buffer(raw: bytes, used: int | None = None):
    """Parse GetSystemCpuSetInformation records into {global_cpu_id: cpu_set_id}."""
    data = memoryview(raw)
    limit = min(len(data), int(used) if used is not None else len(data))
    offset = 0
    result = {}
    while offset + 8 <= limit:
        size, info_type = struct.unpack_from("<II", data, offset)
        if size < 8 or offset + size > limit:
            raise ValueError("Malformed Windows CPU Set record.")
        # CpuSetInformation is enum value 0. CPU_SET starts after the 8-byte header.
        if info_type == 0 and size >= 32:
            cpu_set_id = struct.unpack_from("<I", data, offset + 8)[0]
            group = struct.unpack_from("<H", data, offset + 12)[0]
            logical_index = data[offset + 14]
            result[group * 64 + logical_index] = cpu_set_id
        offset += size
    return result


def _kernel32():
    if os.name != "nt":
        raise OSError("Process CPU affinity is available only on Windows.")
    return ctypes.WinDLL("kernel32", use_last_error=True)


def get_cpu_topology():
    """Return physical-core/logical-thread topology from Windows processor APIs."""
    kernel = _kernel32()
    function = kernel.GetLogicalProcessorInformationEx
    function.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    function.restype = wintypes.BOOL
    required = wintypes.DWORD(0)
    function(RELATION_PROCESSOR_CORE, None, ctypes.byref(required))
    error = ctypes.get_last_error()
    if required.value <= 0 or error not in (0, ERROR_INSUFFICIENT_BUFFER):
        raise ctypes.WinError(error or 1)
    buffer = ctypes.create_string_buffer(required.value)
    returned = wintypes.DWORD(required.value)
    if not function(RELATION_PROCESSOR_CORE, buffer, ctypes.byref(returned)):
        raise ctypes.WinError(ctypes.get_last_error())
    return parse_processor_core_buffer(buffer.raw, returned.value)


def get_cpu_set_id_map():
    """Return optional Windows CPU Set IDs indexed by global logical CPU ID."""
    kernel = _kernel32()
    function = getattr(kernel, "GetSystemCpuSetInformation", None)
    if function is None:
        return {}
    function.argtypes = [ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.HANDLE, wintypes.ULONG]
    function.restype = wintypes.BOOL
    required = wintypes.ULONG(0)
    function(None, 0, ctypes.byref(required), None, 0)
    error = ctypes.get_last_error()
    if required.value <= 0 or error not in (0, ERROR_INSUFFICIENT_BUFFER):
        return {}
    buffer = ctypes.create_string_buffer(required.value)
    returned = wintypes.ULONG(required.value)
    if not function(buffer, required.value, ctypes.byref(returned), None, 0):
        return {}
    try:
        return parse_cpu_set_buffer(buffer.raw, returned.value)
    except Exception:
        return {}


def enumerate_processes(exe_names):
    """Find running processes by executable name without shelling out to tasklist."""
    kernel = _kernel32()
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    enum_processes = psapi.EnumProcesses
    enum_processes.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    enum_processes.restype = wintypes.BOOL
    target_names = {Path(str(name)).name.casefold() for name in exe_names if str(name).strip()}
    if not target_names:
        return []
    capacity = 2048
    pids = None
    while capacity <= 65536:
        pids = (wintypes.DWORD * capacity)()
        needed = wintypes.DWORD(0)
        if not enum_processes(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value < ctypes.sizeof(pids):
            break
        capacity *= 2
    if pids is None:
        return []
    query_image = kernel.QueryFullProcessImageNameW
    query_image.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query_image.restype = wintypes.BOOL
    get_times = kernel.GetProcessTimes
    get_times.argtypes = [wintypes.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME)]
    get_times.restype = wintypes.BOOL
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    result = []
    count = min(capacity, needed.value // ctypes.sizeof(wintypes.DWORD))
    for pid in pids[:count]:
        if not pid:
            continue
        handle = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            continue
        try:
            chars = wintypes.DWORD(32768)
            image = ctypes.create_unicode_buffer(chars.value)
            if not query_image(handle, 0, image, ctypes.byref(chars)):
                continue
            path = image.value
            name = Path(path).name
            if name.casefold() not in target_names:
                continue
            created = FILETIME(); exited = FILETIME(); kernel_time = FILETIME(); user_time = FILETIME()
            created_value = 0
            if get_times(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                created_value = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
            result.append({"pid": int(pid), "name": name, "path": path, "created": created_value})
        finally:
            close_handle(handle)
    return result


def _open_for_affinity(pid):
    kernel = _kernel32()
    open_process = kernel.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    handle = open_process(PROCESS_QUERY_INFORMATION | PROCESS_SET_INFORMATION | PROCESS_SET_LIMITED_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel, handle


def _get_groups(kernel, handle):
    """Return every processor group containing threads from this process."""
    function = getattr(kernel, "GetProcessGroupAffinity", None)
    if function is None:
        return [0]
    function.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.WORD)]
    function.restype = wintypes.BOOL
    capacity = 4
    while capacity <= 256:
        groups = (wintypes.WORD * capacity)()
        count = wintypes.WORD(capacity)
        if function(handle, ctypes.byref(count), groups):
            return [int(groups[i]) for i in range(min(count.value, capacity))]
        error = ctypes.get_last_error()
        if error != ERROR_INSUFFICIENT_BUFFER:
            raise ctypes.WinError(error)
        capacity = max(capacity * 2, int(count.value))
    raise RuntimeError("The target process reports an unsupported number of processor groups.")


def _get_process_mask(kernel, handle):
    """Read legacy affinity. On Win11 multi-group processes Windows may report zero."""
    function = kernel.GetProcessAffinityMask
    function.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
    function.restype = wintypes.BOOL
    process_mask = ctypes.c_size_t(0)
    system_mask = ctypes.c_size_t(0)
    ok = bool(function(handle, ctypes.byref(process_mask), ctypes.byref(system_mask)))
    error = ctypes.get_last_error() if not ok else 0
    if not ok and error not in (0, 87):  # ERROR_INVALID_PARAMETER is expected for multi-group processes.
        raise ctypes.WinError(error)
    if not ok or not process_mask.value or not system_mask.value:
        return {"available": False, "mask": 0, "system_mask": 0}
    return {"available": True, "mask": int(process_mask.value), "system_mask": int(system_mask.value)}


def _set_process_mask(kernel, handle, mask):
    function = kernel.SetProcessAffinityMask
    function.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    function.restype = wintypes.BOOL
    if not function(handle, ctypes.c_size_t(int(mask))):
        raise ctypes.WinError(ctypes.get_last_error())


def _cpu_set_ids_for_cpu_ids(cpu_ids, cpu_set_map):
    ids = [int(x) for x in (cpu_ids or [])]
    missing = [cpu_id for cpu_id in ids if cpu_id not in cpu_set_map]
    if missing:
        raise RuntimeError("Windows did not provide CPU Set IDs for logical CPUs: " + ", ".join(map(str, missing)))
    result = [int(cpu_set_map[cpu_id]) for cpu_id in ids]
    if not result:
        raise ValueError("Select at least one logical processor.")
    return sorted(set(result))


def _read_cpu_set_ids(kernel, handle):
    """Read explicit process-default CPU Set IDs.

    Returns ``None`` when the Windows API is unavailable, an empty list when the
    process has no explicit default CPU Sets, or the exact configured IDs.
    """
    function = getattr(kernel, "GetProcessDefaultCpuSets", None)
    if function is None:
        return None
    function.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    function.restype = wintypes.BOOL

    required = wintypes.ULONG(0)
    ok = bool(function(handle, None, 0, ctypes.byref(required)))
    if not ok:
        get_error = getattr(ctypes, "get_last_error", lambda: 0)
        error = int(get_error())
        if error != ERROR_INSUFFICIENT_BUFFER:
            raise ctypes.WinError(error or 1)
    if required.value == 0:
        if ok:
            return []
        raise RuntimeError("Windows returned an empty CPU Set buffer with an error.")

    capacity = int(required.value)
    while capacity <= 65536:
        values = (wintypes.DWORD * capacity)()
        returned = wintypes.ULONG(capacity)
        if function(handle, values, capacity, ctypes.byref(returned)):
            if returned.value > capacity:
                raise RuntimeError("Windows returned an invalid CPU Set count.")
            return [int(values[index]) for index in range(returned.value)]
        get_error = getattr(ctypes, "get_last_error", lambda: 0)
        error = int(get_error())
        if error != ERROR_INSUFFICIENT_BUFFER:
            raise ctypes.WinError(error or 1)
        capacity = max(capacity * 2, int(returned.value))
    raise RuntimeError("The process reported an unsupported number of default CPU Sets.")


def _write_cpu_sets(kernel, handle, cpu_set_ids):
    function = getattr(kernel, "SetProcessDefaultCpuSets", None)
    if function is None:
        raise OSError("This Windows version does not expose SetProcessDefaultCpuSets.")
    function.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), wintypes.ULONG]
    function.restype = wintypes.BOOL
    values = [int(x) for x in (cpu_set_ids or [])]
    if values:
        array = (wintypes.DWORD * len(values))(*values)
        ok = bool(function(handle, array, len(values)))
    else:
        ok = bool(function(handle, None, 0))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _restore_handle_state(kernel, handle, original):
    """Restore the original CPU mask and explicit CPU Sets on an open process handle."""
    groups_now = _get_groups(kernel, handle)
    original_groups = [int(x) for x in original.get("groups", [])]
    original_group = int(original.get("group", 0))
    original_mask_available = bool(original.get("mask_available", int(original.get("mask", 0)) > 0))

    # We never move a process between groups. A process with a one-group hard mask
    # is restored with SetProcessAffinityMask; a multi-group process is restored
    # through its saved CPU Sets. This avoids calling a non-existent
    # SetProcessGroupAffinity export and avoids corrupting a process' group state.
    if original_mask_available:
        if len(groups_now) != 1 or not groups_now or groups_now[0] != original_group:
            raise RuntimeError("The process processor-group membership changed externally; refusing an unsafe hard-mask restore.")
        _set_process_mask(kernel, handle, int(original["mask"]))

    old_sets = original.get("cpu_set_ids")
    if old_sets is not None:
        _write_cpu_sets(kernel, handle, old_sets)
        read_back = _read_cpu_set_ids(kernel, handle)
        if read_back is None or set(read_back) != set(old_sets):
            raise RuntimeError("Original Windows CPU Sets did not pass read-back verification.")

    if original_mask_available:
        actual = _get_process_mask(kernel, handle)
        if not actual["available"] or actual["mask"] != int(original["mask"]):
            raise RuntimeError("Original process affinity mask did not pass read-back verification.")
    return True


def read_process_affinity(pid):
    """Read process affinity and explicit CPU Sets, including multi-group processes."""
    kernel, handle = _open_for_affinity(pid)
    try:
        groups = _get_groups(kernel, handle)
        mask_info = _get_process_mask(kernel, handle)
        cpu_set_ids = _read_cpu_set_ids(kernel, handle)
        cpu_set_map = get_cpu_set_id_map()
        reverse = {int(set_id): int(cpu_id) for cpu_id, set_id in cpu_set_map.items()}
        cpu_ids = sorted(reverse[x] for x in (cpu_set_ids or []) if int(x) in reverse)
        return {
            "group": groups[0] if groups else 0,
            "groups": groups,
            "mask": int(mask_info["mask"]),
            "system_mask": int(mask_info["system_mask"]),
            "mask_available": bool(mask_info["available"]),
            "cpu_set_ids": cpu_set_ids,
            "cpu_ids": cpu_ids,
        }
    finally:
        kernel.CloseHandle(handle)


def profile_matches(current, group, mask, cpu_ids):
    """Compare a desired profile to the actual process state read from Windows."""
    groups = [int(x) for x in current.get("groups", [])]
    if current.get("mask_available") and len(groups) == 1 and groups[0] == int(group):
        return int(current.get("mask", 0)) == int(mask)
    actual_ids = current.get("cpu_ids")
    return actual_ids is not None and set(map(int, actual_ids)) == set(map(int, cpu_ids))

def apply_process_affinity(pid, group, mask, cpu_ids=None):
    """Apply a hard process affinity mask and verify the resulting Windows state.

    This implementation deliberately fails closed for multi-group processes or a
    selected processor group different from the process' current group. Process
    default CPU Sets are not used as a substitute for a verified hard mask across
    groups, because process-default CPU Sets affect newly created threads and are
    not equivalent to a hard process affinity mask for every existing thread.

    Returns (success, message, original_state). ``original_state`` is returned on
    failure only if a rollback itself failed and recovery data must be persisted.
    """
    mask = int(mask)
    group = int(group)
    if mask <= 0:
        return False, "The selected CPU mask is empty.", None
    kernel, handle = _open_for_affinity(pid)
    original = None
    changed = False
    try:
        groups = _get_groups(kernel, handle)
        mask_info = _get_process_mask(kernel, handle)
        cpu_set_ids = _read_cpu_set_ids(kernel, handle)
        original = {
            "group": groups[0] if groups else 0,
            "groups": list(groups),
            "mask": int(mask_info["mask"]),
            "system_mask": int(mask_info["system_mask"]),
            "mask_available": bool(mask_info["available"]),
            "cpu_set_ids": cpu_set_ids,
        }

        if len(groups) != 1 or not groups or group != groups[0] or not mask_info["available"]:
            return False, (
                "Windows не предоставляет для этого процесса одну общую processor group "
                "с доступной hard affinity mask. Профиль не применён; выбери его текущую "
                "группу CPU или используй систему с поддерживаемой одногрупповой маской."
            ), None
        if mask & ~int(mask_info["system_mask"]):
            return False, "The selected mask includes logical CPUs unavailable to this process.", None

        _set_process_mask(kernel, handle, mask)
        changed = True

        # Optional Windows CPU Sets hint for the same selected logical processors.
        # Only set it when the original state can be read and therefore restored.
        note = "Hard process affinity mask applied and read-back verified."
        cpu_set_map = get_cpu_set_id_map()
        if cpu_ids is not None and cpu_set_map and cpu_set_ids is not None:
            cpu_sets_changed = False
            try:
                wanted_ids = _cpu_set_ids_for_cpu_ids(cpu_ids, cpu_set_map)
                _write_cpu_sets(kernel, handle, wanted_ids)
                cpu_sets_changed = True
                actual_ids = _read_cpu_set_ids(kernel, handle)
                if actual_ids is None or set(actual_ids) != set(wanted_ids):
                    raise RuntimeError("Windows CPU Sets did not pass read-back verification.")
                note += " Windows CPU Sets also verified."
            except Exception as cpu_set_error:
                if cpu_sets_changed:
                    # Never leave an optional scheduler hint changed when it cannot
                    # be verified. A failed reset triggers the outer hard-mask rollback.
                    _write_cpu_sets(kernel, handle, cpu_set_ids)
                    restored_sets = _read_cpu_set_ids(kernel, handle)
                    if restored_sets is None or set(restored_sets) != set(cpu_set_ids):
                        raise RuntimeError(
                            "Optional CPU Sets failed verification and original CPU Sets could not be restored. "
                            + str(cpu_set_error)
                        )
                note += " Optional CPU Sets not applied; hard affinity remains active."

        actual = _get_process_mask(kernel, handle)
        actual_groups = _get_groups(kernel, handle)
        if not actual["available"] or actual["mask"] != mask or len(actual_groups) != 1 or actual_groups[0] != group:
            raise RuntimeError(
                f"Affinity read-back mismatch (groups={actual_groups}, mask=0x{actual['mask']:X}, "
                f"expected group={group}, mask=0x{mask:X})."
            )
        return True, note, original
    except Exception as exc:
        rollback_error = None
        if original is not None and changed:
            try:
                _restore_handle_state(kernel, handle, original)
            except Exception as restore_exc:
                rollback_error = restore_exc
        if rollback_error is not None:
            return False, f"{exc}; rollback also failed: {rollback_error}", original
        return False, str(exc), None
    finally:
        kernel.CloseHandle(handle)


def restore_process_affinity(pid, original):
    """Restore a saved process affinity/CPU Sets snapshot and verify it."""
    if not isinstance(original, dict):
        return False, "No original process affinity snapshot was saved."
    try:
        kernel, handle = _open_for_affinity(pid)
    except Exception as exc:
        return False, str(exc)
    try:
        _restore_handle_state(kernel, handle, original)
        return True, "Original process CPU affinity and CPU Sets restored and verified."
    except Exception as exc:
        return False, str(exc)
    finally:
        kernel.CloseHandle(handle)

def normalize_executable_path(path):
    """Normalize a Windows executable path for case-insensitive exact matching."""
    raw = str(path or "").strip()
    if not raw:
        return ""
    value = os.path.normcase(os.path.normpath(os.path.abspath(os.path.expandvars(os.path.expanduser(raw))))).casefold()
    # QueryFullProcessImageNameW normally returns Win32 paths; normalize optional extended prefixes too.
    if value.startswith("\\\\?\\"):
        value = value[4:]
    elif value.startswith("\\??\\"):
        value = value[4:]
    return value


def match_processes_by_executable_path(processes, expected_path):
    """Return only processes whose full image path matches a selected game EXE.

    Matching by basename alone can accidentally apply one game's affinity profile
    to another game's executable when both are named (for example) game.exe.
    """
    expected = normalize_executable_path(expected_path)
    if not expected:
        return []
    return [proc for proc in processes
            if normalize_executable_path(proc.get("path", "")) == expected]


def select_logical_cpu_ids(topology, group=0, mode="all"):
    """Select logical CPU IDs from a parsed topology.

    mode='primary' selects the first logical thread per physical core;
    mode='smt' selects sibling HT/SMT threads only; mode='all' selects all.
    """
    group = int(group)
    if mode not in {"all", "primary", "smt"}:
        raise ValueError("Unknown logical CPU selection mode.")
    selected = []
    for item in topology:
        if int(item.get("group", 0)) != group:
            continue
        is_smt = bool(item.get("is_smt", False))
        if mode == "primary" and is_smt:
            continue
        if mode == "smt" and not is_smt:
            continue
        selected.append(int(item["cpu_id"]))
    return sorted(set(selected))


def exclude_first_physical_core(topology, cpu_ids, group=0):
    """Remove every logical thread belonging to the first physical core in a group."""
    group = int(group)
    selected = {int(cpu_id) for cpu_id in cpu_ids}
    group_items = [item for item in topology if int(item.get("group", 0)) == group]
    core_ids = sorted({int(item["core_id"]) for item in group_items})
    if not core_ids:
        return sorted(selected)
    first_core = core_ids[0]
    excluded = {int(item["cpu_id"]) for item in group_items if int(item["core_id"]) == first_core}
    return sorted(selected - excluded)
