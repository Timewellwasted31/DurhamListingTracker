"""The desktop's view of what the people the listings are shared with say (discussion): the
suggested offers in the Budget tab, and the Comments tab. At the computer you're the owner, an
Admin: you set the suggested offer, comment, and can delete any comment."""

from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QVBoxLayout, QWidget,
)

from listingtracker import accesskeys, discussion

_CARD = "QFrame#sugg { background: #1f1f33; border: 1px solid #2d2d5e; border-radius: 8px; }"
_OFFICIAL = "QFrame#sugg { background: #1f2a1f; border: 1px solid #4caf50; border-radius: 8px; }"
_BTN = ("QPushButton { background: #333; color: #fff; border: none; border-radius: 5px; "
        "padding: 5px 12px; font-size: 12px; } QPushButton:hover { background: #444; }")


def _clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w:
            w.hide()
            w.deleteLater()
        elif item.layout():
            _clear(item.layout())


def _button(text: str, slot) -> QPushButton:
    b = QPushButton(text)
    b.setStyleSheet(_BTN)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(slot)
    return b


_TONES = {"total": "color: #81d4fa; font-size: 13px; font-weight: bold;",
          "good": "color: #66bb6a; font-size: 12px;", "bad": "color: #ef5350; font-size: 12px;",
          "": "color: #e0e0e0; font-size: 12px;"}


class _ClickFrame(QFrame):
    """A card that opens or closes when clicked (clicks on its buttons stay theirs)."""

    def __init__(self, on_click=None):
        super().__init__()
        self._on_click = on_click
        if on_click:
            self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        if self._on_click and event.button() == Qt.LeftButton:
            self._on_click()
        super().mouseReleaseEvent(event)


class OfferSuggestions(QWidget):
    """The suggested offer for a listing, and each Peer's own compared with it. With details
    (price, down -> detailtabs.suggestion_details), clicking one opens what it comes to: down
    payment, mortgage, monthly cost, closing; try_offer(price, down) shows it in the Offer tab."""

    def __init__(self, listing_id: int, list_price: float, parent=None, details=None, try_offer=None):
        super().__init__(parent)
        self.listing_id = listing_id
        self.list_price = list_price or 0
        self._details = details if self.list_price else None
        self._try_offer = try_offer
        self._open = None  # the opened suggestion's key
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 8, 0, 0)
        self._layout.setSpacing(6)
        self._editing = False
        self.refresh()

    @staticmethod
    def _key(s: dict, official: bool) -> tuple:
        return official, s["author"], s["price"], s.get("down")

    def _toggle(self, key):
        self._open = None if self._open == key else key
        self.refresh()

    def _details_box(self, s: dict) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 6, 0, 0)
        v.setSpacing(4)
        try:
            d = self._details(s["price"], s.get("down"))
        except Exception:  # extra information: never let it break the tab
            err = QLabel("Couldn't work out the figures.")
            err.setStyleSheet("color: #999; font-size: 12px;")
            v.addWidget(err)
            return box
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        grid.setColumnStretch(1, 1)
        for i, (label, value, tone) in enumerate(d["rows"]):
            k = QLabel(label)
            k.setStyleSheet("color: #999; font-size: 12px;")
            val = QLabel(value)
            val.setStyleSheet(_TONES.get(tone, _TONES[""]))
            grid.addWidget(k, i, 0)
            grid.addWidget(val, i, 1)
        v.addLayout(grid)
        for text in ([" · ".join(d["rates"])] if d.get("rates") else []) + ([d["down_note"]] if d.get("down_note") else []):
            note = QLabel(text)
            note.setWordWrap(True)
            note.setStyleSheet("color: #999; font-size: 11px;")
            v.addWidget(note)
        if self._try_offer:
            row = QHBoxLayout()
            row.addWidget(_button("Try it in the Offer tab", lambda: self._try_offer(s["price"], s.get("down"))))
            row.addStretch()
            v.addLayout(row)
        return box

    def _card(self, s: dict, official: bool) -> QFrame:
        key = self._key(s, official)
        frame = _ClickFrame((lambda: self._toggle(key)) if self._details else None)
        frame.setObjectName("sugg")
        frame.setStyleSheet(_OFFICIAL if official else _CARD)
        v = QVBoxLayout(frame)
        v.setContentsMargins(10, 8, 10, 8)
        of_ask = f" ({s['price'] / self.list_price * 100:.0f}% of asking)" if self.list_price else ""
        vs = ""
        if s.get("vs_official"):
            d = s["vs_official"]["diff"]
            color = "#999" if d == 0 else "#ffa726" if d > 0 else "#66bb6a"
            text = "same as suggested" if d == 0 else \
                f"{'+' if d > 0 else '−'}${abs(d):,.0f} ({'+' if d > 0 else '−'}{abs(s['vs_official']['pct'])}%) vs suggested"
            vs = f" &nbsp; <span style='color:{color}; font-size:12px; font-weight:bold'>{text}</span>"
        top = QLabel(f"<b style='font-size:15px'>${s['price']:,.0f}</b>"
                     f"<span style='color:#999'>{of_ask}</span>{vs}")
        v.addWidget(top)
        who = "Suggested offer" if official else "Suggestion"
        meta = QLabel(f"{who} by {escape(s['author'])} · {s['updated'][:10]}")
        meta.setStyleSheet("color: #999; font-size: 11px;")
        v.addWidget(meta)
        if s.get("note"):
            note = QLabel(s["note"])
            note.setWordWrap(True)
            note.setStyleSheet("font-size: 12px;")
            v.addWidget(note)
        if self._details and self._open == key:
            v.addWidget(self._details_box(s))
        elif self._details:
            hint = QLabel("Click for the down payment, monthly cost and more ▾")
            hint.setStyleSheet("color: #81d4fa; font-size: 11px;")
            v.addWidget(hint)
        return frame

    def refresh(self):
        _clear(self._layout)
        head = QLabel("Suggested Offers")
        head.setStyleSheet("color: #81d4fa; font-size: 14px; font-weight: bold;")
        self._layout.addWidget(head)
        official, others = discussion.offers(self.listing_id)
        if self._editing:
            self._layout.addWidget(self._form(official))
        elif official:
            self._layout.addWidget(self._card(official, True))
        else:
            none = QLabel("No suggested offer yet.")
            none.setStyleSheet("color: #999; font-size: 12px;")
            self._layout.addWidget(none)
        if not self._editing:
            row = QHBoxLayout()
            row.addWidget(_button("Change suggested offer" if official else "Set suggested offer",
                                  self._edit))
            if official:
                row.addWidget(_button("Remove", self._remove))
            row.addStretch()
            self._layout.addLayout(row)
        for s in others:
            self._layout.addWidget(self._card(s, False))

    def _form(self, official) -> QFrame:
        frame = QFrame()
        frame.setObjectName("sugg")
        frame.setStyleSheet(_OFFICIAL)
        v = QVBoxLayout(frame)
        self._price = QSpinBox()
        self._price.setRange(discussion.MIN_PRICE, discussion.MAX_PRICE)
        self._price.setSingleStep(1000)
        self._price.setPrefix("$")
        self._price.setGroupSeparatorShown(True)
        self._price.setValue(int(official["price"] if official else self.list_price or 100_000))
        v.addWidget(self._price)
        self._note = QLineEdit(official["note"] if official else "")
        self._note.setPlaceholderText("Note (optional)")
        self._note.setMaxLength(discussion.MAX_NOTE)
        v.addWidget(self._note)
        row = QHBoxLayout()
        row.addWidget(_button("Save", self._save))
        row.addWidget(_button("Cancel", self._cancel))
        row.addStretch()
        v.addLayout(row)
        return frame

    def _edit(self):
        self._editing = True
        self.refresh()

    def _cancel(self):
        self._editing = False
        self.refresh()

    def _save(self):
        discussion.set_offer(self.listing_id, discussion.OFFICIAL, accesskeys.owner_name(),
                             self._price.value(), self._note.text())
        self._editing = False
        self.refresh()

    def _remove(self):
        if QMessageBox.question(self, "Remove Suggested Offer",
                                "Remove the suggested offer for this listing?") == QMessageBox.Yes:
            discussion.remove_offer(self.listing_id, discussion.OFFICIAL)
            self.refresh()


class CommentsTab(QWidget):
    """Everyone's comments on a listing; you can add your own and delete any."""

    def __init__(self, listing_id: int, parent=None):
        super().__init__(parent)
        self.listing_id = listing_id
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        self._list = QVBoxLayout()
        self._list.setSpacing(6)
        outer.addLayout(self._list)
        self._text = QPlainTextEdit()
        self._text.setPlaceholderText(f"Write a comment as {accesskeys.owner_name()}...")
        self._text.setFixedHeight(70)
        outer.addWidget(self._text)
        row = QHBoxLayout()
        row.addWidget(_button("Post", self._post))
        row.addStretch()
        outer.addLayout(row)
        outer.addStretch()
        self.refresh()

    def refresh(self):
        _clear(self._list)
        items = discussion.comments(self.listing_id)
        if not items:
            none = QLabel("No comments yet. People you share your listings with can comment "
                          "here from their phones.")
            none.setWordWrap(True)
            none.setStyleSheet("color: #999; font-size: 12px;")
            self._list.addWidget(none)
        for c in items:
            frame = QFrame()
            frame.setObjectName("sugg")
            frame.setStyleSheet(_CARD)
            v = QVBoxLayout(frame)
            v.setContentsMargins(10, 6, 10, 6)
            head = QHBoxLayout()
            who = QLabel(f"<b>{escape(c['author'])}</b> <span style='color:#999'>· "
                         f"{c['created'][:16].replace('T', ' ')}</span>")
            head.addWidget(who, 1)
            head.addWidget(_button("Delete", lambda _=False, cid=c["id"]: self._delete(cid)))
            v.addLayout(head)
            text = QLabel(c["text"])
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            v.addWidget(text)
            self._list.addWidget(frame)

    def _post(self):
        text = self._text.toPlainText().strip()
        if not text:
            return
        discussion.add_comment(self.listing_id, accesskeys.OWNER_ID, accesskeys.owner_name(), text)
        self._text.clear()
        self.refresh()

    def _delete(self, comment_id: int):
        if QMessageBox.question(self, "Delete Comment", "Delete this comment?") == QMessageBox.Yes:
            discussion.delete_comment(comment_id)
            self.refresh()
