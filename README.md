# ICU Patient Tracker

ICU Patient Tracker is a desktop application for veterinary ICU census management,
hospital-day charting, clinical tasks, SOAP notes, devices, reminders, search, analytics, and
account-based synchronization between a user's approved devices. Guided Day and Overnight Rounds operate on
the same patient records, with watch-cycle rechecks and explicit overnight SOAP promotion.

## Start here

- [Download the Windows or macOS app from Releases](https://github.com/magicjoe7s/Patient_Tracker_Application/releases)
- [Read or download the ICU Patient Tracker Quick Start Guide](docs/ICU-Patient-Tracker-Quick-Start-Guide.pdf)

The Quick Start Guide explains the main screen, charting workflow, SOAP notes, tasks, reminders,
backups, keyboard shortcuts, and recommended first-time setup without requiring readers to browse
the rest of this repository.

The supported application is the Python/PySide6 desktop release. Historical AutoHotkey material is
retained only as a migration and interface reference under [`docs/legacy`](docs/legacy/).

## Install on a Mac

See the [step-by-step Mac installation and quick-start guide](docs/MacQuickStart.md),
including checksum verification and **Privacy & Security > Open Anyway** for the
“developer cannot be verified” warning. Apple Silicon and macOS 13 or newer are required.
Update both Mac and Windows to compatible 0.1.5 clients before syncing updated records.

## Run the Windows application

For normal use, extract the complete release ZIP and run `ICU Patient Tracker.exe` from the
extracted `ICU Patient Tracker` directory. Do not copy the executable away from its `_internal`
directory.

Inside a development checkout, [Open ICU Patient Tracker.cmd](Open%20ICU%20Patient%20Tracker.cmd)
launches the current unpacked build from `dist-current/icu-bulk-add-hide-20261122/ICU Patient Tracker`.
Exit the previous running version from the system tray before reopening the launcher after an update.

Closing the main window hides the resident application. Use **Exit** from the system-tray menu for
a validated shutdown.

Saving before a patient/day or workspace handoff waits for an in-progress autosave and any
newer editor revisions queued during that save. If edits keep changing, the handoff stays
on the current context and reports that edits remain pending; save again before switching.
Save-error windows offer **Keep Editing**, **Retry Save**, and **Save Draft & Exit**.
The draft-exit option closes only after verifying the pending text in local recovery storage;
it does not commit the failed edit to the patient chart. The next launch offers the draft for
review. Recovered text stays paused until explicitly saved, and a successful manual save
resumes normal autosaving. If recovery storage cannot be verified, the app stays open.

### Global shortcuts

| Shortcut | Action |
|---|---|
| `Shift+Alt+I` | Show or hide the main window; in popup mode, restore/expand the popup or collapse it when active |
| `Alt+Shift+T` | Toggle the Task Board |
| `Alt+Shift+R` | Capture a diagnostic result for the selected patient day |
| `Ctrl+Alt+M` | Copy the selected patient's MRN, even when the popup is minimized or another program has focus |

The in-app **Menu > Help / Shortcuts** window is the authoritative shortcut and command reference.

### Busy-shift shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+G` | Go to patient: type part of a name or MRN, Enter opens the chart |
| `F8` / `Shift+F8` | Next / previous census patient with overdue, open, or pending tasks (opens Tasks) |
| `Ctrl+Alt+D` | Disposition menu: one letter applies Home, IMC, Active, admit to ICU/Wards, back to ER, Archive, Deceased |
| `Ctrl+1`…`Ctrl+7` | Chart, Note, Sandbox, Problems, Diagnostics, Devices, Tasks — the same keys in ICU, ER, and Hospitalist mode (ER has no Chart, so `Ctrl+1` opens APSO) |
| `Ctrl+Shift+D` | New Day: creates today's day immediately when the latest day was yesterday; hold Shift on the button to choose a date |
| `F10` | Show or hide the menu bar (it hides again after a menu command) |

The census shows an acuity colour swatch and open-work badges (overdue, to-dos, pending
diagnostics) on each row. The swatch turns blue once the latest day's note is copied to or
marked uploaded in the EMR; hover over the row to see the acuity. Choose **Sort: Triage** to list the sickest patients first, then
those waiting longest. Settings can turn off the automatic popup on small windows, the
minimize-on-result-capture behaviour, and the shortcut hint bar.

The application shortcut follows popup mode until you return to Main. Restoring the popup preserves
its active tab and draft. If opening or expanding it would put any part outside the monitor's usable
area, it moves to that monitor's left edge and fits within the screen, above the taskbar.

The Task Board opens its window before loading tasks. All four panes use one background read;
reopening displays the last loaded list while refreshing, with a visible loading status.
The board remembers which lists are checked, their order, divider sizes, and window size and
position across app restarts on this computer. Choose **Arrange Lists…** to switch between
a 2 x 2 grid, side-by-side lists, or a vertical stack, and use **Move Up / Move Down** to set
the list order. Drag the dividers to adjust space. Changes save automatically; each list's
**Hide completed** preference continues to be remembered too.
Each list has a compact quick-entry box: type a note and press **Enter**, or click **Add**.
The board shows the patient receiving the note; new entries go to that patient's latest
hospital day. Housekeeping is ready for typing when the board first opens. After adding,
the field clears and stays focused for the next note. Unsubmitted drafts stay with their
patient when switching charts during the session. **Edit** changes only the note text,
without priority or bucket questions. Housekeeping notes do not carry to the next day.

To return an existing patient from Home, IMC, or Archived to the active board, choose
**Readmit Patient…** above the census, search by name or MRN, select the patient, and choose
**Reactivate on Active Board**. The existing patient identity and historical chart are preserved.
Patient Search starts with **Active patients** selected. Toggle to **All patients** to include
patients in finished bins. **Entire chart** searches names, ID numbers (MRNs), and clinical text.
Choose **Problems** to search formal problem lists (titles, descriptions, assessments, plans, and
notes), daily and SOAP assessments, and Sandbox text across every hospital day, including resolved
problems and concerns without a formal problem entry. Searches ignore case, accept partial text,
and tolerate small spelling errors in queries or saved text. All query words must match within
the selected scope. Words of four to seven letters allow one edit; longer words allow two,
including swapped adjacent letters. Short words and numeric IDs require literal matches.
Medical synonyms optionally expands a bundled list of veterinary abbreviations and full terms.
The reactivation button is available for eligible inactive
patients. **Readmit Patient…** starts with **All patients** selected to find returning patients.

Choose **Browse All Patients…** in Patient Search to open a large, resizable patient browser.
It starts with every recorded patient, including inactive records, in a sortable table of
name, MRN, species, status, care mode, acuity, match type, and summary. Search the entire chart or problems
and combine status and care-mode filters (ER, ICU, or Inpatient). Inpatient corresponds to
the Hospitalist workflow. These tags reflect the patient's current care mode.
Select a row to preview demographics, the one-liner, and the latest hospital day's problem list,
including problem status and supporting details. Previewing does not change the open chart.
New text searches rank literal matches, similar spellings, synonyms, and synonyms with similar
spellings. **Why this patient matched** shows dated chart excerpts with highlighted words.
Use **Search help** for the supported synonym list and shortcuts such as
`mode:ER status:discharged problem:AKI`, `name:"Bailey Jones"`, and `assessment:pancreatitis`.
Quoted phrases use literal matching. Shortcuts combine with dropdown filters; explicit field
shortcuts search their named fields. See [Master Search](docs/MasterSearch.md) for examples and
synonym references. Column headings change sorting.
Drag the divider to resize the preview. Window size, position, column widths/order, sorting, and
divider position save automatically on this computer and restore after restarting the app.
**Ctrl+F** focuses search and **Down** moves from search into the list.
Press **Enter**, double-click a row, or choose **Open patient chart** to open the selected
record. Browsing and opening historical records preserves their admission status.

When saving a New Patient, an ID number already recorded opens that patient's existing chart
instead of creating a duplicate. Existing demographics, care mode, disposition, and chart history
are retained. A finished patient can then be readmitted with the reactivation controls.

Choose **Bulk Add Patients…** above the census (or **Menu > File > Bulk Add Patients**) to
enter several admissions in one list: name, six-digit ID number, species, code status, and
ICU / ER / Inpatient. Inpatient uses the Hospitalist workflow. Tab moves between fields;
**Add Row** extends the list and **Remove Selected Rows** removes unwanted entries.
Name is required; ID is optional and code status defaults to Unknown. **Add Patients**
(or **Ctrl+S**) saves the whole list and creates each patient's first hospital day.
Blank rows are ignored. Repeated or existing IDs block the entire batch, retaining the list
for correction. Use **Readmit Patient…** for an existing chart.

From any workspace, the patient popup, or the Task Board, **Alt+A** opens Problems
and starts a new problem for the currently selected patient in the free-form editor.
It saves outgoing drafts before switching. It is an in-app shortcut and does not
run while a modal dialog is open or while working in another application.
This editor shares its text and autosave with the Running Problem List in the patient summary.
Use one problem per line and indent supporting details. Select a problem in the list beneath
the editor to move it **Up** or **Down**, drag it to reorder, or change its status.

Carried ICU problems receive a daily relevance review. The patient summary, Problems tab,
and census show how many still need review. Choose **Review problems**, then confirm each
item with **Still relevant**, **Edit and confirm**, or **Resolve**. Progress saves immediately;
**Undo confirmation** reopens an individual review. Later edits retain the day's confirmation,
and each new hospital day starts a fresh review of carried problems. Newly entered problems
need no separate review that day. ER patients are excluded.

Marking the daily SOAP uploaded to the EMR (including copying it) shows a dismissible inline
reminder when carried problems still need review. Uploading and charting remain available.
Guided rounds' Problems **Open** action opens this same review for the bound hospital day.
Existing active ICU patients begin with their latest day; earlier days are left out of review.
Review metadata is included in backups and patient synchronization; update all syncing devices
to this release so they can read the added fields.

The normal hourly popup stays hidden when no work is pending. Snoozed reminders recheck
pending work before reappearing.
SOAP headings place the day number once, directly after **Day** (for example,
`# Day 2 ICU Hospitalization (9a 11/08/2026 – 9a 11/09/2026)`). Existing generated headings
with a misplaced second number are repaired when opened, preserving the remaining note.
New ICU SOAP notes use the AM/PM template with Patient Status, Active Problem List,
Instrumentation, and optional ICU Diagnostics, POCUS, and Ins & Outs sections. The shared
charting fields synchronize with AM exam findings, treatment changes, and clinical assessment;
PM notes and separate POCUS text are preserved during refresh. Existing saved notes retain
their layout and remain compatible with shared-field updates.
At **9 a.m. and 9 p.m. local time**, a **Housekeeping reminder** replaces the normal hourly
popup and lists only open housekeeping tasks for admitted patients. Tasks can be completed
directly from the checklist, and **Snooze 5 minutes** brings the housekeeping popup back.
An empty housekeeping checklist closes after three seconds. The app must be running.
**Shift+Alt+I** retains the window's size, position, and maximized state when toggling it.
Choose **Windows 95** in **Settings > Theme** for silver controls, beveled buttons, navy
selection, and a teal background. Selected task rows use darker gray with black text for readability.
Dark and light themes remain available.
The Windows 95 theme uses Microsoft Sans Serif for correct display of Unicode medical
symbols, including subscripts and superscripts pasted by AutoHotkey.

In **Sandbox**, a line such as `- [ ] Recheck PCV` automatically becomes a task on autosave.
Changing it to `- [x] Recheck PCV` completes the task; changing it back reopens it.
Checking or unchecking the task in the task tracker updates the Sandbox checkbox as well,
including in the Sandbox pop-out. Ordinary notes, empty checkboxes, `#INPUT#` placeholders,
and fenced code examples are left as text. Removing a checkbox line retains its task record.

The patient popup shares the main window’s registered shortcuts, including
**Ctrl+Shift+D** or **Alt+N** for a new hospital day. Day creation and navigation
save outgoing drafts and keep the popup on the selected patient/day.
**Ctrl+1** through **Ctrl+7** and **Ctrl+9** select the corresponding main workspace
section; sections without a popup editor open in Main. Pin and size shortcuts
apply to the popup. **F1** opens the complete shortcut list from either window.

In SOAP/APSO templates, Tab resolves `#INPUT#[prefix /choice 1 /choice 2]` by
showing only the choices as numbered options and retaining the prefix in the output.
For example, `#INPUT#[### ICU Diagnostics:/NE /#INPUT#]` offers **1. NE** and
**2. #INPUT#**, producing `### ICU Diagnostics: NE` or a free-text input after the
heading. A blank prefix adds no text. Cancel leaves the complete placeholder unchanged.
The same behavior applies in the patient popup and with Shift+Tab.

The patient popup follows the selected editor, including **Sandbox**, when opened with
**Ctrl+P** or by shrinking the main window. Use the labeled tabs or **Ctrl+Tab** /
**Ctrl+Shift+Tab** to switch editors. All patients have **Problems** and **Sandbox** tabs. ICU patients have **SOAP**,
ER patients have **APSO**, and Hospitalist patients have **Daily Clinical Summary**.
The popup Problems tab shares the main window’s editor, ordering, status, and review
controls. Problem edits update the matching note and note edits update the problem list.
Choose **ICU**, **ER**, or **Hospitalist** when creating a patient, or change the mode
in the day workspace. Changing mode retains existing notes and chart history.
Hospitalist problems carry forward to the next hospital day; ER problems start fresh. Drag the patient header
to move the floating window, or use its bottom-right grip to resize it. **Min**
(**Alt+M**) collapses it to a small floating box; **Full** restores your editing size.
**Copy to EMR** copies the patient's SOAP, APSO, or Daily Clinical Summary from any popup
tab and marks it uploaded; with minimize-after-copy enabled it collapses the popup.
Click the MRN beside the day, or press **Ctrl+Alt+M** (also in Main), to copy only the MRN.
**Ctrl+Alt+P** toggles keeping it above other windows (on by default), and **Main**
returns to the full workspace. Note edits update the chart silently; a notice appears only
when they collide with other chart edits. **Undo Last Note Change** in the command palette
reverts the last update.

## Storage and safety

Application data is device-local under `%LOCALAPPDATA%\ICUPatientTracker` by default. This includes
the SQLite database, configuration, logs, backups, recovery data, and sync connection settings.
The current database revision is `0020_merge_device_placement`.
On macOS, the corresponding location is `~/Library/Application Support/ICUPatientTracker`.

- Do not place the live SQLite database in a cloud-synchronized folder.
- Use **File > Create Backup** and **File > Restore Backup** for verified database protection.
- Unsaved editor text is captured in a device-local recovery snapshot.
- Release archives contain no clinical data.

## Synchronization

The current production synchronization path uses Supabase. Local work remains available offline;
saved changes are queued and synchronized in the background after an invited account signs in.
Installations enroll automatically, so there is no named-computer selection. Conflicting
patient versions require an explicit local-or-server choice and are never silently merged.

See [Supabase setup](docs/SupabaseSetup.md) for device pairing and operating guidance and
[Sync architecture](docs/SyncArchitecture.md) for the security and data-flow design.

## Develop locally

Requirements: Windows and Python 3.12 or newer.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m icu_patient_tracker.main
```

Run the quality checks with:

```powershell
python -m ruff check src tests
python -m mypy src/icu_patient_tracker
python -m pytest -q
```

## Build the Windows release

```powershell
.\scripts\build_release.ps1
```

The release pipeline runs linting, strict type checking, tests, PyInstaller packaging, a disposable
packaged smoke test, ZIP creation, and SHA-256 generation. Its canonical user artifact is:

```text
dist/icu-patient-tracker-<version>-windows-x64.zip
```

Use `-SkipTests` only for packaging iteration after the same source state has already passed the
full checks. See [Windows release process](docs/Release.md) for clean-machine acceptance.

## Build the macOS release

The macOS application must be built on macOS. On an Apple Silicon Mac with Python 3.12 or newer:

```bash
bash scripts/build_macos.sh
```

This produces a native `.dmg`; signing and notarization require an Apple Developer identity. A
manual GitHub Actions workflow can also create an unsigned Apple Silicon test build. See the
[macOS release process](docs/macOSRelease.md) for compatibility, signing, and acceptance details.

Version tags matching `pyproject.toml` trigger the combined GitHub release workflow. It publishes
the verified Windows ZIP and Apple Silicon DMG together on the repository's Releases page.

## Project map

| Path | Purpose |
|---|---|
| `src/icu_patient_tracker/domain` | Clinical domain model and validation |
| `src/icu_patient_tracker/services` | Application workflows |
| `src/icu_patient_tracker/persistence` | SQLite repositories, migrations, backup, and recovery |
| `src/icu_patient_tracker/ui`, `dialogs`, `widgets` | PySide6 desktop presentation |
| `src/icu_patient_tracker/sync` | Production Supabase transport, authentication, and contracts |
| `tests` | Domain, persistence, service, sync, release, and UI verification |
| `deployment/supabase` | Supabase schema and verification scripts |
| `assets/design` | Non-runtime design masters, including the application-icon source |
| `docs` | Current architecture, operations, migration, and design documentation |
| `docs/legacy` | Historical AutoHotkey references and screenshots |

## Documentation

- [Architecture](docs/Architecture.md)
- [Data model](docs/DataModel.md)
- [Persistence](docs/Persistence.md)
- [Migration strategy](docs/MigrationStrategy.md)
- [Legacy import](docs/LegacyImport.md)
- [Supabase setup](docs/SupabaseSetup.md)
- [Sync architecture](docs/SyncArchitecture.md)
- [Release process](docs/Release.md)
- [UI style guide](docs/UIStyleGuide.md)

Historical documents describe the pre-Python application and are not operating instructions for
the current release.
