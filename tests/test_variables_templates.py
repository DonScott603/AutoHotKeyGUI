import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

# Run Qt without a real display so the GUI tests work headlessly (e.g. in CI).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from ahk_manager import (
    Expansion,
    ExpansionStore,
    TemplateDef,
    VariableDef,
    render_ahk,
    validate_templates,
    validate_variable,
    validate_variables,
)
import app as app_module
from app import ExpansionApp
from qt_cleanup import destroy_all_windows


# A single QApplication must exist for the lifetime of the process.
_qt_app = QApplication.instance() or QApplication([])


class VariableTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        # These build their windows inside the tests rather than in a fixture,
        # and closing one only hides it.
        destroy_all_windows()

    def test_variable_and_template_storage_round_trip(self) -> None:
        store = ExpansionStore(
            sections=["General"],
            expansions=[],
            variables=[
                VariableDef("client_name", "text_input", "Enter client name", "", [], "Client"),
                VariableDef("status", "list_selection", "Choose status", "", ["Pending"], ""),
            ],
            templates=[
                TemplateDef("Client Follow-Up", "Follow-up note", "Dear {VAR:client_name},", ""),
            ],
        )

        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "expansions.json"
            store.save(path)
            loaded = ExpansionStore.load(path)

        self.assertEqual(loaded.variables[0].name, "client_name")
        self.assertEqual(loaded.variables[1].list_options, ["Pending"])
        self.assertEqual(loaded.templates[0].body, "Dear {VAR:client_name},")

    def test_text_input_variable_resolves_to_input_logic(self) -> None:
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "dear", "Dear {VAR:client_name},")],
            variables=[VariableDef("client_name", "text_input", "Enter client name", "", [], "")],
        )

        output = render_ahk(store)

        self.assertIn(
            'Map("name", "client_name", "label", "Enter client name", '
            '"title", "Client Name", "kind", "input", "default", "")',
            output,
        )
        self.assertIn('__tem_result .= __tem_vals["client_name"]', output)

    def test_list_selection_variable_resolves_to_select_logic(self) -> None:
        store = ExpansionStore(
            sections=["Status"],
            expansions=[Expansion("Status", "st", "Status: {VAR:status}")],
            variables=[
                VariableDef("status", "list_selection", "Choose status", "", ["Pending", "Approved"], ""),
            ],
        )

        output = render_ahk(store)

        self.assertIn('TEM_Select(prompt, title, options, winTitle := "")', output)
        self.assertIn(
            '__tem_select_status := TEM_Select("Choose status", "Status", '
            '["Pending", "Approved"], "Text Expansion Manager - st")',
            output,
        )

    def test_date_time_variable_resolves_to_format_time_expression(self) -> None:
        store = ExpansionStore(
            sections=["Dates"],
            expansions=[Expansion("Dates", "today", "Today is {VAR:today_iso}")],
            variables=[VariableDef("today_iso", "date_time", "", "yyyy-MM-dd", [], "")],
        )

        output = render_ahk(store)

        self.assertIn('__tem_result .= FormatTime(A_Now, "yyyy-MM-dd")', output)

    def test_undefined_variable_raises_clear_error(self) -> None:
        store = ExpansionStore(
            sections=["Bad"],
            expansions=[Expansion("Bad", "bad", "{VAR:missing}")],
        )

        with self.assertRaisesRegex(ValueError, 'Undefined variable "missing"'):
            render_ahk(store)

    def test_template_insertion_inserts_body_text(self) -> None:
        app = ExpansionApp()
        try:
            app.store.templates = [
                TemplateDef("Client Follow-Up", "", "Dear {VAR:client_name},", ""),
            ]
            app.replacement_text.setPlainText("")
            app.insert_snippet("{TPL:Client Follow-Up}", app.replacement_text)
            self.assertEqual(app.replacement_text.toPlainText(), "{TPL:Client Follow-Up}")
        finally:
            app.close()

    def test_variable_placeholder_syntax(self) -> None:
        app = ExpansionApp()
        try:
            app.replacement_text.setPlainText("")
            app.insert_replacement_snippet("{VAR:client_name}")
            self.assertEqual(app.replacement_text.toPlainText(), "{VAR:client_name}")
        finally:
            app.close()

    def test_template_body_accepts_variable_insertion_syntax(self) -> None:
        app = ExpansionApp()
        try:
            app.template_body_text.setPlainText("")
            app.insert_snippet("{VAR:client_name}", app.template_body_text)
            self.assertEqual(app.template_body_text.toPlainText(), "{VAR:client_name}")
        finally:
            app.close()

    def test_template_body_accepts_date_time_placeholder(self) -> None:
        app = ExpansionApp()
        try:
            snippet = '{AHK_EXPR:FormatTime(A_Now, "yyyy-MM-dd")}'
            app.template_body_text.setPlainText("")
            app.insert_snippet(snippet, app.template_body_text)
            self.assertEqual(app.template_body_text.toPlainText(), snippet)
        finally:
            app.close()

    def test_template_body_accepts_input_placeholder(self) -> None:
        app = ExpansionApp()
        try:
            snippet = "{AHK_INPUT:client_name|Enter client name|Client Name|}"
            app.template_body_text.setPlainText("")
            app.insert_snippet(snippet, app.template_body_text)
            self.assertEqual(app.template_body_text.toPlainText(), snippet)
        finally:
            app.close()

    def test_template_body_accepts_list_selection_placeholder(self) -> None:
        app = ExpansionApp()
        try:
            snippet = "{AHK_SELECT:status|Choose status|Status|Pending||Approved}"
            app.template_body_text.setPlainText("")
            app.insert_snippet(snippet, app.template_body_text)
            self.assertEqual(app.template_body_text.toPlainText(), snippet)
        finally:
            app.close()

    def test_template_body_accepts_image_placeholder(self) -> None:
        app = ExpansionApp()
        try:
            snippet = r"{AHK_IMAGE:C:\Images\logo.png}"
            app.template_body_text.setPlainText("")
            app.insert_snippet(snippet, app.template_body_text)
            self.assertEqual(app.template_body_text.toPlainText(), snippet)
        finally:
            app.close()

    def test_template_body_accepts_tab_placeholder(self) -> None:
        app = ExpansionApp()
        try:
            app.template_body_text.setPlainText("")
            app.insert_snippet("{AHK_KEY:Tab}", app.template_body_text)
            self.assertEqual(app.template_body_text.toPlainText(), "{AHK_KEY:Tab}")
        finally:
            app.close()

    def test_template_nesting_resolves_when_used_by_expansion(self) -> None:
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "follow", "{TPL:Client Follow-Up}")],
            variables=[VariableDef("client_name", "text_input", "Enter client name", "", [], "")],
            templates=[
                TemplateDef("Greeting", body="Dear {VAR:client_name},"),
                TemplateDef("Client Follow-Up", body="{TPL:Greeting}\nThank you."),
            ],
        )

        output = render_ahk(store)

        self.assertIn('__tem_result .= __tem_vals["client_name"]', output)
        self.assertIn('__tem_result .= "`nThank you."', output)

    def test_template_with_a_literal_body_resolves_in_the_generated_script(self) -> None:
        # The static branch used to emit expansion.replacement, so a template
        # holding nothing but text was sent as the raw {TPL:Name} reference.
        # Every other template test here keeps a {VAR:...} in the body, which
        # takes the dynamic branch and hid this.
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "sig", "{TPL:Signoff}")],
            templates=[TemplateDef("Signoff", body="Regards, Don")],
        )

        output = render_ahk(store)

        self.assertIn(":sig::Regards, Don", output)
        self.assertNotIn(":sig::{TPL:Signoff}", output)

    def test_literal_template_resolves_alongside_surrounding_text(self) -> None:
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "sig", "Thanks. {TPL:Signoff}!")],
            templates=[TemplateDef("Signoff", body="Regards, Don")],
        )

        self.assertIn(":sig::Thanks. Regards, Don!", render_ahk(store))

    def test_nested_literal_templates_resolve(self) -> None:
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "sig", "{TPL:Outer}")],
            templates=[
                TemplateDef("Signoff", body="Regards, Don"),
                TemplateDef("Outer", body="Well? {TPL:Signoff}"),
            ],
        )

        self.assertIn(":sig::Well? Regards, Don", render_ahk(store))

    def test_the_source_marker_keeps_the_unresolved_reference(self) -> None:
        # Import reads the marker in preference to the hotstring, so resolving
        # the emitted text must not flatten the template out of the round trip.
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "sig", "{TPL:Signoff}")],
            templates=[TemplateDef("Signoff", body="Regards, Don")],
        )

        self.assertIn('"replacement":"{TPL:Signoff}"', render_ahk(store))

    def test_a_template_that_resolves_to_nothing_is_skipped(self) -> None:
        # "::" with nothing after it is read as an execute hotstring and the
        # script fails to load, which the empty-replacement guard at the top of
        # render_expansion cannot see through a template.
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "sig", "{TPL:Empty}")],
            templates=[TemplateDef("Empty", body="")],
        )

        output = render_ahk(store)

        self.assertNotIn(":sig::\n", output)
        self.assertIn('; Skipped "sig"', output)

    def test_circular_template_reference_is_rejected(self) -> None:
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "bad", "{TPL:A}")],
            templates=[
                TemplateDef("A", body="{TPL:B}"),
                TemplateDef("B", body="{TPL:A}"),
            ],
        )

        with self.assertRaisesRegex(ValueError, "Circular template reference detected: A -> B -> A"):
            render_ahk(store)

    def test_self_reference_is_rejected(self) -> None:
        store = ExpansionStore(
            sections=["Letters"],
            expansions=[Expansion("Letters", "bad", "{TPL:A}")],
            templates=[TemplateDef("A", body="{TPL:A}")],
        )

        with self.assertRaisesRegex(ValueError, "Circular template reference detected: A -> A"):
            render_ahk(store)

    def test_template_editor_has_same_insertion_buttons(self) -> None:
        app = ExpansionApp()
        try:
            labels = {button.text() for button in app.findChildren(QPushButton)}
            for label in {
                "Variable",
                "Template",
                "Date/Time",
                "Input Box",
                "List Selection",
                "Tab",
                "Enter",
                "Image",
            }:
                self.assertIn(label, labels)
        finally:
            app.close()

    def test_the_insertion_buttons_read_down_the_grid_in_order(self) -> None:
        # Two to a row, so the order of INSERTION_ACTIONS is what the user
        # reads: Image with the other content, then the key presses together.
        self.assertEqual(
            [label for label, _handler in app_module.INSERTION_ACTIONS],
            [
                "Date/Time",
                "Input Box",
                "List Selection",
                "Image",
                "Tab",
                "Enter",
                "Key Combo",
                "Delay",
                "Variable",
                "Template",
            ],
        )

    def test_the_enter_button_inserts_an_enter_key(self) -> None:
        app = ExpansionApp()
        try:
            app.replacement_text.setPlainText("")
            app.insert_enter(app.replacement_text)
            self.assertEqual(app.replacement_text.toPlainText(), "{AHK_KEY:Enter}")
        finally:
            app.close()

    def test_duplicate_variable_names_are_invalid(self) -> None:
        with self.assertRaisesRegex(ValueError, "Duplicate variable name"):
            validate_variables([
                VariableDef("client_name", "text_input"),
                VariableDef("client_name", "text_input"),
            ])

    def test_duplicate_template_names_are_invalid(self) -> None:
        with self.assertRaisesRegex(ValueError, "Duplicate template name"):
            validate_templates([
                TemplateDef("Follow Up", body="One"),
                TemplateDef("Follow Up", body="Two"),
            ])

    def test_a_name_the_generator_uses_is_accepted_and_works(self) -> None:
        # These were rejected while the answer was copied into a local named by
        # the user. It is a map key now, so there is nothing left to collide
        # with and refusing them would only be turning away valid input.
        for name in ("__tem_result", "__tem_vals", "__tem_fields", "__tem_parts"):
            with self.subTest(name):
                validate_variable(VariableDef(name, "text_input"))

    def test_a_builtin_or_keyword_name_is_accepted_and_works(self) -> None:
        for name in ("A_Now", "a_endchar", "if", "true", "loop", "SendText"):
            with self.subTest(name):
                validate_variable(VariableDef(name, "text_input"))

    def test_such_a_name_reaches_the_script_only_as_a_key(self) -> None:
        # The property that makes the above safe: never in identifier position.
        store = ExpansionStore(
            sections=["G"],
            expansions=[Expansion("G", "x", "{VAR:A_Now}/{VAR:SendText}")],
            variables=[
                VariableDef("A_Now", "text_input", "P", "", [], ""),
                VariableDef("SendText", "text_input", "P", "", [], ""),
            ],
        )

        output = render_ahk(store)

        self.assertIn('__tem_result .= __tem_vals["A_Now"]', output)
        self.assertIn('__tem_result .= __tem_vals["SendText"]', output)
        for name in ("A_Now", "SendText"):
            self.assertIsNone(
                re.search(rf"(?m)^\s*{name}\s*:=", output),
                f"{name} was assigned as a local",
            )

    def test_names_differing_only_in_case_stay_distinct(self) -> None:
        # AutoHotkey locals are case-insensitive, so two locals named Client and
        # client were one variable and the second answer won both times. Map
        # keys are case-sensitive, which is what keeps them apart.
        store = ExpansionStore(
            sections=["G"],
            expansions=[Expansion("G", "x", "{VAR:Client}/{VAR:client}")],
            variables=[
                VariableDef("Client", "text_input", "Upper", "", [], ""),
                VariableDef("client", "text_input", "Lower", "", [], ""),
            ],
        )

        output = render_ahk(store)

        self.assertIn('__tem_result .= __tem_vals["Client"]', output)
        self.assertIn('__tem_result .= __tem_vals["client"]', output)

    def test_an_invalid_identifier_is_still_rejected(self) -> None:
        for name in ("has space", "1leading", "has-dash", ""):
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    validate_variable(VariableDef(name, "text_input"))

    def test_ordinary_names_are_still_accepted(self) -> None:
        for name in ("client_name", "this", "amount", "a", "_temp", "tem_plate"):
            with self.subTest(name):
                validate_variable(VariableDef(name, "text_input"))

    def test_literal_only_expansion_still_generates_simple_hotstring(self) -> None:
        store = ExpansionStore(
            sections=["Common"],
            expansions=[Expansion("Common", "brb", "Be right back")],
        )

        self.assertIn(":CT:brb::Be right back", render_ahk(store))


if __name__ == "__main__":
    unittest.main()
