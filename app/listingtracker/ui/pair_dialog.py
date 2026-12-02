"""QR code pairing dialog — desktop shows QR, mobile scans to connect."""

from __future__ import annotations

import json
import threading
import urllib.request
from io import BytesIO

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap, QImage
from PySide6.QtWidgets import (
    QApplication, QDialog, QGridLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from listingtracker.remote import HTTP_PORT, api_key, lan_ip


DIALOG_WIDTH = 420


def _fetch_pair_info(port: int) -> dict:
    """Ask the API server on this computer how it can be reached; {} if it is not running."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/pair-info", timeout=2) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError):
        return {}


class PairDialog(QDialog):
    def __init__(self, parent=None, port: int = HTTP_PORT):
        super().__init__(parent)
        self.setWindowTitle("Pair Mobile Device")
        self.setFixedWidth(DIALOG_WIDTH)
        self.setStyleSheet("""
            QDialog { background: #1a1a2e; }
            QLabel { color: #e0e0e0; }
        """)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(24, 24, 24, 24)

        title = QLabel("Pair Your Mobile Device")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #fff;")
        layout.addWidget(title)

        desc = QLabel(
            "Open the Durham Listings app on your phone\n"
            "and tap 'Scan QR Code' to connect."
        )
        desc.setAlignment(Qt.AlignCenter)
        desc.setStyleSheet("font-size: 13px; color: #aaa; margin-bottom: 8px;")
        layout.addWidget(desc)

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setFixedSize(300, 300)
        self.qr_label.setStyleSheet(
            "background: #fff; border-radius: 12px; padding: 10px;"
        )
        layout.addWidget(self.qr_label, alignment=Qt.AlignCenter)

        info = _fetch_pair_info(port)
        if info:
            hint_text = info.pop("remote", {}).get("message", "")
            self.pair_data = info
        else:
            hint_text = "The API server is not running, so only this Wi-Fi network will work"
            self.pair_data = {"url": f"http://{lan_ip()}:{port}", "key": api_key()}
        server_url = (self.pair_data.get("urls") or [self.pair_data["url"]])[0]
        self.qr_data = json.dumps(self.pair_data, separators=(",", ":"))
        self._generate_qr(self.qr_data)

        big_btn = QPushButton("Show the QR code full screen (for a screenshot)")
        big_btn.setCursor(Qt.PointingHandCursor)
        big_btn.setStyleSheet(
            "QPushButton { background: none; color: #6c9eff; border: none; font-size: 13px; }"
            "QPushButton:hover { text-decoration: underline; }"
        )
        big_btn.clicked.connect(lambda: _BigQr(self, self.qr_data).exec())
        layout.addWidget(big_btn, alignment=Qt.AlignCenter)

        hint = QLabel(hint_text)
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 11px; color: #666; font-style: italic;")
        layout.addWidget(hint)

        # Manual entry needs the certificate fingerprint on a secure address, so it is part of it
        fp = self.pair_data.get("fp", "")
        manual_address = f"{server_url}#{fp}" if server_url.startswith("https://") and fp else server_url

        self.details_btn = QPushButton("Show manual details")
        self.details_btn.setCursor(Qt.PointingHandCursor)
        self.details_btn.setStyleSheet(
            "QPushButton { background: none; color: #6c9eff; border: none; font-size: 13px; }"
            "QPushButton:hover { text-decoration: underline; }"
        )
        self.details_btn.clicked.connect(self._toggle_details)
        layout.addWidget(self.details_btn, alignment=Qt.AlignCenter)

        self.details = QWidget()
        grid = QGridLayout(self.details)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        for row, (label, value) in enumerate((("Server address", manual_address),
                                              ("API key", self.pair_data["key"]))):
            name = QLabel(label)
            name.setStyleSheet("font-size: 12px; color: #aaa;")
            field = QLineEdit(value)
            field.setReadOnly(True)
            field.setCursorPosition(0)
            field.setStyleSheet(
                "QLineEdit { background: #242444; color: #e8e8f0; border: 1px solid #2d2d5e; "
                "border-radius: 6px; padding: 6px 8px; font-family: Consolas, monospace; font-size: 12px; }"
            )
            copy_btn = QPushButton("Copy")
            copy_btn.setCursor(Qt.PointingHandCursor)
            copy_btn.setStyleSheet(
                "QPushButton { background: #333; color: #fff; border: none; border-radius: 6px; "
                "padding: 6px 12px; font-size: 12px; } QPushButton:hover { background: #444; }"
            )
            copy_btn.clicked.connect(lambda _=False, v=value, b=copy_btn: self._copy(v, b))
            grid.addWidget(name, row * 2, 0, 1, 2)
            grid.addWidget(field, row * 2 + 1, 0)
            grid.addWidget(copy_btn, row * 2 + 1, 1)
        note = QLabel("In the phone app, tap “Enter details manually” and enter both exactly as shown.")
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11px; color: #888;")
        grid.addWidget(note, 4, 0, 1, 2)
        self.details.setVisible(False)
        layout.addWidget(self.details)

        mail_btn = QPushButton("Email me when the address changes…")
        mail_btn.setCursor(Qt.PointingHandCursor)
        mail_btn.setStyleSheet(
            "QPushButton { background: none; color: #6c9eff; border: none; font-size: 13px; }"
            "QPushButton:hover { text-decoration: underline; }"
        )
        mail_btn.clicked.connect(lambda: AddressMailDialog(self, self.pair_data).exec())
        layout.addWidget(mail_btn, alignment=Qt.AlignCenter)

        close_btn = QPushButton("Close")
        close_btn.setStyleSheet(
            "QPushButton { background: #333; color: #fff; border: none; "
            "border-radius: 6px; padding: 10px 24px; font-size: 14px; }"
            "QPushButton:hover { background: #444; }"
        )
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignCenter)
        self._fit_height()

    def _toggle_details(self):
        show = not self.details.isVisible()
        self.details.setVisible(show)
        self.details_btn.setText("Hide manual details" if show else "Show manual details")
        self._fit_height()

    def _fit_height(self):
        self.setFixedHeight(self.layout().totalHeightForWidth(DIALOG_WIDTH))

    def _copy(self, value: str, button: QPushButton):
        QApplication.clipboard().setText(value)
        button.setText("Copied")
        QTimer.singleShot(1500, lambda: button.setText("Copy"))

    def _generate_qr(self, data: str):
        try:
            self.qr_label.setPixmap(_qr_pixmap(data, 280))
        except ImportError:
            self.qr_label.setText(
                f"qrcode package not installed.\n\n"
                f"Manual pairing:\n"
                f"URL: {self.pair_data['url']}\n"
                f"Key: {self.pair_data['key'][:8]}..."
            )
            self.qr_label.setStyleSheet(
                "background: #2a2a3e; color: #aaa; border-radius: 12px; "
                "padding: 20px; font-size: 12px;"
            )


def _qr_pixmap(data: str, size: int) -> QPixmap:
    """The QR code at about `size` pixels, with sharp square modules (each a whole number of
    pixels), so it still reads when photographed or screenshotted through remote desktop."""
    import qrcode
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                       box_size=1, border=4)
    qr.add_data(data)
    qr.make(fit=True)
    modules = qr.modules_count + 2 * qr.border
    qr.box_size = max(1, size // modules)
    buf = BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    return QPixmap.fromImage(QImage.fromData(buf.getvalue()))


class _BigQr(QDialog):
    """The pairing QR code filling the screen: a phone away from home can pair from a
    screenshot of it taken through remote desktop. Click or press Esc to close."""

    def __init__(self, parent, data: str):
        super().__init__(parent)
        self.setWindowTitle("Pairing QR Code")
        self.setStyleSheet("QDialog { background: #fff; } QLabel { color: #333; }")
        screen = (parent.screen() if parent else QApplication.primaryScreen()).geometry()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 12)
        qr = QLabel()
        qr.setAlignment(Qt.AlignCenter)
        qr.setPixmap(_qr_pixmap(data, int(min(screen.width(), screen.height()) * 0.9)))
        layout.addWidget(qr, 1)
        note = QLabel("Take a screenshot on your phone, then in the app tap "
                      "“Use a screenshot of the QR code”. Click anywhere or press Esc to close.")
        note.setAlignment(Qt.AlignCenter)
        note.setStyleSheet("font-size: 14px;")
        layout.addWidget(note)
        self.showFullScreen()

    def mousePressEvent(self, event):
        self.accept()


_FIELD = (
    "QLineEdit { background: #242444; color: #e8e8f0; border: 1px solid #2d2d5e; "
    "border-radius: 6px; padding: 6px 8px; font-size: 13px; }"
)
_BUTTON = (
    "QPushButton { background: #333; color: #fff; border: none; border-radius: 6px; "
    "padding: 8px 16px; font-size: 13px; } QPushButton:hover { background: #444; }"
    "QPushButton:disabled { color: #777; }"
)


class _Done(QObject):
    finished = Signal(str)  # empty when it worked, else what went wrong


class AddressMailDialog(QDialog):
    """Turn on the email that tells the phone the computer's new address (addressmail)."""

    def __init__(self, parent, pair_data: dict):
        super().__init__(parent)
        from listingtracker import addressmail
        self.setWindowTitle("Address Change Emails")
        self.setFixedWidth(DIALOG_WIDTH + 40)
        self.setStyleSheet("QDialog { background: #1a1a2e; } QLabel { color: #e0e0e0; }")
        urls = pair_data.get("urls") or []
        self.url = urls[0] if urls else ""

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(24, 24, 24, 24)

        intro = QLabel(
            "Your internet provider changes your home's address now and then. Away from home, the "
            "phone app can't find the new one by itself, so this computer can email it to you: "
            "copy it from the email, then tap Enter new address in the app.\n\n"
            "The email is sent through your own email account. It needs an app password: a "
            "separate password for this app that your account makes for you in its security "
            "settings (Gmail: Google Account › Security › 2-Step Verification › App passwords). "
            "The password stays on this computer, encrypted, and only goes to your email "
            "provider's mail server.\n\n"
            "Gmail, Yahoo, iCloud, AOL and others are set up for you; for another provider, type "
            "its outgoing (SMTP) server below. Outlook and Hotmail may not allow apps to send "
            "this way: if so, send from another account and put your Hotmail address in Send to."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("font-size: 12px; color: #bbb;")
        layout.addWidget(intro)

        self.email = QLineEdit(addressmail.email_address())
        self.email.setPlaceholderText("Your email address")
        self.email.setStyleSheet(_FIELD)
        layout.addWidget(self.email)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText(
            "App password (saved, encrypted)" if addressmail.configured() else "App password")
        self.password.setStyleSheet(_FIELD)
        layout.addWidget(self.password)
        self.to = QLineEdit(addressmail.recipient() if addressmail.recipient() != addressmail.email_address() else "")
        self.to.setPlaceholderText("Send to (leave empty to send to yourself)")
        self.to.setStyleSheet(_FIELD)
        layout.addWidget(self.to)
        self.server = QLineEdit(addressmail.server_setting())
        self.server.setPlaceholderText("Mail server (leave empty for Gmail, Yahoo, iCloud…)")
        self.server.setStyleSheet(_FIELD)
        layout.addWidget(self.server)

        self.status = QLabel("On: emails go to " + addressmail.recipient()
                             if addressmail.configured() else "Off")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-size: 12px; color: #8fd18f;" if addressmail.configured()
                                  else "font-size: 12px; color: #888;")
        layout.addWidget(self.status)

        row = QGridLayout()
        self.save_btn = QPushButton("Save and send a test email")
        self.off_btn = QPushButton("Turn off")
        close_btn = QPushButton("Close")
        for i, b in enumerate((self.save_btn, self.off_btn, close_btn)):
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(_BUTTON)
            row.addWidget(b, 0, i)
        layout.addLayout(row)
        self.off_btn.setEnabled(addressmail.configured())
        self.save_btn.clicked.connect(self._save)
        self.off_btn.clicked.connect(self._turn_off)
        close_btn.clicked.connect(self.accept)

        self._done = _Done()
        self._done.finished.connect(self._sent)
        self._fit_height()

    def _fit_height(self):
        self.setFixedHeight(self.layout().totalHeightForWidth(DIALOG_WIDTH + 40))

    def _say(self, text: str, color: str):
        self.status.setText(text)
        self.status.setStyleSheet(f"font-size: 12px; color: {color};")
        self._fit_height()

    def _save(self):
        from listingtracker import addressmail
        email = self.email.text().strip()
        password = self.password.text().strip()
        to = self.to.text().strip()
        if "@" not in email:
            return self._say("Enter your email address.", "#f0a35e")
        if to and "@" not in to:
            return self._say("Send to should be an email address, or empty.", "#f0a35e")
        if not password and not (addressmail.configured() and email == addressmail.email_address()):
            return self._say("Enter the app password.", "#f0a35e")
        try:
            addressmail.save(email, password or None, to=to, server=self.server.text())
        except addressmail.MailError as e:  # a mistyped mail server: nothing was saved
            return self._say(str(e), "#f0a35e")
        self.password.clear()
        self.password.setPlaceholderText("App password (saved, encrypted)")
        self.save_btn.setEnabled(False)
        self._say("Sending a test email…", "#bbb")

        def work():
            try:
                addressmail.send_test(self.url)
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
        if error:
            self._say(error, "#f07a7a")
        else:
            self._say(f"On. A test email went to {addressmail.recipient()}: copy the address "
                      "in it to reconnect the phone app when it can't find this computer.", "#8fd18f")

    def _turn_off(self):
        from listingtracker import addressmail
        addressmail.turn_off()
        self.email.clear()
        self.password.clear()
        self.to.clear()
        self.server.clear()
        self.password.setPlaceholderText("App password")
        self.off_btn.setEnabled(False)
        self._say("Off. The email account and its app password are forgotten.", "#888")
