from __future__ import annotations

from collections import namedtuple
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.system_monitor.collectors import (
    SystemMonitorCollector,
    calculate_counter_rate,
    parse_nvidia_smi_csv,
)


CpuFreq = namedtuple("CpuFreq", "current min max")
VirtualMemory = namedtuple("VirtualMemory", "total available percent")
SwapMemory = namedtuple("SwapMemory", "total used free percent")
MemoryInfo = namedtuple("MemoryInfo", "rss vms private")
NetIo = namedtuple("NetIo", "bytes_sent bytes_recv")
NetStats = namedtuple("NetStats", "isup speed")
Partition = namedtuple("Partition", "device mountpoint fstype opts")
DiskUsage = namedtuple("DiskUsage", "total used free percent")


class FakeProcess:
    def __init__(self, pid, name, memory_info):
        self.pid = pid
        self.info = {
            "pid": pid,
            "name": name,
            "memory_info": memory_info,
        }


class FakePsutil:
    class NoSuchProcess(Exception):
        pass

    class AccessDenied(Exception):
        pass

    class ZombieProcess(Exception):
        pass

    def __init__(self):
        self.cpu_calls = 0
        self.swap_error = None
        self.net_values = []
        self.partitions = []
        self.disk_failures = set()

    def cpu_count(self, logical=True):
        return 8 if logical else 4

    def cpu_percent(self, interval=None, percpu=False):
        self.cpu_calls += 1
        return [10.0, 20.0] if percpu else 15.0

    def cpu_freq(self):
        return CpuFreq(3200.0, 800.0, 4500.0)

    def virtual_memory(self):
        return VirtualMemory(16_000, 6_000, 62.5)

    def swap_memory(self):
        if self.swap_error:
            raise self.swap_error
        return SwapMemory(8_000, 2_000, 6_000, 25.0)

    def process_iter(self, attrs, ad_value=None):
        return iter(
            [
                FakeProcess(10, None, MemoryInfo(4_000, 3_000, 3_000)),
                FakeProcess(20, "editor.exe", MemoryInfo(8_000, 6_000, 6_000)),
            ]
        )

    def net_io_counters(self):
        return self.net_values.pop(0)

    def net_if_stats(self):
        return {"Ethernet": NetStats(True, 1000)}

    def disk_partitions(self, all=False):
        return list(self.partitions)

    def disk_usage(self, mountpoint):
        if mountpoint in self.disk_failures:
            raise OSError("not ready")
        return DiskUsage(100_000, 60_000, 40_000, 60.0)


class FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FeatureCCollectorTests(unittest.TestCase):
    def test_counter_rate_rejects_reset_and_invalid_elapsed_time(self):
        self.assertEqual(calculate_counter_rate(300, 100, 2.0), 100.0)
        self.assertIsNone(calculate_counter_rate(50, 100, 2.0))
        self.assertIsNone(calculate_counter_rate(300, 100, 0.0))

    def test_nvidia_csv_parser_supports_multiple_gpus_and_na(self):
        output = (
            "0, GPU-a, 55, 40, 8192, 2048, NVIDIA RTX A\n"
            "1, GPU-b, N/A, 0, 4096, N/A, NVIDIA RTX B\n"
        )
        rows = parse_nvidia_smi_csv(output)

        self.assertEqual([row["index"] for row in rows], [0, 1])
        self.assertEqual(rows[0]["name"], "NVIDIA RTX A")
        self.assertEqual(rows[0]["memory_percent"], 25.0)
        self.assertIsNone(rows[1]["temperature_c"])
        self.assertIsNone(rows[1]["memory_used_mib"])

    def test_nvidia_csv_parser_rejects_truncated_rows(self):
        with self.assertRaises(ValueError):
            parse_nvidia_smi_csv("0, GPU-a, 55")

    def test_cpu_first_sample_is_warming_then_returns_values(self):
        psutil = FakePsutil()
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            platform_name="Test",
        )
        collector._cpu_name = "Test CPU"

        first = collector.collect_cpu()
        second = collector.collect_cpu()

        self.assertEqual(first.status, "warming")
        self.assertIsNone(first.data["usage_percent"])
        self.assertEqual(second.status, "ok")
        self.assertEqual(second.data["usage_percent"], 15.0)
        self.assertEqual(second.data["per_cpu_percent"], [10.0, 20.0])

    def test_cpu_name_uses_cim_without_shell_or_wmic(self):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return FakeCompletedProcess(stdout="Official CPU Name\r\n")

        collector = SystemMonitorCollector(
            psutil_module=FakePsutil(),
            command_runner=runner,
            platform_name="Windows",
        )
        with patch(
            "modules.system_monitor.collectors.shutil.which",
            side_effect=lambda name: "powershell.exe" if "powershell" in name else None,
        ):
            name = collector._get_cpu_name()

        self.assertEqual(name, "Official CPU Name")
        self.assertEqual(calls[0][0][0], "powershell.exe")
        self.assertIn("Get-CimInstance", calls[0][0][-1])
        self.assertNotIn("shell", calls[0][1])

    def test_missing_psutil_returns_an_unavailable_result(self):
        collector = SystemMonitorCollector(
            psutil_module=FakePsutil(),
            platform_name="Test",
        )
        collector.psutil = None

        result = collector.collect_cpu()

        self.assertEqual(result.status, "unavailable")
        self.assertIn("psutil", result.message)

    def test_memory_keeps_commit_pagefile_and_process_metrics_separate(self):
        psutil = FakePsutil()
        psutil.swap_error = RuntimeError("PDH unavailable")
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            platform_name="Windows",
            monotonic=lambda: 100.0,
        )
        collector._get_system_commit = lambda: (12_000, 24_000)
        collector._get_pagefile_usage_via_ntapi = lambda: (_ for _ in ()).throw(
            RuntimeError("NT API unavailable")
        )
        collector._get_pagefile_usage_via_cim = lambda: (_ for _ in ()).throw(
            RuntimeError("CIM unavailable")
        )

        result = collector.collect_memory()

        self.assertEqual(result.status, "partial")
        self.assertEqual(result.data["ram"]["used"], 10_000)
        self.assertEqual(result.data["commit"]["used"], 12_000)
        self.assertEqual(result.data["commit"]["percent"], 50.0)
        self.assertEqual(result.data["pagefile"]["status"], "unavailable")
        self.assertEqual(
            result.data["top_working_set"][0]["name"],
            "editor.exe",
        )
        self.assertEqual(
            result.data["top_private_commit"][1]["name"],
            "PID 10",
        )

    def test_memory_pagefile_success_is_independent_from_commit(self):
        psutil = FakePsutil()
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            platform_name="Test",
        )
        collector._get_system_commit = lambda: (5_000, 20_000)

        result = collector.collect_memory()

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.data["pagefile"]["total"], 8_000)
        self.assertEqual(result.data["pagefile"]["percent"], 25.0)
        self.assertEqual(result.data["commit"]["limit"], 20_000)

    def test_memory_prefers_ntapi_to_broken_performance_counters(self):
        psutil = FakePsutil()
        psutil.swap_error = RuntimeError("PDH unavailable")
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            platform_name="Windows",
        )
        collector._get_system_commit = lambda: (5_000, 20_000)
        collector._get_pagefile_usage_via_ntapi = lambda: (
            6 * 1024**3,
            2 * 1024**3,
        )

        result = collector.collect_memory()

        pagefile = result.data["pagefile"]
        self.assertEqual(result.status, "ok")
        self.assertEqual(pagefile["status"], "ok")
        self.assertEqual(pagefile["source"], "windows-ntapi")
        self.assertEqual(pagefile["total"], 6 * 1024**3)
        self.assertEqual(pagefile["used"], 2 * 1024**3)

    def test_memory_uses_cim_when_pagefile_performance_counters_fail(self):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return FakeCompletedProcess(
                stdout=(
                    '[{"AllocatedBaseSize":4096,"CurrentUsage":512},'
                    '{"AllocatedBaseSize":2048,"CurrentUsage":256}]'
                )
            )

        psutil = FakePsutil()
        psutil.swap_error = RuntimeError("PDH unavailable")
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            command_runner=runner,
            platform_name="Windows",
        )
        collector._get_system_commit = lambda: (5_000, 20_000)
        collector._get_pagefile_usage_via_ntapi = lambda: (_ for _ in ()).throw(
            RuntimeError("NT API unavailable")
        )

        with patch(
            "modules.system_monitor.collectors.shutil.which",
            side_effect=lambda name: "powershell.exe" if "powershell" in name else None,
        ):
            result = collector.collect_memory()

        pagefile = result.data["pagefile"]
        self.assertEqual(result.status, "ok")
        self.assertEqual(pagefile["status"], "ok")
        self.assertEqual(pagefile["source"], "windows-cim")
        self.assertEqual(pagefile["total"], 6144 * 1024**2)
        self.assertEqual(pagefile["used"], 768 * 1024**2)
        self.assertEqual(pagefile["percent"], 12.5)
        self.assertIn("Win32_PageFileUsage", calls[0][0][-1])

    def test_gpu_nonzero_exit_uses_generic_adapter_fallback(self):
        def runner(*args, **kwargs):
            return FakeCompletedProcess(returncode=1, stderr="driver unavailable")

        collector = SystemMonitorCollector(
            psutil_module=FakePsutil(),
            command_runner=runner,
            platform_name="Windows",
            monotonic=lambda: 100.0,
        )
        collector._video_controllers = [
            {
                "name": "Generic GPU",
                "source": "wmi",
                "utilization_percent": None,
                "temperature_c": None,
                "memory_total_mib": None,
                "memory_used_mib": None,
                "memory_percent": None,
            }
        ]

        result = collector.collect_gpu()

        self.assertEqual(result.status, "partial")
        self.assertEqual(result.data["gpus"][0]["name"], "Generic GPU")
        self.assertIn("driver unavailable", result.message)

    def test_network_uses_baseline_and_rejects_counter_reset(self):
        psutil = FakePsutil()
        psutil.net_values = [
            NetIo(1_000, 2_000),
            NetIo(1_400, 2_800),
            NetIo(100, 200),
        ]
        times = iter([10.0, 12.0, 14.0])
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            monotonic=lambda: next(times),
            platform_name="Test",
        )

        first = collector.collect_network()
        second = collector.collect_network()
        reset = collector.collect_network()

        self.assertEqual(first.status, "warming")
        self.assertEqual(second.data["upload_bytes_per_sec"], 200.0)
        self.assertEqual(second.data["download_bytes_per_sec"], 400.0)
        self.assertEqual(reset.status, "warming")
        self.assertIsNone(reset.data["upload_bytes_per_sec"])

    def test_disk_reports_partial_when_one_partition_is_unavailable(self):
        psutil = FakePsutil()
        psutil.partitions = [
            Partition("C:", "C:\\", "NTFS", "rw"),
            Partition("D:", "D:\\", "NTFS", "rw"),
        ]
        psutil.disk_failures.add("D:\\")
        collector = SystemMonitorCollector(
            psutil_module=psutil,
            platform_name="Windows",
        )

        result = collector.collect_disk()

        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.data["disks"]), 1)
        self.assertEqual(result.data["disks"][0]["mountpoint"], "C:\\")


if __name__ == "__main__":
    unittest.main()
