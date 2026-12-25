from __future__ import annotations

import json
import importlib
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Some existing lightweight-GUI tests leave PyQt/config stubs in sys.modules.
# Remove only incomplete stubs so this integration test remains order-independent.
loaded_qtcore = sys.modules.get("PyQt6.QtCore")
if loaded_qtcore is not None and not hasattr(loaded_qtcore, "QFileInfo"):
    for module_name in list(sys.modules):
        if module_name == "PyQt6" or module_name.startswith("PyQt6."):
            sys.modules.pop(module_name, None)
    importlib.invalidate_caches()

loaded_config = sys.modules.get("modules.config_manager")
if loaded_config is not None and not hasattr(loaded_config, "LAUNCHER_CONFIG_FILE"):
    sys.modules.pop("modules.config_manager", None)

from PyQt6.QtCore import QByteArray, QBuffer, QIODevice
from PyQt6.QtGui import QImage

from modules import feature_start
from modules.metadata import favicon_provider


def _png_bytes() -> bytes:
    image = QImage(32, 32, QImage.Format.Format_ARGB32)
    image.fill(0xFF336699)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    return bytes(data)


class _FakeResponse:
    def __init__(self, body: bytes, url: str, content_type: str):
        self.body = body
        self.url = url
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=16 * 1024):
        for offset in range(0, len(self.body), chunk_size):
            yield self.body[offset:offset + chunk_size]


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.max_redirects = None
        self.closed = False

    def get(self, *_args, **_kwargs):
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class FeatureStartPureTests(unittest.TestCase):
    def test_legacy_list_migrates_to_version_two(self):
        config, skipped, migrated = feature_start.validate_launcher_config(
            [{"name": "App", "path": r"C:\Tools\App.exe"}]
        )

        self.assertTrue(migrated)
        self.assertEqual(skipped, 0)
        self.assertEqual(config["version"], 2)
        self.assertEqual(config["apps"][0]["name"], "App")
        self.assertEqual(config["bookmarks"], feature_start.DEFAULT_BOOKMARKS)

    def test_invalid_and_duplicate_entries_are_skipped(self):
        config, skipped, _migrated = feature_start.validate_launcher_config({
            "version": 2,
            "apps": [
                {"name": "A", "path": r"C:\Tools\App.exe"},
                {"name": "duplicate", "path": r"c:\tools\APP.exe"},
                "bad",
            ],
            "folders": [{"name": "", "path": "x"}],
            "bookmarks": [
                {"name": "Site", "url": "https://EXAMPLE.com"},
                {"name": "duplicate", "url": "https://example.com"},
                {"name": "credentials", "url": "https://user:pass@example.com"},
            ],
        })

        self.assertGreaterEqual(skipped, 4)
        self.assertEqual(len(config["apps"]), 1)
        self.assertEqual(len(config["folders"]), 0)
        self.assertEqual(len(config["bookmarks"]), 1)

    def test_atomic_save_failure_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "launcher.json")
            Path(target).write_text('{"old": true}', encoding="utf-8")

            with mock.patch.object(feature_start.os, "replace", side_effect=OSError("blocked")):
                with self.assertRaises(OSError):
                    feature_start.atomic_write_json(target, {"new": True})

            self.assertEqual(Path(target).read_text(encoding="utf-8"), '{"old": true}')
            self.assertEqual(list(Path(tmpdir).glob(".launcher-*.json")), [])

    def test_load_data_migrates_legacy_file_and_keeps_backup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy = os.path.join(tmpdir, "legacy.json")
            current = os.path.join(tmpdir, "config", "launcher.json")
            Path(legacy).write_text(
                json.dumps([{"name": "Legacy", "path": r"C:\Legacy.exe"}]),
                encoding="utf-8",
            )
            owner = types.SimpleNamespace(
                config_file=current,
                legacy_config_file=legacy,
                apps=[],
                folders=[],
                _initial_status_message="",
            )

            feature_start.FeatureStartWidget.load_data(owner)

            saved = json.loads(Path(current).read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 2)
            self.assertEqual(saved["apps"][0]["name"], "Legacy")
            self.assertTrue(os.path.exists(legacy + ".migrated.bak"))

    def test_windows_path_key_deduplicates_case_and_slashes(self):
        first = feature_start.local_path_key(r"C:\Tools\App.exe")
        second = feature_start.local_path_key(r"c:/tools/APP.exe")
        self.assertEqual(first, second)

    def test_exe_launch_spec_never_uses_shell(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executable = os.path.join(tmpdir, "tool.exe")
            Path(executable).touch()
            spec = feature_start.build_launch_spec(executable)

        self.assertEqual(spec["kind"], "process")
        self.assertFalse(spec["shell"])
        self.assertEqual(spec["args"], [os.path.abspath(executable)])

    def test_batch_launch_spec_preserves_startfile_semantics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            batch = os.path.join(tmpdir, "start.cmd")
            Path(batch).write_text("@echo off", encoding="utf-8")
            spec = feature_start.build_launch_spec(batch)

        self.assertEqual(spec["kind"], "startfile")
        self.assertEqual(spec["cwd"], os.path.dirname(os.path.abspath(batch)))

    def test_vbs_launch_spec_preserves_startfile_semantics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            script = os.path.join(tmpdir, "run.vbs")
            Path(script).write_text("", encoding="utf-8")
            spec = feature_start.build_launch_spec(script)

        self.assertEqual(spec["kind"], "startfile")
        self.assertEqual(spec["cwd"], os.path.dirname(os.path.abspath(script)))

    def test_ps1_launch_spec_runs_via_powershell(self):
        powershell = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        with tempfile.TemporaryDirectory() as tmpdir:
            script = os.path.join(tmpdir, "run.ps1")
            Path(script).write_text("Write-Host ok", encoding="utf-8")
            spec = feature_start.build_launch_spec(
                script, resolver=mock.Mock(return_value=powershell)
            )

        self.assertEqual(spec["kind"], "process")
        self.assertFalse(spec["shell"])
        self.assertEqual(
            spec["args"],
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                os.path.abspath(script),
            ],
        )

    def test_launch_app_calls_startfile_with_working_directory_for_batch(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            batch = os.path.join(tmpdir, "start.bat")
            Path(batch).write_text("@echo off", encoding="utf-8")
            owner = types.SimpleNamespace(
                _get_system_exe_path=lambda _name: None,
                update_status=lambda *_args, **_kwargs: None,
            )
            with mock.patch.object(feature_start.os, "startfile") as startfile:
                result = feature_start.FeatureStartWidget.launch_app(owner, batch)

        self.assertTrue(result)
        startfile.assert_called_once_with(
            os.path.abspath(batch),
            cwd=os.path.dirname(os.path.abspath(batch)),
        )

    def test_launch_app_calls_startfile_for_vbs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            script = os.path.join(tmpdir, "run.vbs")
            Path(script).write_text("", encoding="utf-8")
            owner = types.SimpleNamespace(
                _get_system_exe_path=lambda _name: None,
                update_status=lambda *_args, **_kwargs: None,
            )
            with mock.patch.object(feature_start.os, "startfile") as startfile:
                result = feature_start.FeatureStartWidget.launch_app(owner, script)

        self.assertTrue(result)
        startfile.assert_called_once_with(
            os.path.abspath(script),
            cwd=os.path.dirname(os.path.abspath(script)),
        )

    def test_open_app_folder_uses_launcher_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executable = os.path.join(tmpdir, "tool.exe")
            Path(executable).touch()
            owner = types.SimpleNamespace(
                _get_system_exe_path=lambda _name: None,
                update_status=lambda *_args, **_kwargs: None,
            )
            with mock.patch.object(
                feature_start.ShellGateway, "open_folder", return_value=True
            ) as open_folder:
                result = feature_start.FeatureStartWidget.open_app_folder(
                    owner, {"name": "Tool", "path": executable}
                )

        self.assertTrue(result)
        open_folder.assert_called_once_with(os.path.abspath(tmpdir))

    def test_launch_app_runs_ps1_via_powershell(self):
        powershell = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        with tempfile.TemporaryDirectory() as tmpdir:
            script = os.path.join(tmpdir, "run.ps1")
            Path(script).write_text("Write-Host ok", encoding="utf-8")
            owner = types.SimpleNamespace(
                _get_system_exe_path=lambda name: (
                    powershell if name == "powershell" else None
                ),
                update_status=lambda *_args, **_kwargs: None,
            )
            with mock.patch.object(feature_start.subprocess, "Popen") as popen:
                result = feature_start.FeatureStartWidget.launch_app(owner, script)

        self.assertTrue(result)
        self.assertFalse(popen.call_args.kwargs["shell"])
        self.assertEqual(
            popen.call_args.args[0],
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                os.path.abspath(script),
            ],
        )

    def test_dropped_script_is_added_to_apps(self):
        for suffix in (".vbs", ".ps1"):
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as tmpdir:
                    script = os.path.join(tmpdir, f"run{suffix}")
                    Path(script).write_text("", encoding="utf-8")
                    owner = types.SimpleNamespace(
                        apps=[],
                        folders=[],
                        save_data=lambda: True,
                        refresh_apps_list=lambda: None,
                        refresh_folder_list=lambda: None,
                        side_menu=mock.Mock(),
                    )
                    feature_start.FeatureStartWidget._process_dropped_path(owner, script)

                self.assertEqual(owner.apps, [{"name": "run", "path": script}])
                self.assertEqual(owner.folders, [])

    def test_add_new_app_dialog_filter_includes_script_suffixes(self):
        owner = types.SimpleNamespace(apps=[], save_data=lambda: False)
        with mock.patch.object(
            feature_start.QFileDialog,
            "getOpenFileName",
            return_value=("", ""),
        ) as dialog:
            feature_start.FeatureStartWidget.add_new_app(owner)
        filter_text = dialog.call_args.args[3]
        self.assertIn("*.vbs", filter_text)
        self.assertIn("*.ps1", filter_text)

    def test_launch_app_calls_popen_without_shell_for_exe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            executable = os.path.join(tmpdir, "tool.exe")
            Path(executable).touch()
            owner = types.SimpleNamespace(
                _get_system_exe_path=lambda _name: None,
                update_status=lambda *_args, **_kwargs: None,
            )
            with mock.patch.object(feature_start.subprocess, "Popen") as popen:
                result = feature_start.FeatureStartWidget.launch_app(owner, executable)

        self.assertTrue(result)
        self.assertFalse(popen.call_args.kwargs["shell"])

    def test_url_normalization_rejects_credentials(self):
        self.assertEqual(
            feature_start.normalize_bookmark_url("Example.com"),
            "https://example.com",
        )
        self.assertEqual(
            feature_start.normalize_bookmark_url("https://user:pass@example.com"),
            "",
        )

    def test_open_bookmark_reports_desktop_service_failure(self):
        item = mock.Mock()
        item.data.return_value = {"name": "Site", "url": "https://example.com"}
        owner = types.SimpleNamespace(update_status=mock.Mock())
        with (
            mock.patch.object(feature_start.QDesktopServices, "openUrl", return_value=False),
            mock.patch.object(feature_start.QMessageBox, "warning") as warning,
        ):
            result = feature_start.FeatureStartWidget.open_bookmark(owner, item)

        self.assertFalse(result)
        warning.assert_called_once()

    def test_finished_favicon_worker_does_not_restart_queue_while_hidden(self):
        thread = types.SimpleNamespace(
            _start_url="https://example.com",
            cancelled=True,
            deleteLater=mock.Mock(),
        )
        owner = types.SimpleNamespace(
            _favicon_threads=[thread],
            _active_favicon_urls={"https://example.com"},
            _pending_favicon_downloads=feature_start.deque(),
            _downloads_enabled=False,
            _closing=False,
            _get_favicon_cache_path=lambda _url: "missing.png",
            _start_pending_favicon_downloads=mock.Mock(),
        )

        feature_start.FeatureStartWidget._cleanup_favicon_thread(owner, thread)

        self.assertEqual(list(owner._pending_favicon_downloads), [])
        owner._start_pending_favicon_downloads.assert_not_called()
        thread.deleteLater.assert_called_once()


class FaviconProviderTests(unittest.TestCase):
    def test_html_icons_are_ranked_and_fallback_is_appended(self):
        html = """
        <base href="https://cdn.example.com/assets/">
        <link rel="icon" href="/small.png" sizes="16x16">
        <link rel="shortcut icon" href="large.png" sizes="64x64">
        """

        candidates = favicon_provider.discover_favicon_candidates(
            html, "https://example.com/path/page"
        )

        self.assertEqual(candidates[0], "https://cdn.example.com/assets/large.png")
        self.assertEqual(candidates[1], "https://cdn.example.com/small.png")
        self.assertEqual(candidates[-1], "https://example.com/favicon.ico")

    def test_credentials_and_non_http_urls_are_rejected(self):
        self.assertEqual(
            favicon_provider.discover_favicon_candidates("", "file:///tmp/a"),
            [],
        )
        self.assertEqual(
            favicon_provider.discover_favicon_candidates(
                "", "https://user:pass@example.com"
            ),
            [],
        )

    def test_favicon_download_validates_and_atomically_saves_png(self):
        html = b'<link rel="icon" href="/icon.png" sizes="32x32">'
        session = _FakeSession([
            _FakeResponse(html, "https://example.com/", "text/html; charset=utf-8"),
            _FakeResponse(_png_bytes(), "https://example.com/icon.png", "image/png"),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "favicon.png")
            with mock.patch("requests.Session", return_value=session):
                source = favicon_provider.fetch_favicon_png(
                    "https://example.com/page", target
                )

            self.assertEqual(source, "https://example.com/icon.png")
            self.assertFalse(QImage(target).isNull())
            self.assertTrue(session.closed)

    def test_oversized_response_is_rejected(self):
        response = _FakeResponse(
            b"x" * 20,
            "https://example.com/icon.png",
            "image/png",
        )
        response.headers["Content-Length"] = "20"

        with self.assertRaises(ValueError):
            favicon_provider._read_limited(response, 10, lambda: False)

    def test_bad_image_does_not_create_cache_file(self):
        session = _FakeSession([
            _FakeResponse(b"", "https://example.com/", "text/html"),
            _FakeResponse(b"not an image", "https://example.com/favicon.ico", "image/png"),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "favicon.png")
            with mock.patch("requests.Session", return_value=session):
                with self.assertRaises(ValueError):
                    favicon_provider.fetch_favicon_png("https://example.com", target)
            self.assertFalse(os.path.exists(target))

    def test_cache_ttl(self):
        with tempfile.NamedTemporaryFile() as cache:
            now = time.time()
            os.utime(cache.name, (now - 10, now - 10))
            self.assertTrue(
                favicon_provider.favicon_cache_is_fresh(
                    cache.name, now=now, ttl_seconds=20
                )
            )
            self.assertFalse(
                favicon_provider.favicon_cache_is_fresh(
                    cache.name, now=now, ttl_seconds=5
                )
            )

    def test_downloader_marks_interruption_as_cancelled(self):
        worker = feature_start.FaviconDownloader(
            "https://example.com", os.devnull
        )
        with mock.patch.object(
            feature_start, "fetch_favicon_png", side_effect=InterruptedError
        ):
            worker.run()
        self.assertTrue(worker.cancelled)
        self.assertFalse(worker.succeeded)


if __name__ == "__main__":
    unittest.main()
