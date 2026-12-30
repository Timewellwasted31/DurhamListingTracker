"""The Offers view: the top suggested offers to buy, ranked by the value score at the offered price,
and the top favourite rentals at their rent; with both looked at, each top offer to buy set against
each top rental that fits (offersboard). Styled like the rest of the window: light blue titles,
cards on the dark blue-grey surfaces the detail pane uses."""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from listingtracker.ui.discussion_panel import _ClickFrame

logger = logging.getLogger(__name__)

TITLE = "#81d4fa"  # the window's titles: the sidebar's, the detail pane's cards and tab heads
# A category: the detail pane's card (its CARD_STYLE)
CARD_STYLE = (f"QGroupBox {{ background: #1e1e1e; border: 1px solid #333; border-radius: 8px; margin-top: 14px; "
              f"padding: 14px 10px 10px 10px; font-weight: bold; font-size: 14px; color: #ccc; }}"
              f"QGroupBox::title {{ subcontrol-origin: margin; left: 14px; padding: 0 6px; color: {TITLE}; }}"
              "QGroupBox QLabel { background: transparent; border: none; }")
# A home: the blue-grey surface of the header cards, lit blue when pointed at, like a selected listing
ROW_STYLE = ("QFrame#boardRow { background: #1a1a2e; border: 1px solid #2a2a3e; border-radius: 8px; }"
             "QFrame#boardRow:hover { border-color: #42a5f5; background: #1d2333; }"
             "QFrame#boardRow QLabel { background: transparent; border: none; }")
BOX_STYLE = ("color: #9e9e9e; font-size: 11px; background: #151520; border: 1px solid #333; "
             "border-radius: 6px; padding: 8px; margin: 4px 0;")
RANK_STYLE = ("color: #fff; background: #1565c0; border-radius: 11px; font-size: 12px; font-weight: bold; "
              "min-width: 22px; max-width: 22px; min-height: 22px; max-height: 22px;")
STATUS_WORDS = {"rent": {"FOR_SALE": "For rent", "SOLD": "Rented", "SOLD_CONDITIONAL": "Rented"}}
BETTER, WORSE = "#66bb6a", "#ffa726"


def _grade_color(value) -> str:
    if value is None:
        return "#888"
    return "#66bb6a" if value >= 60 else "#ffa726" if value >= 40 else "#ef5350"


def _place(h: dict) -> str:
    return (f"#{h['unit']} " if h.get("unit") else "") + (h.get("address") or "")


def _outcome(advantage: float, size: str = "") -> str:
    """How much better or worse off buying leaves the buyer, coloured."""
    if not advantage:
        return "<b>even</b>"
    color, word = (BETTER, "better") if advantage > 0 else (WORSE, "worse")
    return f"<b style='color:{color}{size}'>${abs(advantage):,.0f} {word} off</b>"


class OffersBoard(QWidget):
    """Emits listing_chosen(listing id, deal, at its offer) when a row is clicked."""

    listing_chosen = Signal(int, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.setContentsMargins(12, 8, 12, 0)
        title = QLabel("OFFERS")
        title.setStyleSheet(f"color: {TITLE}; font-size: 14px; font-weight: bold;")
        top.addWidget(title)
        top.addStretch()
        refresh = QPushButton("Refresh")
        refresh.setObjectName("recheckBtn")  # the window's blue button
        refresh.clicked.connect(self.refresh)
        top.addWidget(refresh)
        outer.addLayout(top)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(self._scroll, 1)
        self._cfg = None
        self._profile = None

    def set_buyer(self, cfg, profile) -> None:
        self._cfg, self._profile = cfg, profile

    def refresh(self) -> None:
        from listingtracker.offersboard import TOP, board
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(12, 0, 12, 12)
        try:
            categories = board(self._cfg, self._profile) if self._cfg else []
        except Exception as e:  # the board is a view: never let it break the window
            logger.warning("Offers board unavailable: %s", e)
            categories = []
        if not categories:
            layout.addWidget(self._note("Nothing to show yet."))
        for c in categories:
            rent = c["deal"] == "rent"
            card = QGroupBox(c["title"])
            card.setStyleSheet(CARD_STYLE)
            box = QVBoxLayout(card)
            box.setContentsMargins(8, 6, 8, 8)
            box.setSpacing(6)
            total = c.get("total") or len(c["offers"])
            shown = f"Top {TOP} of {total}" if total > TOP else "Your" if rent else "All"
            box.addWidget(self._section(
                f"{shown} favourite rentals, by value score at their rent (rentals take no offers)" if rent
                else f"{shown} suggested offers, by value score at the offered price"))
            if c.get("requirements"):
                box.addWidget(self._note(f"Held to your profile: {c['requirements']}. Homes that fit come first."))
            if c.get("no_rental"):
                box.addWidget(self._note(c["no_rental"]))
            market = c.get("market")
            if market and market.get("trends"):
                box.addWidget(self._market(market))
            rentals = next((h["vs_rentals"] for h in c["offers"] if h.get("vs_rentals")), None)
            if rentals:  # the rentals every offer to buy is set against (the same ones for all)
                names = "; ".join(f"{_place(v['rental'])} at ${v['rental']['rent']:,.0f} a month "
                                  f"(${v['rental']['monthly']:,.0f} all-in)" for v in rentals)
                box.addWidget(self._note(
                    f"Each offer is set against your top favourite rentals that fit your profile: {names}. "
                    f"Assumed {c.get('compared') or ''}; change these in the buyer profile. Buying puts all your "
                    "savings down after closing costs; each month, whichever costs less invests the difference."))
            for i, h in enumerate(c["offers"]):
                box.addWidget(self._row(i, h))
            if not c["offers"]:
                box.addWidget(self._note("No favourite rentals yet: favorite a rental (★) to add it."
                                         if rent else "No suggested offers yet."))
            layout.addWidget(card)
        layout.addStretch()
        self._scroll.setWidget(body)

    @staticmethod
    def _market(m: dict) -> QLabel:
        """Which way home prices and rents have been going, and the best and worst cases for buying."""
        def rate(v):
            if v is None:
                return ""
            color = "#66bb6a" if v > 0 else "#ef5350" if v < 0 else "#aaa"
            return f"<b style='color:{color}'>{'+' if v > 0 else '−' if v < 0 else ''}{abs(v)}%</b>"
        lines = [f"<b style='color:{TITLE}'>Which way prices are going</b>"]
        for t in m["trends"]:
            parts = [f"{rate(t['last_year'])} last year" if t.get("last_year") is not None else "",
                     f"{rate(t['three_years'])} a year over 3 years" if t.get("three_years") is not None else "",
                     f"{rate(t['long'])} a year since {t.get('since') or ''}" if t.get("long") is not None else ""]
            lines.append(f"• <span style='color:#ddd'>{t['label']}</span>: " + ", ".join(p for p in parts if p)
                         + f" ({t['source']})")
        c = m.get("cases")
        if c:
            lines.append(f"<b style='color:#ddd'>Best case for buying</b>: homes {rate(c['best']['home_growth'])} and rent "
                         f"{rate(c['best']['rent_growth'])} a year. <b style='color:#ddd'>Worst case</b>: homes "
                         f"{rate(c['worst']['home_growth'])} and rent {rate(c['worst']['rent_growth'])} a year: the "
                         "highest and lowest of these trends.")
        lbl = QLabel("<br>".join(lines))
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(BOX_STYLE)
        return lbl

    @staticmethod
    def _section(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color: {TITLE}; font-size: 12px; font-weight: bold;")
        return lbl

    @staticmethod
    def _note(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #999; font-size: 12px; font-weight: normal; padding: 2px 0;")
        return lbl

    def _row(self, i: int, h: dict) -> QFrame:
        rent, offer = h["deal"] == "rent", h.get("offer")
        frame = _ClickFrame(lambda: self.listing_chosen.emit(h["id"], h["deal"], bool(offer)))
        frame.setObjectName("boardRow")
        frame.setStyleSheet(ROW_STYLE)
        grid = QGridLayout(frame)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(1, 1)
        rank = QLabel(str(i + 1))
        rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rank.setStyleSheet(RANK_STYLE)
        grid.addWidget(rank, 0, 0, Qt.AlignmentFlag.AlignTop)
        lines = [f"<b style='color:#fff; font-size:13px'>{_place(h)}</b>"]
        facts = [f"{h['beds']} bd" if h.get("beds") is not None else "", f"{h['baths']} ba" if h.get("baths") else "",
                 f"{h['sqft']:,} sqft" if h.get("sqft") else "", h.get("city") or ""]
        status = h.get("status")
        if status and status != "FOR_SALE":
            facts.append(STATUS_WORDS.get(h["deal"], {}).get(status, status.replace("_", " ").title()))
        lines.append("<span style='color:#aaa'>" + "  ·  ".join(f for f in facts if f) + "</span>")
        if offer:
            sign = "+" if offer["vs_asking"] > 0 else "−" if offer["vs_asking"] < 0 else ""
            lines.append(f"<span style='color:#aaa'>{'Suggested offer' if offer['official'] else 'Suggestion'} by "
                         f"{offer['author']}: </span><b style='color:{TITLE}'>${offer['price']:,.0f}</b>"
                         f"<span style='color:#aaa'> ({sign}{abs(offer['vs_asking'])}% vs asking)</span>")
        if h.get("issues"):
            lines.append("<b style='color:#ef5350'>Doesn't fit: " + "  ·  ".join(h["issues"]) + "</b>")
        money = []
        if h.get("monthly"):
            money.append(("At this offer: " if offer else "") + f"${h['monthly']:,.0f}/mo all-in")
        if h.get("qualifies") is True:
            money.append("<span style='color:#66bb6a'>✓ qualifies</span>")
        elif h.get("qualifies") is False:
            money.append("doesn't qualify")
        if money:
            lines.append("<span style='color:#aaa'>" + "  ·  ".join(money) + "</span>")
        text = QLabel("<br>".join(lines))
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setWordWrap(True)
        grid.addWidget(text, 0, 1)
        if h.get("vs_rentals"):
            grid.addWidget(self._versus(h["vs_rentals"]), 1, 1)
        side = QVBoxLayout()
        side.setSpacing(0)
        value = h.get("value")
        val = QLabel(f"{value}" if value is not None else "—")
        val.setStyleSheet(f"color: {_grade_color(value)}; font-size: 20px; font-weight: bold;")
        val.setAlignment(Qt.AlignmentFlag.AlignRight)
        side.addWidget(val)
        cap = QLabel("value")
        cap.setStyleSheet("color: #888; font-size: 10px;")
        cap.setAlignment(Qt.AlignmentFlag.AlignRight)
        side.addWidget(cap)
        price = QLabel(f"${h['price']:,.0f}" + ("/mo" if rent else ""))
        price.setStyleSheet("color: #aaa; font-size: 11px; padding-top: 4px;")
        price.setAlignment(Qt.AlignmentFlag.AlignRight)
        side.addWidget(price)
        side.addStretch()
        grid.addLayout(side, 0, 2, 2, 1)
        return frame

    @staticmethod
    def _versus(comparisons: list) -> QLabel:
        """Where this offer to buy leaves the buyer against each top rental, after the years compared."""
        years = comparisons[0]["over"]["years"]
        lines = [f"<b style='color:{TITLE}'>Against renting, over {years} years</b>"]
        for v in comparisons:
            ov, r = v["over"], v["rental"]
            cases = [f"{label}: {_outcome(ov[name]['advantage'])}" for name, label in
                     (("best", "best case"), ("worst", "worst case")) if ov.get(name)]
            lines.append(f"• <span style='color:#ddd'>{_place(r)}</span> (${r['rent']:,.0f}/mo): buying leaves you "
                         f"{_outcome(ov['advantage'])} (about ${abs(ov['per_month']):,.0f}/mo)"
                         + (f"<br>&nbsp;&nbsp;&nbsp;{' · '.join(cases)}" if cases else "")
                         + f"<br>&nbsp;&nbsp;&nbsp;<span style='color:#888'>renting: ${ov['rent']['paid']:,.0f} in rent "
                           f"and costs, savings grow to ${ov['rent']['savings']:,.0f}</span>")
        b = comparisons[0]["over"]["buy"]
        lines.append(f"<span style='color:#888'>Buying: ${b['upfront']:,.0f} up front and ${b['paid']:,.0f} in "
                     f"payments and costs; sold for ${b['sale']:,.0f}, ${b['equity']:,.0f} comes back after "
                     f"${b['selling_costs']:,.0f} selling costs and ${b['mortgage_left']:,.0f} still owed.</span>")
        lbl = QLabel("<br>".join(lines))
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("QLabel { color: #aaa; font-size: 11px; background: #151520; border: 1px solid #2a2a3e; "
                          "border-radius: 6px; padding: 6px 8px; }")
        return lbl
