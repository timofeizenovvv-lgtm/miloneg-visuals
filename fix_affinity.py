from pathlib import Path
p = Path('/mnt/data/work_processes/process_affinity.py')
s = p.read_text(encoding='utf-8')
# Remove unused access constant that unnecessarily requested extra process rights.
s = s.replace('PROCESS_SET_LIMITED_INFORMATION = 0x2000\n', '')
s = s.replace('PROCESS_QUERY_INFORMATION | PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_LIMITED_INFORMATION', 'PROCESS_QUERY_INFORMATION | PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION')
# Replace group getter and broken SetProcessGroupAffinity helper with robust mask/CPU-set helpers.
start = s.index('def _get_groups(kernel, handle):')
end = s.index('\ndef apply_process_affinity(', start)
replacement = r'''def _get_groups(kernel, handle):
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
'''
s = s[:start] + replacement + s[end:]
# Replace apply function up to normalize_executable_path.
start = s.index('def apply_process_affinity(')
end = s.index('\ndef normalize_executable_path(', start)
replacement = r'''def apply_process_affinity(pid, group, mask, cpu_ids=None):
    """Apply a game's selected logical processors and verify the resulting Windows state.

    On a single processor group, use hard process affinity plus CPU Sets when available.
    On Windows 11 multi-group processes (or when the selected group differs from the
    process primary group), use Windows CPU Sets, then read the exact set back.
    Returns (success, message, original_state).
    """
    mask = int(mask)
    group = int(group)
    if mask <= 0:
        return False, "The selected CPU mask is empty.", None
    kernel, handle = _open_for_affinity(pid)
    original = None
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

        # A legacy process mask is valid only for a one-group process and the same group.
        needs_cpu_sets_only = (len(groups) != 1 or not mask_info["available"] or group != groups[0])
        if needs_cpu_sets_only:
            cpu_set_map = get_cpu_set_id_map()
            if not cpu_set_map or cpu_ids is None:
                raise RuntimeError("Для выбранной группы нужен Windows CPU Sets API; обычная маска процесса не может переключить процессорную группу.")
            wanted_ids = _cpu_set_ids_for_cpu_ids(cpu_ids, cpu_set_map)
            _write_cpu_sets(kernel, handle, wanted_ids)
            actual_ids = _read_cpu_set_ids(kernel, handle)
            if actual_ids is None or set(actual_ids) != set(wanted_ids):
                raise RuntimeError("Windows CPU Sets не прошли проверку чтением после применения.")
            return True, "Windows CPU Sets across processor groups applied and read-back verified.", original

        if mask & ~int(mask_info["system_mask"]):
            raise ValueError("The selected mask includes logical CPUs unavailable to this process.")
        _set_process_mask(kernel, handle, mask)

        # CPU Sets are an additional scheduler hint. The hard mask remains authoritative
        # on supported single-group systems, so an unavailable optional API is reported.
        note = "Hard process affinity mask applied and read-back verified."
        cpu_set_map = get_cpu_set_id_map()
        if cpu_ids is not None and cpu_set_map:
            try:
                wanted_ids = _cpu_set_ids_for_cpu_ids(cpu_ids, cpu_set_map)
                _write_cpu_sets(kernel, handle, wanted_ids)
                actual_ids = _read_cpu_set_ids(kernel, handle)
                if actual_ids is not None and set(actual_ids) == set(wanted_ids):
                    note += " Windows CPU Sets also verified."
                else:
                    if cpu_set_ids is not None:
                        _write_cpu_sets(kernel, handle, cpu_set_ids)
                    note += " Optional CPU Sets read-back unavailable; hard affinity is active."
            except Exception:
                # Do not lose the hard affinity just because the optional CPU Sets hint
                # is unavailable on an older Windows build.
                try:
                    if cpu_set_ids is not None:
                        _write_cpu_sets(kernel, handle, cpu_set_ids)
                except Exception:
                    pass
                note += " Optional CPU Sets not available; hard affinity is active."

        actual = _get_process_mask(kernel, handle)
        actual_groups = _get_groups(kernel, handle)
        if not actual["available"] or actual["mask"] != mask or len(actual_groups) != 1 or actual_groups[0] != group:
            raise RuntimeError(f"Affinity read-back mismatch (groups={actual_groups}, mask=0x{actual['mask']:X}, expected group={group}, mask=0x{mask:X}).")
        return True, note, original
    except Exception as exc:
        if original is not None:
            try:
                _restore_handle_state(kernel, handle, original)
            except Exception:
                pass
        return False, str(exc), original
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
'''
s = s[:start] + replacement + s[end:]
# Add explicit cpu_id data for group-aware process matching is already in read_process_affinity.
p.write_text(s, encoding='utf-8', newline='')
print('Updated process_affinity.py')
