"""Headless canonical SOAP editor workflow tests."""

from datetime import timedelta
from pathlib import Path

from PySide6.QtGui import QTextCursor

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.domain.enums import Acuity, CodeStatus


def test_opening_saved_soap_repairs_legacy_heading_without_changing_body(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(mrn=None, name="Bella", species="Canine")
        patient_id = runtime.controller.context.patient_id
        assert patient_id is not None
        legacy = (
            "# Day #INPUT# ICU hospitalization 2 9a 11/08/2026 - 9a 11/09/2026\n"
            "Custom clinical content.  Keep  spaces."
        )
        with runtime.database.unit_of_work() as unit:
            patient = unit.patients.get(patient_id)
            patient.hospital_days[0].soap_documents[-1].update_markdown(legacy)
            unit.patients.save(patient)
        panel = runtime.window.workspace.soap
        panel.refresh(force=True)
        expected = legacy.replace(
            "# Day #INPUT# ICU hospitalization 2", "# Day 2 ICU hospitalization"
        )
        assert panel.markdown.toPlainText() == expected
        selected = runtime.controller.selected_day()
        assert selected is not None
        assert selected.soap_documents[-1].markdown_text == expected
    finally:
        runtime.shutdown()


def test_canonical_editor_uses_configured_staff_and_wraps_input_navigation(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
            soap_daytime_resident="Dr. Configured",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(mrn=None, name="Bella", species="Canine")
        panel = runtime.window.workspace.soap
        assert panel.markdown.toPlainText().startswith("# Day 1 ICU Hospitalization")
        assert (
            "**Code Status:** #INPUT#[ /CPR /DNR /DVM Discretion /DNR with assist]"
            in panel.markdown.toPlainText()
        )
        assert "**Patient Status:** #INPUT#" in panel.markdown.toPlainText()
        assert "## AM" in panel.markdown.toPlainText()
        assert "## PM" in panel.markdown.toPlainText()
        assert panel.save()
        assert "*Daytime Primary ICU Resident:* Dr. Configured" in panel.markdown.toPlainText()

        cursor = panel.markdown.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        panel.markdown.setTextCursor(cursor)
        assert panel.focus_next_placeholder()
        assert panel.markdown.textCursor().selectedText() == "#INPUT#"
        first_position = panel.markdown.textCursor().selectionStart()
        assert panel.focus_previous_placeholder()
        assert panel.markdown.textCursor().selectedText() == "#INPUT#"
        assert panel.markdown.textCursor().selectionStart() > first_position
    finally:
        runtime.shutdown()


def test_code_status_and_daily_acuity_synchronize_with_soap_both_directions(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(mrn=None, name="Bella", species="Canine")
        summary = runtime.window.workspace.patient_summary
        charting = runtime.window.workspace.charting
        soap = runtime.window.workspace.soap
        assert [summary.code_status.itemText(index) for index in range(6)] == [
            "Unknown",
            "CPR",
            "DNR",
            "DVM discretion",
            "DNR with assist",
            "Limited",
        ]
        assert [charting.acuity.itemText(index) for index in range(5)] == [
            "#INPUT#",
            "Stable",
            "Watcher",
            "Unstable",
            "Critical",
        ]

        summary.code_status.setCurrentIndex(summary.code_status.findData(CodeStatus.DNR_ASSIST))
        charting.acuity.setCurrentIndex(charting.acuity.findData(Acuity.UNSTABLE))
        assert runtime.controller.flush_pending()
        runtime.application.processEvents()

        markdown = runtime.controller.selected_day().soap_documents[-1].markdown_text
        assert "**Code Status:** DNR with assist" in markdown
        assert "**Patient Status:** unstable" in markdown

        edited = markdown.replace(
            "**Code Status:** DNR with assist", "**Code Status:** DVM discretion"
        ).replace("**Patient Status:** unstable", "**Patient Status:** critical")
        soap.markdown.setPlainText(edited)
        assert soap.save()
        assert runtime.controller.flush_pending()
        runtime.application.processEvents()

        patient = runtime.controller.selected_patient()
        day = runtime.controller.selected_day()
        assert patient is not None and day is not None
        assert patient.code_status is CodeStatus.DVM_DISCRETION
        assert day.acuity is Acuity.CRITICAL
        assert summary.code_status.currentData() == CodeStatus.DVM_DISCRETION
        assert summary.acuity.currentData() == Acuity.CRITICAL
        assert charting.acuity.currentData() == Acuity.CRITICAL
    finally:
        runtime.shutdown()


def test_manual_saves_round_trip_all_shared_soap_fields(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        workspace = runtime.window.workspace
        summary = workspace.patient_summary
        charting = workspace.charting
        devices = workspace.instrumentation
        soap = workspace.soap

        summary.one_line_summary.setPlainText("Post-operative monitoring")
        summary.code_status.setCurrentIndex(summary.code_status.findData(CodeStatus.LIMITED))
        assert summary.save()
        assert not runtime.controller.has_pending_editor("patient-summary")
        summary.running_problems.setPlainText("• Anemia\n   • PCV 22%")
        assert summary.apply_problem_list()
        assert not runtime.controller.has_pending_editor("problem-list")
        devices.editor.setPlainText("PIV — left cephalic")
        assert devices.save()
        charting.acuity.setCurrentIndex(charting.acuity.findData(Acuity.WATCHER))
        charting.diagnostics.setPlainText("- [ ] CBC\n- [x] Chemistry: normal")
        assert charting.save()
        assert not runtime.controller.has_pending_editor("charting")

        markdown = runtime.controller.selected_day().soap_documents[-1].markdown_text
        assert "**Code Status:** Limited" in markdown
        assert "**Patient Status:** watcher" in markdown
        assert "**One-Liner:** Post-operative monitoring" in markdown
        assert "- Anemia\n   - PCV 22%" in markdown
        assert "- PIV — left cephalic" in markdown
        assert "- [ ] CBC" in markdown
        assert "- Chemistry: normal" in markdown

        edited = (
            markdown.replace("**Code Status:** Limited", "**Code Status:** Full Code")
            .replace("**Patient Status:** watcher", "**Patient Status:** stable")
            .replace(
                "**One-Liner:** Post-operative monitoring",
                "**One-Liner:** Comfortable overnight",
            )
            .replace("- Anemia\n   - PCV 22%", "- Hypotension\n   - Fluid responsive")
            .replace("- [ ] CBC\n- Chemistry: normal", "- [x] CBC: PCV 28%")
            .replace("- PIV — left cephalic", "- NG tube — right nare")
        )
        soap.markdown.setPlainText(edited)
        assert soap.save()
        runtime.application.processEvents()

        patient = runtime.controller.selected_patient()
        day = runtime.controller.selected_day()
        assert patient is not None and day is not None
        assert patient.code_status is CodeStatus.FULL_CODE
        assert patient.acuity is Acuity.STABLE
        assert patient.one_line_summary == "Comfortable overnight"
        assert day.acuity is Acuity.STABLE
        assert [(problem.title, problem.description) for problem in day.problem_list.problems] == [
            ("Hypotension", "Fluid responsive")
        ]
        assert [device.anatomical_location for device in day.instrumentation.active_devices] == [
            "NG tube — right nare"
        ]
        tasks = runtime.controller.diagnostic_tasks_for(patient.id, day.id)
        assert [(task.title, task.diagnostic_result.result_text) for task in tasks] == [
            ("CBC", "PCV 28%")
        ]
        assert tasks[0].status.value == "completed"
        assert summary.one_line_summary.toPlainText() == "Comfortable overnight"
        assert summary.code_status.currentData() == CodeStatus.FULL_CODE
        assert charting.acuity.currentData() == Acuity.STABLE
        assert devices.editor.toPlainText() == "NG tube — right nare"
        assert charting.diagnostics.toPlainText() == "- [x] CBC: PCV 28%"
    finally:
        runtime.shutdown()


def test_save_now_merges_concurrent_soap_and_structured_drafts(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
            autosave_debounce_seconds=60,
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        workspace = runtime.window.workspace
        workspace.soap.markdown.setPlainText(
            workspace.soap.markdown.toPlainText().replace(
                "**Code Status:** #INPUT#[ /CPR /DNR /DVM Discretion /DNR with assist]",
                "**Code Status:** CPR",
            )
        )
        workspace.patient_summary.one_line_summary.setPlainText("Eating overnight")
        workspace.patient_summary.running_problems.setPlainText("• Anemia")
        workspace.instrumentation.editor.setPlainText("PIV — left cephalic")
        workspace.charting.acuity.setCurrentIndex(
            workspace.charting.acuity.findData(Acuity.WATCHER)
        )
        workspace.charting.diagnostics.setPlainText("- [ ] CBC")

        assert runtime.controller.flush_pending()
        day = runtime.controller.selected_day()
        patient = runtime.controller.selected_patient()
        assert day is not None and patient is not None
        markdown = day.soap_documents[-1].markdown_text
        assert patient.code_status is CodeStatus.FULL_CODE
        assert patient.one_line_summary == "Eating overnight"
        assert day.acuity is Acuity.WATCHER
        assert [problem.title for problem in day.problem_list.active_problems] == ["Anemia"]
        assert [device.anatomical_location for device in day.instrumentation.active_devices] == [
            "PIV — left cephalic"
        ]
        diagnostic_titles = [
            task.title for task in runtime.controller.diagnostic_tasks_for(patient.id, day.id)
        ]
        assert diagnostic_titles == ["CBC"]
        assert "**Code Status:** CPR" in markdown
        assert "**Patient Status:** watcher" in markdown
        assert "**One-Liner:** Eating overnight" in markdown
        assert "- Anemia" in markdown
        assert "- PIV — left cephalic" in markdown
        assert "- [ ] CBC" in markdown
    finally:
        runtime.shutdown()


def test_new_day_carries_patient_context_hospital_day_and_case_staff(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        workspace = runtime.window.workspace
        first_day = runtime.controller.selected_day()
        assert first_day is not None
        first_soap = workspace.soap.markdown.toPlainText()
        edited = (
            first_soap.replace("# Day 1", "# Day 6", 1)
            .replace(
                "**Code Status:** #INPUT#[ /CPR /DNR /DVM Discretion /DNR with assist]",
                "**Code Status:** DNR",
            )
            .replace("## Active Problem List\n- #INPUT#", "## Active Problem List\n- Anemia")
            .replace(
                "*Daytime Primary ICU Resident:* #INPUT#",
                "*Daytime Primary ICU Resident:* Dr. Day",
            )
            .replace(
                "*Overnight Primary ICU Resident:* #INPUT#",
                "*Overnight Primary ICU Resident:* Dr. Night",
            )
            .replace("*Faculty:* #INPUT#", "*Faculty:* Dr. Faculty")
        )
        workspace.soap.markdown.setPlainText(edited)
        assert workspace.soap.save()

        second_day = workspace.create_day(first_day.start_at + timedelta(days=1))
        assert second_day is not None
        second_soap = workspace.soap.markdown.toPlainText()

        assert second_day.calendar_date == first_day.calendar_date + timedelta(days=1)
        assert [problem.title for problem in second_day.problem_list.active_problems] == ["Anemia"]
        assert second_day.overnight_resident == "Dr. Night"
        assert second_day.faculty == "Dr. Faculty"
        assert second_soap.startswith("# Day 7 ICU Hospitalization (")
        assert "**Code Status:** DNR" in second_soap
        assert "- Anemia" in second_soap
        assert "*Daytime Primary ICU Resident:* Dr. Day" in second_soap
        assert "*Overnight Primary ICU Resident:* Dr. Night" in second_soap
        assert "*Faculty:* Dr. Faculty" in second_soap
    finally:
        runtime.shutdown()


def test_am_charting_refresh_preserves_pm_and_recommendation_content(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(mrn=None, name="Bella", species="Canine")
        soap = runtime.window.workspace.soap
        existing = (
            soap.markdown.toPlainText()
            .replace(
                "## PM\n\n**Pertinent Exam Findings / POCUS**\n- #INPUT#",
                "## PM\n\n**Pertinent Exam Findings / POCUS**\n- Overnight exam",
                1,
            )
            .replace(
                "- #INPUT#[ /#INPUT# /No significant changes; AM assessment and "
                "recommendations remain applicable]",
                "- Overnight assessment",
                1,
            )
            .replace(
                "*Faculty:* #INPUT#",
                "*Faculty:* #INPUT#\n\n*Diagnostics*\n- Recheck CBC overnight",
                1,
            )
        )
        soap.markdown.setPlainText(existing)
        assert soap.save()

        charting = runtime.window.workspace.charting
        charting.examination.setPlainText("BAR; hydrated")
        charting.diagnostics.setPlainText("CBC stable\nChemistry normal")
        charting.treatment.setPlainText("Reduce crystalloid rate")
        charting.assessment.setPlainText("Perfusion improving")
        assert charting.save()

        refreshed = soap.markdown.toPlainText()
        assert "**Pertinent Exam Findings / POCUS**\n- BAR; hydrated" in refreshed
        assert "### ICU Diagnostics:\n- [ ] CBC stable\n- [ ] Chemistry normal" in refreshed
        assert "**Treatment Changes**\n- Reduce crystalloid rate" in refreshed
        assert "**Clinical Assessment**\n- Perfusion improving" in refreshed
        assert "**Pertinent Exam Findings / POCUS**\n- Overnight exam" in refreshed
        assert "**Clinical Assessment**\n- Overnight assessment" in refreshed
        assert "*Diagnostics*\n- Recheck CBC overnight" in refreshed

        day = runtime.controller.selected_day()
        assert day is not None
        assert day.clinical_summary == ""
        assert [task.title for task in runtime.controller.tasks()] == [
            "CBC stable",
            "Chemistry normal",
        ]
        assert day.assessment == "Perfusion improving"
    finally:
        runtime.shutdown()


def test_successful_structured_saves_automatically_refresh_soap_mapping(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        workspace = runtime.window.workspace
        workspace.patient_summary.one_line_summary.setPlainText("Post-operative monitoring")
        assert workspace.patient_summary.save()
        assert "**One-Liner:** Post-operative monitoring" in workspace.soap.markdown.toPlainText()

        workspace.charting.examination.setPlainText("BAR and comfortable")
        workspace.charting.treatment.setPlainText("Continue fluids")
        assert workspace.charting.save()
        markdown = workspace.soap.markdown.toPlainText()
        assert "**Pertinent Exam Findings / POCUS**\n- BAR and comfortable" in markdown
        assert "**Treatment Changes**\n- Continue fluids" in markdown
    finally:
        runtime.shutdown()
