"""Search examples and safely rendered, attributed chart excerpts."""

from html import escape

from PySide6.QtWidgets import QDialog, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from icu_patient_tracker.services.search_matching import MatchEvidence
from icu_patient_tracker.services.search_synonyms import MEDICAL_SYNONYMS


def evidence_html(evidence: tuple[MatchEvidence, ...]) -> str:
    if not evidence:
        return "Browse the patient list, or enter a search to see why a patient matched."
    parts = []
    for match in sorted(evidence, key=lambda entry: entry.method == "filter"):
        cursor = 0
        snippet = []
        for start, end in match.highlights:
            snippet.append(escape(match.snippet[cursor:start]))
            snippet.append(
                '<span style="background-color:#ffe082;color:#202020;">'
                + escape(match.snippet[start:end]) + "</span>"
            )
            cursor = end
        snippet.append(escape(match.snippet[cursor:]))
        parts.append(
            f"<p><b>{escape(match.query)}</b><br>{escape(match.description)}<br>"
            + "".join(snippet).replace("\n", "<br>") + "</p>"
        )
    return "".join(parts)


def show_search_help(parent: QWidget) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Master Search Help")
    dialog.resize(700, 590)
    contents = QTextBrowser()
    contents.setOpenExternalLinks(True)
    synonyms = "<br>".join(escape(" ↔ ".join(group)) for group in MEDICAL_SYNONYMS)
    contents.setHtml(
        "<h3>Search shortcuts</h3>"
        "<p>Combine terms with spaces: every term must match. Shortcuts also combine with "
        "the status and care-mode dropdowns. Set dropdowns to All to broaden a search.</p>"
        "<p><b>name:Bailey</b> — patient name<br>"
        "<b>mrn:123456</b> or <b>id:123456</b> — ID number<br>"
        "<b>problem:AKI</b> — formal problem lists across all days<br>"
        "<b>summary:surgery</b> — one-liner or daily clinical summary<br>"
        "<b>assessment:pancreatitis</b> — daily and SOAP assessments<br>"
        "<b>soap:insulin</b> or <b>sandbox:insulin</b> — the named chart section<br>"
        "<b>species:Canine</b><br>"
        "<b>mode:ER</b>, <b>mode:ICU</b>, <b>mode:Inpatient</b><br>"
        "<b>status:admitted</b>, <b>transferred</b>, <b>discharged</b>, "
        "<b>deceased</b>, or <b>archived</b><br>"
        '<b>text:pancreatitis</b> — text in the current search scope</p>'
        '<p>Example: <b>mode:ER status:discharged problem:AKI</b></p>'
        '<p>Use double quotes for literal phrases: <b>name:"Bailey Jones"</b> or '
        '<b>problem:"acute kidney injury"</b>. Quoted text uses neither spelling correction '
        'nor synonym expansion. Names and numeric IDs never expand to medical synonyms.</p>'
        "<h3>Medical synonyms</h3><p>Enabled by default; uncheck Medical synonyms to disable. "
        "These explicit pairs work in either direction in clinical text:</p><p>"
        + synonyms + "</p><p>Literal matches rank first, followed by similar spellings, "
        "synonyms, and synonyms with similar spellings. Match explanations retain the saved "
        "wording, including negative, suspected, and historical mentions. Finding a term does "
        "not establish a diagnosis. Search does not change the chart.</p>"
    )
    close = QPushButton("Close")
    close.clicked.connect(dialog.accept)
    layout = QVBoxLayout(dialog)
    layout.addWidget(contents)
    layout.addWidget(close)
    dialog.exec()
