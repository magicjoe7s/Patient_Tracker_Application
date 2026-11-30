"""Busy-shift speed features: stable tab keys, quick switcher, census badges, F8, dispo."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QDialog

from icu_patient_tracker.dialogs.device_entry_dialog import (
    DeviceEntry,
    DeviceEntryDialog,
    parse_placed_date,
)
from icu_patient_tracker.dialogs.quick_switcher_dialog import QuickSwitcherDialog, rank_patient
from icu_patient_tracker.domain.enums import (
    Acuity,
    AdmissionStatus,
    CareMode,
    DeviceType,
    SOAPDocumentType,
    TaskCategory,
)
from icu_patient_tracker.services.search_service import SearchResult, SearchSort
from icu_patient_tracker.ui.workflow_preferences import AUTO_POPUP_WHEN_SMALL
from icu_patient_tracker.widgets.patient_panel import ACUITY_COLORS, EMR_COPIED_COLOR
from tests.ui.test_panels import make_selected_runtime


def result(name: str, mrn: str | None = None, **values: object) -> SearchResult:
    from uuid import uuid4

    return SearchResult(
        uuid4(),
        mrn,
        name,
        "Canine",
        AdmissionStatus.ADMITTED,
        values.pop("acuity", Acuity.UNKNOWN),  # type: ignore[arg-type]
        "",
        False,
        **values,  # type: ignore[arg-type]
    )


def test_numbered_tab_keys_mean_the_same_surface_in_every_care_mode(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        workspace = runtime.window.workspace
        expected_common = {
            3: workspace.sandbox,
            4: workspace.problems,
            5: workspace.diagnostics_page,
            6: workspace.devices_page,
            7: workspace.tasks,
        }
        for mode, chart, note in (
            (CareMode.ICU, workspace.charting, workspace.soap),
            (CareMode.HOSPITALIST, workspace.charting, workspace.er_progress),
            (CareMode.ER, workspace.er_apso, workspace.er_apso),
        ):
            assert runtime.controller.change_patient_care_mode(mode) is not None
            workspace.refresh()
            assert workspace.select_slot(1)
            assert workspace.tabs.currentWidget() is chart
            assert workspace.select_slot(2)
            assert workspace.tabs.currentWidget() is note
            for slot, widget in expected_common.items():
                assert workspace.select_slot(slot)
                assert workspace.tabs.currentWidget() is widget, (mode, slot)
            tooltip = workspace.tabs.tabToolTip(workspace.tabs.indexOf(workspace.problems))
            assert "Ctrl+4" in tooltip
    finally:
        runtime.shutdown()


def test_quick_switcher_ranks_prefix_then_mrn_then_typo() -> None:
    bella = result("Bella Smith", "A100")
    milo = result("Milo", "B200")
    assert rank_patient(bella, "bel") == 0
    assert rank_patient(bella, "smi") == 0
    assert rank_patient(milo, "b2") == 1
    assert rank_patient(bella, "ella") == 2
    assert rank_patient(bella, "bellla") is not None
    assert rank_patient(milo, "zzz") is None


def test_quick_switcher_enter_selects_highlighted_patient(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        census = (result("Bella"), result("Milo", "B200"), result("Luna"))
        dialog = QuickSwitcherDialog(lambda _all: census)
        dialog.search.setText("mil")
        assert dialog.results.count() == 1
        dialog._accept_current()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selected_patient_id == census[1].patient_id
    finally:
        runtime.shutdown()


def test_census_rows_show_work_badges_and_acuity_swatch(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        assert controller.add_task("Recheck lactate") is not None
        assert controller.add_task("CBC", category=TaskCategory.DIAGNOSTIC) is not None
        runtime.window.patient_panel.refresh()
        row = controller.patients()[0]
        assert row.open_todos == 1
        assert row.pending_diagnostics == 1
        list_row = runtime.window.patient_panel._row(row)
        assert "1 to-do" in list_row.secondary
        assert "1 Dx pending" in list_row.secondary
        assert list_row.decoration is not None
        assert "Acuity" in list_row.tooltip
    finally:
        runtime.shutdown()


@pytest.mark.parametrize(
    ("care_mode", "document_type"),
    [
        (CareMode.ICU, SOAPDocumentType.DAILY),
        (CareMode.ER, SOAPDocumentType.ADMISSION),
        (CareMode.HOSPITALIST, SOAPDocumentType.PROGRESS),
    ],
)
def test_census_swatch_turns_blue_only_while_latest_note_is_copied(
    tmp_path: Path, care_mode: CareMode, document_type: SOAPDocumentType
) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        panel = runtime.window.patient_panel
        if care_mode is not CareMode.ICU:
            assert controller.change_patient_care_mode(care_mode) is not None
        document = controller.save_soap(None, markdown_text="", document_type=document_type)
        assert document is not None
        document = controller.ensure_soap_markdown(document.id)
        assert document is not None

        def shown() -> tuple[str, str]:
            # The census overview and a full-aggregate search must always agree.
            model = panel.model
            row = next(
                item for item in model._rows if item.identifier == controller.context.patient_id
            )
            full = panel._row(controller.selected_patient())
            assert (full.decoration, full.tooltip) == (row.decoration, row.tooltip)
            return row.decoration, row.tooltip

        plain = shown()
        assert plain[0] in ACUITY_COLORS.values() and "Copied" not in plain[1]
        assert controller.copy_soap(document.id)
        runtime.application.processEvents()
        color, tooltip = shown()
        assert color == EMR_COPIED_COLOR
        assert tooltip.startswith("Acuity: ") and "Copied to EMR" in tooltip

        assert controller.set_document_emr_uploaded(document.id, False) is not None
        runtime.application.processEvents()
        assert shown() == plain
        assert controller.set_document_emr_uploaded(document.id, True) is not None
        runtime.application.processEvents()
        assert shown()[0] == EMR_COPIED_COLOR

        day = controller.selected_day()
        assert day is not None
        assert controller.create_day(day.start_at + timedelta(days=1)) is not None
        panel.refresh()
        assert shown()[0] in ACUITY_COLORS.values()
    finally:
        runtime.shutdown()


def test_triage_sort_puts_sickest_then_longest_waiting_first(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        services = runtime.controller.services
        stable = services.patients.create(name="Stable Sam", species="Canine")
        critical = services.patients.create(name="Critical Cleo", species="Feline")
        day = services.days.list(critical.id)[-1]
        services.days.update(critical.id, day.id, acuity=Acuity.CRITICAL)
        order = [row.name for row in runtime.controller.patients(sort=SearchSort.TRIAGE)]
        assert order[0] == "Critical Cleo"
        assert set(order) == {"Bella", "Stable Sam", "Critical Cleo"}
        assert stable.id in {row.id for row in runtime.controller.patients()}
    finally:
        runtime.shutdown()


def test_f8_jumps_to_next_patient_with_open_work(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        services = runtime.controller.services
        busy = services.patients.create(name="Busy Bo", species="Canine")
        services.patients.create(name="Quiet Quinn", species="Canine")
        day = services.days.list(busy.id)[-1]
        services.tasks.create(busy.id, day.id, title="Recheck PCV")
        window = runtime.window
        window.patient_panel.refresh()
        assert window._jump_to_open_work(1)
        assert runtime.controller.context.patient_id == busy.id
        assert window.workspace.tabs.currentWidget() is window.workspace.tasks
        # Only one patient has work, so F8 again stays on that patient.
        assert window._jump_to_open_work(1)
        assert runtime.controller.context.patient_id == busy.id
    finally:
        runtime.shutdown()


def test_disposition_and_care_mode_shortcuts_apply_changes(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        patient_id = runtime.controller.context.patient_id
        assert patient_id is not None
        assert window._apply_care_mode_disposition(CareMode.ER)
        assert runtime.controller.selected_patient().care_mode is CareMode.ER
        assert window._apply_disposition(AdmissionStatus.DISCHARGED)
        assert (
            runtime.controller.services.patients.get(patient_id).admission_status
            is AdmissionStatus.DISCHARGED
        )
        assert window._apply_disposition(AdmissionStatus.ADMITTED)
        assert (
            runtime.controller.services.patients.get(patient_id).admission_status
            is AdmissionStatus.ADMITTED
        )
    finally:
        runtime.shutdown()


def test_new_day_after_yesterday_is_created_without_a_prompt(tmp_path: Path, monkeypatch) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        patient_id = controller.context.patient_id
        assert patient_id is not None
        services = controller.services
        yesterday = date.today() - timedelta(days=1)
        # Make the only hospital day yesterday's, as on a normal ICU morning.
        with services.patients._unit_of_work_factory() as unit_of_work:  # type: ignore[attr-defined]
            patient = unit_of_work.patients.get(patient_id)
            day = patient.hospital_days[-1]
            day.calendar_date = yesterday
            day.start_at = datetime.combine(yesterday, time(8), tzinfo=day.start_at.tzinfo)
            unit_of_work.patients.save(patient)
        controller.select_patient(patient_id)

        from PySide6.QtWidgets import QInputDialog

        def fail(*_args: object, **_kwargs: object) -> tuple[str, bool]:
            raise AssertionError("New Day should not prompt after yesterday's day")

        monkeypatch.setattr(QInputDialog, "getText", fail)
        runtime.window.workspace.prompt_create_day()
        selected = controller.selected_day()
        assert selected is not None
        assert selected.calendar_date == date.today()
    finally:
        runtime.shutdown()


def test_device_entry_form_and_date_parsing(tmp_path: Path, monkeypatch) -> None:
    today = date(2026, 11, 16)
    assert parse_placed_date("", today) == today
    assert parse_placed_date("11-14", today) == date(2026, 11, 14)
    assert parse_placed_date("11/3", today) == date(2026, 11, 3)

    runtime = make_selected_runtime(tmp_path)
    try:
        dialog = DeviceEntryDialog(
            "Jugular line", ask_size=True, ask_side=True, ask_location=False, today=today
        )
        dialog.size_input.setText("5 Fr")
        dialog.left.setChecked(True)
        dialog.placed_input.setText("11-15")
        dialog._submit()
        assert dialog.entry == DeviceEntry("5 Fr", "Left", "", date(2026, 11, 15))

        panel = runtime.window.workspace.instrumentation
        monkeypatch.setattr(
            panel,
            "_ask_device_entry",
            lambda _label, _choice: DeviceEntry("", "Left", "", date.today()),
        )
        panel.checkboxes["Jugular line"].click()
        jugular = next(
            device
            for device in runtime.controller.devices()
            if device.device_type is DeviceType.CENTRAL_VENOUS_CATHETER
        )
        assert jugular.anatomical_location == "Left jugular"
    finally:
        runtime.shutdown()


def test_auto_popup_on_small_window_can_be_turned_off(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        config = runtime.controller.settings()
        assert config is not None
        preferences = dict(config.user_preferences)
        preferences[AUTO_POPUP_WHEN_SMALL] = False
        runtime.controller.update_settings(user_preferences=preferences)
        window._load_workflow_preferences()
        window.show()
        window.resizeEvent(QResizeEvent(QSize(700, 500), QSize(1270, 780)))
        runtime.application.processEvents()
        assert not window._popup_in_use
        assert window.shortcut_hints.text().startswith("Ctrl+G")
    finally:
        runtime.shutdown()


def test_f10_reveals_hidden_menu_bar_and_hides_it_again(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.show()
        assert window.menuBar().isHidden()
        window._toggle_menu_bar()
        assert window.menuBar().isVisible()
        window._toggle_menu_bar()
        assert window.menuBar().isHidden()
        assert window.actions_by_name["toggle_menu_bar"].shortcut().toString() == "F10"
    finally:
        runtime.shutdown()
