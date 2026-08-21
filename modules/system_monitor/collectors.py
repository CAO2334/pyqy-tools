from __future__ import annotations

import csv
import ctypes
import io
import json
import math
import os
import platform
import shutil
import subprocess
import time
from typing import Any, Callable

from .models import CollectionResult

try:
    import psutil as _psutil
except ImportError:  # pragma: no cover - exercised with dependency injection
    _psutil = None


class CollectorUnavailable(RuntimeError):
    """Raised when a local telemetry source cannot provide a value."""


def _clean_optional_number(value: Any, number_type: type = float):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() in {"N/A", "NA", "NONE", "-", "[NOT SUPPORTED]"}:
        return None
    try:
        return number_type(text)
    except (TypeError, ValueError):
        return None


def _bounded_percent(value: Any) -> float | None:
    parsed = _clean_optional_number(value, float)
    if parsed is None or not math.isfinite(parsed):
        return None
    return max(0.0, min(100.0, parsed))


def calculate_counter_rate(
    current_value: int,
    previous_value: int,
    elapsed_seconds: float,
) -> float | None:
    """Return a non-negative byte rate, or None when the baseline reset."""

    if elapsed_seconds <= 0 or current_value < previous_value:
        return None
    return (current_value - previous_value) / elapsed_seconds


def parse_nvidia_smi_csv(output: str) -> list[dict[str, Any]]:
    """Parse one official nvidia-smi CSV row per GPU."""

    rows: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(output or ""), skipinitialspace=True)
    for raw_row in reader:
        if not raw_row or not any(cell.strip() for cell in raw_row):
            continue
        if len(raw_row) < 7:
            raise ValueError(f"nvidia-smi returned {len(raw_row)} columns, expected 7")

        index_text, uuid, temp, util, memory_total, memory_used = raw_row[:6]
        name = ",".join(raw_row[6:]).strip()
        index = _clean_optional_number(index_text, int)
        total_mib = _clean_optional_number(memory_total, float)
        used_mib = _clean_optional_number(memory_used, float)
        memory_percent = None
        if total_mib and used_mib is not None:
            memory_percent = _bounded_percent(used_mib / total_mib * 100.0)

        rows.append(
            {
                "index": index,
                "uuid": uuid.strip() or None,
                "name": name or "NVIDIA GPU",
                "temperature_c": _clean_optional_number(temp, float),
                "utilization_percent": _bounded_percent(util),
                "memory_total_mib": total_mib,
                "memory_used_mib": used_mib,
                "memory_percent": memory_percent,
                "source": "nvidia-smi",
            }
        )
    return rows


class SystemMonitorCollector:
    """Stateful, UI-independent collector for local system telemetry."""

    def __init__(
        self,
        *,
        psutil_module=None,
        command_runner: Callable[..., Any] | None = None,
        monotonic: Callable[[], float] | None = None,
        wall_time: Callable[[], float] | None = None,
        platform_name: str | None = None,
    ) -> None:
        self.psutil = _psutil if psutil_module is None else psutil_module
        self.command_runner = command_runner or subprocess.run
        self.monotonic = monotonic or time.monotonic
        self.wall_time = wall_time or time.time
        self.platform_name = platform_name or platform.system()

        self._cpu_primed = False
        self._cpu_name: str | None = None
        self._video_controllers: list[dict[str, Any]] | None = None
        self._last_net_io = None
        self._last_net_time: float | None = None
        self._source_failures: dict[str, int] = {}
        self._source_retry_after: dict[str, float] = {}

    def collect(
        self,
        page: str,
        should_stop: Callable[[], bool] | None = None,
    ) -> CollectionResult:
        method = getattr(self, f"collect_{page}", None)
        if method is None:
            return CollectionResult(status="error", message=f"未知监控页面：{page}")
        return method(should_stop=should_stop)

    def _require_psutil(self):
        if self.psutil is None:
            raise CollectorUnavailable("缺少 psutil，无法读取系统监控数据")
        return self.psutil

    @staticmethod
    def _subprocess_window_options() -> dict[str, Any]:
        options: dict[str, Any] = {}
        if hasattr(subprocess, "STARTUPINFO"):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            options["startupinfo"] = startupinfo
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        return options

    def _run_command(self, command: list[str], timeout: float = 4.0):
        return self.command_runner(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            **self._subprocess_window_options(),
        )

    def _record_failure(self, source: str) -> None:
        failures = min(self._source_failures.get(source, 0) + 1, 6)
        self._source_failures[source] = failures
        self._source_retry_after[source] = self.monotonic() + min(60.0, 2.0**failures)

    def _record_success(self, source: str) -> None:
        self._source_failures.pop(source, None)
        self._source_retry_after.pop(source, None)

    def _retry_allowed(self, source: str) -> bool:
        return self.monotonic() >= self._source_retry_after.get(source, 0.0)

    def _get_cpu_name(self) -> str:
        if self._cpu_name:
            return self._cpu_name

        candidates: list[str] = []
        if self.platform_name == "Windows":
            powershell = shutil.which("powershell.exe") or shutil.which("powershell")
            if powershell:
                command = [
                    powershell,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    (
                        "Get-CimInstance -ClassName Win32_Processor | "
                        "Select-Object -First 1 -ExpandProperty Name"
                    ),
                ]
                try:
                    result = self._run_command(command)
                    if result.returncode == 0:
                        candidates.append((result.stdout or "").strip())
                except (OSError, subprocess.SubprocessError):
                    pass

        candidates.extend(
            [
                platform.processor(),
                os.environ.get("PROCESSOR_IDENTIFIER", ""),
            ]
        )
        self._cpu_name = next(
            (value.strip() for value in candidates if value and value.strip()),
            "处理器型号不可用",
        )
        return self._cpu_name

    def collect_cpu(self, should_stop=None) -> CollectionResult:
        try:
            psutil = self._require_psutil()
        except CollectorUnavailable as exc:
            return CollectionResult(status="unavailable", message=str(exc))

        logical_count = psutil.cpu_count(logical=True) or 0
        physical_count = psutil.cpu_count(logical=False) or 0
        usage = psutil.cpu_percent(interval=None)
        per_cpu = psutil.cpu_percent(interval=None, percpu=True)

        status = "ok"
        message = ""
        if not self._cpu_primed:
            self._cpu_primed = True
            usage = None
            per_cpu = []
            status = "warming"
            message = "CPU 正在建立采样基线"

        frequency = None
        try:
            freq = psutil.cpu_freq()
            if freq:
                frequency = _clean_optional_number(freq.current, float)
        except Exception:
            pass

        return CollectionResult(
            status=status,
            message=message,
            data={
                "name": self._get_cpu_name(),
                "usage_percent": _bounded_percent(usage),
                "per_cpu_percent": [
                    _bounded_percent(value) or 0.0 for value in (per_cpu or [])
                ],
                "frequency_mhz": frequency,
                "logical_count": logical_count,
                "physical_count": physical_count,
            },
        )

    def _get_system_commit(self) -> tuple[int, int]:
        if self.platform_name != "Windows":
            raise CollectorUnavailable("系统提交内存仅在 Windows 上提供")

        class PERFORMANCE_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("CommitTotal", ctypes.c_size_t),
                ("CommitLimit", ctypes.c_size_t),
                ("CommitPeak", ctypes.c_size_t),
                ("PhysicalTotal", ctypes.c_size_t),
                ("PhysicalAvailable", ctypes.c_size_t),
                ("SystemCache", ctypes.c_size_t),
                ("KernelTotal", ctypes.c_size_t),
                ("KernelPaged", ctypes.c_size_t),
                ("KernelNonpaged", ctypes.c_size_t),
                ("PageSize", ctypes.c_size_t),
                ("HandleCount", ctypes.c_ulong),
                ("ProcessCount", ctypes.c_ulong),
                ("ThreadCount", ctypes.c_ulong),
            ]

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        get_performance_info = psapi.GetPerformanceInfo
        get_performance_info.argtypes = [
            ctypes.POINTER(PERFORMANCE_INFORMATION),
            ctypes.c_ulong,
        ]
        get_performance_info.restype = ctypes.c_int

        info = PERFORMANCE_INFORMATION()
        info.cb = ctypes.sizeof(info)
        if not get_performance_info(ctypes.byref(info), info.cb):
            error_code = ctypes.get_last_error()
            raise OSError(error_code, "GetPerformanceInfo failed")
        return (
            int(info.CommitTotal * info.PageSize),
            int(info.CommitLimit * info.PageSize),
        )

    def _get_pagefile_usage_via_cim(self) -> tuple[int, int]:
        """Read page-file allocation without relying on PDH performance counters."""

        if self.platform_name != "Windows":
            raise CollectorUnavailable("页面文件 CIM 数据仅在 Windows 上提供")

        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        if not powershell:
            raise CollectorUnavailable("找不到 PowerShell，无法读取页面文件备用数据")

        command = [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "Get-CimInstance -ClassName Win32_PageFileUsage | "
                "Select-Object AllocatedBaseSize,CurrentUsage | "
                "ConvertTo-Json -Compress"
            ),
        ]
        result = self._run_command(command)
        if result.returncode != 0:
            detail = (result.stderr or "").strip()
            raise CollectorUnavailable(detail or "Win32_PageFileUsage 查询失败")

        output = (result.stdout or "").strip()
        if not output:
            return 0, 0
        payload = json.loads(output)
        if payload is None:
            return 0, 0
        records = payload if isinstance(payload, list) else [payload]

        total_mib = 0
        used_mib = 0
        for record in records:
            if not isinstance(record, dict):
                continue
            total_mib += max(
                0,
                int(_clean_optional_number(record.get("AllocatedBaseSize"), int) or 0),
            )
            used_mib += max(
                0,
                int(_clean_optional_number(record.get("CurrentUsage"), int) or 0),
            )

        total = total_mib * 1024**2
        used = min(total, used_mib * 1024**2) if total > 0 else 0
        return total, used

    def _get_pagefile_usage_via_ntapi(self) -> tuple[int, int]:
        """Read aggregate page-file pages through the local Windows NT API."""

        if self.platform_name != "Windows":
            raise CollectorUnavailable("页面文件 NT API 数据仅在 Windows 上提供")

        class UNICODE_STRING(ctypes.Structure):
            _fields_ = [
                ("Length", ctypes.c_ushort),
                ("MaximumLength", ctypes.c_ushort),
                ("Buffer", ctypes.c_void_p),
            ]

        class SYSTEM_PAGEFILE_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("NextEntryOffset", ctypes.c_ulong),
                ("TotalSize", ctypes.c_ulong),
                ("TotalInUse", ctypes.c_ulong),
                ("PeakUsage", ctypes.c_ulong),
                ("PageFileName", UNICODE_STRING),
            ]

        class SYSTEM_INFO(ctypes.Structure):
            _fields_ = [
                ("wProcessorArchitecture", ctypes.c_ushort),
                ("wReserved", ctypes.c_ushort),
                ("dwPageSize", ctypes.c_ulong),
                ("lpMinimumApplicationAddress", ctypes.c_void_p),
                ("lpMaximumApplicationAddress", ctypes.c_void_p),
                ("dwActiveProcessorMask", ctypes.c_size_t),
                ("dwNumberOfProcessors", ctypes.c_ulong),
                ("dwProcessorType", ctypes.c_ulong),
                ("dwAllocationGranularity", ctypes.c_ulong),
                ("wProcessorLevel", ctypes.c_ushort),
                ("wProcessorRevision", ctypes.c_ushort),
            ]

        ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
        query = ntdll.NtQuerySystemInformation
        query.argtypes = [
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        query.restype = ctypes.c_long

        buffer_size = 64 * 1024
        buffer = ctypes.create_string_buffer(buffer_size)
        returned_length = ctypes.c_ulong()
        system_pagefile_information = 18
        status = query(
            system_pagefile_information,
            buffer,
            buffer_size,
            ctypes.byref(returned_length),
        )
        if status != 0:
            raise OSError(
                int(status) & 0xFFFFFFFF,
                "NtQuerySystemInformation(SystemPageFileInformation) failed",
            )

        total_pages = 0
        used_pages = 0
        offset = 0
        minimum_size = ctypes.sizeof(SYSTEM_PAGEFILE_INFORMATION)
        data_length = min(buffer_size, max(returned_length.value, minimum_size))
        while offset + minimum_size <= data_length:
            entry = SYSTEM_PAGEFILE_INFORMATION.from_buffer(buffer, offset)
            total_pages += int(entry.TotalSize)
            used_pages += int(entry.TotalInUse)
            next_offset = int(entry.NextEntryOffset)
            if next_offset == 0:
                break
            if next_offset < minimum_size or offset + next_offset >= data_length:
                raise ValueError("Windows 返回了无效的页面文件信息偏移")
            offset += next_offset

        system_info = SYSTEM_INFO()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_system_info = kernel32.GetSystemInfo
        get_system_info.argtypes = [ctypes.POINTER(SYSTEM_INFO)]
        get_system_info.restype = None
        get_system_info(ctypes.byref(system_info))
        page_size = int(system_info.dwPageSize)
        if page_size <= 0:
            raise ValueError("Windows 返回了无效的系统页大小")

        total = total_pages * page_size
        used = min(total, used_pages * page_size) if total > 0 else 0
        return total, used

    @staticmethod
    def _normalise_process_name(name: Any, pid: int) -> str:
        text = str(name or "").strip()
        return text or f"PID {pid}"

    def _collect_process_memory(
        self,
        psutil,
        should_stop: Callable[[], bool] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        working_set: list[dict[str, Any]] = []
        private_commit: list[dict[str, Any]] = []
        scanned = 0

        try:
            iterator = psutil.process_iter(
                ["pid", "name", "memory_info"],
                ad_value=None,
            )
        except TypeError:
            iterator = psutil.process_iter(["pid", "name", "memory_info"])

        for proc in iterator:
            if should_stop and should_stop():
                break
            try:
                info = getattr(proc, "info", None) or {}
                pid = int(info.get("pid") or getattr(proc, "pid", 0) or 0)
                name = self._normalise_process_name(info.get("name"), pid)
                memory_info = info.get("memory_info")
                if memory_info is None:
                    continue
                scanned += 1

                rss = int(getattr(memory_info, "rss", 0) or 0)
                if rss > 0:
                    working_set.append(
                        {"pid": pid, "name": name, "bytes": rss}
                    )

                private_bytes = getattr(memory_info, "private", None)
                if private_bytes is None and self.platform_name == "Windows":
                    private_bytes = getattr(memory_info, "vms", None)
                private_bytes = int(private_bytes or 0)
                if private_bytes > 0:
                    private_commit.append(
                        {"pid": pid, "name": name, "bytes": private_bytes}
                    )
            except (
                getattr(psutil, "NoSuchProcess", Exception),
                getattr(psutil, "AccessDenied", Exception),
                getattr(psutil, "ZombieProcess", Exception),
            ):
                continue
            except (AttributeError, TypeError, ValueError):
                continue

        working_set.sort(key=lambda item: item["bytes"], reverse=True)
        private_commit.sort(key=lambda item: item["bytes"], reverse=True)
        return working_set[:8], private_commit[:8], scanned

    def collect_memory(self, should_stop=None) -> CollectionResult:
        try:
            psutil = self._require_psutil()
        except CollectorUnavailable as exc:
            return CollectionResult(status="unavailable", message=str(exc))

        messages: list[str] = []
        status = "ok"
        memory = psutil.virtual_memory()
        total = int(memory.total)
        available = int(memory.available)
        used = max(0, total - available)

        commit_used = None
        commit_limit = None
        try:
            commit_used, commit_limit = self._get_system_commit()
        except Exception as exc:
            status = "partial"
            messages.append(f"提交内存不可用：{exc}")

        pagefile: dict[str, Any] = {
            "status": "unavailable",
            "total": None,
            "used": None,
            "free": None,
            "percent": None,
            "source": None,
            "message": "页面文件数据不可用",
        }
        if self._retry_allowed("pagefile"):
            pagefile_total = None
            pagefile_used = None
            source = None
            source_message = ""

            if self.platform_name == "Windows":
                try:
                    pagefile_total, pagefile_used = (
                        self._get_pagefile_usage_via_ntapi()
                    )
                    source = "windows-ntapi"
                except Exception:
                    pass

            if pagefile_total is None or pagefile_used is None:
                try:
                    swap = psutil.swap_memory()
                    pagefile_total = int(swap.total)
                    pagefile_used = int(swap.used)
                    pagefile_free = int(swap.free)
                    pagefile_percent = _bounded_percent(swap.percent)
                    source = "psutil"
                except Exception:
                    pagefile_free = None
                    pagefile_percent = None

            if (
                (pagefile_total is None or pagefile_used is None)
                and self.platform_name == "Windows"
            ):
                try:
                    pagefile_total, pagefile_used = (
                        self._get_pagefile_usage_via_cim()
                    )
                    source = "windows-cim"
                    source_message = "已切换到 Windows CIM 备用数据源"
                except Exception:
                    pass

            if pagefile_total is None or pagefile_used is None:
                self._record_failure("pagefile")
                pagefile["message"] = (
                    "Windows 页面文件数据源均不可用"
                    if self.platform_name == "Windows"
                    else "页面文件数据源不可用"
                )
                status = "partial"
                messages.append(pagefile["message"])
            elif pagefile_total > 0:
                pagefile = {
                    "status": "ok",
                    "total": pagefile_total,
                    "used": pagefile_used,
                    "free": (
                        pagefile_free
                        if source == "psutil" and pagefile_free is not None
                        else max(0, pagefile_total - pagefile_used)
                    ),
                    "percent": (
                        pagefile_percent
                        if source == "psutil" and pagefile_percent is not None
                        else _bounded_percent(
                            pagefile_used / pagefile_total * 100.0
                        )
                    ),
                    "source": source,
                    "message": source_message,
                }
                self._record_success("pagefile")
            else:
                pagefile["source"] = source
                pagefile["message"] = "系统未配置页面文件或总量为 0"
                self._record_success("pagefile")
        else:
            pagefile["message"] = "页面文件源暂时退避，稍后重试"
            status = "partial"

        working_set, private_commit, scanned = self._collect_process_memory(
            psutil,
            should_stop,
        )

        return CollectionResult(
            status=status,
            message="；".join(messages),
            data={
                "ram": {
                    "total": total,
                    "available": available,
                    "used": used,
                    "percent": _bounded_percent(memory.percent),
                },
                "commit": {
                    "used": commit_used,
                    "limit": commit_limit,
                    "percent": (
                        _bounded_percent(commit_used / commit_limit * 100.0)
                        if commit_used is not None and commit_limit
                        else None
                    ),
                },
                "pagefile": pagefile,
                "top_working_set": working_set,
                "top_private_commit": private_commit,
                "processes_scanned": scanned,
            },
        )

    def _get_video_controllers(self) -> list[dict[str, Any]]:
        if self._video_controllers is not None:
            return self._video_controllers
        self._video_controllers = []
        if self.platform_name != "Windows":
            return self._video_controllers

        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        if not powershell:
            return self._video_controllers
        command = [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "Get-CimInstance -ClassName Win32_VideoController | "
                "Select-Object Name,DriverVersion | ConvertTo-Json -Compress"
            ),
        ]
        try:
            result = self._run_command(command)
            if result.returncode != 0 or not (result.stdout or "").strip():
                return self._video_controllers
            payload = json.loads(result.stdout)
            values = payload if isinstance(payload, list) else [payload]
            for index, item in enumerate(values):
                name = str(item.get("Name") or "").strip()
                if name:
                    self._video_controllers.append(
                        {
                            "index": index,
                            "uuid": None,
                            "name": name,
                            "driver_version": item.get("DriverVersion"),
                            "temperature_c": None,
                            "utilization_percent": None,
                            "memory_total_mib": None,
                            "memory_used_mib": None,
                            "memory_percent": None,
                            "source": "wmi",
                        }
                    )
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass
        return self._video_controllers

    def collect_gpu(self, should_stop=None) -> CollectionResult:
        if not self._retry_allowed("nvidia-smi"):
            adapters = self._get_video_controllers()
            return CollectionResult(
                data={"gpus": adapters},
                status="partial" if adapters else "unavailable",
                message="NVIDIA 数据源暂时退避，显示基础显卡信息",
            )

        executable = shutil.which("nvidia-smi") or "nvidia-smi"
        command = [
            executable,
            (
                "--query-gpu=index,uuid,temperature.gpu,utilization.gpu,"
                "memory.total,memory.used,name"
            ),
            "--format=csv,noheader,nounits",
        ]
        try:
            result = self._run_command(command, timeout=3.0)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()
                raise CollectorUnavailable(detail or "nvidia-smi 返回非零状态")
            gpus = parse_nvidia_smi_csv(result.stdout)
            if not gpus:
                raise CollectorUnavailable("nvidia-smi 未返回 GPU")
            self._record_success("nvidia-smi")
            return CollectionResult(data={"gpus": gpus})
        except (
            OSError,
            subprocess.SubprocessError,
            CollectorUnavailable,
            ValueError,
        ) as exc:
            self._record_failure("nvidia-smi")
            adapters = self._get_video_controllers()
            return CollectionResult(
                data={"gpus": adapters},
                status="partial" if adapters else "unavailable",
                message=f"NVIDIA 实时指标不可用：{exc}",
            )

    def collect_disk(self, should_stop=None) -> CollectionResult:
        try:
            psutil = self._require_psutil()
        except CollectorUnavailable as exc:
            return CollectionResult(status="unavailable", message=str(exc))

        disks: list[dict[str, Any]] = []
        errors: list[str] = []
        partitions = psutil.disk_partitions(all=False)
        for part in partitions:
            if should_stop and should_stop():
                break
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception as exc:
                errors.append(f"{part.mountpoint}: {exc}")
                continue
            disks.append(
                {
                    "mountpoint": part.mountpoint,
                    "device": part.device or part.mountpoint,
                    "fstype": part.fstype or "未知",
                    "opts": part.opts or "",
                    "total": int(usage.total),
                    "used": int(usage.used),
                    "free": int(usage.free),
                    "percent": _bounded_percent(usage.percent),
                }
            )

        if not disks:
            return CollectionResult(
                data={"disks": []},
                status="unavailable",
                message="没有可访问的磁盘分区",
            )
        return CollectionResult(
            data={"disks": disks},
            status="partial" if errors else "ok",
            message=(f"{len(errors)} 个分区暂不可访问" if errors else ""),
        )

    def collect_network(self, should_stop=None) -> CollectionResult:
        try:
            psutil = self._require_psutil()
        except CollectorUnavailable as exc:
            return CollectionResult(status="unavailable", message=str(exc))

        try:
            current = psutil.net_io_counters(nowrap=True)
        except TypeError:
            current = psutil.net_io_counters()
        now = self.monotonic()
        if current is None:
            return CollectionResult(
                status="unavailable",
                message="网络计数器不可用",
            )

        interfaces: list[dict[str, Any]] = []
        try:
            for name, stats in psutil.net_if_stats().items():
                interfaces.append(
                    {
                        "name": name,
                        "is_up": bool(stats.isup),
                        "speed_mbps": int(stats.speed or 0),
                    }
                )
        except Exception:
            pass

        sent_speed = None
        recv_speed = None
        status = "warming"
        message = "正在建立网络采样基线"
        if self._last_net_io is not None and self._last_net_time is not None:
            elapsed = now - self._last_net_time
            if 0.1 <= elapsed <= 8.0:
                sent_speed = calculate_counter_rate(
                    int(current.bytes_sent),
                    int(self._last_net_io.bytes_sent),
                    elapsed,
                )
                recv_speed = calculate_counter_rate(
                    int(current.bytes_recv),
                    int(self._last_net_io.bytes_recv),
                    elapsed,
                )
                if sent_speed is None or recv_speed is None:
                    message = "网络计数器已重置，正在重新建立基线"
                else:
                    status = "ok"
                    message = ""
            else:
                message = "采样间隔变化，正在重新建立网络基线"

        self._last_net_io = current
        self._last_net_time = now
        return CollectionResult(
            status=status,
            message=message,
            data={
                "upload_bytes_per_sec": sent_speed,
                "download_bytes_per_sec": recv_speed,
                "total_sent": int(current.bytes_sent),
                "total_received": int(current.bytes_recv),
                "interfaces": interfaces,
            },
        )
