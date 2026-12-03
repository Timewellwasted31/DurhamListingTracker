"""Sharing the listings with someone else's phone: a QR code with its own key and level of access
(accesskeys), and the list of phones they're shared with, each removable."""

from __future__ import annotations

import json
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton,
    QVBoxLayout, QWidget,
)

from listingtracker import accesskeys

WIDTH = 520
# The phone app, for someone who doesn't have it yet: every release carries it under this name
APP_DOWNLOAD = ("https://github.com/Timewellwasted31/DurhamListingTracker/releases/latest/"
                "download/DurhamListings.apk")

_FIELD = ("QLineEdit { background: #242444; color: #e8e8f0; border: 1px solid #2d2d5e; "
          "border-radius: 6px; padding: 6px 8px; font-size: 13px; }")
_BUTTON = ("QPushButton { background: #333; color: #fff; border: none; border-radius: 6px; "
           "padding: 8px 16px; font-size: 13px; } QPushButton:hover { background: #444; }"
           "QPushButton:disabled { color: #777; }")
_LINK = ("QPushButton { background: none; color: #6c9eff; border: none; font-size: 13px; }"
         "QPushButton:hover { text-decoration: underline; }")
_RADIO = "QRadioButton { color: #e0e0e0; font-size: 13px; font-weight: bold; }"


def share_payload(pair_data: dict, key: str, role: str) -> str:
    """What the share QR code holds: how to reach this computer, and the new key."""
    data = {k: v for k, v in pair_data.items() if k in ("url", "urls", "fp")}
    data.update(key=key, role=role, name=accesskeys.label())
    return json.dumps(data, separators=(",", ":"))


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%b %d, %Y") if ts else "never"


class ShareDialog(QDialog):
    def __init__(self, parent, pair_data: dict):
        super().__init__(parent)
        self.pair_data = pair_data
        self.setWindowTitle("Share Your Listings")
        self.setFixedWidth(WIDTH)
        self.setStyleSheet("QDialog { background: #1a1a2e; } QLabel { color: #e0e0e0; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        intro = QLabel(
            "Let a friend or family member see the listings you've found. They install the "
            "Durham Listings app on their phone and scan the QR code made here. Each person gets "
            "their own code, and you can remove anyone's access below at any time.")
        intro.setWordWrap(True)
        intro.setStyleSheet("font-size: 12px; color: #bbb;")
        layout.addWidget(intro)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.addWidget(self._small("Their name"), 0, 0)
        self.person = QLineEdit()
        self.person.setPlaceholderText("e.g. Mom")
        self.person.setStyleSheet(_FIELD)
        form.addWidget(self.person, 0, 1)
        form.addWidget(self._small("Shown on their phone as"), 1, 0)
        self.label = QLineEdit(accesskeys.label())
        self.label.setStyleSheet(_FIELD)
        self.label.editingFinished.connect(lambda: accesskeys.set_label(self.label.text()))
        form.addWidget(self.label, 1, 1)
        form.addWidget(self._small("Your name, on your comments"), 2, 0)
        self.owner = QLineEdit(accesskeys.owner_name())
        self.owner.setStyleSheet(_FIELD)
        self.owner.editingFinished.connect(lambda: accesskeys.set_owner_name(self.owner.text()))
        form.addWidget(self.owner, 2, 1)
        layout.addLayout(form)

        self.roles = QButtonGroup(self)
        for role in accesskeys.ROLES:
            radio = QRadioButton(accesskeys.ROLE_LABELS[role])
            radio.setStyleSheet(_RADIO)
            radio.setChecked(role == "viewer")
            self.roles.addButton(radio)
            radio.setProperty("role", role)
            layout.addWidget(radio)
            help_text = QLabel(accesskeys.ROLE_HELP[role])
            help_text.setWordWrap(True)
            help_text.setStyleSheet("font-size: 11px; color: #999; margin-left: 22px;")
            layout.addWidget(help_text)

        make_row = QHBoxLayout()
        self.make_btn = QPushButton("Make their QR code")
        self.make_btn.setStyleSheet(_BUTTON)
        self.make_btn.setCursor(Qt.PointingHandCursor)
        self.make_btn.clicked.connect(self._make)
        make_row.addWidget(self.make_btn)
        self.app_btn = QPushButton("They need the app first…")
        self.app_btn.setStyleSheet(_LINK)
        self.app_btn.setCursor(Qt.PointingHandCursor)
        self.app_btn.clicked.connect(self._show_app_download)
        make_row.addWidget(self.app_btn)
        make_row.addStretch()
        layout.addLayout(make_row)

        # The QR code once made: shown here once, never again
        self.qr_box = QWidget()
        qr_layout = QVBoxLayout(self.qr_box)
        qr_layout.setContentsMargins(0, 0, 0, 0)
        self.qr_title = QLabel()
        self.qr_title.setAlignment(Qt.AlignCenter)
        self.qr_title.setWordWrap(True)
        self.qr_title.setStyleSheet("font-size: 13px; color: #fff; font-weight: bold;")
        qr_layout.addWidget(self.qr_title)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignCenter)
        self.qr.setStyleSheet("background: #fff; border-radius: 10px; padding: 8px;")
        qr_layout.addWidget(self.qr, alignment=Qt.AlignCenter)
        self.qr_note = QLabel()
        self.qr_note.setWordWrap(True)
        self.qr_note.setAlignment(Qt.AlignCenter)
        self.qr_note.setStyleSheet("font-size: 11px; color: #999;")
        qr_layout.addWidget(self.qr_note)
        self.big_btn = QPushButton("Show it full screen")
        self.big_btn.setStyleSheet(_LINK)
        self.big_btn.setCursor(Qt.PointingHandCursor)
        qr_layout.addWidget(self.big_btn, alignment=Qt.AlignCenter)
        self.qr_box.setVisible(False)
        layout.addWidget(self.qr_box)
        self._qr_data = ""
        self.big_btn.clicked.connect(self._full_screen)

        heading = QLabel("Shared with")
        heading.setStyleSheet("font-size: 13px; color: #fff; font-weight: bold; margin-top: 6px;")
        layout.addWidget(heading)
        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(4)
        layout.addLayout(self.list_box)

        close_btn = QPushButton("Close")
        close_btn.setStyleSheet(_BUTTON)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignRight)

        self._fill_list()
        self._fit()

    @staticmethod
    def _small(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-size: 12px; color: #aaa;")
        return label

    def _fit(self):
        self.setFixedHeight(self.layout().totalHeightForWidth(WIDTH))

    def _role(self) -> str:
        return self.roles.checkedButton().property("role")

    def _show_qr(self, title: str, data: str, note: str):
        from listingtracker.ui.pair_dialog import _qr_pixmap
        self._qr_data = data
        self.qr_title.setText(title)
        self.qr.setPixmap(_qr_pixmap(data, 220))
        self.qr_note.setText(note)
        self.qr_box.setVisible(True)
        self._fit()

    def _full_screen(self):
        from listingtracker.ui.pair_dialog import _BigQr
        if self._qr_data:
            _BigQr(self, self._qr_data).exec()

    def _show_app_download(self):
        self._show_qr(
            "Scan with their phone's camera to download the app",
            APP_DOWNLOAD,
            "Their phone may ask to allow installing apps from the browser. Once it's "
            "installed, make their QR code and have them tap Scan QR Code in the app.")

    def _make(self):
        accesskeys.set_label(self.label.text())
        name = self.person.text().strip()
        if not name:
            self.person.setFocus()
            self.person.setPlaceholderText("Enter their name first")
            return
        role = self._role()
        _share, key = accesskeys.create(name, role)
        self._show_qr(
            f"{name}'s QR code ({accesskeys.ROLE_LABELS[role]})",
            share_payload(self.pair_data, key, role),
            f"In the Durham Listings app, {name} taps Scan QR Code (or Add a computer). "
            "This code is shown only now: it works until you remove it below.")
        self.person.clear()
        self._fill_list()
        self._fit()

    def _fill_list(self):
        while self.list_box.count():
            item = self.list_box.takeAt(0)
            if item.widget():
                item.widget().hide()  # gone now, not only once Qt gets round to deleting it
                item.widget().deleteLater()
        items = accesskeys.shares()
        if not items:
            empty = QLabel("Nobody yet.")
            empty.setStyleSheet("font-size: 12px; color: #888;")
            self.list_box.addWidget(empty)
            return
        for share in items:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            text = QLabel(f"<b>{_esc(share.name)}</b> · {accesskeys.ROLE_LABELS.get(share.role, share.role)}"
                          f"<span style='color:#888'> · last used {_when(share.last_used)}</span>")
            text.setStyleSheet("font-size: 12px;")
            h.addWidget(text, 1)
            remove = QPushButton("Remove")
            remove.setStyleSheet(_BUTTON)
            remove.setCursor(Qt.PointingHandCursor)
            remove.clicked.connect(lambda _=False, s=share: self._remove(s))
            h.addWidget(remove)
            self.list_box.addWidget(row)

    def _remove(self, share):
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(
                self, "Remove Access",
                f"Remove {share.name}'s access? Their phone stops seeing your listings right away. "
                "You can share with them again later with a new QR code.") != QMessageBox.Yes:
            return
        accesskeys.remove(share.id)
        self._fill_list()
        self._fit()


def _esc(text: str) -> str:
    from html import escape
    return escape(text)
