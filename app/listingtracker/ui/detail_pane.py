"""Detail pane — tabbed layout with Highlights, Utilities/Budget, Financials with sliders."""

from __future__ import annotations

import logging
import math
from datetime import date, timedelta
from html import escape
from typing import Optional

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit,
    QPushButton, QScrollArea, QFrame, QGridLayout, QGroupBox,
    QTabWidget, QSlider, QSpinBox, QSizePolicy,
)
from PySide6.QtCore import Qt, Signal, QObject, QThread
from PySide6.QtGui import QPixmap, QCursor

from listingtracker.models import Listing, Snapshot, Status
from listingtracker.finance import (
    FinanceConfig, monthly_carrying_cost, max_qualifying_price,
    qualifies, price_per_sqft, fee_per_sqft, closing_costs, max_down_payment, mortgage_breakdown,
    down_payment_for_budget, price_target_for_budget, _calc_dp_scenario,
    down_payment_required,
)
from listingtracker.crossref import CrossRefResult, EnrichmentResult, EnrichmentItem
from listingtracker.search import check_deal_breakers
from listingtracker.lastcheck import can_buy
from listingtracker.valuescore import compute_value_metrics, ValueMetrics
from listingtracker.areanews import AreaNews, CATEGORY_LABELS, SCOPES
from listingtracker.profiles import BuyerProfile
from listingtracker.ui.commute_tab import CommuteTab
from listingtracker import db as listing_db
from listingtracker import images as listing_images
from listingtracker import pricehistory
from listingtracker import rentals
from listingtracker import detailtabs

logger = logging.getLogger(__name__)

CARD_STYLE = """
QGroupBox {
    background: #1e1e1e;
    border: 1px solid #333;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: bold;
    font-size: 13px;
    color: #ccc;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 6px;
    color: #81d4fa;
}
"""

TAB_STYLE = """
QTabWidget::pane {
    border: 1px solid #333;
    border-radius: 6px;
    background: #1e1e1e;
    padding: 8px;
}
QTabBar::tab {
    background: #2a2a3e;
    color: #aaa;
    border: 1px solid #333;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 16px;
    margin-right: 2px;
    font-size: 12px;
}
QTabBar::tab:selected {
    background: #1e1e1e;
    color: #81d4fa;
    font-weight: bold;
}
QTabBar::tab:hover:!selected {
    background: #333;
    color: #ccc;
}
"""

SLIDER_STYLE = """
QSlider::groove:horizontal {
    border: 1px solid #444;
    height: 6px;
    background: #2a2a3e;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #81d4fa;
    border: 1px solid #5bb;
    width: 16px;
    margin: -5px 0;
    border-radius: 8px;
}
QSlider::sub-page:horizontal {
    background: #3a6a8a;
    border-radius: 3px;
}
"""

VAL_LABEL = "color: #e0e0e0; font-size: 13px;"
KEY_LABEL = "color: #888; font-size: 12px;"
BIG_NUM = "color: #fff; font-size: 22px; font-weight: bold;"
QUALIFY_YES = "color: #66bb6a; font-size: 15px; font-weight: bold;"
QUALIFY_NO = "color: #ef5350; font-size: 15px; font-weight: bold;"

AREA_NEWS_COLORS = {
    "violent": "#ef5350",
    "theft": "#ffa726",
    "fire": "#ff8a65",
    "death": "#b0bec5",
    "disruption": "#81d4fa",
}

class _ImageDownloadWorker(QObject):
    finished = Signal(int, list)  # listing_id, list of local paths

    def __init__(self, listing_id: int):
        super().__init__()
        self.listing_id = listing_id

    def run(self):
        try:
            paths = listing_images.download_listing_images(self.listing_id)
        except Exception:
            paths = []
        self.finished.emit(self.listing_id, paths)


class _ImageGallery(QWidget):
    """Horizontally scrollable listing photo gallery with nav arrows."""

    google_maps_requested = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paths: list[str] = []
        self._current = 0
        self._pixmap_cache: dict[str, QPixmap] = {}
        self.setFixedHeight(220)
        self.setStyleSheet("background: transparent;")
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(2)

        img_row = QHBoxLayout()
        img_row.setSpacing(0)

        self._prev_btn = QPushButton("<")
        self._prev_btn.setFixedSize(28, 180)
        self._prev_btn.setStyleSheet(
            "QPushButton { background: rgba(30,30,30,180); color: #fff; border: none; "
            "font-size: 18px; font-weight: bold; border-radius: 4px; }"
            "QPushButton:hover { background: rgba(60,60,60,200); }"
        )
        self._prev_btn.clicked.connect(self._go_prev)
        img_row.addWidget(self._prev_btn)

        self._image_label = QLabel()
        self._image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image_label.setMinimumHeight(180)
        self._image_label.setStyleSheet(
            "background: #151520; border: 1px solid #333; border-radius: 6px;"
        )
        self._image_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        img_row.addWidget(self._image_label, 1)

        self._next_btn = QPushButton(">")
        self._next_btn.setFixedSize(28, 180)
        self._next_btn.setStyleSheet(
            "QPushButton { background: rgba(30,30,30,180); color: #fff; border: none; "
            "font-size: 18px; font-weight: bold; border-radius: 4px; }"
            "QPushButton:hover { background: rgba(60,60,60,200); }"
        )
        self._next_btn.clicked.connect(self._go_next)
        img_row.addWidget(self._next_btn)

        layout.addLayout(img_row)

        bottom = QHBoxLayout()
        self._counter = QLabel()
        self._counter.setStyleSheet("color: #888; font-size: 11px;")
        bottom.addWidget(self._counter)
        bottom.addStretch()

        self._gmaps_btn = QPushButton("Google Maps")
        self._gmaps_btn.setStyleSheet(
            "QPushButton { background: #2a4a2a; color: #a5d6a7; border: none; "
            "border-radius: 3px; padding: 3px 10px; font-size: 11px; }"
            "QPushButton:hover { background: #3a6a3a; }"
        )
        self._gmaps_btn.setToolTip("Open location in Google Maps")
        self._gmaps_btn.setVisible(False)
        bottom.addWidget(self._gmaps_btn)

        self._streetview_btn = QPushButton("Street View")
        self._streetview_btn.setStyleSheet(
            "QPushButton { background: #2a3a5a; color: #90caf9; border: none; "
            "border-radius: 3px; padding: 3px 10px; font-size: 11px; }"
            "QPushButton:hover { background: #3a5a7a; }"
        )
        self._streetview_btn.setToolTip("Open Google Street View")
        self._streetview_btn.setVisible(False)
        bottom.addWidget(self._streetview_btn)

        layout.addLayout(bottom)

    def set_images(self, paths: list[str]):
        self._paths = paths
        self._current = 0
        self._show_current()

    def set_coords(self, lat: float, lon: float):
        if lat and lon:
            self._gmaps_btn.setVisible(True)
            self._streetview_btn.setVisible(True)
            maps_url = f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
            sv_url = f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lon}"
            try:
                self._gmaps_btn.clicked.disconnect()
            except RuntimeError:
                pass
            try:
                self._streetview_btn.clicked.disconnect()
            except RuntimeError:
                pass
            self._gmaps_btn.clicked.connect(lambda: self._open_url(maps_url))
            self._streetview_btn.clicked.connect(lambda: self._open_url(sv_url))
        else:
            self._gmaps_btn.setVisible(False)
            self._streetview_btn.setVisible(False)

    def set_loading(self):
        self._image_label.setText("Loading photos...")
        self._image_label.setStyleSheet(
            "background: #151520; border: 1px solid #333; border-radius: 6px; "
            "color: #666; font-size: 12px;"
        )
        self._counter.setText("")
        self._prev_btn.setVisible(False)
        self._next_btn.setVisible(False)

    def set_no_images(self):
        self._image_label.setText("No photos available")
        self._image_label.setStyleSheet(
            "background: #151520; border: 1px solid #333; border-radius: 6px; "
            "color: #555; font-size: 12px;"
        )
        self._counter.setText("")
        self._prev_btn.setVisible(False)
        self._next_btn.setVisible(False)

    def _show_current(self):
        if not self._paths:
            self.set_no_images()
            return

        self._current = max(0, min(self._current, len(self._paths) - 1))
        path = self._paths[self._current]

        if path not in self._pixmap_cache:
            pm = QPixmap(path)
            if not pm.isNull():
                self._pixmap_cache[path] = pm

        pm = self._pixmap_cache.get(path)
        if pm and not pm.isNull():
            scaled = pm.scaled(
                self._image_label.width() or 500, 180,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._image_label.setPixmap(scaled)
            self._image_label.setStyleSheet(
                "background: #0a0a12; border: 1px solid #333; border-radius: 6px;"
            )
        else:
            self._image_label.setText("Failed to load image")
            self._image_label.setStyleSheet(
                "background: #151520; border: 1px solid #333; border-radius: 6px; "
                "color: #555; font-size: 12px;"
            )

        total = len(self._paths)
        self._counter.setText(f"Photo {self._current + 1} of {total}")
        self._prev_btn.setVisible(total > 1)
        self._next_btn.setVisible(total > 1)

    def _go_prev(self):
        if self._paths:
            self._current = (self._current - 1) % len(self._paths)
            self._show_current()

    def _go_next(self):
        if self._paths:
            self._current = (self._current + 1) % len(self._paths)
            self._show_current()

    @staticmethod
    def _open_url(url: str):
        import webbrowser
        webbrowser.open(url)


PTYPE_HEADER_COLORS = {
    "CONDO": "#1a2e24",
    "TOWN": "#1a2434",
    "FREE": "#1a2434",
    "SEMI": "#1a2434",
    "RENTAL": "#2e1a1a",
}

def _header_bg_for_ptype(snap_property_type: Optional[str], url: str = "",
                          maintenance_fee: Optional[float] = None) -> str:
    if snap_property_type:
        pt = snap_property_type.lower()
        if "condo" in pt or "apartment" in pt:
            return PTYPE_HEADER_COLORS["CONDO"]
        if "town" in pt:
            return PTYPE_HEADER_COLORS["TOWN"]
        if "semi" in pt:
            return PTYPE_HEADER_COLORS["SEMI"]
        if "detach" in pt:
            return PTYPE_HEADER_COLORS["FREE"]
    url_lower = url.lower()
    if "rent" in url_lower or "lease" in url_lower:
        return PTYPE_HEADER_COLORS["RENTAL"]
    if "condo" in url_lower or "apartment" in url_lower:
        return PTYPE_HEADER_COLORS["CONDO"]
    if maintenance_fee and maintenance_fee > 0:
        return PTYPE_HEADER_COLORS["CONDO"]
    if "townhouse" in url_lower or "townhome" in url_lower:
        return PTYPE_HEADER_COLORS["TOWN"]
    if "house" in url_lower or "detached" in url_lower:
        return PTYPE_HEADER_COLORS["FREE"]
    return "#1a1a2e"


class DetailPane(QWidget):
    notes_saved = Signal(int, str)
    open_in_browser = Signal(str)
    research_requested = Signal(int)
    apply_enrichment_requested = Signal(int, dict)
    fetch_history_requested = Signal(int)
    favorite_toggled = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._listing: Optional[Listing] = None
        self._snapshots: list[Snapshot] = []
        self._finance_cfg = FinanceConfig()
        self._cross_ref: Optional[CrossRefResult] = None
        self._enrichment: Optional[EnrichmentResult] = None
        self._enrichment_searching: bool = False
        self._profile: Optional[BuyerProfile] = None
        self._commute_tab: Optional[CommuteTab] = None
        self._area_news: dict[int, AreaNews] = {}
        self._area_news_searching: set[int] = set()
        self._slider_updating = False
        self._build_ui()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._content = QWidget()
        self._content.setStyleSheet("background: transparent;")
        self._layout = QVBoxLayout(self._content)
        self._layout.setContentsMargins(16, 12, 16, 12)
        self._layout.setSpacing(0)

        # Header container with property-type colored background
        self._header_container = QFrame()
        self._header_container.setStyleSheet(
            "QFrame { background: #1a1a2e; border-radius: 8px; padding: 0; margin: 0 0 6px 0; }"
        )
        hdr_layout = QVBoxLayout(self._header_container)
        hdr_layout.setContentsMargins(14, 10, 14, 10)
        hdr_layout.setSpacing(0)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.title_label = QLabel("Select a listing to view details")
        self.title_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #fff; background: transparent;")
        self.title_label.setWordWrap(True)
        title_row.addWidget(self.title_label, 1)

        self._fav_btn = QPushButton("☆")
        self._fav_btn.setFixedSize(32, 32)
        self._fav_btn.setToolTip("Toggle favorite")
        self._fav_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; font-size: 22px; color: #666; }"
            "QPushButton:hover { color: #ffd54f; }"
        )
        self._fav_btn.clicked.connect(self._toggle_favorite)
        self._fav_btn.setVisible(False)
        title_row.addWidget(self._fav_btn)
        hdr_layout.addLayout(title_row)

        self.subtitle_label = QLabel()
        self.subtitle_label.setStyleSheet("font-size: 13px; color: #ccc; margin-bottom: 4px; background: transparent;")
        hdr_layout.addWidget(self.subtitle_label)

        self.status_label = QLabel()
        self.status_label.setStyleSheet("font-size: 14px; margin-bottom: 2px; background: transparent;")
        hdr_layout.addWidget(self.status_label)

        self.price_hero = QLabel()
        self.price_hero.setTextFormat(Qt.TextFormat.RichText)
        self.price_hero.setStyleSheet(BIG_NUM + " background: transparent;")
        hdr_layout.addWidget(self.price_hero)

        self.qualify_label = QLabel()
        self.qualify_label.setStyleSheet("background: transparent;")
        hdr_layout.addWidget(self.qualify_label)

        # Property stats row
        self.stats_label = QLabel()
        self.stats_label.setStyleSheet("color: #81d4fa; font-size: 13px; font-weight: bold; padding: 6px 0 2px 0; background: transparent;")
        hdr_layout.addWidget(self.stats_label)

        self.commute_label = QLabel()
        self.commute_label.setStyleSheet("color: #ccc; font-size: 12px; padding: 0 0 2px 0; background: transparent;")
        self.commute_label.setVisible(False)
        hdr_layout.addWidget(self.commute_label)

        self.type_label = QLabel()
        self.type_label.setStyleSheet("color: #ddd; font-size: 11px; padding: 0 0 2px 0; background: transparent;")
        hdr_layout.addWidget(self.type_label)

        self.pos_label = QLabel()
        self.pos_label.setStyleSheet(
            "color: #fff; background: #c62828; font-size: 11px; font-weight: bold; "
            "padding: 2px 8px; border-radius: 3px; margin: 2px 0;"
        )
        self.pos_label.setVisible(False)
        hdr_layout.addWidget(self.pos_label)

        self.broker_label = QLabel()
        self.broker_label.setStyleSheet("color: #aaa; font-size: 11px; padding-top: 2px; background: transparent;")
        self.broker_label.setWordWrap(True)
        hdr_layout.addWidget(self.broker_label)

        self._layout.addWidget(self._header_container)

        # Image gallery
        self._gallery = _ImageGallery()
        self._gallery.setVisible(False)
        self._layout.addWidget(self._gallery)

        self._img_thread: QThread | None = None
        self._img_worker: _ImageDownloadWorker | None = None

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(TAB_STYLE)
        self._layout.addWidget(self.tabs)

        # Cards area (for non-tab cards like cross-check, enrichment, parse errors, timeline)
        self.cards_widget = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_widget)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(0)
        self._layout.addWidget(self.cards_widget)

        # Chart area with fetch history button
        self.chart_container = QWidget()
        self.chart_layout = QVBoxLayout(self.chart_container)
        self.chart_layout.setContentsMargins(0, 8, 0, 0)

        chart_header = QHBoxLayout()
        chart_title = self._chart_title = QLabel("Price History")
        chart_title.setStyleSheet("color: #81d4fa; font-size: 12px; font-weight: bold;")
        chart_header.addWidget(chart_title)
        chart_header.addStretch()
        self.fetch_history_btn = QPushButton("Fetch History")
        self.fetch_history_btn.setStyleSheet(
            "QPushButton { background: #5c3d99; color: #e0c0ff; border: none; "
            "border-radius: 4px; padding: 4px 12px; font-size: 11px; }"
            "QPushButton:hover { background: #7b52c7; }"
            "QPushButton:disabled { background: #3a3a3a; color: #666; }"
        )
        self.fetch_history_btn.clicked.connect(self._request_fetch_history)
        chart_header.addWidget(self.fetch_history_btn)
        self.chart_layout.addLayout(chart_header)

        self.chart_widget = QLabel("No price history")
        self.chart_widget.setMinimumHeight(180)
        self.chart_widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.chart_widget.setStyleSheet(
            "background: #1e1e1e; border: 1px solid #333; border-radius: 8px; "
            "color: #666; font-size: 12px;"
        )
        self.chart_layout.addWidget(self.chart_widget)

        self.forecast_label = QLabel()
        self.forecast_label.setWordWrap(True)
        self.forecast_label.setTextFormat(Qt.TextFormat.RichText)
        self.forecast_label.setStyleSheet(
            "background: #1a1a2e; border: 1px solid #6c63ff; border-radius: 8px; "
            "padding: 8px 10px; color: #ccc; font-size: 12px; margin-top: 6px;"
        )
        self.forecast_label.setVisible(False)
        self.chart_layout.addWidget(self.forecast_label)
        self._layout.addWidget(self.chart_container)

        # Notes
        notes_group = QGroupBox("My Notes")
        notes_group.setStyleSheet(CARD_STYLE)
        notes_inner = QVBoxLayout(notes_group)
        self.notes_edit = QTextEdit()
        self.notes_edit.setMaximumHeight(80)
        self.notes_edit.setStyleSheet(
            "QTextEdit { background: #252525; color: #ddd; border: 1px solid #444; "
            "border-radius: 4px; padding: 4px; font-size: 12px; }"
        )
        notes_inner.addWidget(self.notes_edit)

        btn_row = QHBoxLayout()
        self.save_notes_btn = QPushButton("Save Notes")
        self.save_notes_btn.setStyleSheet(
            "QPushButton { background: #2d5a27; color: #fff; border: none; "
            "border-radius: 4px; padding: 5px 14px; font-size: 12px; }"
            "QPushButton:hover { background: #3a7a30; }"
        )
        self.save_notes_btn.clicked.connect(self._save_notes)
        btn_row.addWidget(self.save_notes_btn)

        self.open_btn = QPushButton("Open in Browser")
        self.open_btn.setStyleSheet(
            "QPushButton { background: #1a5276; color: #fff; border: none; "
            "border-radius: 4px; padding: 5px 14px; font-size: 12px; }"
            "QPushButton:hover { background: #21689a; }"
        )
        self.open_btn.clicked.connect(self._open_browser)
        btn_row.addWidget(self.open_btn)

        self.research_btn = QPushButton("Research More Details")
        self.research_btn.setToolTip(
            "Check other listing sites, fetch price history, and search local news "
            "for crime, fires and other incidents near this home"
        )
        self.research_btn.setStyleSheet(
            "QPushButton { background: #00695c; color: #fff; border: none; "
            "border-radius: 4px; padding: 5px 14px; font-size: 12px; }"
            "QPushButton:hover { background: #00897b; }"
            "QPushButton:disabled { background: #3a3a3a; color: #888; }"
        )
        self.research_btn.clicked.connect(self._request_research)
        btn_row.addWidget(self.research_btn)
        btn_row.addStretch()
        notes_inner.addLayout(btn_row)
        self._layout.addWidget(notes_group)

        self._layout.addStretch()
        scroll.setWidget(self._content)
        outer.addWidget(scroll)

    def _show_commute_summary(self, text: str):
        self.commute_label.setText(text)
        self.commute_label.setVisible(True)

    def _listing_cfg(self) -> FinanceConfig:
        """The finance settings with the shown home's utilities (what its fee doesn't cover, at
        its city's averages) in its monthly costs."""
        from listingtracker import utilitycosts
        snap = self._snapshots[-1] if self._snapshots else None
        return utilitycosts.cfg_for(self._finance_cfg, snap, self._listing.city if self._listing else "")

    def set_finance_config(self, cfg: FinanceConfig):
        self._finance_cfg = cfg
        if self._listing and self._snapshots:
            self._update_display()

    def set_profile(self, profile: Optional[BuyerProfile]):
        self._profile = profile
        if self._listing and self._snapshots:
            self._update_display()

    def set_cross_ref(self, xref: Optional[CrossRefResult], update: bool = True):
        self._cross_ref = xref
        if update and self._listing and self._snapshots:
            self._update_display()

    def set_enrichment(self, enrichment: Optional[EnrichmentResult], searching: bool = False):
        self._enrichment = enrichment
        self._enrichment_searching = searching
        if self._listing and self._snapshots:
            self._update_display()

    def show_listing(self, listing: Listing, snapshots: list[Snapshot]):
        if not self._listing or self._listing.id != listing.id:
            self._enrichment = None
            self._enrichment_searching = False
        self._listing = listing
        self._snapshots = snapshots
        self._update_display()

    def _update_display(self):
        listing = self._listing
        if not listing:
            return

        snap = self._snapshots[-1] if self._snapshots else None
        self._prices = pricehistory.summarize(listing.id, self._snapshots)

        # Title
        addr = listing.address or "Unknown Address"
        if listing.unit:
            addr = f"Unit {listing.unit} — {addr}"
        self.title_label.setText(addr)
        self._fav_btn.setVisible(True)
        self._update_favorite_btn()

        # Subtitle
        parts = []
        if listing.building_name:
            parts.append(listing.building_name)
        if listing.city:
            parts.append(listing.city)
        if listing.neighbourhood:
            parts.append(listing.neighbourhood)
        if listing.mls_number:
            parts.append(f"MLS# {listing.mls_number}")
        self.subtitle_label.setText("  ·  ".join(parts) if parts else "")

        # Status
        if snap:
            status_text = snap.status.value if isinstance(snap.status, Status) else str(snap.status)
            colors = {
                "FOR_SALE": "#66bb6a", "SOLD": "#ef5350", "SOLD_CONDITIONAL": "#ffa726",
                "TERMINATED": "#ef5350", "EXPIRED": "#888", "DELISTED": "#888",
                "BLOCKED": "#ffa726", "UNKNOWN": "#666",
            }
            c = colors.get(status_text, "#666")
            shown = status_text.replace("_", " ")
            if rentals.is_rental(listing):  # a rental is for rent, then rented
                shown = {"FOR_SALE": "FOR RENT", "SOLD": "RENTED", "SOLD_CONDITIONAL": "RENTED"}.get(status_text, shown)
            self.status_label.setText(
                f'<span style="color:{c}; font-weight:bold; font-size:13px;">'
                f'● {shown}</span>'
            )
        else:
            self.status_label.setText('<span style="color:#666;">No data yet</span>')

        # Price hero
        sold = self._prices.sold
        if snap and snap.list_price and rentals.is_rental(listing):
            # The monthly rent where a sale shows its asking price, the year's rent smaller beside it
            self.price_hero.setText(f'${snap.list_price:,.0f}<span style="font-size:14px;">/mo</span>&nbsp;&nbsp;'
                                    f'<span style="font-size:12px; font-weight:normal; color:#999;">'
                                    f'${snap.list_price * 12:,.0f}/yr</span>')
            self.price_hero.setVisible(True)
        elif snap and sold:
            # A sold listing leads with what it sold for, and when, beside what it asked
            day = date.fromisoformat(sold[0][:10])
            when = f"{day:%b} {day.day}, {day.year}"
            asked = f" · asked ${snap.list_price:,.0f}" if snap.list_price else ""
            self.price_hero.setText(
                f"${sold[1]:,.0f}&nbsp;&nbsp;<span style=\"font-size:12px; font-weight:normal; color:#999;\">"
                f"Sold {when}{asked}</span>")
            self.price_hero.setVisible(True)
        elif snap and snap.list_price:
            self._seller_estimate = None
            hero = f"${snap.list_price:,.0f}"
            # What the seller likely paid, in smaller text beside it: their recorded purchase, or
            # an estimate from similar homes' sales when there is none
            bought = self._prices.bought
            if bought:
                paid = f"Bought ${bought[1]:,.0f} · {bought[0][:4]}"
            else:
                from listingtracker import purchaseprice
                est = purchaseprice.estimate(purchaseprice.home_for(listing, snap, purchaseprice.type_guesser()),
                                             purchaseprice.sales_pool())
                paid = f"Est. ${est.price:,.0f} · ~{est.year}" if est else ""
                self._seller_estimate = (str(est.year), est.price) if est else None
            if paid:
                hero += f'&nbsp;&nbsp;<span style="font-size:12px; font-weight:normal; color:#999;">{paid}</span>'
            self.price_hero.setText(hero)
            self.price_hero.setVisible(True)
        else:
            self.price_hero.setVisible(False)

        # Clear old cards
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.commute_label.setVisible(False)
        if self._commute_tab is not None:
            self._commute_tab.deleteLater()
            self._commute_tab = None

        if not snap:
            self.qualify_label.setVisible(False)
            self.stats_label.setVisible(False)
            self.type_label.setVisible(False)
            self.pos_label.setVisible(False)
            self.broker_label.setVisible(False)
            self.tabs.setVisible(False)
            self._gallery.setVisible(False)
            hdr_color = _header_bg_for_ptype(None, listing.url)
            self._header_container.setStyleSheet(
                f"QFrame {{ background: {hdr_color}; border-radius: 8px; padding: 0; margin: 0 0 6px 0; }}"
            )
            self.notes_edit.setPlainText(listing.user_notes or "")
            return

        cfg = self._listing_cfg()
        fee_includes = snap.fee_includes or ""

        # Qualification badge + deal-breaker check
        breakers = check_deal_breakers(snap, self._profile) if self._profile else []
        if not can_buy(snap.status):
            self.qualify_label.setVisible(False)  # sold or withdrawn: nothing to qualify for
        elif snap.list_price:
            if rentals.is_rental(listing):
                q = rentals.qualifies(snap.list_price, cfg)
            else:
                q = qualifies(
                    snap.list_price, snap.maintenance_fee or 0,
                    snap.taxes_annual or 0, fee_includes, cfg
                )
            if breakers:
                self.qualify_label.setText(f"DEAL BREAKER: {breakers[0]}")
                self.qualify_label.setStyleSheet(QUALIFY_NO)
            elif q:
                self.qualify_label.setText("QUALIFIES")
                self.qualify_label.setStyleSheet(QUALIFY_YES)
            else:
                self.qualify_label.setText("DOES NOT QUALIFY")
                self.qualify_label.setStyleSheet(QUALIFY_NO)
            self.qualify_label.setVisible(True)
        else:
            if breakers:
                self.qualify_label.setText(f"DEAL BREAKER: {breakers[0]}")
                self.qualify_label.setStyleSheet(QUALIFY_NO)
                self.qualify_label.setVisible(True)
            else:
                self.qualify_label.setVisible(False)

        # Stats row
        ppsf = fpsf = None
        if snap.list_price:
            ppsf = price_per_sqft(snap.list_price, snap.sqft_min, snap.sqft_max)
            fpsf = fee_per_sqft(snap.maintenance_fee or 0, snap.sqft_min, snap.sqft_max)

        stats_parts = []
        if snap.beds:
            stats_parts.append(f"{snap.beds} Bed{'s' if snap.beds > 1 else ''}")
        if snap.baths:
            stats_parts.append(f"{snap.baths} Bath{'s' if snap.baths > 1 else ''}")
        sqft_str = self._format_sqft(snap.sqft_min, snap.sqft_max)
        if sqft_str != "—":
            stats_parts.append(f"{sqft_str} sqft")
        if snap.parking:
            stats_parts.append(self._clean_field(snap.parking))
        if stats_parts:
            self.stats_label.setText("  ·  ".join(stats_parts))
            self.stats_label.setVisible(True)
        else:
            self.stats_label.setVisible(False)

        # A rental's terms under its type: when it's free, the lease, what the rent includes
        terms = ([f"{label}: {value}" for label, value in detailtabs.rental_facts(snap) if label != "Parking"]
                 if rentals.is_rental(listing) else [])
        if snap.property_type or terms:
            self.type_label.setText("  ·  ".join(([snap.property_type] if snap.property_type else []) + terms))
            self.type_label.setWordWrap(True)
            self.type_label.setVisible(True)
        else:
            self.type_label.setVisible(False)

        if snap.power_of_sale:
            self.pos_label.setText("POWER OF SALE")
            self.pos_label.setVisible(True)
        else:
            self.pos_label.setVisible(False)

        if snap.broker:
            self.broker_label.setText(f"Listed by {self._clean_field(snap.broker)}")
            self.broker_label.setVisible(True)
        else:
            self.broker_label.setVisible(False)

        # Update header color based on property type
        hdr_color = _header_bg_for_ptype(
            snap.property_type, listing.url, snap.maintenance_fee
        )
        self._header_container.setStyleSheet(
            f"QFrame {{ background: {hdr_color}; border-radius: 8px; padding: 0; margin: 0 0 6px 0; }}"
        )

        # Image gallery
        self._load_images(listing)

        # Build tabs
        self.tabs.clear()
        self.tabs.setVisible(True)

        # Tab 1: Highlights
        hl_tab = self._build_highlights_tab(snap)
        self.tabs.addTab(hl_tab, "Highlights")

        # Tab 2: Utilities & Inclusions
        util_tab = self._build_utilities_tab(snap, fee_includes)
        self.tabs.addTab(util_tab, "Utilities && Inclusions")

        if rentals.is_rental(listing):
            # A rental: no budget, offer or sales; its own monthly cost and value
            if snap.list_price:
                self.tabs.addTab(self._build_rent_tab(snap), "Rent && Value")
        else:
            # Tab 3: Budget
            budget_tab = self._build_budget_tab(snap, fee_includes)
            self.tabs.addTab(budget_tab, "Budget")

            # Tab 4: Value Score
            if snap.list_price:
                value_tab = self._build_value_tab(snap, fee_includes)
                self.tabs.addTab(value_tab, "Value")

            # Offer tab (combined offer + financials)
            if snap.list_price:
                offer_tab = self._build_offer_tab(snap, listing.id, fee_includes, listing.city or "", listing)
                self.tabs.addTab(offer_tab, "Offer")

            if snap.list_price:
                comp_tab = self._build_comparables_tab(listing, snap)
                self.tabs.addTab(comp_tab, "Comparables")

            try:
                from listingtracker import buildingsales
                building = buildingsales.summary_for(listing, snap)
            except Exception as e:  # the sales are extra: never let them stop the listing showing
                logger.warning("Building sales unavailable for %s: %s", listing.url, e)
                building = None
            if building:
                self.tabs.addTab(self._build_building_sales_tab(building), "Building Sales")

        from listingtracker import discussion
        from listingtracker.ui.discussion_panel import CommentsTab
        count = len(discussion.comments(listing.id))
        self.tabs.addTab(CommentsTab(listing.id), f"Comments ({count})" if count else "Comments")

        if self._profile:
            self._commute_tab = CommuteTab(listing, self._profile)
            self._commute_tab.summary_ready.connect(self._show_commute_summary)
            self.tabs.addTab(self._commute_tab, "Commute")

        # Non-tab cards
        if snap.parse_errors:
            err_card = self._make_card("Parse Warnings")
            err_label = QLabel(snap.parse_errors)
            err_label.setWordWrap(True)
            err_label.setStyleSheet("color: #ef5350; font-size: 12px;")
            err_card.layout().addWidget(err_label)
            self.cards_layout.addWidget(err_card)

        if self._profile:
            warnings = self._check_timeline_warnings(snap)
            if warnings:
                tl_card = self._make_card("Timeline")
                for w in warnings:
                    wl = QLabel(w["text"])
                    wl.setWordWrap(True)
                    color = "#ffa726" if w["level"] == "warn" else "#ef5350"
                    wl.setStyleSheet(f"color: {color}; font-size: 12px; padding: 2px 0;")
                    tl_card.layout().addWidget(wl)
                self.cards_layout.addWidget(tl_card)

        if self._cross_ref is not None and listing:
            self._build_crossref_card(listing, self._cross_ref)
        if (self._enrichment or self._enrichment_searching) and listing:
            self._build_enrichment_card(listing)
        if listing.id in self._area_news or listing.id in self._area_news_searching:
            self._build_area_news_card(listing)

        self.notes_edit.setPlainText(listing.user_notes or "")
        self._update_chart()

    # --- Tab builders ---

    def _build_highlights_tab(self, snap: Snapshot) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)

        items = detailtabs.highlights(snap, self._prices.days_on_market,
                                      rental=bool(self._listing and rentals.is_rental(self._listing)))

        for i, (label, value) in enumerate(items):
            col = (i % 2) * 2
            r = i // 2
            grid.addWidget(self._hl_key(label), r, col)
            grid.addWidget(self._hl_val(value), r, col + 1)

        layout.addLayout(grid)
        layout.addStretch()
        return w

    def _build_utilities_tab(self, snap: Snapshot, fee_includes: str) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)

        rental = bool(self._listing and rentals.is_rental(self._listing))
        items = detailtabs.utilities(snap, rental=rental)

        for i, (label, value) in enumerate(items):
            col = (i % 2) * 2
            r = i // 2
            grid.addWidget(self._hl_key(label), r, col)
            v = self._hl_val(value)
            if value == "Included":
                v.setStyleSheet("color: #66bb6a; font-size: 13px; font-weight: bold; padding: 2px 0;")
            elif value == "Not Included":
                v.setStyleSheet("color: #ef5350; font-size: 13px; font-weight: bold; padding: 2px 0;")
            grid.addWidget(v, r, col + 1)

        layout.addLayout(grid)

        from listingtracker import utilitycosts
        cost_lbl = QLabel("Utilities you'd pay: " + utilitycosts.describe(
            utilitycosts.estimate(snap, self._listing.city if self._listing else ""), rental=rental))
        cost_lbl.setStyleSheet("color: #ddd; font-size: 12px; margin-top: 8px;")
        cost_lbl.setWordWrap(True)
        layout.addWidget(cost_lbl)

        if fee_includes:
            sep = QFrame()
            sep.setFrameShape(QFrame.Shape.HLine)
            sep.setStyleSheet("color: #333; margin: 8px 0;")
            layout.addWidget(sep)
            inc_lbl = QLabel(f"Rent includes: {detailtabs.included_in_rent(snap)}" if rental
                             else f"Fee includes: {self._clean_field(fee_includes)}")
            inc_lbl.setStyleSheet("color: #888; font-size: 11px;")
            inc_lbl.setWordWrap(True)
            layout.addWidget(inc_lbl)

        layout.addStretch()
        return w

    def _build_budget_tab(self, snap: Snapshot, fee_includes: str) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)

        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)

        items = detailtabs.budget(snap)

        for i, (label, value) in enumerate(items):
            col = (i % 2) * 2
            r = i // 2
            grid.addWidget(self._hl_key(label), r, col)
            grid.addWidget(self._hl_val(value), r, col + 1)

        layout.addLayout(grid)

        # Monthly budget analysis
        if self._profile and self._profile.monthly_allin_target > 0 and snap.list_price:
            budget_target = self._profile.monthly_allin_target
            cfg = self._listing_cfg()
            mcc = monthly_carrying_cost(
                snap.list_price, snap.maintenance_fee or 0,
                snap.taxes_annual or 0, fee_includes, cfg
            )

            sep = QFrame()
            sep.setFrameShape(QFrame.Shape.HLine)
            sep.setStyleSheet("color: #333; margin: 8px 0;")
            layout.addWidget(sep)

            budget_hdr = QLabel(f"Monthly Budget Target: ${budget_target:,.0f}/mo")
            budget_hdr.setStyleSheet(
                "color: #81d4fa; font-size: 13px; font-weight: bold; margin-bottom: 4px;"
            )
            layout.addWidget(budget_hdr)

            budget_grid = QGridLayout()
            budget_grid.setColumnStretch(1, 1)
            budget_grid.setHorizontalSpacing(12)
            budget_grid.setVerticalSpacing(6)
            brow = 0

            if mcc is not None:
                diff = mcc - budget_target
                if diff <= 0:
                    status_txt = f"${abs(diff):,.0f}/mo under budget"
                    status_color = "#66bb6a"
                else:
                    status_txt = f"${diff:,.0f}/mo over budget"
                    status_color = "#ef5350"
                budget_grid.addWidget(self._hl_key("Current vs Budget"), brow, 0)
                sv = self._hl_val(status_txt)
                sv.setStyleSheet(f"color: {status_color}; font-size: 14px; font-weight: bold;")
                budget_grid.addWidget(sv, brow, 1)
                brow += 1

            if mcc is not None and mcc > budget_target:
                dp_needed = down_payment_for_budget(
                    snap.list_price, snap.maintenance_fee or 0,
                    snap.taxes_annual or 0, fee_includes,
                    budget_target, cfg,
                )
                if dp_needed is not None:
                    budget_grid.addWidget(self._hl_key("Down Payment Needed"), brow, 0)
                    dp_lbl = self._hl_val(
                        f"${dp_needed:,.0f} ({dp_needed/snap.list_price*100:.0f}%)"
                    )
                    dp_extra = dp_needed - max_down_payment(snap.list_price, cfg)
                    if dp_extra > 0:
                        dp_lbl.setStyleSheet("color: #ef5350; font-size: 14px; font-weight: bold;")
                    else:
                        dp_lbl.setStyleSheet("color: #66bb6a; font-size: 14px; font-weight: bold;")
                    budget_grid.addWidget(dp_lbl, brow, 1)
                    brow += 1

                price_tgt = price_target_for_budget(
                    snap.maintenance_fee or 0, snap.taxes_annual or 0,
                    fee_includes, budget_target, cfg,
                )
                if price_tgt > 0:
                    budget_grid.addWidget(self._hl_key("Price Target"), brow, 0)
                    reduction = snap.list_price - price_tgt
                    pt_lbl = self._hl_val(f"${price_tgt:,.0f} (-${reduction:,.0f})")
                    pt_lbl.setStyleSheet("color: #ffa726; font-size: 14px; font-weight: bold;")
                    budget_grid.addWidget(pt_lbl, brow, 1)

            layout.addLayout(budget_grid)

        # What you and the people you share with suggest offering
        from listingtracker.ui.discussion_panel import OfferSuggestions
        layout.addWidget(OfferSuggestions(snap.listing_id, snap.list_price or 0,
                                          details=self._suggestion_details,
                                          try_offer=self._try_suggested_offer))

        layout.addStretch()
        return w

    def _build_rent_tab(self, snap: Snapshot) -> QWidget:
        """A rental's monthly cost, whether a landlord would likely take the buyer, and its value
        score (rentals)."""
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)
        cfg = self._listing_cfg()
        v = rentals.value_metrics(snap.list_price, snap.sqft_min, snap.sqft_max, snap.beds, cfg)
        score = v.score or 0
        color = "#66bb6a" if score >= 60 else "#ffa726" if score >= 40 else "#ef5350"
        head = QLabel(f"Value Score: {v.score:.0f}" if v.score is not None else "Value Score: —")
        head.setStyleSheet(f"color: {color}; font-size: 22px; font-weight: bold; margin-bottom: 8px;")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(head)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setHorizontalSpacing(24)
        rows = [("Rent", f"${snap.list_price:,.0f}"),
                ("Utilities (est.)", f"${rentals.utilities(cfg):,.0f}"),
                ("Tenant insurance", f"${rentals.TENANT_INSURANCE:,.0f}"),
                ("Monthly all-in", f"${v.monthly_cost:,.0f}" if v.monthly_cost else "—"),
                ("Rent / sqft", f"${v.rent_psf:.2f}" if v.rent_psf else "—")]
        rows += [(label, f"{sub:.0f}  ({weight * 100:.0f}% of the score)") for label, sub, weight in v.components]
        for r, (label, value) in enumerate(rows):
            grid.addWidget(self._hl_key(label), r, 0)
            grid.addWidget(self._hl_val(value), r, 1)
        layout.addLayout(grid)
        q = rentals.qualifies(snap.list_price, cfg)
        share = f"{rentals.RENT_SHARE_OF_INCOME * 100:.0f}%"
        note = QLabel(("Landlords usually take a household whose rent is at most " + share + " of its income"
                       + (f": up to ${cfg.annual_income / 12 * rentals.RENT_SHARE_OF_INCOME:,.0f} a month for yours"
                          if cfg.annual_income > 0 else "") + ". " if q is not None else "")
                      + "Utilities are city averages; many rentals include some.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #999; font-size: 11px; margin-top: 8px;")
        layout.addWidget(note)
        layout.addStretch()
        return w

    def _build_value_tab(self, snap: Snapshot, fee_includes: str) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)

        cfg = self._listing_cfg()
        vm = compute_value_metrics(
            snap.list_price, snap.maintenance_fee, snap.taxes_annual,
            fee_includes, snap.sqft_min, snap.sqft_max, snap.beds, cfg,
        )

        # Composite score header
        score_color = "#66bb6a" if (vm.score or 0) >= 60 else (
            "#ffa726" if (vm.score or 0) >= 40 else "#ef5350"
        )
        score_label = QLabel(f"Value Score: {vm.score:.0f}" if vm.score is not None else "Value Score: —")
        score_label.setStyleSheet(
            f"color: {score_color}; font-size: 22px; font-weight: bold; margin-bottom: 8px;"
        )
        score_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(score_label)

        # Per-sqft metrics grid
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)

        metrics = [
            ("Price / sqft", f"${vm.price_psf:,.0f}" if vm.price_psf else "—"),
            ("Fee / sqft", f"${vm.fee_psf:.2f}" if vm.fee_psf else "—"),
            ("Tax / sqft", f"${vm.tax_psf:.2f}" if vm.tax_psf else "—"),
            ("Amenity Cost / sqft", f"${vm.amenity_cost:.2f}" if vm.amenity_cost else "—"),
        ]
        for i, (label, value) in enumerate(metrics):
            col = (i % 2) * 2
            r = i // 2
            grid.addWidget(self._hl_key(label), r, col)
            grid.addWidget(self._hl_val(value), r, col + 1)

        layout.addLayout(grid)

        # Score breakdown
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #333; margin: 8px 0;")
        layout.addWidget(sep)

        breakdown_hdr = QLabel("Score Breakdown")
        breakdown_hdr.setStyleSheet(
            "color: #81d4fa; font-size: 13px; font-weight: bold; margin-bottom: 4px;"
        )
        layout.addWidget(breakdown_hdr)

        bars_layout = QVBoxLayout()
        bars_layout.setSpacing(4)

        components = [(label, getattr(vm, attr), weight)
                      for label, attr, weight in detailtabs.VALUE_COMPONENTS]

        for name, sub_score, weight in components:
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = QLabel(f"{name} ({weight*100:.0f}%)")
            lbl.setFixedWidth(150)
            lbl.setStyleSheet("color: #aaa; font-size: 12px;")
            row.addWidget(lbl)

            bar_bg = QFrame()
            bar_bg.setFixedHeight(14)
            bar_bg.setStyleSheet("background: #1a1a2e; border-radius: 3px;")
            bar_inner = QFrame(bar_bg)
            pct = max(0, min(100, sub_score))
            bar_color = "#66bb6a" if pct >= 60 else ("#ffa726" if pct >= 40 else "#ef5350")
            bar_inner.setStyleSheet(
                f"background: {bar_color}; border-radius: 3px;"
            )
            bar_inner.setFixedHeight(14)
            bar_inner.setFixedWidth(max(1, int(pct * 1.8)))
            row.addWidget(bar_bg, 1)

            score_val = QLabel(f"{sub_score:.0f}")
            score_val.setFixedWidth(30)
            score_val.setAlignment(Qt.AlignmentFlag.AlignRight)
            score_val.setStyleSheet(f"color: {bar_color}; font-size: 12px; font-weight: bold;")
            row.addWidget(score_val)

            bars_layout.addLayout(row)

        layout.addLayout(bars_layout)
        layout.addStretch()
        return w

    def _build_offer_tab(self, snap: Snapshot, listing_id: int, fee_includes: str, city: str = "",
                         listing: Optional[Listing] = None) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)

        cfg = self._listing_cfg()
        dom = self._prices.days_on_market
        price = snap.list_price
        sqft = snap.sqft_max or snap.sqft_min or 0

        peer_stats = listing_db.get_peer_stats(
            listing_id, city=city, beds=snap.beds or 0,
            list_price=price, sqft=sqft,
        )

        pct_range, advice = detailtabs.offer_bracket(dom, peer_stats)

        # --- Market context ---
        if dom is not None and dom > 0:
            dom_lbl = QLabel(f"Days on Market: {dom}")
            dom_lbl.setStyleSheet("color: #81d4fa; font-size: 13px; font-weight: bold;")
            layout.addWidget(dom_lbl)

        advice_lbl = QLabel(advice)
        advice_lbl.setStyleSheet("color: #ffa726; font-size: 12px; margin: 4px 0 8px 0;")
        advice_lbl.setWordWrap(True)
        layout.addWidget(advice_lbl)

        # --- Offer price slider + editable percentage ---
        price_hdr = QLabel("Your Offer")
        price_hdr.setStyleSheet("color: #81d4fa; font-size: 12px; font-weight: bold;")
        layout.addWidget(price_hdr)

        price_lo = int(price * 0.70)
        price_hi = int(price * 1.05)
        default_pct = (pct_range[0] + pct_range[1]) // 2
        default_offer = int(price * default_pct / 100)

        offer_row = QHBoxLayout()
        self._offer_slider = QSlider(Qt.Orientation.Horizontal)
        self._offer_slider.setStyleSheet(SLIDER_STYLE)
        self._offer_slider.setRange(price_lo, price_hi)
        self._offer_slider.setValue(default_offer)
        self._offer_slider.setSingleStep(1000)
        self._offer_slider.setPageStep(5000)

        self._offer_display = QLabel(f"${default_offer:,}")
        self._offer_display.setStyleSheet("color: #fff; font-size: 14px; font-weight: bold; min-width: 100px;")
        self._offer_display.setAlignment(Qt.AlignmentFlag.AlignRight)

        self._offer_pct_spin = QSpinBox()
        self._offer_pct_spin.setRange(70, 105)
        self._offer_pct_spin.setValue(default_pct)
        self._offer_pct_spin.setSuffix("%")
        self._offer_pct_spin.setStyleSheet(
            "QSpinBox { background: #2a2a2a; color: #fff; border: 1px solid #555; "
            "border-radius: 3px; padding: 2px 4px; font-size: 13px; font-weight: bold; "
            "min-width: 60px; max-width: 70px; }"
        )
        self._offer_pct_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)

        offer_row.addWidget(self._offer_slider, stretch=1)
        offer_row.addWidget(self._offer_display)
        offer_row.addWidget(self._offer_pct_spin)
        layout.addLayout(offer_row)

        # --- Suggested price (clickable) ---
        suggested_price, factors = self._offer_factors(listing, snap, price, dom, peer_stats)
        self._suggested_offer_price = suggested_price

        suggest_row = QHBoxLayout()
        range_lo_dollar = int(price * pct_range[0] / 100)
        range_hi_dollar = int(price * pct_range[1] / 100)
        range_lbl = QLabel(
            (f"Usual after {dom} day{'s' if dom != 1 else ''} on the market: " if dom else "Usual range: ") +
            f"${range_lo_dollar:,} -- ${range_hi_dollar:,} "
            f"({pct_range[0]}% -- {pct_range[1]}%)"
        )
        range_lbl.setStyleSheet("color: #888; font-size: 11px;")
        suggest_row.addWidget(range_lbl)

        if suggested_price:
            suggest_pct = suggested_price / price * 100 if price > 0 else 0
            self._suggest_btn = QPushButton(f"Suggested: ${suggested_price:,} ({suggest_pct:.1f}%)")
            self._suggest_btn.setStyleSheet(
                "QPushButton { background: #2d4a1e; color: #a5d6a7; border: 1px solid #4caf50; "
                "border-radius: 4px; padding: 3px 10px; font-size: 11px; font-weight: bold; }"
                "QPushButton:hover { background: #3a6027; border-color: #66bb6a; }"
            )
            self._suggest_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._suggest_btn.clicked.connect(lambda: self._apply_suggested_offer())
            suggest_row.addWidget(self._suggest_btn)
        suggest_row.addStretch()
        layout.addLayout(suggest_row)

        # --- Everything the suggestion weighed, as the buyer sees it ---
        if factors:
            f_hdr = QLabel("What affects your offer")
            f_hdr.setStyleSheet("color: #81d4fa; font-size: 12px; font-weight: bold; margin-top: 6px;")
            layout.addWidget(f_hdr)
            tone_color = {"good": "#66bb6a", "bad": "#ef5350"}
            for f in factors:
                effect = (f' <span style="color:#888;">(offer {detailtabs.signed(f["effect"])})</span>'
                          if f.get("effect") else "")
                f_lbl = QLabel(f'<span style="color:{tone_color.get(f["tone"], "#bbb")};">'
                               f'{escape(f["text"])}</span>{effect}')
                f_lbl.setTextFormat(Qt.TextFormat.RichText)
                f_lbl.setWordWrap(True)
                f_lbl.setStyleSheet("font-size: 11px; margin-left: 6px;")
                layout.addWidget(f_lbl)

        # --- Down payment slider with percentage spinner ---
        dp_hdr = QLabel("Down Payment")
        dp_hdr.setStyleSheet("color: #81d4fa; font-size: 12px; font-weight: bold; margin-top: 4px;")
        layout.addWidget(dp_hdr)

        min_dp = math.ceil(down_payment_required(default_offer))
        max_dp = int(min(max_down_payment(default_offer, cfg), default_offer * 0.99))
        if max_dp < min_dp:
            max_dp = min_dp

        dp_row = QHBoxLayout()
        self._dp_slider = QSlider(Qt.Orientation.Horizontal)
        self._dp_slider.setStyleSheet(SLIDER_STYLE)
        self._dp_slider.setRange(min_dp, max_dp)
        self._dp_slider.setValue(min_dp)
        self._dp_slider.setSingleStep(1000)
        self._dp_slider.setPageStep(5000)

        self._dp_display = QLabel(f"${min_dp:,}")
        self._dp_display.setStyleSheet("color: #fff; font-size: 14px; font-weight: bold; min-width: 90px;")
        self._dp_display.setAlignment(Qt.AlignmentFlag.AlignRight)

        min_dp_pct = max(5, int(min_dp / default_offer * 100)) if default_offer > 0 else 5
        max_dp_pct = int(max_dp / default_offer * 100) if default_offer > 0 else 99
        self._dp_pct_spin = QSpinBox()
        self._dp_pct_spin.setRange(min_dp_pct, min(max_dp_pct, 99))
        self._dp_pct_spin.setValue(min_dp_pct)
        self._dp_pct_spin.setSuffix("%")
        self._dp_pct_spin.setStyleSheet(
            "QSpinBox { background: #2a2a2a; color: #fff; border: 1px solid #555; "
            "border-radius: 3px; padding: 2px 4px; font-size: 13px; font-weight: bold; "
            "min-width: 60px; max-width: 70px; }"
        )
        self._dp_pct_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)

        dp_row.addWidget(self._dp_slider, stretch=1)
        dp_row.addWidget(self._dp_display)
        dp_row.addWidget(self._dp_pct_spin)
        layout.addLayout(dp_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #333; margin: 6px 0;")
        layout.addWidget(sep)

        # --- Results area ---
        self._offer_results = QWidget()
        self._offer_results_layout = QVBoxLayout(self._offer_results)
        self._offer_results_layout.setContentsMargins(0, 2, 0, 0)
        layout.addWidget(self._offer_results)

        self._offer_list_price = price
        self._offer_snap = snap
        self._offer_fee_includes = fee_includes

        self._offer_slider.valueChanged.connect(self._on_offer_slider_changed)
        self._offer_pct_spin.valueChanged.connect(self._on_offer_pct_changed)
        self._dp_slider.valueChanged.connect(self._on_dp_slider_changed)
        self._dp_pct_spin.valueChanged.connect(self._on_dp_pct_changed)
        self._recalc_offer()

        layout.addStretch()
        return w

    def _on_offer_slider_changed(self):
        if self._slider_updating:
            return
        self._slider_updating = True

        price = self._offer_list_price
        offer = self._offer_slider.value()
        pct = int(offer / price * 100) if price > 0 else 100
        self._offer_pct_spin.blockSignals(True)
        self._offer_pct_spin.setValue(pct)
        self._offer_pct_spin.blockSignals(False)

        self._sync_dp_range(offer)
        self._slider_updating = False
        self._recalc_offer()

    def _on_offer_pct_changed(self):
        if self._slider_updating:
            return
        self._slider_updating = True

        price = self._offer_list_price
        pct = self._offer_pct_spin.value()
        offer = int(price * pct / 100)
        self._offer_slider.blockSignals(True)
        self._offer_slider.setValue(offer)
        self._offer_slider.blockSignals(False)

        self._sync_dp_range(offer)
        self._slider_updating = False
        self._recalc_offer()

    def _on_dp_slider_changed(self):
        if self._slider_updating:
            return
        self._slider_updating = True

        offer = self._offer_slider.value()
        dp = self._dp_slider.value()
        pct = int(dp / offer * 100) if offer > 0 else 0
        self._dp_display.setText(f"${dp:,}")
        self._dp_pct_spin.blockSignals(True)
        self._dp_pct_spin.setValue(pct)
        self._dp_pct_spin.blockSignals(False)

        self._slider_updating = False
        self._recalc_offer()

    def _on_dp_pct_changed(self):
        if self._slider_updating:
            return
        self._slider_updating = True

        offer = self._offer_slider.value()
        pct = self._dp_pct_spin.value()
        dp = int(offer * pct / 100)
        min_dp = math.ceil(down_payment_required(offer))
        if dp < min_dp:
            dp = min_dp
        self._dp_slider.blockSignals(True)
        self._dp_slider.setValue(dp)
        self._dp_slider.blockSignals(False)
        self._dp_display.setText(f"${dp:,}")

        self._slider_updating = False
        self._recalc_offer()

    def _sync_dp_range(self, offer: int):
        cfg = self._listing_cfg()
        min_dp = math.ceil(down_payment_required(offer))
        max_dp = int(min(max_down_payment(offer, cfg), offer * 0.99))
        if max_dp < min_dp:
            max_dp = min_dp
        dp = self._dp_slider.value()
        self._dp_slider.blockSignals(True)
        self._dp_slider.setRange(min_dp, max_dp)
        if dp < min_dp:
            self._dp_slider.setValue(min_dp)
            dp = min_dp
        self._dp_slider.blockSignals(False)

        min_pct = max(5, int(min_dp / offer * 100)) if offer > 0 else 5
        max_pct = int(max_dp / offer * 100) if offer > 0 else 99
        cur_pct = int(dp / offer * 100) if offer > 0 else min_pct
        self._dp_pct_spin.blockSignals(True)
        self._dp_pct_spin.setRange(min_pct, min(max_pct, 99))
        self._dp_pct_spin.setValue(cur_pct)
        self._dp_pct_spin.blockSignals(False)

        self._dp_display.setText(f"${dp:,}")

    def _offer_factors(self, listing: Optional[Listing], snap: Snapshot, price: float,
                       dom: int | None, peer_stats: dict) -> tuple[int | None, list[dict]]:
        """The suggested offer and what it weighed: similar homes, comparables for sale, the
        building's sales, the price history and what the seller paid (detailtabs.offer_factors)."""
        building = comps = None
        if listing is not None:
            from listingtracker import buildingsales, comparables
            try:
                building = buildingsales.summary_for(listing, snap)
            except Exception as e:  # extra information: never let it break the tab
                logger.warning("Building sales unavailable: %s", e)
            try:
                comps = comparables.comparables_for(listing, snap, with_trends=False)
            except Exception as e:
                logger.warning("Comparables unavailable: %s", e)
        return detailtabs.offer_factors(price, dom, peer_stats, snap, building=building, comps=comps,
                                        prices=self._prices,
                                        estimate=getattr(self, "_seller_estimate", None))

    def _suggestion_details(self, price: float, down=None) -> dict:
        """What a suggested offer comes to with these finances (see detailtabs.suggestion_details)."""
        from listingtracker.profiles import rate_options
        cfg = self._listing_cfg()
        rates = rate_options(self._profile, cfg.contract_rate, cfg.amortization_years)
        return detailtabs.suggestion_details(self._snapshots[-1], price, down, cfg, rates)

    def _try_suggested_offer(self, price: float, down=None):
        """The Offer tab, set to a suggestion's price and down payment."""
        if not hasattr(self, "_offer_slider"):
            return
        self._apply_suggested_offer(int(price), int(down) if down else None)
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == "Offer":
                self.tabs.setCurrentIndex(i)
                break

    def _apply_suggested_offer(self, suggested: Optional[int] = None, down: Optional[int] = None):
        """Set the offer slider to the computed suggested price (or the given one, with its down
        payment)."""
        if suggested is None:
            suggested = getattr(self, "_suggested_offer_price", None)
        if not suggested:
            return
        price = self._offer_list_price
        pct = int(suggested / price * 100) if price > 0 else 95

        self._slider_updating = True
        self._offer_slider.blockSignals(True)
        self._offer_pct_spin.blockSignals(True)
        self._offer_slider.setValue(suggested)
        self._offer_pct_spin.setValue(pct)
        self._offer_slider.blockSignals(False)
        self._offer_pct_spin.blockSignals(False)
        self._sync_dp_range(suggested)
        if down:
            self._dp_slider.blockSignals(True)
            self._dp_slider.setValue(down)  # kept within what the price allows
            self._dp_slider.blockSignals(False)
            self._sync_dp_range(suggested)
        self._slider_updating = False
        self._recalc_offer()

    def _recalc_offer(self):
        offer = self._offer_slider.value()
        price = self._offer_list_price
        snap = self._offer_snap
        fee_includes = self._offer_fee_includes
        cfg = self._listing_cfg()

        pct = offer / price * 100 if price > 0 else 0
        self._offer_display.setText(f"${offer:,}")

        savings = int(price - offer)
        dp_amount = self._dp_slider.value()

        while self._offer_results_layout.count():
            item = self._offer_results_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

        # --- Offer summary ---
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)

        val_style = "color: #e0e0e0; font-size: 13px; font-weight: bold;"
        total_style = "color: #81d4fa; font-size: 14px; font-weight: bold;"

        row_idx = 0
        grid.addWidget(self._hl_key("List Price"), row_idx, 0)
        grid.addWidget(self._hl_val(f"${price:,.0f}"), row_idx, 1)

        row_idx += 1
        grid.addWidget(self._hl_key("Your Offer"), row_idx, 0)
        offer_lbl = self._hl_val(f"${offer:,.0f}")
        offer_lbl.setStyleSheet("color: #81d4fa; font-size: 15px; font-weight: bold;")
        grid.addWidget(offer_lbl, row_idx, 1)

        row_idx += 1
        grid.addWidget(self._hl_key("Savings"), row_idx, 0)
        sav_lbl = self._hl_val(detailtabs.signed_money(savings) if savings else "$0")
        if savings > 0:
            sav_lbl.setStyleSheet("color: #66bb6a; font-size: 13px; font-weight: bold;")
        elif savings < 0:
            sav_lbl.setStyleSheet("color: #ef5350; font-size: 13px; font-weight: bold;")
        grid.addWidget(sav_lbl, row_idx, 1)

        self._offer_results_layout.addLayout(grid)

        # --- Mortgage breakdown ---
        scenario = _calc_dp_scenario(
            offer, dp_amount,
            snap.maintenance_fee or 0, snap.taxes_annual or 0,
            fee_includes, cfg,
        )

        rate_lbl = QLabel(
            f"Rate: {cfg.contract_rate*100:.2f}%  ·  "
            f"Amortization: {cfg.amortization_years}yr"
        )
        rate_lbl.setStyleSheet("color: #aaa; font-size: 11px; padding: 4px 0 2px 0;")
        self._offer_results_layout.addWidget(rate_lbl)

        fin_grid = QGridLayout()
        fin_grid.setHorizontalSpacing(12)
        fin_grid.setVerticalSpacing(3)
        fin_grid.setColumnStretch(0, 1)
        fin_grid.setColumnStretch(1, 0)

        fin_rows = [
            ("Mortgage", f"${scenario['total_mortgage']:,.0f}"),
        ]
        if scenario["cmhc_insurance"] > 0:
            fin_rows.append(("CMHC Insurance", f"${scenario['cmhc_insurance']:,.0f}"))
        fin_rows += [
            ("Monthly P+I", f"${scenario['monthly_pi']:,.0f}"),
            ("Utilities (est.)", f"${scenario['monthly_utilities']:,.0f}"),
            ("Monthly Total", f"${scenario['monthly_total']:,.0f}"),
        ]

        for i, (label, value) in enumerate(fin_rows):
            fin_grid.addWidget(self._hl_key(label), i, 0)
            vl = QLabel(value)
            vl.setAlignment(Qt.AlignmentFlag.AlignRight)
            vl.setStyleSheet(total_style if label == "Monthly Total" else val_style)
            fin_grid.addWidget(vl, i, 1)

        self._offer_results_layout.addLayout(fin_grid)

        # --- Extra items ---
        extras_grid = QGridLayout()
        extras_grid.setColumnStretch(1, 1)
        extras_grid.setColumnStretch(3, 1)
        extras_grid.setHorizontalSpacing(20)
        extras_grid.setVerticalSpacing(4)

        max_p = max_qualifying_price(
            snap.maintenance_fee or 0, snap.taxes_annual or 0,
            fee_includes, cfg
        )
        # Closing costs come out of the money for the purchase, before the down payment
        closing = closing_costs(offer, scenario["down_payment"], cfg.first_time_buyer)
        cash = cfg.down_payment_available - scenario["down_payment"] - closing["total"]

        extra_items = [
            ("Max Qualifying", f"${max_p:,.0f}"),
            ("Closing Costs", f"${closing['total']:,.0f}"),
            ("Land Transfer Tax", f"${closing['land_transfer_tax']:,.0f}"),
            ("Total Interest", f"${scenario['total_interest']:,.0f}"),
        ]
        if cfg.first_time_buyer:
            extra_items.append(("FTB Rebate", f"-${closing['ftb_rebate']:,.0f}"))
        if closing["cmhc_tax"]:
            extra_items.append(("Tax on CMHC", f"${closing['cmhc_tax']:,.0f}"))
        extra_items.append(("Legal and Other", f"${closing['legal_and_other']:,.0f}"))
        if cash >= 1:  # a smaller down payment than the most the buyer has
            extra_items.append(("Savings Left", f"${cash:,.0f}"))
        elif cash <= -1:
            extra_items.append(("Short By", f"${-cash:,.0f}"))

        for i, (label, value) in enumerate(extra_items):
            col = (i % 2) * 2
            r = i // 2
            extras_grid.addWidget(self._hl_key(label), r, col)
            vl = self._hl_val(value)
            if label == "Short By":
                vl.setStyleSheet("color: #ef5350; font-size: 14px; font-weight: bold;")
            extras_grid.addWidget(vl, r, col + 1)

        self._offer_results_layout.addLayout(extras_grid)

    def _build_building_sales_tab(self, b: dict) -> QWidget:
        """What other units in this building sold for (from strata.ca), and how this price compares."""
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(4, 4, 4, 4)
        sales = b.get("sales") or []
        if not sales:
            msg = QLabel(f"No sales on record in this building in the last 3 years "
                         f"(read {b.get('checked') or 'never'}).")
            msg.setStyleSheet("color: #888; font-size: 12px; padding: 20px;")
            msg.setWordWrap(True)
            outer.addWidget(msg)
            outer.addStretch()
            return w

        def money(v):
            return f"${v:,.0f}" if v else "—"

        def pct(v):
            return f"{v:+.1f}%" if v is not None else ""

        lines = []
        if b.get("median_price"):
            lines.append(f"<b>{b['count_year']}</b> sold in the last 12 months · median "
                         f"<b>{money(b['median_price'])}</b>"
                         + (f" · <b>${b['median_ppsf']:,}</b>/sq ft" if b.get("median_ppsf") else "")
                         + (f" · sold at <b>{b['sold_to_ask']:.1f}%</b> of asking" if b.get("sold_to_ask") else "")
                         + f" <span style='color:#888'>({b['basis']})</span>")
        if b.get("vs_building_pct") is not None:
            colour = "#ef5350" if b["vs_building_pct"] > 5 else "#4caf50" if b["vs_building_pct"] < -5 else "#ffd54f"
            lines.append(f"This listing: <b>${b['listing_ppsf']:,}</b>/sq ft, "
                         f"<b style='color:{colour}'>{pct(b['vs_building_pct'])}</b> vs the building")
        if b.get("alike_median"):
            colour = "#ef5350" if (b.get("vs_alike_pct") or 0) > 5 else "#4caf50" if (b.get("vs_alike_pct") or 0) < -5 else "#ffd54f"
            lines.append(f"Units like this one (same bedrooms, similar size): {b['alike_count']} sold, "
                         f"recent median <b>{money(b['alike_median'])}</b>"
                         + (f" · asking is <b style='color:{colour}'>{pct(b['vs_alike_pct'])}</b>"
                            if b.get("vs_alike_pct") is not None else ""))
        head = QLabel("<br>".join(lines))
        head.setTextFormat(Qt.TextFormat.RichText)
        head.setWordWrap(True)
        head.setStyleSheet("color: #ddd; font-size: 12px; margin-bottom: 6px;")
        outer.addWidget(head)

        rows = []
        for s in sales:
            beds = f"{s.get('beds') or 0}{'+' + str(s['beds_plus']) if s.get('beds_plus') else ''}"
            ask = s.get("list_price")
            vs = f"{s['sold_price'] / ask * 100:.0f}%" if ask else ""
            ppsf = f"${s['sold_price'] / s['sqft']:,.0f}" if s.get("sqft") else ""
            style = " style='background:#1a3a1a'" if s.get("alike") else ""
            rows.append(
                f"<tr{style}><td>{escape(s['sold_date'])}</td><td>{escape(str(s['unit']))}</td>"
                f"<td>{beds} bd · {s.get('baths') or '?'} ba</td><td align=right>{s.get('sqft') or ''}</td>"
                f"<td align=right><b>{money(s['sold_price'])}</b></td><td align=right>{money(ask)}</td>"
                f"<td align=right>{vs}</td><td align=right>{ppsf}</td></tr>")
        table = QLabel(
            "<table cellspacing=0 cellpadding=3 width='100%' style='font-size:12px;color:#ddd'>"
            "<tr style='color:#81d4fa'><th align=left>Sold</th><th align=left>Unit</th><th align=left>Layout</th>"
            "<th align=right>Sq ft</th><th align=right>Sold for</th><th align=right>Asked</th>"
            "<th align=right>of ask</th><th align=right>$/sq ft</th></tr>" + "".join(rows) + "</table>")
        table.setTextFormat(Qt.TextFormat.RichText)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(table)
        outer.addWidget(scroll, 1)

        note = QLabel(f"Green rows are units like this one. From strata.ca, read {b.get('checked') or '—'}.")
        note.setStyleSheet("color: #888; font-size: 11px;")
        outer.addWidget(note)
        return w

    def _build_comparables_tab(self, listing: Listing, snap: Snapshot) -> QWidget:
        from listingtracker.comparables import PRICE_TOLERANCE, comparables_for

        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(4, 4, 4, 4)

        fav_price = snap.list_price or 0
        comps = [(c, c["snap"]) for c in comparables_for(listing, snap)]
        # Cheaper ones that are at least as big first: they're better value outright
        comps.sort(key=lambda cs: (cs[1].list_price > fav_price, -cs[0]["similarity_score"]))

        if not comps:
            empty = QLabel(
                "No comparable properties for sale right now.\n\n"
                "Cheaper homes in the same city that are at least as big are listed here,\n"
                "and similar ones priced higher, with when their cuts may bring them closer."
            )
            empty.setStyleSheet("color: #888; font-size: 12px; padding: 20px;")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(empty)
            layout.addStretch()
            return w

        cheaper = sum(1 for _, cs in comps if cs.list_price <= fav_price)
        hdr = QLabel(f"{cheaper} cheaper and at least as big, {len(comps) - cheaper} similar but "
                     f"priced above ${fav_price:,.0f}")
        hdr.setStyleSheet("color: #81d4fa; font-size: 13px; font-weight: bold; margin-bottom: 8px;")
        hdr.setWordWrap(True)
        layout.addWidget(hdr)

        range_lbl = QLabel(f"Target range: ${fav_price - PRICE_TOLERANCE:,.0f} — ${fav_price + PRICE_TOLERANCE:,.0f}")
        range_lbl.setStyleSheet("color: #aaa; font-size: 11px; margin-bottom: 12px;")
        layout.addWidget(range_lbl)

        for c, comp_snap in comps[:10]:
            gap = comp_snap.list_price - fav_price
            in_range = gap <= PRICE_TOLERANCE
            trend = c.get("price_trend_pct_per_month")
            predicted = c.get("predicted_target_date")

            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background: {'#1a3a1a' if in_range else '#1a1a2e'}; "
                f"border: 1px solid {'#4caf50' if in_range else '#2d2d5e'}; "
                f"border-radius: 8px; padding: 8px; margin-bottom: 4px; }}"
            )
            card_layout = QVBoxLayout(card)
            card_layout.setSpacing(4)

            # Address + score
            addr = QLabel(f"{c['address']} — {c['city']}")
            addr.setStyleSheet("color: #fff; font-size: 13px; font-weight: bold;")
            addr.setWordWrap(True)
            card_layout.addWidget(addr)

            # Price row
            price_txt = f"${comp_snap.list_price:,.0f}"
            gap_txt = f"+${gap:,.0f}" if gap >= 0 else f"−${-gap:,.0f}"
            if gap <= 0:
                gap_txt += "  ·  AS BIG, LOWER PRICE"
                gap_color = "#4caf50"  # as much home for less: good for the buyer
            elif in_range:
                gap_txt += "  ·  IN RANGE"
                gap_color = "#4caf50"
            elif gap <= PRICE_TOLERANCE * 2:
                gap_color = "#ffd54f"
            else:
                gap_color = "#ef5350"

            price_row = QHBoxLayout()
            pl = QLabel(price_txt)
            pl.setStyleSheet("color: #6c63ff; font-size: 14px; font-weight: bold;")
            price_row.addWidget(pl)
            gl = QLabel(gap_txt)
            gl.setStyleSheet(f"color: {gap_color}; font-size: 12px; font-weight: bold;")
            price_row.addWidget(gl)

            score_l = QLabel(f"Match: {c['similarity_score']:.0f}%")
            score_l.setStyleSheet("color: #888; font-size: 11px;")
            score_l.setAlignment(Qt.AlignmentFlag.AlignRight)
            price_row.addWidget(score_l)
            card_layout.addLayout(price_row)

            # Specs row
            specs = []
            if comp_snap.beds:
                specs.append(f"{comp_snap.beds} bd")
            if comp_snap.baths:
                specs.append(f"{comp_snap.baths} ba")
            sf = comp_snap.sqft_max or comp_snap.sqft_min
            if sf:
                specs.append(f"{sf:,} sqft")
            if specs:
                spec_l = QLabel(" · ".join(specs))
                spec_l.setStyleSheet("color: #aaa; font-size: 11px;")
                card_layout.addWidget(spec_l)

            # Trend + prediction
            if trend:  # a listing that never changed price has no trend to show
                trend_color = "#4caf50" if trend < 0 else "#ef5350"  # falling prices suit the buyer
                trend_txt = f"{'−' if trend < 0 else '+'}{abs(trend):.1f}%/month"
                if predicted:
                    trend_txt += f"  —  in range by ~{predicted}"
                trend_l = QLabel(trend_txt)
                trend_l.setStyleSheet(f"color: {trend_color}; font-size: 11px;")
                card_layout.addWidget(trend_l)

            layout.addWidget(card)

        layout.addStretch()
        return w

    # --- Helpers ---

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

    def _check_timeline_warnings(self, snap: Optional[Snapshot]) -> list[dict]:
        warnings = []
        today = date.today()
        p = self._profile

        if p.close_by_date:
            try:
                close_dt = date.fromisoformat(p.close_by_date)
                days_left = (close_dt - today).days
                if days_left < 0:
                    warnings.append({"level": "error", "text": f"Close-by date has passed ({p.close_by_date})"})
                elif days_left <= 30:
                    warnings.append({"level": "error", "text": f"Only {days_left} days until close-by deadline ({close_dt.strftime('%b %d, %Y')})"})
                elif days_left <= 90:
                    warnings.append({"level": "warn", "text": f"{days_left} days until close-by deadline ({close_dt.strftime('%b %d, %Y')})"})
            except ValueError:
                pass

        if p.earliest_offer_date:
            try:
                earliest = date.fromisoformat(p.earliest_offer_date)
                if today < earliest:
                    days_until = (earliest - today).days
                    warnings.append({"level": "warn", "text": f"Cannot offer yet — earliest offer date is {earliest.strftime('%b %d, %Y')} ({days_until} days)"})
            except ValueError:
                pass

        if p.latest_offer_date:
            try:
                latest = date.fromisoformat(p.latest_offer_date)
                days_left = (latest - today).days
                if days_left < 0:
                    warnings.append({"level": "error", "text": f"Latest offer date has passed ({latest.strftime('%b %d, %Y')})"})
                elif days_left <= 14:
                    warnings.append({"level": "warn", "text": f"Only {days_left} days until latest offer deadline ({latest.strftime('%b %d, %Y')})"})
            except ValueError:
                pass

        return warnings

    def _make_card(self, title: str) -> QGroupBox:
        card = QGroupBox(title)
        card.setStyleSheet(CARD_STYLE)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 4, 8, 8)
        return card

    def _key_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(KEY_LABEL)
        return lbl

    def _val_label(self, text: str) -> QLabel:
        lbl = QLabel(self._clean_field(text))
        lbl.setStyleSheet(VAL_LABEL)
        lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        return lbl

    @staticmethod
    def _sanitize_exposure(raw: Optional[str]) -> str:
        return detailtabs.sanitize_exposure(raw)

    def _hl_key(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet("color: #999; font-size: 12px; padding: 2px 0;")
        return lbl

    def _hl_val(self, text: str) -> QLabel:
        lbl = QLabel(self._clean_field(text))
        lbl.setStyleSheet("color: #fff; font-size: 14px; font-weight: bold; padding: 2px 0;")
        lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        return lbl

    @staticmethod
    def _clean_field(raw: str) -> str:
        """Strip JSON/structured junk from scraped fields into human-readable text."""
        return detailtabs.clean_field(raw)

    def _build_crossref_card(self, listing: Listing, xref: Optional[CrossRefResult]):
        other = [l for l in xref.listings if l.id != listing.id] if xref else []
        if not other:
            return

        card = self._make_card(f"Cross-Check ({len(other) + 1} sources)")

        match_label = QLabel(f"Matched by: {xref.match_reason}")
        match_label.setStyleSheet("color: #81d4fa; font-size: 12px; margin-bottom: 4px;")
        card.layout().addWidget(match_label)

        for ol in other:
            ol_snap = xref.snapshots.get(ol.id)
            price_str = f"${ol_snap.list_price:,.0f}" if ol_snap and ol_snap.list_price else "no price"
            source_label = QLabel(f"  {ol.site}: {ol.address or ol.url[:40]} — {price_str}")
            source_label.setStyleSheet("color: #aaa; font-size: 11px;")
            source_label.setWordWrap(True)
            card.layout().addWidget(source_label)

        if xref.comparisons:
            sep = QFrame()
            sep.setFrameShape(QFrame.Shape.HLine)
            sep.setStyleSheet("color: #333; margin: 6px 0;")
            card.layout().addWidget(sep)

            header_label = QLabel("Field Verification:")
            header_label.setStyleSheet("color: #888; font-size: 11px; font-weight: bold; margin-top: 4px;")
            card.layout().addWidget(header_label)

            grid = QGridLayout()
            grid.setColumnStretch(1, 1)

            agreed_count = sum(1 for c in xref.comparisons if c.agreed)
            total = len(xref.comparisons)

            row = 0
            for comp in xref.comparisons:
                if comp.agreed:
                    icon = "OK"
                    icon_style = "color: #66bb6a; font-size: 12px; font-weight: bold;"
                else:
                    icon = "!!"
                    icon_style = "color: #ffa726; font-size: 12px; font-weight: bold;"

                icon_label = QLabel(icon)
                icon_label.setStyleSheet(icon_style)
                icon_label.setFixedWidth(24)
                grid.addWidget(icon_label, row, 0)

                field_label = QLabel(comp.label)
                field_label.setStyleSheet(KEY_LABEL)
                grid.addWidget(field_label, row, 1)

                if comp.agreed and comp.consensus is not None:
                    val = self._format_xref_value(comp.field, comp.consensus)
                    val_label = QLabel(val)
                    val_label.setStyleSheet("color: #66bb6a; font-size: 12px;")
                    grid.addWidget(val_label, row, 2)
                else:
                    parts = []
                    for site, val in comp.values.items():
                        parts.append(f"{site}: {self._format_xref_value(comp.field, val)}")
                    val_label = QLabel("  |  ".join(parts))
                    val_label.setStyleSheet("color: #ffa726; font-size: 11px;")
                    val_label.setWordWrap(True)
                    grid.addWidget(val_label, row, 2)

                row += 1

            card.layout().addLayout(grid)

            summary = QLabel(f"{agreed_count}/{total} fields agree across all sources")
            color = "#66bb6a" if agreed_count == total else "#ffa726"
            summary.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: bold; margin-top: 6px;")
            card.layout().addWidget(summary)

        self.cards_layout.addWidget(card)

    def _build_enrichment_card(self, listing: Listing):
        enrichment = self._enrichment
        searching = self._enrichment_searching

        card = self._make_card("Data Enrichment")

        if searching:
            search_label = QLabel("Searching other sites for data...")
            search_label.setStyleSheet("color: #81d4fa; font-size: 12px; font-style: italic;")
            card.layout().addWidget(search_label)

        if enrichment and enrichment.items:
            missing_items = [i for i in enrichment.items if i.current_value is None]
            differ_items = [i for i in enrichment.items if i.current_value is not None]

            if missing_items:
                hdr = QLabel(f"Found {len(missing_items)} missing field{'s' if len(missing_items) != 1 else ''}:")
                hdr.setStyleSheet("color: #66bb6a; font-size: 12px; font-weight: bold; margin-top: 4px;")
                card.layout().addWidget(hdr)

                grid = QGridLayout()
                grid.setColumnStretch(1, 1)
                grid.setHorizontalSpacing(12)
                grid.setVerticalSpacing(4)

                for row, item in enumerate(missing_items):
                    field_lbl = QLabel(item.label)
                    field_lbl.setStyleSheet(KEY_LABEL)
                    grid.addWidget(field_lbl, row, 0)

                    val_str = self._format_xref_value(item.field, item.found_value)
                    val_lbl = QLabel(f"{val_str}  ({item.source_site})")
                    val_lbl.setStyleSheet("color: #66bb6a; font-size: 12px;")
                    grid.addWidget(val_lbl, row, 1)

                card.layout().addLayout(grid)

            if differ_items:
                if missing_items:
                    sep = QFrame()
                    sep.setFrameShape(QFrame.Shape.HLine)
                    sep.setStyleSheet("color: #333; margin: 4px 0;")
                    card.layout().addWidget(sep)

                hdr2 = QLabel(f"{len(differ_items)} field{'s' if len(differ_items) != 1 else ''} differ:")
                hdr2.setStyleSheet("color: #ffa726; font-size: 12px; font-weight: bold; margin-top: 4px;")
                card.layout().addWidget(hdr2)

                grid2 = QGridLayout()
                grid2.setColumnStretch(1, 1)
                grid2.setHorizontalSpacing(12)
                grid2.setVerticalSpacing(4)

                for row, item in enumerate(differ_items):
                    field_lbl = QLabel(item.label)
                    field_lbl.setStyleSheet(KEY_LABEL)
                    grid2.addWidget(field_lbl, row, 0)

                    cur_str = self._format_xref_value(item.field, item.current_value)
                    new_str = self._format_xref_value(item.field, item.found_value)
                    diff_lbl = QLabel(f"{cur_str} -> {new_str}  ({item.source_site})")
                    diff_lbl.setStyleSheet("color: #ffa726; font-size: 12px;")
                    diff_lbl.setWordWrap(True)
                    grid2.addWidget(diff_lbl, row, 1)

                card.layout().addLayout(grid2)

            if not searching:
                btn_row = QHBoxLayout()

                if missing_items:
                    apply_missing_btn = QPushButton(f"Apply {len(missing_items)} Missing")
                    apply_missing_btn.setStyleSheet(
                        "QPushButton { background: #2d5a27; color: #fff; border: none; "
                        "border-radius: 4px; padding: 5px 14px; font-size: 12px; }"
                        "QPushButton:hover { background: #3a7a30; }"
                    )
                    fields = {i.field: i.found_value for i in missing_items}
                    apply_missing_btn.clicked.connect(
                        lambda checked=False, f=fields: self._apply_fields(f)
                    )
                    btn_row.addWidget(apply_missing_btn)

                if differ_items:
                    apply_all_btn = QPushButton(f"Apply All {len(enrichment.items)}")
                    apply_all_btn.setStyleSheet(
                        "QPushButton { background: #bf360c; color: #fff; border: none; "
                        "border-radius: 4px; padding: 5px 14px; font-size: 12px; }"
                        "QPushButton:hover { background: #d84315; }"
                    )
                    all_fields = {i.field: i.found_value for i in enrichment.items}
                    apply_all_btn.clicked.connect(
                        lambda checked=False, f=all_fields: self._apply_fields(f)
                    )
                    btn_row.addWidget(apply_all_btn)

                btn_row.addStretch()
                card.layout().addLayout(btn_row)

        elif enrichment and not enrichment.items and not searching:
            no_data = QLabel("No additional data found on other sites")
            no_data.setStyleSheet("color: #888; font-size: 12px; font-style: italic;")
            card.layout().addWidget(no_data)

        if enrichment and enrichment.sites_searched and not searching:
            sites_str = ", ".join(enrichment.sites_searched)
            searched_lbl = QLabel(f"Searched: {sites_str}")
            searched_lbl.setStyleSheet("color: #555; font-size: 10px; margin-top: 6px;")
            card.layout().addWidget(searched_lbl)

        self.cards_layout.addWidget(card)

    def _build_area_news_card(self, listing: Listing):
        card = self._make_card("Local Area News")
        layout = card.layout()

        if listing.id in self._area_news_searching:
            searching = QLabel("Searching local news for crime, fires and other incidents...")
            searching.setStyleSheet("color: #81d4fa; font-size: 12px; font-style: italic;")
            layout.addWidget(searching)

        news = self._area_news.get(listing.id)
        if news is not None and news.failed:
            failed = QLabel("Couldn't reach the news search. Check your connection and try again.")
            failed.setStyleSheet("color: #ffa726; font-size: 12px;")
            layout.addWidget(failed)
        elif news is not None:
            headings = {"street": "On {}", "neighbourhood": "In {}", "city": "Around {}"}
            windows = {"street": "past 5 years", "neighbourhood": "past 2 years", "city": "past year"}
            for scope in SCOPES:
                if scope not in news.scope_names:
                    continue
                heading = QLabel(f"{headings[scope].format(news.scope_names[scope])}  ·  {windows[scope]}")
                heading.setStyleSheet("color: #81d4fa; font-size: 12px; font-weight: bold; margin-top: 6px;")
                layout.addWidget(heading)

                incidents = news.for_scope(scope)
                if not incidents:
                    none = QLabel("No incident reports found.")
                    none.setStyleSheet("color: #888; font-size: 12px; padding-left: 8px;")
                    layout.addWidget(none)
                for incident in incidents:
                    when = (f"{incident.published:%b} {incident.published.day}, {incident.published.year}"
                            if incident.published else "Undated")
                    details = [when, incident.source] if incident.source else [when]
                    if incident.reports > 1:
                        details.append(f"{incident.reports} reports")
                    row = QLabel(
                        f'<span style="color:{AREA_NEWS_COLORS[incident.category]}; font-weight:bold;">'
                        f'{escape(CATEGORY_LABELS[incident.category])}</span>&nbsp;&nbsp;'
                        f'<a href="{escape(incident.url, quote=True)}" style="color:#e0e0e0;">'
                        f'{escape(incident.title)}</a>'
                        f'<span style="color:#888;">&nbsp;&nbsp;{escape(" · ".join(details))}</span>'
                    )
                    row.setTextFormat(Qt.TextFormat.RichText)
                    row.setWordWrap(True)
                    row.setStyleSheet("font-size: 12px; padding: 1px 0 1px 8px;")
                    row.linkActivated.connect(self.open_in_browser.emit)
                    layout.addWidget(row)

            caveat = QLabel(
                "Headlines from Google News, matched by keyword. Street results are articles that mention "
                "the street; neighbourhood results are headlines that name it. Open a headline to "
                "confirm it concerns this location."
            )
            caveat.setWordWrap(True)
            caveat.setStyleSheet("color: #666; font-size: 10px; margin-top: 6px;")
            layout.addWidget(caveat)

        self.cards_layout.addWidget(card)

    @staticmethod
    def _format_xref_value(field_name: str, value: object) -> str:
        if value is None:
            return "—"
        if field_name in ("list_price", "maintenance_fee", "taxes_annual"):
            try:
                return f"${float(value):,.0f}"
            except (ValueError, TypeError):
                return str(value)
        if field_name == "status":
            return str(value).replace("_", " ")
        return str(value)

    def _format_sqft(self, sqft_min, sqft_max):
        if sqft_min and sqft_max and sqft_min != sqft_max:
            return f"{sqft_min:,}–{sqft_max:,}"
        if sqft_min:
            return f"{sqft_min:,}"
        if sqft_max:
            return f"{sqft_max:,}"
        return "—"

    def _update_forecast(self):
        rental = bool(self._listing and rentals.is_rental(self._listing))
        self._chart_title.setText("Rent History" if rental else "Price History")
        fc = None if rental else self._prices.forecast  # sale prices' cuts: no guide to a rent
        self.forecast_label.setVisible(fc is not None)
        if not fc:
            return
        when = "Due now" if fc.overdue else f"Around {fc.expected:%b} {fc.expected.day}, {fc.expected.year}"
        span = (f"likely by {fc.latest:%b} {fc.latest.day}" if fc.overdue
                else f"likely {fc.earliest:%b} {fc.earliest.day} – {fc.latest:%b} {fc.latest.day}")
        self.forecast_label.setText(
            f'<span style="color:#81d4fa; font-weight:bold;">Next price drop:</span> '
            f'<b style="color:#b0aaff;">{when}</b> ({span}, {fc.confidence} confidence) '
            f'to about <b>${fc.price:,.0f}</b> <span style="color:#66bb6a;">(−{fc.pct * 100:.1f}%)</span>'
            f'<br><span style="color:#999;">{escape(fc.basis)}</span>'
        )

    def _update_chart(self):
        self._update_forecast()
        points = self._prices.points
        if not points:
            self._show_chart_message("No price history")
            return
        if len(points) < 2:
            listed = self._prices.list_date or points[0][0].isoformat()
            self._show_chart_message(f"No price changes since listing ({listed})")
            return

        try:
            import matplotlib
            matplotlib.use("QtAgg")
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            fig = Figure(figsize=(6, 2.5), dpi=100, facecolor="#1e1e1e")
            ax = fig.add_subplot(111)
            ax.set_facecolor("#1e1e1e")

            # Each price holds until the next change; carry the current one to today
            dates = [d for d, _ in points] + [max(date.today(), points[-1][0])]
            vals = [p for _, p in points] + [points[-1][1]]
            ax.step(dates, vals, where="post", linewidth=2, color="#42a5f5")
            ax.plot(dates[:-1], vals[:-1], "o", markersize=5, color="#90caf9")
            ax.set_ylabel("Price ($)", color="#888")
            ax.tick_params(colors="#888")
            for spine in ax.spines.values():
                spine.set_color("#444")
            fig.autofmt_xdate()
            fig.tight_layout()

            self._swap_chart_widget(FigureCanvasQTAgg(fig))

        except ImportError:
            self._show_chart_message("Install matplotlib for charts")

    def _swap_chart_widget(self, new: QWidget):
        """Put `new` where the chart goes, in the same spot in the layout."""
        old = self.chart_widget
        index = self.chart_layout.indexOf(old)
        self.chart_layout.removeWidget(old)
        old.deleteLater()
        self.chart_widget = new
        self.chart_layout.insertWidget(index, new)

    def _show_chart_message(self, text: str, color: str = "#666"):
        """Show a text placeholder where the chart goes, replacing a drawn chart if there is one."""
        if not isinstance(self.chart_widget, QLabel):
            label = QLabel()
            label.setMinimumHeight(180)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._swap_chart_widget(label)
        self.chart_widget.setText(text)
        self.chart_widget.setStyleSheet(
            "background: #1e1e1e; border: 1px solid #333; border-radius: 8px; "
            f"color: {color}; font-size: 12px;"
        )

    def _load_images(self, listing: Listing):
        """Show cached images immediately, download missing ones in background."""
        from listingtracker import geo

        self._gallery.setVisible(True)

        # Set Google Maps/Street View coords from geocode cache
        address = (listing.address or "").strip()
        city = (listing.city or "").strip()
        cache_key = f"listing:{address.lower()}|{city.lower()}"
        cached = geo._cache_get(cache_key)
        if cached and isinstance(cached, dict) and cached.get("place"):
            p = cached["place"]
            self._gallery.set_coords(p.get("lat", 0), p.get("lon", 0))
        else:
            self._gallery.set_coords(0, 0)

        cached = listing_images.get_cached_images(listing.id)
        if cached:
            self._gallery.set_images(cached)
        else:
            db_images = listing_db.get_listing_images(listing.id)
            if not db_images:
                snap = self._snapshots[-1] if self._snapshots else None
                if snap:
                    listing_images.extract_from_cached_html(
                        listing.id, listing.url,
                        snapshot_id=snap.id,
                        raw_html_path=snap.raw_html_path,
                    )
                    db_images = listing_db.get_listing_images(listing.id)
            if db_images:
                self._gallery.set_loading()
                self._start_image_download(listing.id)
            else:
                self._gallery.set_no_images()

    def _start_image_download(self, listing_id: int):
        if self._img_thread and self._img_thread.isRunning():
            return
        thread = QThread()
        worker = _ImageDownloadWorker(listing_id)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_images_ready)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: setattr(self, "_img_thread", None))
        thread.finished.connect(lambda: setattr(self, "_img_worker", None))
        self._img_worker = worker
        self._img_thread = thread
        thread.start()

    def _on_images_ready(self, listing_id: int, paths: list[str]):
        if self._listing and self._listing.id == listing_id:
            if paths:
                self._gallery.set_images(paths)
            else:
                self._gallery.set_no_images()

    def _toggle_favorite(self):
        if self._listing:
            self.favorite_toggled.emit(self._listing.id)

    def _update_favorite_btn(self):
        if self._listing and self._listing.favorited:
            self._fav_btn.setText("★")
            self._fav_btn.setStyleSheet(
                "QPushButton { background: transparent; border: none; font-size: 22px; color: #ffd54f; }"
                "QPushButton:hover { color: #fff; }"
            )
        else:
            self._fav_btn.setText("☆")
            self._fav_btn.setStyleSheet(
                "QPushButton { background: transparent; border: none; font-size: 22px; color: #666; }"
                "QPushButton:hover { color: #ffd54f; }"
            )

    def _save_notes(self):
        if self._listing:
            self.notes_saved.emit(self._listing.id, self.notes_edit.toPlainText())

    def _open_browser(self):
        """The listing's page; when the home is on several sites, a menu of them to pick from."""
        if not self._listing:
            return
        from PySide6.QtWidgets import QMenu
        from listingtracker.db import listing_links
        links = listing_links(self._listing.id)
        if len(links) < 2:
            self.open_in_browser.emit(self._listing.url)
            return
        menu = QMenu(self)
        for link in links:
            action = menu.addAction(f"View on {link['site']}")
            action.triggered.connect(lambda _=False, url=link["url"]: self.open_in_browser.emit(url))
        menu.exec(self.open_btn.mapToGlobal(self.open_btn.rect().bottomLeft()))

    def _request_research(self):
        if self._listing:
            self.research_requested.emit(self._listing.id)

    def current_listing_id(self) -> Optional[int]:
        return self._listing.id if self._listing else None

    def set_research_running(self, running: bool):
        self.research_btn.setEnabled(not running)
        self.research_btn.setText("Researching..." if running else "Research More Details")
        # Research runs its own history fetch; a second one would collide with it
        self.fetch_history_btn.setEnabled(not running)

    def set_area_news(self, listing_id: int, news: Optional[AreaNews], searching: bool = False):
        if searching:
            self._area_news_searching.add(listing_id)
        else:
            self._area_news_searching.discard(listing_id)
        if news is not None:
            self._area_news[listing_id] = news
        if self._listing and self._listing.id == listing_id and self._snapshots:
            self._update_display()

    def _request_fetch_history(self):
        if self._listing:
            self.fetch_history_btn.setEnabled(False)
            self.fetch_history_btn.setText("Fetching...")
            self.fetch_history_requested.emit(self._listing.id)

    def set_history_fetch_done(self, found_new: bool = False):
        self.fetch_history_btn.setEnabled(True)
        self.fetch_history_btn.setText("Fetch History")
        # Leave an already-drawn chart alone; only the empty placeholder gets the notice
        if not found_new and isinstance(self.chart_widget, QLabel):
            self._show_chart_message("No additional price history found", "#ffa726")

    def _apply_fields(self, fields: dict):
        if self._listing:
            self.apply_enrichment_requested.emit(self._listing.id, fields)
