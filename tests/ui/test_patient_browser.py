"""Full-history browsing, filtering, and explicit chart navigation."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.dialogs.patient_browser_dialog import (
    BROWSER_LAYOUT_PREFERENCE,
    PatientBrowserDialog,
)
from icu_patient_tracker.domain.enums import AdmissionStatus, CareMode
from tests.ui.test_main_window import make_runtime
from tests.ui.wait import wait_for


def test_browser_includes_history_filters_sorts_and_opens_selected_chart(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        service = runtime.controller.services.patients
        historical = service.create(name="Zulu historical", species="Canine", mrn="123456")
        runtime.controller.services.days.update(
            historical.id, historical.hospital_days[0].id, assessment="Prior pancreatitis"
        )
        service.change_status(historical.id, AdmissionStatus.DISCHARGED)
        active = service.create(name="Alpha active", species="Feline")
        runtime.controller.select_patient(active.id)
        runtime.window._show_patient_search()
        search = runtime.window._patient_search_dialog
        search.search.setText("Alpha")
        search.browse_button.click()
        browser = search._browser
        assert browser is not None
        assert wait_for(lambda: browser.model.rowCount() == 2)
        assert browser.search.text() == ""
        assert browser.model.item(0, 0).text() == active.name
        assert runtime.controller.context.patient_id == active.id

        browser.results.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        assert browser.model.item(0, 0).text() == historical.name
        browser.results.setCurrentIndex(browser.model.index(0, 0))
        assert "123456" in browser.preview.toPlainText()
        assert runtime.controller.context.patient_id == active.id

        browser.search_field.setCurrentText("Problems")
        browser.search.setText("pancreatitis")
        assert wait_for(lambda: browser.model.rowCount() == 1)
        assert browser.selected_id() == historical.id
        browser.status_filter.setCurrentIndex(
            browser.status_filter.findData(AdmissionStatus.ADMITTED)
        )
        assert wait_for(lambda: "0 patients" in browser.count_label.text())
        assert not browser.open_button.isEnabled()
        browser.status_filter.setCurrentIndex(0)
        assert wait_for(lambda: browser.model.rowCount() == 1)
        browser.search.setFocus()
        QTest.keyClick(browser.search, Qt.Key.Key_Return)
        assert runtime.controller.context.patient_id == historical.id
        assert service.get(historical.id).admission_status is AdmissionStatus.DISCHARGED
        assert not browser.isVisible()
        assert not search.isVisible()
    finally:
        runtime.shutdown()


def test_browser_cancel_preserves_chart_and_reopening_refreshes_records(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        service = runtime.controller.services.patients
        patient = service.create(name="Original", species="Canine")
        runtime.controller.select_patient(patient.id)
        runtime.window._show_patient_search()
        search = runtime.window._patient_search_dialog
        search.browse_button.click()
        browser = search._browser
        assert wait_for(lambda: browser.model.rowCount() == 1)
        browser.reject()
        assert runtime.controller.context.patient_id == patient.id
        service.create(name="New arrival", species="Feline")
        search.browse_button.click()
        assert search._browser is browser
        assert wait_for(lambda: browser.model.rowCount() == 2)
        browser.search.setFocus()
        QTest.keyClick(browser.search, Qt.Key.Key_Down)
        assert browser.results.hasFocus()
        browser.reject()
    finally:
        runtime.shutdown()


def test_browser_combines_care_mode_status_and_chart_search(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        service = runtime.controller.services.patients
        er = service.create(name="ER case", species="Canine", care_mode=CareMode.ER)
        service.change_status(er.id, AdmissionStatus.DISCHARGED)
        inpatient = service.create(
            name="Inpatient case", species="Feline", care_mode=CareMode.HOSPITALIST
        )
        service.create(name="ICU case", species="Canine", care_mode=CareMode.ICU)
        runtime.window._show_patient_search()
        search = runtime.window._patient_search_dialog
        search.browse_button.click()
        browser = search._browser
        assert wait_for(lambda: browser.model.rowCount() == 3)
        assert {browser.model.item(row, 4).text() for row in range(3)} == {
            "ER", "ICU", "Inpatient",
        }
        for mode, expected, label in (
            (CareMode.ER, er, "ER"),
            (CareMode.HOSPITALIST, inpatient, "Inpatient"),
        ):
            browser.care_mode_filter.setCurrentIndex(browser.care_mode_filter.findData(mode))
            assert wait_for(lambda expected=expected: browser.selected_id() == expected.id)
            assert browser.selected_id() == expected.id
            assert browser.model.item(0, 4).text() == label
            assert f"Care mode: {label}" in browser.preview.toPlainText()
        browser.care_mode_filter.setCurrentIndex(browser.care_mode_filter.findData(CareMode.ER))
        browser.status_filter.setCurrentIndex(
            browser.status_filter.findData(AdmissionStatus.ADMITTED)
        )
        assert wait_for(lambda: "0 patients" in browser.count_label.text())
        browser.status_filter.setCurrentIndex(
            browser.status_filter.findData(AdmissionStatus.DISCHARGED)
        )
        browser.search.setText("case")
        assert wait_for(lambda: browser.model.rowCount() == 1)
        assert browser.selected_id() == er.id
        browser.care_mode_filter.setCurrentIndex(
            browser.care_mode_filter.findData(CareMode.HOSPITALIST)
        )
        assert wait_for(lambda: "0 patients" in browser.count_label.text())
        browser.reject()
    finally:
        runtime.shutdown()


def test_browser_remembers_layout_across_restart(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        browser = PatientBrowserDialog(runtime.controller)
        browser.show_browser()
        # Fit the headless test screen; Qt intentionally clamps oversized geometry on restore.
        browser.resize(760, 650)
        runtime.application.processEvents()
        browser.results.setColumnWidth(0, 247)
        browser.results.horizontalHeader().moveSection(4, 1)
        browser.results.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        browser.splitter.setSizes([350, 290])
        expected_size = browser.size()
        expected_split = browser.splitter.sizes()
        browser.reject()
        stored = runtime.controller.settings().user_preferences[BROWSER_LAYOUT_PREFERENCE]
        assert set(stored) == {"geometry", "header", "splitter"}
    finally:
        runtime.shutdown()
    reopened = create_runtime(["tracker"], tmp_path / "config.json")
    try:
        browser = PatientBrowserDialog(reopened.controller)
        browser.show_browser()
        reopened.application.processEvents()
        assert browser.size() == expected_size
        assert browser.results.columnWidth(0) == 247
        header = browser.results.horizontalHeader()
        assert header.visualIndex(4) == 1
        assert header.sortIndicatorSection() == 3
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        actual_split = browser.splitter.sizes()
        assert abs(
            actual_split[0] / sum(actual_split) - expected_split[0] / sum(expected_split)
        ) < 0.05
        browser.reject()
    finally:
        reopened.shutdown()


def test_fuzzy_browser_preview_shows_one_liner_and_problem_list_without_switching_chart(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        service = runtime.controller.services.patients
        selected = service.create(name="Current patient", species="Canine")
        target = service.create(name="Historical case", species="Feline")
        service.update_summary(target.id, one_line_summary="Recovering after surgery")
        runtime.controller.services.problems.add(
            target.id, target.hospital_days[0].id, title="Pancreatits",
            description="Monitoring appetite",
        )
        runtime.controller.select_patient(selected.id)
        browser = PatientBrowserDialog(runtime.controller)
        browser.show_browser()
        browser.search.setText("pancreatitis")
        assert wait_for(lambda: browser.model.rowCount() == 1)
        assert browser.model.item(0, 6).text() == "Similar match"
        assert wait_for(lambda: "Monitoring appetite" in browser.preview.toPlainText())
        text = browser.preview.toPlainText()
        assert "Recovering after surgery" in text
        assert "Pancreatits" in text
        assert target.hospital_days[0].calendar_date.isoformat() in text
        assert runtime.controller.context.patient_id == selected.id
        browser.reject()
    finally:
        runtime.shutdown()


def test_browser_explains_synonym_shortcuts_and_recovers_from_query_errors(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(
            name="Search target", species="Canine", care_mode=CareMode.ER,
        )
        runtime.controller.services.problems.add(
            patient.id, patient.hospital_days[0].id, title="Acute kidney injury",
        )
        runtime.controller.services.patients.change_status(patient.id, AdmissionStatus.DISCHARGED)
        browser = PatientBrowserDialog(runtime.controller)
        browser.show_browser()
        browser.search.setText("mode:ER status:discharged problem:AKI")
        assert wait_for(lambda: browser.model.rowCount() == 1)
        assert browser.model.item(0, 6).text() == "Synonym match"
        assert "AKI → acute kidney injury" in browser.match_details.toPlainText()
        assert "Problem list" in browser.match_details.toPlainText()
        browser.synonyms_toggle.setChecked(False)
        assert wait_for(lambda: "0 patients" in browser.count_label.text())
        browser.search.setText("mode:missing")
        assert "mode:ER" in browser.count_label.text()
        assert not browser.open_button.isEnabled()
        browser.search.setText('problem:"Acute kidney injury"')
        assert wait_for(lambda: browser.model.rowCount() == 1)
        assert browser.model.item(0, 6).text() == "Exact match"
        assert browser.help_button.text() == "Search help"
        browser.reject()
    finally:
        runtime.shutdown()
