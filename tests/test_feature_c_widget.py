from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication

    from modules.feature_c import FeatureCWidget, _format_bytes, get_feature
    from modules.system_monitor.models import CollectionResult, MonitorSnapshot
except ImportError:
    QApplication = None


class FakeCollector:
    def collect(self, page, should_stop=None):
        data = {
            "cpu": {
                "name": "Test CPU",
                "usage_percent": 25.0,
                "per_cpu_percent": [20.0, 30.0],
                "frequency_mhz": 3200.0,
                "logical_count": 2,
                "physical_count": 1,
            },
            "memory": {
                "ram": {
                    "total": 16 * 1024**3,
                    "used": 8 * 1024**3,
                    "available": 8 * 1024**3,
                    "percent": 50.0,
                },
                "commit": {
                    "used": 10 * 1024**3,
                    "limit": 20 * 1024**3,
                    "percent": 50.0,
                },
                "pagefile": {
                    "status": "unavailable",
                    "percent": None,
                    "message": "not available",
                },
                "top_working_set": [],
                "top_private_commit": [],
            },
            "gpu": {
                "gpus": [
                    {
                        "index": 0,
                        "uuid": "GPU-a",
                        "name": "GPU A",
                        "temperature_c": 50.0,
                        "utilization_percent": 20.0,
                        "memory_total_mib": 8192.0,
                        "memory_used_mib": 2048.0,
                        "memory_percent": 25.0,
                        "source": "nvidia-smi",
                    }
                ]
            },
            "disk": {"disks": []},
            "network": {
                "upload_bytes_per_sec": None,
                "download_bytes_per_sec": None,
                "total_sent": 100,
                "total_received": 200,
                "interfaces": [],
            },
        }[page]
        return CollectionResult(data=data)


class SlowCollector(FakeCollector):
    def collect(self, page, should_stop=None):
        time.sleep(0.2)
        return super().collect(page, should_stop=should_stop)


class InterruptibleCollector(FakeCollector):
    def __init__(self):
        self.started = threading.Event()

    def collect(self, page, should_stop=None):
        self.started.set()
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if should_stop and should_stop():
                break
            time.sleep(0.01)
        return super().collect(page, should_stop=should_stop)


@unittest.skipIf(QApplication is None, "PyQt6 is not available")
class FeatureCWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = FeatureCWidget(collector=FakeCollector())

    def tearDown(self):
        self.widget.shutdown()
        self.widget.deleteLater()
        self.app.processEvents()

    def test_registration_shape_is_discoverable(self):
        info = get_feature()
        self.assertEqual(info["name"], "系统监控")
        self.assertEqual(info["category"], "系统管理")
        self.assertIs(info["widget"], FeatureCWidget)

    def test_one_timer_is_reused_across_all_pages(self):
        timer = self.widget.timer
        timer_children_before = self.widget.findChildren(QTimer)

        for page in ("cpu", "memory", "gpu", "disk", "network", "cpu"):
            self.widget._show_page(page)
            self.assertIs(self.widget.timer, timer)

        timer_children_after = self.widget.findChildren(QTimer)
        self.assertEqual(len(timer_children_after), len(timer_children_before))
        self.assertEqual(timer_children_after.count(timer), 1)

    def test_stale_snapshot_is_not_applied_after_page_switch(self):
        self.widget._show_page("cpu")
        old_generation = self.widget._generation
        self.widget._show_page("network")
        stale = MonitorSnapshot(
            page="cpu",
            generation=old_generation,
            data={
                "name": "Stale CPU",
                "usage_percent": 99.0,
                "per_cpu_percent": [],
                "frequency_mhz": None,
                "logical_count": 0,
                "physical_count": 0,
            },
        )

        self.widget._handle_snapshot(stale)

        self.assertEqual(self.widget.cpu_name_label.text(), "正在读取处理器型号…")
        self.assertEqual(self.widget.current_page, "network")

    def test_gpu_page_builds_one_card_per_gpu(self):
        self.widget._show_page("gpu")
        self.widget._apply_gpu(
            {
                "gpus": [
                    {
                        "index": 0,
                        "uuid": "GPU-a",
                        "name": "GPU A",
                        "utilization_percent": 20,
                        "temperature_c": 50,
                        "memory_total_mib": 8192,
                        "memory_used_mib": 2048,
                        "memory_percent": 25,
                        "source": "nvidia-smi",
                    },
                    {
                        "index": 1,
                        "uuid": "GPU-b",
                        "name": "GPU B",
                        "utilization_percent": None,
                        "temperature_c": None,
                        "memory_total_mib": None,
                        "memory_used_mib": None,
                        "memory_percent": None,
                        "source": "wmi",
                    },
                ]
            }
        )

        self.assertEqual(len(self.widget.gpu_cards), 2)
        self.assertEqual(
            self.widget.gpu_cards["GPU-b"]["usage_label"].text(),
            "N/A",
        )

    def test_shutdown_stops_worker_thread(self):
        self.assertTrue(self.widget.worker_thread.isRunning())
        self.widget.shutdown()
        self.assertFalse(self.widget.worker_thread.isRunning())
        self.assertIsNone(self.widget.worker)

    def test_close_interrupts_an_in_flight_collection_before_deletion(self):
        collector = InterruptibleCollector()
        widget = FeatureCWidget(collector=collector)
        widget.show()
        deadline = time.monotonic() + 2.0
        while not collector.started.is_set() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)

        started = time.monotonic()
        self.assertTrue(widget.can_close())
        elapsed = time.monotonic() - started

        self.assertTrue(collector.started.is_set())
        self.assertLess(elapsed, 1.0)
        self.assertFalse(widget.worker_thread.isRunning())
        widget.deleteLater()
        self.app.processEvents()

    def test_slow_collection_does_not_block_gui_event_loop(self):
        widget = FeatureCWidget(collector=SlowCollector())
        heartbeat = {"count": 0}
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(
            lambda: heartbeat.__setitem__("count", heartbeat["count"] + 1)
        )
        loop = QEventLoop()

        def finish(snapshot):
            if snapshot.page == "cpu":
                loop.quit()

        widget.worker.result_ready.connect(finish)
        timer.start()
        widget.show()
        QTimer.singleShot(2000, loop.quit)
        loop.exec()
        timer.stop()
        self.app.processEvents()

        self.assertGreaterEqual(heartbeat["count"], 5)
        self.assertEqual(widget.cpu_name_label.text(), "Test CPU")
        widget.shutdown()
        widget.deleteLater()

    def test_binary_units_are_labelled_as_iec_units(self):
        self.assertEqual(_format_bytes(1024), "1.0 KiB")
        self.assertEqual(_format_bytes(1024**2, per_second=True), "1.0 MiB/s")


if __name__ == "__main__":
    unittest.main()
