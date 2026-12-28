import struct
import unittest
import sys
import ctypes
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import process_affinity


class CpuMaskTests(unittest.TestCase):
    def test_mask_builds_from_logical_ids_in_one_group(self):
        self.assertEqual(process_affinity.mask_from_cpu_ids([0, 1, 3], 0), 0b1011)

    def test_mask_ignores_ids_from_other_groups(self):
        self.assertEqual(process_affinity.mask_from_cpu_ids([64, 65, 130, 131], 2), 0b1100)

    def test_empty_group_mask_is_rejected(self):
        with self.assertRaises(ValueError):
            process_affinity.mask_from_cpu_ids([64, 65], 0)

    def test_processor_topology_parser_identifies_smt_siblings(self):
        records = []
        # One physical core with logical CPU 0 + 1 (SMT sibling).
        body = struct.pack("<BB20sH", 0, 0, bytes(20), 1)
        group_mask = struct.pack("<QH6x", 0b0011, 0)
        records.append(struct.pack("<II", 0, 8 + len(body) + len(group_mask)) + body + group_mask)
        # Another physical core with logical CPU 2 + 3.
        group_mask2 = struct.pack("<QH6x", 0b1100, 0)
        records.append(struct.pack("<II", 0, 8 + len(body) + len(group_mask2)) + body + group_mask2)
        parsed = process_affinity.parse_processor_core_buffer(b"".join(records))
        self.assertEqual([x["cpu_id"] for x in parsed], [0, 1, 2, 3])
        self.assertEqual([x["is_smt"] for x in parsed], [False, True, False, True])
        self.assertEqual([x["core_id"] for x in parsed], [0, 0, 1, 1])

    def test_cpu_set_parser_maps_global_cpu_ids(self):
        # CPU Set info record: 8-byte header + Id + Group + logical/core/cache/node/eff/flags/reserved.
        record = struct.pack("<IIIH6BIQ", 32, 0, 501, 1, 3, 0, 0, 0, 0, 0, 0, 0)
        parsed = process_affinity.parse_cpu_set_buffer(record)
        self.assertEqual(parsed, {67: 501})

    def test_malformed_topology_record_is_rejected(self):
        with self.assertRaises(ValueError):
            process_affinity.parse_processor_core_buffer(struct.pack("<II", 0, 999) + bytes(8))

    def test_empty_executable_path_does_not_match(self):
        processes = [{"pid": 101, "name": "game.exe", "path": r"C:\Games\game.exe"}]
        self.assertEqual(process_affinity.match_processes_by_executable_path(processes, ""), [])

    def test_exact_executable_path_prevents_same_name_collision(self):
        processes = [
            {"pid": 101, "name": "game.exe", "path": r"C:\Games\A\game.exe"},
            {"pid": 202, "name": "game.exe", "path": r"D:\Games\B\game.exe"},
        ]
        selected = process_affinity.match_processes_by_executable_path(processes, r"C:\Games\A\game.exe")
        self.assertEqual([x["pid"] for x in selected], [101])

    def test_primary_and_hyper_threading_selections(self):
        topology = [
            {"cpu_id": 0, "group": 0, "core_id": 0, "is_smt": False},
            {"cpu_id": 1, "group": 0, "core_id": 0, "is_smt": True},
            {"cpu_id": 2, "group": 0, "core_id": 1, "is_smt": False},
            {"cpu_id": 3, "group": 0, "core_id": 1, "is_smt": True},
            {"cpu_id": 64, "group": 1, "core_id": 2, "is_smt": False},
        ]
        self.assertEqual(process_affinity.select_logical_cpu_ids(topology, 0, "primary"), [0, 2])
        self.assertEqual(process_affinity.select_logical_cpu_ids(topology, 0, "smt"), [1, 3])
        self.assertEqual(process_affinity.select_logical_cpu_ids(topology, 0, "all"), [0, 1, 2, 3])

    def test_reserve_first_physical_core_removes_all_smt_siblings(self):
        topology = [
            {"cpu_id": 0, "group": 0, "core_id": 0, "is_smt": False},
            {"cpu_id": 1, "group": 0, "core_id": 0, "is_smt": True},
            {"cpu_id": 2, "group": 0, "core_id": 1, "is_smt": False},
            {"cpu_id": 3, "group": 0, "core_id": 1, "is_smt": True},
            {"cpu_id": 64, "group": 1, "core_id": 2, "is_smt": False},
        ]
        self.assertEqual(process_affinity.exclude_first_physical_core(topology, [0, 1, 2, 3], 0), [2, 3])
        self.assertEqual(process_affinity.exclude_first_physical_core(topology, [64], 1), [])

    def test_unknown_selection_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            process_affinity.select_logical_cpu_ids([], 0, "turbo")


class _FakeWinApiFunction:
    def __init__(self, values):
        self.values = list(values)
        self.argtypes = None
        self.restype = None

    def __call__(self, handle, buffer, capacity, required_ptr):
        required_ptr._obj.value = len(self.values)
        if buffer is None:
            return not bool(self.values)
        if capacity < len(self.values):
            return False
        for index, value in enumerate(self.values):
            buffer[index] = value
        return True


class _FakeKernel:
    def __init__(self, values):
        self.GetProcessDefaultCpuSets = _FakeWinApiFunction(values)


class ProcessCpuSetReadTests(unittest.TestCase):
    def test_reads_process_default_cpu_sets(self):
        kernel = _FakeKernel([10, 23, 45])
        with patch.object(ctypes, "get_last_error", lambda: 122, create=True):
            self.assertEqual(process_affinity._read_cpu_set_ids(kernel, 123), [10, 23, 45])

    def test_empty_process_cpu_sets_returns_empty_list(self):
        kernel = _FakeKernel([])
        self.assertEqual(process_affinity._read_cpu_set_ids(kernel, 123), [])

    def test_missing_cpu_set_api_returns_none(self):
        self.assertIsNone(process_affinity._read_cpu_set_ids(object(), 123))


if __name__ == "__main__":
    unittest.main()
