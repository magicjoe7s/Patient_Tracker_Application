"""Background network jobs and GUI-thread reconciliation for automatic sync."""

from __future__ import annotations

import json
import logging
import platform
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from icu_patient_tracker.app.account_profile import request_profile_reset
from icu_patient_tracker.services.clinical_sync_service import ClinicalSyncService, SyncConflict
from icu_patient_tracker.sync.credentials import create_token_store
from icu_patient_tracker.sync.project import PROJECT_URL, PUBLISHABLE_KEY
from icu_patient_tracker.sync.supabase_auth import SupabaseAuth
from icu_patient_tracker.sync.supabase_gateway import (
    SupabaseAccountGateway,
    SupabaseSyncGateway,
)
from icu_patient_tracker.sync.validation import validate_change_page
from icu_patient_tracker.ui.controller import PresentationController
from icu_patient_tracker.ui.reentrancy import non_reentrant
from icu_patient_tracker.ui.sync_preview import (
    compare_snapshots,
    describe_snapshot,
    patient_name,
    recommended_source,
)


class _NetworkJob(QThread):
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(self, operation: Callable[[], Any], parent: QObject) -> None:
        super().__init__(parent)
        self.operation = operation

    def run(self) -> None:
        try:
            self.result_ready.emit(self.operation())
        except Exception as error:
            # Never surface request bodies, tokens or database parameters.
            from icu_patient_tracker.sync.http_gateway import SyncTransportError
            from icu_patient_tracker.sync.supabase_auth import SignInRequired

            safe_message = (
                str(error)
                if isinstance(error, (SignInRequired, SyncTransportError))
                else "Unexpected sync error; local changes remain saved. Contact support."
            )
            logging.getLogger(__name__).warning("Sync request failed: %s", safe_message)
            self.failed.emit(safe_message)
        finally:
            self.operation = lambda: None


class QtSyncAdapter(QObject):
    """Network work never runs on Qt's UI thread or holds an SQLite transaction."""

    AUTOMATIC_SYNC_INTERVAL_MS = 12 * 60 * 60 * 1000

    def __init__(
        self,
        service: ClinicalSyncService,
        controller: PresentationController,
        window: Any,
        config_path: Path,
        *,
        account_required: bool = False,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        super().__init__(window)
        self.service = service
        self.controller = controller
        self.window = window
        self.path = config_path.parent / "sync_connection.json"
        self.device_id = uuid4()
        self.device_label = self._default_device_label()
        self.workspace_id: UUID | None = None
        self.user_id = ""
        self.credential_target = f"account-device/{self.device_id}"
        self.email = ""
        self.last_error = ""
        self.enabled = False
        self.auth: SupabaseAuth | None = None
        self.account_gateway: SupabaseAccountGateway | None = None
        self.gateway: SupabaseSyncGateway | None = None
        self.job: _NetworkJob | None = None
        self.stopped = False
        self.reviewing = False
        self._monotonic = monotonic
        self._now = now
        self._last_automatic_sync_at: float | None = None
        self._last_automatic_wall_time: datetime | None = None
        self._last_completed_sync_at: datetime | None = None
        self.account_required = account_required
        self.locked = account_required
        self.button = QPushButton("Sync: Set up")
        self.button.setAccessibleName("Sync status and settings")
        self.button.clicked.connect(self.show_settings)
        self.sync_now_button = QPushButton("Sync now")
        self.sync_now_button.setAccessibleName("Sync patients now")
        self.sync_now_button.setToolTip("Sync saved patient changes without signing in again")
        self.sync_now_button.setEnabled(False)
        self.sync_now_button.clicked.connect(lambda: self.tick(manual=True))
        window.statusBar().addPermanentWidget(self.sync_now_button)
        window.statusBar().addPermanentWidget(self.button)
        self.timer = QTimer(self)
        self.timer.setInterval(self.AUTOMATIC_SYNC_INTERVAL_MS)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self._update_sync_tooltip()
        try:
            if self.path.exists():
                config = json.loads(self.path.read_text(encoding="utf-8"))
                self.email = config.get("email", "")
                if config.get("version") == 2:
                    self.device_id = UUID(config["device_id"])
                    workspace = str(config.get("workspace_id") or "")
                    self.workspace_id = UUID(workspace) if workspace else None
                    self.user_id = str(config.get("user_id") or "")
                    if self.user_id:
                        UUID(self.user_id)
                    self.device_label = str(config.get("device_label") or self.device_label)
                    self.credential_target = str(
                        config.get("credential_target") or f"account-device/{self.device_id}"
                    )
                else:
                    identity = self.service.identity()
                    if identity is None:
                        raise ValueError("Legacy connection has no local sync identity")
                    self.device_id, self.workspace_id = identity
                    self.device_label = str(config.get("device") or self.device_label)
                    self.credential_target = f"{self.workspace_id}/{self.device_id}"
                self.enabled = config.get("enabled") is True
                self._connect_objects()
                if self.auth is not None and self.auth.has_saved_session():
                    self._set_locked(False)
                self.button.setText("Sync: Paused")
                if self.enabled:
                    self.sync_now_button.setEnabled(True)
                    self.button.setText("Sync: Connecting")
                    QTimer.singleShot(2000, self.tick)
        except (OSError, RuntimeError, ValueError, KeyError):
            self.enabled = False
            self.button.setText("Sync: Setup required")
        if self.account_required and self.locked:
            self._set_locked(True)
            QTimer.singleShot(0, self.show_settings)

    @staticmethod
    def _default_device_label() -> str:
        label = " ".join(platform.node().split())[:100]
        return label or f"{platform.system() or 'Computer'} device"

    def _connect_objects(self) -> None:
        self.auth = SupabaseAuth(
            PROJECT_URL, PUBLISHABLE_KEY, create_token_store(self.credential_target)
        )
        self.account_gateway = SupabaseAccountGateway(
            PROJECT_URL,
            publishable_key=PUBLISHABLE_KEY,
            access_token_provider=self.auth.access_token,
        )
        self.gateway = (
            SupabaseSyncGateway(
                PROJECT_URL,
                publishable_key=PUBLISHABLE_KEY,
                access_token_provider=self.auth.access_token,
                workspace_id=self.workspace_id,
                device_id=self.device_id,
            )
            if self.workspace_id is not None
            else None
        )

    def _new_connection(self) -> tuple[SupabaseAuth, SupabaseAccountGateway]:
        auth = SupabaseAuth(
            PROJECT_URL,
            PUBLISHABLE_KEY,
            create_token_store(self.credential_target),
        )
        account_gateway = SupabaseAccountGateway(
            PROJECT_URL,
            publishable_key=PUBLISHABLE_KEY,
            access_token_provider=auth.access_token,
        )
        return auth, account_gateway

    def _save_connection(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 2,
                    "device_id": str(self.device_id),
                    "device_label": self.device_label,
                    "workspace_id": str(self.workspace_id) if self.workspace_id else "",
                    "user_id": self.user_id,
                    "credential_target": self.credential_target,
                    "enabled": self.enabled,
                    "email": self.email,
                    "locked": self.locked,
                }
            ),
            encoding="utf-8",
        )
        temporary.replace(self.path)

    def _initialize_local(self) -> None:
        if self.workspace_id is None:
            raise ValueError("The account workspace has not been established.")
        self.service.initialize(self.device_label, self.device_id, self.workspace_id)

    def _set_locked(self, locked: bool) -> None:
        self.locked = locked
        if hasattr(self.window, "set_account_locked"):
            self.window.set_account_locked(locked)
        else:
            central = self.window.centralWidget()
            if central is not None:
                central.setEnabled(not locked)
        if locked:
            self.sync_now_button.setEnabled(False)
            self.button.setText("Account: Sign in required")

    def _start_job(self, operation: Callable[[], Any], success: Callable[[Any], None]) -> None:
        if self.stopped or self.job is not None:
            return
        job = _NetworkJob(operation, self)
        self.job = job
        self.sync_now_button.setEnabled(False)
        job.result_ready.connect(
            lambda result: success(result)
            if not self.stopped and self.job is job else None
        )
        job.failed.connect(
            lambda message: self._show_failure(message)
            if not self.stopped and self.job is job else None
        )
        job.finished.connect(lambda: self._job_finished(job))
        job.start()

    def _show_failure(self, message: str) -> None:
        self.last_error = message
        self.button.setText("Sync: Failed — click for details")
        self.button.setToolTip(message + "\nOpen Sync for details and sign-in.")

    def _job_finished(self, job: _NetworkJob) -> None:
        job.deleteLater()
        if self.job is not job:
            return
        self.job = None
        self.sync_now_button.setEnabled(self.enabled and not self.stopped)

    def tick(self, *, manual: bool = False, continuation: bool = False) -> None:
        """Run one sync cycle, throttling only automatic top-level attempts."""
        if self.stopped or not self.enabled or self.job is not None or self.reviewing:
            return
        now = self._monotonic()
        if (
            not manual
            and not continuation
            and self._last_automatic_sync_at is not None
            and now - self._last_automatic_sync_at < self.AUTOMATIC_SYNC_INTERVAL_MS / 1000
        ):
            remaining_seconds = self.AUTOMATIC_SYNC_INTERVAL_MS / 1000 - (
                now - self._last_automatic_sync_at
            )
            QTimer.singleShot(max(1, int(remaining_seconds * 1000) + 1), self.tick)
            return
        if self.controller.context.is_dirty:
            if not manual:
                QTimer.singleShot(60_000, self.tick)
                return  # Keep automatic sync away from an active typing session.
            if not self.controller.flush_pending():
                self.button.setText("Sync: Waiting for local save")
                return
        try:
            if self.workspace_id is None:
                return
            operations, cursor = self.service.prepare(self.device_id)
            gateway = self.gateway
            if gateway is None:
                return
            if not manual and not continuation:
                self._last_automatic_sync_at = now
                self._last_automatic_wall_time = self._now()
                self._update_sync_tooltip()
            self.button.setText("Sync: Syncing")

            def exchange() -> Any:
                results = (
                    gateway.push(
                        workspace_id=str(self.workspace_id),
                        device_id=str(self.device_id),
                        operations=operations,
                    )
                    if operations
                    else ()
                )
                page = gateway.changes(workspace_id=str(self.workspace_id), after=cursor)
                validate_change_page(cursor, page.changes, page.next_cursor, page.has_more)
                return results, page

            def finish(result: Any) -> None:
                try:
                    # Save edits typed during the request before applying remote data.
                    if not self.controller.flush_pending():
                        self.button.setText("Sync: Waiting for local save")
                        return
                    results, page = result
                    changed, queued, conflicts = self.service.finish(
                        operations, results, page, self.device_id
                    )
                    self.last_error = ""
                    self.button.setText(
                        f"Sync: {conflicts} conflicts"
                        if conflicts
                        else f"Sync: {queued} queued"
                        if queued
                        else "Sync: Syncing"
                        if page.has_more
                        else "Sync: Synced"
                    )
                    if changed:
                        self._refresh_views()
                    if page.has_more or (queued and not conflicts):
                        QTimer.singleShot(
                            1000,
                            lambda: self.tick(manual=manual, continuation=True),
                        )
                    elif not conflicts:
                        self._last_completed_sync_at = self._now()
                        self._update_sync_tooltip()
                except Exception as error:
                    logging.getLogger(__name__).warning(
                        "Local sync reconciliation failed: %s", type(error).__name__
                    )
                    self._show_failure(
                        "Downloaded changes could not be applied locally. "
                        "Your local data was preserved; review conflicts or contact support."
                    )

            self._start_job(exchange, finish)
        except Exception as error:
            logging.getLogger(__name__).warning(
                "Local sync preparation failed: %s", type(error).__name__
            )
            self._show_failure(
                "Local changes could not be prepared for sync. "
                "Your data was preserved; contact support."
            )

    def _update_sync_tooltip(self) -> None:
        last = (
            self._last_completed_sync_at.strftime("%I:%M %p").lstrip("0")
            if self._last_completed_sync_at is not None
            else "Not yet synced"
        )
        next_sync = (
            (self._last_automatic_wall_time + timedelta(hours=12)).strftime("%I:%M %p").lstrip("0")
            if self._last_automatic_wall_time is not None
            else "After connection"
        )
        self.button.setToolTip(
            f"Last completed: {last}\nNext automatic attempt: {next_sync}\n"
            "Use Sync now for an immediate check; open status for settings."
        )

    def _refresh_views(self) -> None:
        context = self.controller.context
        patient_id, day_id = self.service.selection(context.patient_id, context.hospital_day_id)
        if patient_id != context.patient_id:
            self.controller.select_patient(patient_id)
        elif day_id != context.hospital_day_id:
            context.select_day(day_id)
        self.controller.context_changed.emit(context)
        self.window.patient_panel.refresh()
        self.window.workspace.refresh()
        self.window._refresh_task_views("", "synced")

    @non_reentrant
    def show_settings(self) -> None:
        if self.stopped:
            return
        if self.job is not None:
            self.window.statusBar().showMessage(
                "A sync request is finishing. Try again shortly.", 5000
            )
            return
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Sync between computers")
        layout = QVBoxLayout(dialog)
        layout.addWidget(
            QLabel(
                "Sign in with an invited tracker account. This computer joins that account "
                "automatically; there is no computer profile to select.\n"
                "A remembered login keeps the local cache available offline. Signing out "
                "locks the clinical workspace on this computer."
            )
        )
        form = QFormLayout()
        email = QLineEdit()
        email.setText(self.email)
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("This computer", QLabel(self.device_label))
        form.addRow("Tracker Auth email", email)
        form.addRow("Tracker Auth password", password)
        layout.addLayout(form)
        label = QLabel(f"Sync issue: {self.last_error}" if self.last_error else self.button.text())
        label.setWordWrap(True)
        layout.addWidget(label)
        connect = QPushButton("Sign in")
        sync_now = QPushButton("Sync now")
        sync_now.setEnabled(self.enabled)
        pause = QPushButton("Pause syncing" if self.enabled else "Resume syncing")
        review = QPushButton("Review conflicts")
        devices = QPushButton("Manage account devices")
        devices.setEnabled(bool(self.user_id and self.workspace_id))
        signout = QPushButton("Sign out and lock this computer")
        reset_profile = QPushButton("Archive and reset local account profile")
        for button in (
            sync_now,
            connect,
            pause,
            review,
            devices,
            signout,
            reset_profile,
        ):
            layout.addWidget(button)

        def remember_email() -> None:
            self.email = email.text().strip()
            try:
                self._save_connection()
            except OSError:
                label.setText("Could not save the email on this computer.")

        email.editingFinished.connect(remember_email)

        def schedule_profile_reset() -> bool:
            if not self.controller.flush_pending():
                label.setText("Save pending changes before archiving this profile.")
                return False
            request_profile_reset(self.path.parent)
            dialog.accept()
            QMessageBox.information(
                self.window,
                "Local profile archived on restart",
                "The app will close. Reopen it, then sign in to start with an empty "
                "account-linked database. The previous profile will be retained under "
                "archived-profiles.",
            )
            QTimer.singleShot(0, self.window.exit_requested.emit)
            return True

        def login() -> None:
            remember_email()
            if not email.text().strip() or not password.text():
                label.setText("Enter your tracker email and password.")
                return
            if self.service.identity() is None and self.service.has_clinical_data():
                choice = QMessageBox.question(
                    dialog,
                    "Link existing patient records",
                    "This computer already has local patient records. Choose Yes to upload "
                    "them to the account after sign-in. Choose No to archive this local "
                    "profile and restart with an empty database.",
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if choice == QMessageBox.StandardButton.Cancel:
                    return
                if choice == QMessageBox.StandardButton.No:
                    schedule_profile_reset()
                    return
            try:
                auth, account_gateway = self._new_connection()
            except Exception as error:
                label.setText(str(error))
                return
            login_email, login_password = email.text(), password.text()
            password.clear()
            dialog.accept()
            self.button.setText("Sync: Signing in")

            def authenticate() -> Any:
                from icu_patient_tracker.sync.supabase_auth import SignInRequired

                identity = auth.sign_in(login_email, login_password)
                if self.user_id and identity.user_id != self.user_id:
                    auth.sign_out()
                    raise SignInRequired(
                        "This computer is bound to another tracker account. Archive and reset "
                        "the local profile before using a different account."
                    )
                bootstrap = account_gateway.bootstrap(self.device_id, self.device_label)
                if bootstrap.device_status != "active":
                    auth.sign_out()
                    raise SignInRequired(
                        "This computer was revoked. Reset its local profile to enroll it again."
                    )
                return identity, bootstrap

            def connected(result: Any) -> None:
                identity, bootstrap = result
                previous_workspace = self.workspace_id
                self.workspace_id = UUID(bootstrap.workspace_id)
                try:
                    self._initialize_local()
                except Exception:
                    self.workspace_id = previous_workspace
                    logging.getLogger(__name__).warning(
                        "Account binding did not match the local sync database"
                    )
                    self._show_failure(
                        "This database is already bound to another account or device. "
                        "The previous local profile was kept."
                    )
                    return
                self.user_id = identity.user_id
                self.email = identity.email or self.email
                self.auth = auth
                self.account_gateway = account_gateway
                self.gateway = SupabaseSyncGateway(
                    PROJECT_URL,
                    publishable_key=PUBLISHABLE_KEY,
                    access_token_provider=auth.access_token,
                    workspace_id=self.workspace_id,
                    device_id=self.device_id,
                )
                self.last_error = ""
                self.enabled = True
                self._set_locked(False)
                self._save_connection()
                self.button.setText("Sync: Signed in; checking")
                QTimer.singleShot(1000, lambda: self.tick(manual=True))

            self._start_job(authenticate, connected)

        def toggle() -> None:
            if self.auth is None:
                label.setText("Sign in first.")
                return
            self.enabled = not self.enabled
            self._save_connection()
            self.sync_now_button.setEnabled(self.enabled)
            self.button.setText("Sync: Connecting" if self.enabled else "Sync: Paused")
            dialog.accept()
            if self.enabled:
                QTimer.singleShot(0, self.tick)

        def synchronize() -> None:
            dialog.accept()
            QTimer.singleShot(0, lambda: self.tick(manual=True))

        def forget() -> None:
            if self.auth is not None:
                self.auth.sign_out()
            self.enabled = False
            self._set_locked(True)
            self._save_connection()
            dialog.accept()

        connect.clicked.connect(login)
        sync_now.clicked.connect(synchronize)
        pause.clicked.connect(toggle)

        def manage_devices() -> None:
            dialog.accept()
            self.show_devices()

        devices.clicked.connect(manage_devices)
        signout.clicked.connect(forget)

        def reset_bound_profile() -> None:
            if QMessageBox.question(
                dialog,
                "Archive and reset local profile",
                "Archive this computer's database, backups, recovery snapshot, and account "
                "connection, then close the app? Cloud data is not deleted.",
            ) == QMessageBox.StandardButton.Yes:
                schedule_profile_reset()

        reset_profile.clicked.connect(reset_bound_profile)

        def review_all() -> None:
            dialog.accept()
            self.review_conflicts()

        review.clicked.connect(review_all)
        previous_reviewing = self.reviewing
        self.reviewing = True
        try:
            dialog.exec()
        finally:
            self.reviewing = previous_reviewing

    @non_reentrant
    def show_devices(self) -> None:
        if self.stopped or self.job is not None:
            return
        if self.account_gateway is None or self.workspace_id is None:
            QMessageBox.information(self.window, "Account devices", "Sign in first.")
            return
        account_gateway = self.account_gateway
        workspace_id = self.workspace_id
        self.button.setText("Sync: Loading devices")

        def present(items: Any) -> None:
            self.button.setText("Sync: Synced" if self.enabled else "Sync: Paused")
            dialog = QDialog(self.window)
            dialog.setWindowTitle("Account devices")
            layout = QVBoxLayout(dialog)
            layout.addWidget(
                QLabel(
                    "Signed-in computers join automatically. Revocation stops future cloud "
                    "sync but cannot erase records already cached on that computer."
                )
            )
            listing = QListWidget()
            for item in items:
                status = "revoked" if item.revoked_at else "active"
                current = " — this computer" if item.device_id == str(self.device_id) else ""
                row = QListWidgetItem(
                    f"{item.label}{current}\n{status}; last seen "
                    f"{item.last_seen_at.astimezone().strftime('%Y-%m-%d %I:%M %p')}"
                )
                row.setData(Qt.ItemDataRole.UserRole, item.device_id)
                if item.revoked_at is not None:
                    row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                listing.addItem(row)
            layout.addWidget(listing)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            revoke = buttons.addButton(
                "Revoke selected device", QDialogButtonBox.ButtonRole.ActionRole
            )
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)

            def revoke_selected() -> None:
                selected = listing.currentItem()
                if selected is None:
                    return
                device_id = UUID(str(selected.data(Qt.ItemDataRole.UserRole)))
                if (
                    QMessageBox.question(
                        dialog,
                        "Revoke device",
                        "Stop this computer from synchronizing with the account?",
                    )
                    != QMessageBox.StandardButton.Yes
                ):
                    return
                dialog.accept()

                def revoked(_result: Any) -> None:
                    if device_id == self.device_id:
                        if self.auth is not None:
                            self.auth.sign_out()
                        self.enabled = False
                        self._set_locked(True)
                        self._save_connection()
                    QMessageBox.information(
                        self.window, "Account devices", "The device has been revoked."
                    )

                self._start_job(lambda: account_gateway.revoke(workspace_id, device_id), revoked)

            revoke.clicked.connect(revoke_selected)
            dialog.exec()

        self._start_job(lambda: account_gateway.devices(workspace_id), present)

    @non_reentrant
    def review_conflicts(self) -> None:
        if self.stopped:
            return
        if not self.controller.flush_pending():
            return
        conflicts = self.service.conflicts()
        if not conflicts:
            QMessageBox.information(self.window, "Sync conflicts", "No unresolved conflicts.")
            return
        previous_reviewing = self.reviewing
        self.reviewing = True
        try:
            for conflict in conflicts:
                self._review_one(conflict)
        finally:
            self.reviewing = previous_reviewing

    @non_reentrant
    def _review_one(self, conflict: SyncConflict) -> None:
        local, revision = self.service.local_version(conflict.entity_id)
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Review patient sync conflict")
        dialog.resize(1100, 760)
        layout = QVBoxLayout(dialog)
        local_name = patient_name(local)
        server_name = patient_name(conflict.server_payload)
        patient = local_name if local_name == server_name else f"{local_name} / {server_name}"
        patient_label = QLabel(f"Patient: {patient}")
        patient_label.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(patient_label)
        layout.addWidget(
            QLabel(
                "Compare every discrepancy below, then choose which complete patient version "
                "to keep. The suggestion is based on the latest recorded edit time; review the "
                "clinical values before accepting it."
            )
        )
        differences = QPlainTextEdit()
        differences.setAccessibleName(f"Discrepancies for {patient}")
        differences.setReadOnly(True)
        differences.setPlainText(compare_snapshots(local, conflict.server_payload))
        layout.addWidget(differences, 3)

        columns = QHBoxLayout()
        for title, payload in (
            ("Complete version — this computer", local),
            ("Complete version — other computer / server", conflict.server_payload),
        ):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            text = QPlainTextEdit()
            text.setReadOnly(True)
            text.setPlainText(describe_snapshot(payload))
            column.addWidget(text)
            columns.addLayout(column)
        layout.addLayout(columns)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        suggestion = recommended_source(local, conflict.server_payload)
        local_text = "Keep this computer"
        server_text = "Use other computer / server"
        if suggestion == "local":
            local_text += " — suggested (most recent)"
        elif suggestion == "server":
            server_text += " — suggested (most recent)"
        keep_local = buttons.addButton(local_text, QDialogButtonBox.ButtonRole.AcceptRole)
        keep_server = buttons.addButton(server_text, QDialogButtonBox.ButtonRole.AcceptRole)
        keep_local.setDefault(suggestion == "local")
        keep_server.setDefault(suggestion == "server")
        buttons.rejected.connect(dialog.reject)

        def resolve(local_choice: bool) -> None:
            try:
                if not self.controller.flush_pending():
                    return
                self.service.resolve(conflict, local_choice, revision)
                self._refresh_views()
                dialog.accept()
            except Exception:
                QMessageBox.warning(
                    dialog, "Conflict changed", "Reopen this conflict to review the latest values."
                )

        keep_local.clicked.connect(lambda: resolve(True))
        keep_server.clicked.connect(lambda: resolve(False))
        layout.addWidget(buttons)
        dialog.exec()

    def sync_before_shutdown(self) -> bool:
        """Make one final, complete sync attempt after pending edits are saved."""
        if self.stopped or not self.enabled or self.gateway is None:
            return True

        # Let an exchange that was already in flight reconcile its response before
        # taking a final snapshot of the local outbox and server cursor.
        self.timer.stop()
        if self.job is not None:
            self.job.wait()
            QCoreApplication.processEvents()
            if self.job is not None:
                logging.getLogger(__name__).warning(
                    "Final sync skipped because the active sync could not finish cleanly"
                )
                return False

        try:
            if not self.controller.flush_pending():
                logging.getLogger(__name__).warning(
                    "Final sync skipped because pending local changes could not be saved"
                )
                return False

            if self.workspace_id is None:
                return True
            device_id = self.device_id
            while True:
                operations, cursor = self.service.prepare(device_id)
                results = (
                    self.gateway.push(
                        workspace_id=str(self.workspace_id),
                        device_id=str(self.device_id),
                        operations=operations,
                    )
                    if operations
                    else ()
                )
                page = self.gateway.changes(workspace_id=str(self.workspace_id), after=cursor)
                validate_change_page(cursor, page.changes, page.next_cursor, page.has_more)
                _changed, queued, conflicts = self.service.finish(
                    operations, results, page, device_id
                )
                # A delayed retry can be included in the queued count without
                # being returned by prepare(). Do not spin during shutdown when
                # there is no operation that can be sent yet.
                if conflicts or (not page.has_more and (not queued or not operations)):
                    break

            self.last_error = ""
            self._last_completed_sync_at = self._now()
            self.button.setText(f"Sync: {conflicts} conflicts" if conflicts else "Sync: Synced")
            self._update_sync_tooltip()
            logging.getLogger(__name__).info("Final shutdown sync completed")
            return True
        except Exception as error:
            # Shutdown remains safe and local-first when the network is unavailable.
            logging.getLogger(__name__).warning(
                "Final shutdown sync failed; local changes remain queued: %s",
                type(error).__name__,
            )
            return False

    def stop(self) -> None:
        self.stopped = True
        self.timer.stop()
        if self.job is not None:
            self.job.wait()  # Only during shutdown; HTTP requests have finite timeouts.
