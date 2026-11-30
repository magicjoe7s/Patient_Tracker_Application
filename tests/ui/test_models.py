"""Stable list updates avoid resetting selection for ordinary content changes."""

from PySide6.QtCore import QItemSelectionModel

from icu_patient_tracker.ui.models import ListRow, StableListModel


def test_replace_updates_rows_in_place_when_identifiers_are_stable() -> None:
    model = StableListModel((ListRow("a", "Alpha"), ListRow("b", "Beta")))
    selection = QItemSelectionModel(model)
    selection.setCurrentIndex(
        model.index(1, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    resets: list[bool] = []
    changes: list[tuple[int, int]] = []
    model.modelReset.connect(lambda: resets.append(True))
    model.dataChanged.connect(
        lambda first, last, _roles: changes.append((first.row(), last.row()))
    )

    model.replace((ListRow("a", "Alpha updated"), ListRow("b", "Beta")))

    assert resets == []
    assert changes == [(0, 0)]
    assert selection.currentIndex().row() == 1


def test_replace_resets_when_identifier_order_changes() -> None:
    model = StableListModel((ListRow("a", "Alpha"), ListRow("b", "Beta")))
    resets: list[bool] = []
    model.modelReset.connect(lambda: resets.append(True))

    model.replace((ListRow("b", "Beta"), ListRow("a", "Alpha")))

    assert resets == [True]
