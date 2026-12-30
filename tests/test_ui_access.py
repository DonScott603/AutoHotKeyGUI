"""Running the script with UI access, for windows ordinary programs cannot reach.

Windows Voice Access takes the focus as it opens and runs with more privilege
than a script, so an expansion's key presses never arrived. AutoHotkey's UI
Access build gets through, but cannot be started, listed or stopped by the
calls that work on an ordinary script.
"""

import json
import os
import subprocess
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

# Run Qt without a real display so the GUI tests work headlessly (e.g. in CI).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import app as app_module
import ui_access
from ahk_manager import AppSettings
from app import ExpansionApp
from qt_cleanup import destroy_all_windows

# A single QApplication must exist for the lifetime of the process.
_qt_app = QApplication.instance() or QApplication([])

_UIA_EXE = ui_access.find_executable(None)


class SettingTests(unittest.TestCase):
    def _load(self, data: dict[str, object]) -> AppSettings:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return AppSettings.load(path, Path("default.ahk"))

    def test_settings_from_before_it_existed_leave_it_off(self) -> None:
        self.assertFalse(self._load({"generated_ahk_path": "a.ahk"}).run_with_ui_access)

    def test_it_round_trips(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "settings.json"
            AppSettings("a.ahk", "", True).save(path)
            self.assertTrue(AppSettings.load(path, Path("default.ahk")).run_with_ui_access)

    def test_a_value_that_is_not_true_or_false_is_refused(self) -> None:
        # bool("false") is True, which would grant the privilege.
        with self.assertRaisesRegex(ValueError, "run_with_ui_access"):
            self._load({"run_with_ui_access": "false"})


class TitleTests(unittest.TestCase):
    def test_the_path_is_read_from_the_window_title(self) -> None:
        self.assertEqual(
            ui_access.script_path_from_title(r"C:\3 - My Scripts\a.ahk - AutoHotkey v2.0.26"),
            r"C:\3 - My Scripts\a.ahk",
        )

    def test_another_title_gives_no_path(self) -> None:
        self.assertIsNone(ui_access.script_path_from_title("My macros"))


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        destroy_all_windows()
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        root = Path(self._temp.name)
        patcher = mock.patch.multiple(
            app_module,
            JSON_PATH=root / "expansions.json",
            SETTINGS_PATH=root / "settings.json",
            UI_PREFS_PATH=root / "ui_prefs.json",
            AHK_PATH=root / "text_expansions.ahk",
            DEFAULT_BACKUP_DIR=root / "backups",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = root
        self.app = ExpansionApp()
        self.addCleanup(self.app.close)
        self.script = self.app.current_ahk_path()
        self.script.write_text("", encoding="utf-8")

    def _saved(self) -> bool:
        return json.loads((self.root / "settings.json").read_text())["run_with_ui_access"]

    def test_ticking_the_box_saves_the_setting(self) -> None:
        self.assertFalse(self.app.ui_access_check.isChecked())
        self.app.ui_access_check.setChecked(True)
        self.assertTrue(self._saved())
        self.app.ui_access_check.setChecked(False)
        self.assertFalse(self._saved())

    def test_the_setting_chooses_how_the_script_is_started(self) -> None:
        exe = Path("AutoHotkey64_UIA.exe")
        with (
            mock.patch.object(ui_access, "find_executable", return_value=exe),
            mock.patch.object(ui_access, "launch") as launch,
            mock.patch.object(ExpansionApp, "_find_autohotkey", return_value=Path("a.exe")),
            mock.patch.object(app_module.subprocess, "Popen") as popen,
        ):
            self.app._launch_ahk()
            popen.assert_called_once()
            launch.assert_not_called()

            self.app.ui_access_check.setChecked(True)
            self.app._launch_ahk()
            launch.assert_called_once_with(exe, str(self.script))
            popen.assert_called_once()

    def test_a_missing_ui_access_version_stops_nothing(self) -> None:
        self.app.ui_access_check.setChecked(True)
        with (
            mock.patch.object(ui_access, "find_executable", return_value=None),
            mock.patch.object(ExpansionApp, "_terminate_matching_ahk_processes") as stop,
            mock.patch.object(app_module, "show_error") as show_error,
        ):
            self.app.generate_and_run_ahk()

        stop.assert_not_called()
        self.assertIn("UI Access version", show_error.call_args.args[2])

    def test_a_script_with_no_command_line_is_recognised_as_ours(self) -> None:
        query = mock.Mock(
            stdout='{"ProcessId":7,"Name":"AutoHotkey64_UIA.exe","CommandLine":null}'
        )
        with (
            mock.patch.object(app_module.subprocess, "run", return_value=query),
            mock.patch.object(
                ui_access, "script_paths_by_pid", return_value={7: str(self.script)}
            ),
        ):
            scripts = self.app._classified_running_scripts()

        self.assertEqual([(item.pid, item.owned) for item in scripts], [(7, True)])

    def test_the_helper_is_used_only_when_taskkill_fails(self) -> None:
        denied = subprocess.CalledProcessError(1, "taskkill")
        with (
            mock.patch.object(ui_access, "find_executable", return_value=Path("u.exe")),
            mock.patch.object(ui_access, "stop", side_effect=[True, False]) as stop,
            mock.patch.object(app_module.subprocess, "run") as run,
        ):
            self.app._stop_process(7)
            stop.assert_not_called()

            run.side_effect = denied
            self.assertEqual(self.app._stop_process(7), 1)
            with self.assertRaisesRegex(ValueError, "Could not stop"):
                self.app._stop_process(7)

    def test_run_without_ui_access_first_stops_our_ui_access_script(self) -> None:
        ours = app_module.RunningScript(7, "AutoHotkey64_UIA.exe", [str(self.script)], True)
        plain = app_module.RunningScript(8, "AutoHotkey64.exe", [str(self.script)], True)
        theirs = app_module.RunningScript(9, "AutoHotkey64_UIA.exe", ["x.ahk"], False)
        with (
            mock.patch.object(
                ui_access, "script_paths_by_pid", return_value={7: str(self.script)}
            ),
            mock.patch.object(
                ExpansionApp, "_classified_running_scripts", return_value=[ours, plain, theirs]
            ),
            mock.patch.object(ExpansionApp, "_stop_process") as stop,
            mock.patch.object(ExpansionApp, "_launch_ahk"),
        ):
            self.app.run_ahk()

        stop.assert_called_once_with(7)


@unittest.skipUnless(_UIA_EXE, "AutoHotkey v2 with UI access is not installed")
class RealProcessTests(unittest.TestCase):
    """Against Windows itself: which calls are refused is not ours to mock."""

    def setUp(self) -> None:
        assert _UIA_EXE is not None
        self.exe = _UIA_EXE
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.script = Path(self._temp.name).resolve() / "does nothing.ahk"
        self.script.write_text(
            "#Requires AutoHotkey v2.0\n#SingleInstance Force\nPersistent\n", encoding="utf-8"
        )

    def _start(self) -> ui_access.UiAccessProcess:
        process = ui_access.launch(self.exe, str(self.script))
        # Before the folder cleanup, and harmless once the process has ended.
        self.addCleanup(process.terminate)
        deadline = time.monotonic() + 10
        while process.pid not in ui_access.script_paths_by_pid():
            self.assertLess(time.monotonic(), deadline, "the script never appeared")
            time.sleep(0.05)
        return process

    def test_a_script_is_started_recognised_and_ended_by_its_handle(self) -> None:
        process = self._start()

        self.assertIsNone(process.poll())
        self.assertEqual(
            os.path.normcase(ui_access.script_paths_by_pid()[process.pid]),
            os.path.normcase(str(self.script)),
        )
        process.terminate()
        process.wait(timeout=5)
        self.assertIsNotNone(process.poll())

    def test_a_script_is_stopped_without_its_handle(self) -> None:
        process = self._start()

        self.assertTrue(ui_access.stop(process.pid, self.exe))
        self.assertIsNotNone(process.poll())

    def test_the_helper_refuses_any_other_program(self) -> None:
        self.assertFalse(ui_access.stop(os.getpid(), self.exe))


if __name__ == "__main__":
    unittest.main()
