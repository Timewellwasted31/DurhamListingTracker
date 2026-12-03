"""Setting up the recovery email: the email that tells the user the computer's new address when
the home's internet address changes, so the phone app can reconnect away from home (addressmail).

The form is shared by the first-run setup wizard and the phone pairing window."""

from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QDialog, QGridLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

DIALOG_WIDTH = 460

INTRO = (
    "Your internet provider changes your home's address now and then. Away from home, the "
    "phone app can't find the new one by itself, so this computer can email it to you: copy it "
    "from the email, then tap Enter new address in the app.\n\n"
    "The email is sent through your own email account. It needs an app password: a separate "
    "password for this app that your account makes for you in its security settings (Gmail: "
    "myaccount.google.com/apppasswords, with 2-Step Verification on). The password stays on this "
    "computer, encrypted, and only goes to your email provider's mail server.\n\n"
    "Gmail, Yahoo, iCloud, AOL and others are set up for you; for another provider, type its "
    "outgoing (SMTP) server below. Outlook and Hotmail may not allow apps to send this way: if "
    "so, send from another account and put your Hotmail address in Send to."
)

_FIELD = (
    "QLineEdit { background: #242444; color: #e8e8f0; border: 1px solid #2d2d5e; "
    "border-radius: 6px; padding: 6px 8px; font-size: 13px; }"
)
_BUTTON = (
    "QPushButton { background: #333; color: #fff; border: none; border-radius: 6px; "
    "padding: 8px 16px; font-size: 13px; } QPushButton:hover { background: #444; }"
    "QPushButton:disabled { color: #777; }"
)
OK, WARN, BAD, MUTED = "#8fd18f", "#f0a35e", "#f07a7a", "#888"


class _Done(QObject):
    finished = Signal(str)  # empty when it worked, else what went wrong


def current_server_url() -> str:
    """The computer's most widely reachable address, as the phone pairing offers it."""
    from listingtracker.remote import HTTP_PORT
    from listingtracker.ui.pair_dialog import _fetch_pair_info
    info = _fetch_pair_info(HTTP_PORT)
    urls = info.get("urls") or []
    return urls[0] if urls else ""


class AddressMailForm(QWidget):
    """Email account fields, a test email and a switch-off. `resized` fires when the status
    text changes length, so a dialog around it can fit its height."""

    resized = Signal()

    def __init__(self, parent=None, url: Callable[[], str] = current_server_url, intro: bool = True,
                 with_off: bool = True):
        super().__init__(parent)
        from listingtracker import addressmail
        self._url = url
        self.tested = addressmail.configured()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        if intro:
            text = QLabel(INTRO)
            text.setWordWrap(True)
            text.setStyleSheet("font-size: 12px; color: #bbb;")
            layout.addWidget(text)

        self.email = QLineEdit(addressmail.email_address())
        self.email.setPlaceholderText("Your email address")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText(
            "App password (saved, encrypted)" if addressmail.configured() else "App password")
        recipient = addressmail.recipient()
        self.to = QLineEdit(recipient if recipient != addressmail.email_address() else "")
        self.to.setPlaceholderText("Send to (leave empty to send to yourself)")
        self.server = QLineEdit(addressmail.server_setting())
        self.server.setPlaceholderText("Mail server (leave empty for Gmail, Yahoo, iCloud…)")
        for field in (self.email, self.password, self.to, self.server):
            field.setStyleSheet(_FIELD)
            field.textEdited.connect(self._edited)
            layout.addWidget(field)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        if addressmail.configured():
            self._say("On: emails go to " + addressmail.recipient(), OK)
        else:
            self._say("Off", MUTED)

        row = QGridLayout()
        self.save_btn = QPushButton("Save and send a test email")
        self.save_btn.clicked.connect(self._save)
        buttons = [self.save_btn]
        self.off_btn = QPushButton("Turn off")
        self.off_btn.clicked.connect(self._turn_off)
        self.off_btn.setEnabled(addressmail.configured())
        if with_off:
            buttons.append(self.off_btn)
        self.extra_row = row
        for i, b in enumerate(buttons):
            b.setCursor(Qt.PointingHandCursor)
            b.setAutoDefault(False)
            b.setStyleSheet(_BUTTON)
            row.addWidget(b, 0, i)
        layout.addLayout(row)

        self._done = _Done()
        self._done.finished.connect(self._sent)

    def pending(self) -> bool:
        """Something typed that hasn't been saved and checked with a test email yet."""
        return not self.tested and bool(self.email.text().strip() or self.password.text().strip())

    def _edited(self):
        from listingtracker import addressmail
        self.tested = addressmail.configured() and not self.password.text() \
            and self.email.text().strip() == addressmail.email_address()

    def _say(self, text: str, color: str):
        self.status.setText(text)
        self.status.setStyleSheet(f"font-size: 12px; color: {color};")
        self.resized.emit()

    def _save(self):
        from listingtracker import addressmail
        email = self.email.text().strip()
        password = self.password.text().strip()
        to = self.to.text().strip()
        if "@" not in email:
            return self._say("Enter your email address.", WARN)
        if to and "@" not in to:
            return self._say("Send to should be an email address, or empty.", WARN)
        if not password and not (addressmail.configured() and email == addressmail.email_address()):
            return self._say("Enter the app password.", WARN)
        try:
            addressmail.save(email, password or None, to=to, server=self.server.text())
        except addressmail.MailError as e:  # a mistyped mail server: nothing was saved
            return self._say(str(e), WARN)
        self.password.clear()
        self.password.setPlaceholderText("App password (saved, encrypted)")
        self.save_btn.setEnabled(False)
        self._say("Sending a test email…", "#bbb")

        def work():
            try:
                addressmail.send_test(self._url())
                self._done.finished.emit("")
            except addressmail.MailError as e:  # worded for the user, never holds the password
                self._done.finished.emit(str(e))
            except Exception as e:
                self._done.finished.emit(f"The email couldn't be sent ({type(e).__name__}).")
        threading.Thread(target=work, name="address-mail-test", daemon=True).start()

    def _sent(self, error: str):
        from listingtracker import addressmail
        self.save_btn.setEnabled(True)
        self.off_btn.setEnabled(addressmail.configured())
        self.tested = not error
        if error:
            self._say(error, BAD)
        else:
            self._say(f"On. A test email went to {addressmail.recipient()}: copy the address "
                      "in it to reconnect the phone app when it can't find this computer.", OK)

    def _turn_off(self):
        from listingtracker import addressmail
        addressmail.turn_off()
        for field in (self.email, self.password, self.to, self.server):
            field.clear()
        self.password.setPlaceholderText("App password")
        self.off_btn.setEnabled(False)
        self.tested = False
        self._say("Off. The email account and its app password are forgotten.", MUTED)


class AddressMailDialog(QDialog):
    """The recovery email on its own, from the phone pairing window."""

    def __init__(self, parent=None, pair_data: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Recovery Email")
        self.setFixedWidth(DIALOG_WIDTH)
        self.setStyleSheet("QDialog { background: #1a1a2e; } QLabel { color: #e0e0e0; }")
        urls = (pair_data or {}).get("urls") or []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        self.form = AddressMailForm(self, url=(lambda: urls[0]) if urls else current_server_url)
        layout.addWidget(self.form)
        close_btn = QPushButton("Close")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setAutoDefault(False)
        close_btn.setStyleSheet(_BUTTON)
        close_btn.clicked.connect(self.accept)
        self.form.extra_row.addWidget(close_btn, 0, self.form.extra_row.columnCount())
        self.form.resized.connect(self._fit_height)
        self._fit_height()

    def _fit_height(self):
        self.setFixedHeight(self.layout().totalHeightForWidth(DIALOG_WIDTH))
