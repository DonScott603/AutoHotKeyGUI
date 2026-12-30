"""Delays inside an expansion -- {AHK_DELAY:1500} waits 1.5 seconds.

Every key press is followed by a fixed 100 ms pause, which is too short when
the key opens a window: the text that follows is typed before the window can
take it. A delay lets the expansion say how long to wait.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

# Run Qt without a real display so the GUI tests work headlessly (e.g. in CI).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPlainTextEdit

import app as app_module
from ahk_manager import (
    Expansion,
    ExpansionStore,
    TemplateDef,
    collect_placeholder_summary,
    generate_ahk,
    import_ahk,
    normalize_delay,
    parse_replacement_template,
    placeholder_problems,
    render_ahk,
)
from app import DelayDialog, ExpansionApp
from qt_cleanup import destroy_all_windows

# A single QApplication must exist for the lifetime of the process.
_qt_app = QApplication.instance() or QApplication([])

_REQUESTED = "{AHK_KEY:^+n}{AHK_DELAY:1500}Sample Name{AHK_KEY:Enter}"


def _store(*expansions: Expansion) -> ExpansionStore:
    return ExpansionStore(sections=["Common"], expansions=list(expansions))


def _block(replacement: str) -> str:
    output = render_ahk(_store(Expansion("Common", ";wait", replacement)))
    return output.split(":;wait::\n", 1)[1].split("\n}\n", 1)[0]


class NotationTests(unittest.TestCase):
    def test_the_range_is_accepted_and_normalised(self) -> None:
        for value, expected in (("1", "1"), (" 500 ", "500"), ("0500", "500"), ("30000", "30000")):
            with self.subTest(value=value):
                self.assertEqual(normalize_delay(value), expected)

    def test_anything_else_is_refused(self) -> None:
        # The value becomes code, so a looser parse could break every
        # expansion. The last two are digits to str.isdigit and a number too
        # long for int().
        for value in ("", "0", "-1", "1.5", "1s", "abc", "30001", "5)", "٥", "9" * 5000):
            with self.subTest(value=value[:10]), self.assertRaisesRegex(ValueError, "AHK_DELAY"):
                normalize_delay(value)

    def test_a_bad_delay_is_a_problem_before_generation(self) -> None:
        store = _store(Expansion("Common", ";bad", "a{AHK_DELAY:soon}b"))

        self.assertEqual(len(placeholder_problems(store)), 1)
        with self.assertRaisesRegex(ValueError, "AHK_DELAY"):
            render_ahk(store)


class GenerationTests(unittest.TestCase):
    def test_text_before_the_delay_is_sent_before_the_wait(self) -> None:
        block = _block("before{AHK_DELAY:500}after")

        before = block.index('"before"')
        send = block.index("SendText(__tem_result)")
        wait = block.index("Sleep(500)")
        after = block.index('"after"')
        self.assertEqual(sorted((before, send, wait, after)), [before, send, wait, after])

    def test_a_delay_after_a_final_key_does_not_replay_the_ending_character(self) -> None:
        # The key moved the caret; waiting does not move it back.
        self.assertNotIn("A_EndChar", _block("Value{AHK_KEY:Tab}{AHK_DELAY:500}"))

    def test_a_delay_after_text_still_replays_the_ending_character(self) -> None:
        self.assertIn("A_EndChar", _block("Value{AHK_DELAY:500}"))

    def test_a_delay_in_a_template_is_generated(self) -> None:
        store = _store(Expansion("Common", ";tpl", "{TPL:Slow}"))
        store.templates.append(TemplateDef("Slow", body="a{AHK_DELAY:700}b"))

        self.assertIn("    Sleep(700)", render_ahk(store))

    def test_the_form_preview_shows_the_wait(self) -> None:
        self.assertIn('"[wait 1.5 s]"', _block("{AHK_INPUT:n|Name|Name|}{AHK_DELAY:1500}!"))

    def test_the_summary_lists_every_wait(self) -> None:
        summary = collect_placeholder_summary(
            parse_replacement_template("a{AHK_DELAY:1500}b{AHK_DELAY:1500}c")
        )

        self.assertIn("Delays: 1.5 s, 1.5 s", summary)


class RoundTripTests(unittest.TestCase):
    def _round_trip(self, replacement: str, keep_markers: bool) -> str:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "generated.ahk"
            generate_ahk(_store(Expansion("Common", ";wait", replacement)), path, backup=False)
            if not keep_markers:
                lines = path.read_text(encoding="utf-8-sig").splitlines()
                path.write_text(
                    "\n".join(line for line in lines if "@tem" not in line), encoding="utf-8"
                )
            imported = import_ahk(path)
        self.assertEqual(len(imported.expansions), 1)
        return imported.expansions[0].replacement

    def test_delays_round_trip_with_and_without_markers(self) -> None:
        # Without markers the block is read back, where a key's own pause must
        # not become a delay, nor a delay of the same length be taken for it.
        for replacement in (
            _REQUESTED,
            "{AHK_KEY:Tab}{AHK_DELAY:100}x",
            "a{AHK_DELAY:500}{AHK_DELAY:500}b",
        ):
            for keep_markers in (True, False):
                with self.subTest(replacement=replacement, keep_markers=keep_markers):
                    self.assertEqual(self._round_trip(replacement, keep_markers), replacement)


class DialogTests(unittest.TestCase):
    def setUp(self) -> None:
        destroy_all_windows()

    def test_seconds_become_milliseconds(self) -> None:
        dialog = DelayDialog(None)
        # Every tenth in the range: a truncated float would lose a millisecond
        # on some of them and not others.
        for tenths in range(1, 301):
            dialog.seconds_spin.setValue(tenths / 10)
            dialog.accept()
            self.assertEqual(dialog.choice, f"{{AHK_DELAY:{tenths * 100}}}")

    def test_the_default_is_half_a_second(self) -> None:
        dialog = DelayDialog(None)
        dialog.accept()
        self.assertEqual(dialog.choice, "{AHK_DELAY:500}")

    def test_the_dialog_cannot_exceed_what_generation_accepts(self) -> None:
        dialog = DelayDialog(None)
        dialog.seconds_spin.setValue(999)
        dialog.accept()
        self.assertEqual(dialog.choice, "{AHK_DELAY:30000}")

    def test_the_button_inserts_at_the_cursor_and_cancel_inserts_nothing(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with mock.patch.multiple(
                app_module,
                JSON_PATH=root / "expansions.json",
                SETTINGS_PATH=root / "settings.json",
                UI_PREFS_PATH=root / "ui_prefs.json",
                AHK_PATH=root / "text_expansions.ahk",
                DEFAULT_BACKUP_DIR=root / "backups",
            ):
                app = ExpansionApp()
                try:
                    target: QPlainTextEdit = app.replacement_text
                    target.setPlainText("ab")
                    cursor = target.textCursor()
                    cursor.setPosition(1)
                    target.setTextCursor(cursor)

                    with mock.patch.object(DelayDialog, "exec", lambda dialog: 0):
                        app.insert_delay(target)
                    self.assertEqual(target.toPlainText(), "ab")

                    def confirm(dialog: DelayDialog) -> int:
                        dialog.accept()
                        return 1

                    with mock.patch.object(DelayDialog, "exec", confirm):
                        app.insert_delay(target)
                    self.assertEqual(target.toPlainText(), "a{AHK_DELAY:500}b")
                finally:
                    app.close()


if __name__ == "__main__":
    unittest.main()
