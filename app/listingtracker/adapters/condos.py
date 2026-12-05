"""Adapter for condos.ca listings."""

from __future__ import annotations

import re
import logging
from typing import Optional

from listingtracker.adapters.base import UNIT_PATTERN, SiteAdapter, split_unit
from listingtracker.models import Status

logger = logging.getLogger(__name__)


class CondosAdapter(SiteAdapter):
    site_name = "condos.ca"
    domain_pattern = r"condos\.ca"

    @classmethod
    def is_listing_url(cls, url: str) -> bool:
        """condos.ca listing URLs contain /unit- in the path."""
        from urllib.parse import urlparse
        path = urlparse(url).path.lower()
        return "/unit-" in path

    def parse(self, html: str, url: str = "") -> dict:
        errors = []
        result = {}

        # The page's structured data opens with condos.ca's own office ("36 Distillery Lane,
        # Unit 500", Toronto); the home's address is in its RealEstateListing block after it
        start = html.find('"@type":"RealEstateListing"')
        listing_part = html[start:] if start >= 0 else html
        street = self._extract(
            listing_part, errors, "address",
            r'"streetAddress"\s*:\s*"([^"]+)"',
            r'<h1[^>]*>([^<]*\d+[^<]*(?:St|Ave|Rd|Dr|Blvd|Crt|Cres)[^<]*)</h1>',
        )
        result["unit"], result["address"] = split_unit(street)  # "209 - 290 Liberty Street N"
        if not result["unit"]:
            m = re.search(r"/unit-([A-Za-z]{0,3}\d{1,5}[A-Za-z]?)-", url or "")
            result["unit"] = m.group(1).upper() if m else self._extract(
                listing_part, errors, None, r'"unitNumber"\s*:\s*"([^"]+)"', UNIT_PATTERN)
        result["building_name"] = self._extract(
            html, errors, None,
            r'<[^>]*class="[^"]*building.?name[^"]*"[^>]*>([^<]+)<',
        )
        # The town the link is filed under ("/clarington/...") is the one the app groups by;
        # the page itself may name the community instead ("Bowmanville")
        town = re.match(r"https?://(?:www\.)?condos\.ca/([a-z][a-z-]+)/", url or "")
        result["city"] = (town.group(1).replace("-", " ").title() if town
                          else self._extract(listing_part, errors, "city", r'"addressLocality"\s*:\s*"([^"]+)"'))
        result["neighbourhood"] = self._extract(html, errors, None, r'"neighborhood"\s*:\s*"([^"]+)"')
        result["mls_number"] = self._extract(
            html, errors, None,
            r'MLS[®#:\s]*([A-Z]\d{7,})',
        )
        # Condos.ca lists rentals beside sales; a rental's title gives a monthly rent ("$1,100/mo")
        title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        if title and re.search(r"\$[\d,]+\s*/\s*mo\b", title.group(1)):
            result["is_rental"] = True
        if not result["mls_number"]:
            # The page only writes it in with a script; the listing's address ends with it
            m = re.search(r"-([A-Z]\d{7,})/?$", url or "")
            result["mls_number"] = m.group(1) if m else None
        result["status"] = self._extract_status(html, errors)
        result["list_price"] = self._extract_price_val(html, errors)
        result["maintenance_fee"] = self._safe_float(
            self._extract(html, errors, None,
                          r'(?:Maintenance|Condo)\s*Fee[^$]*\$([\d,]+(?:\.\d{2})?)')
        )
        result["taxes_annual"] = self._safe_float(
            self._extract(html, errors, None, r'Tax(?:es)?[^$]*\$([\d,]+(?:\.\d{2})?)')
        )
        result["beds"] = self._safe_int(
            self._extract(html, errors, None, r'(\d+)\s*[Bb]ed')
        )
        result["baths"] = self._safe_int(
            self._extract(html, errors, None, r'(\d+)\s*[Bb]ath')
        )
        sqft = self._extract_sqft(html)
        result["sqft_min"] = sqft[0]
        result["sqft_max"] = sqft[1]
        result["parking"] = self._sanitize_field(
            self._extract(html, errors, None, r'Parking\s*:?\s*([^<\n]{1,80})'))
        result["locker"] = self._sanitize_field(
            self._extract(html, errors, None, r'Locker\s*:?\s*(Yes|No|Owned|[^<\n]{1,50})'))
        result["balcony"] = self._sanitize_field(
            self._extract(html, errors, None, r'Balcony\s*:?\s*([^<\n]{1,50})'))
        result["exposure"] = self._extract(html, errors, None, r'(?:Exposure|Facing)\s*:?\s*([NSEW][^<\n]{0,20})')
        result["days_on_market"] = self._safe_int(
            self._extract(html, errors, None, r'(\d+)\s*(?:days?\s*on\s*market|DOM)')
        )
        result["broker"] = self._extract(html, errors, None, r'(?:Listed by|Brokerage)\s*:?\s*([^<\n]{3,80})')
        result["fee_includes"] = self._fee_includes(html)
        result["year_built"] = self._safe_int(
            self._extract(html, errors, None,
                          r'"yearBuilt"\s*:\s*"?(\d{4})"?',
                          r'(?:Year\s*Built|Built\s*in|Completed)\s*:?\s*(\d{4})')
        )
        result["site_estimate"] = None
        if self._detect_power_of_sale(html):
            result["power_of_sale"] = True
        result["parse_errors"] = "; ".join(errors) if errors else None
        return result

    @staticmethod
    def _fee_includes(html: str) -> Optional[str]:
        """The items under "Included in Maintenance Fees", as "Cable TV, Heat, Hydro"; None when the
        page has no such list."""
        from html import unescape
        m = re.search(r'>\s*Included in Maintenance Fees?\s*</h\d>(.*?)(?:<h[1-6][\s>]|$)', html, re.S | re.I)
        if not m:
            return None
        block = m.group(1)
        items = (re.findall(r'class="[^"]*CopyContDiv[^"]*"[^>]*>([^<]+)<', block)
                 or re.findall(r'<div[^>]*>([^<>]{2,40})</div>', block))
        items = [unescape(i).strip() for i in items if i.strip()]
        return ", ".join(dict.fromkeys(items)) or None

    def _extract(self, html: str, errors: list, field_name: Optional[str], *patterns: str) -> Optional[str]:
        for p in patterns:
            m = re.search(p, html, re.IGNORECASE)
            if m:
                return m.group(1).strip()
        if field_name:
            errors.append(f"parse failed for condos.ca: {field_name}")
        return "" if field_name else None

    @staticmethod
    def _header_status(html: str) -> Optional[str]:
        """The status the listing's own header shows, just above its title: the asking price while
        it's for sale, 'Sold Conditional', or 'Sold for $…' (the page's data still says Active then,
        and the similar homes further down have headers of their own)."""
        title = re.search(r'<h2[^>]*class="[^"]*styles___Title', html)
        if not title:
            return None
        block = html[max(0, title.start() - 800):title.start()]
        block = block[block.rfind("styles___Listing-"):] if "styles___Listing-" in block else block[-300:]
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", block.split(">", 1)[-1])).strip().lower()
        if not text:
            return None
        if text.startswith("sold conditional") or text.startswith("conditionally sold"):
            return Status.SOLD_CONDITIONAL.value
        if text.startswith("sold"):
            return Status.SOLD.value
        for word, status in (("terminated", Status.TERMINATED), ("expired", Status.EXPIRED),
                             ("suspended", Status.DELISTED)):
            if text.startswith(word):
                return status.value
        if text.startswith("$"):
            return Status.FOR_SALE.value
        return None

    def _extract_status(self, html: str, errors: list) -> str:
        shown = self._header_status(html)
        if shown:
            return shown
        m = re.search(r'"listing[_-]?status"\s*:\s*"([^"]+)"', html, re.IGNORECASE)
        if m:
            return Status.normalize(m.group(1)).value
        if re.search(r'class="[^"]*sold[^"]*"', html, re.IGNORECASE):
            return Status.SOLD.value
        if re.search(r'\$[\d,]+', html):
            return Status.FOR_SALE.value
        errors.append("parse failed for condos.ca: status")
        return Status.UNKNOWN.value

    def _extract_price_val(self, html: str, errors: list) -> Optional[float]:
        patterns = [
            r'"price"\s*:\s*"?\$?([\d,]+)"?',
            r'class="[^"]*price[^"]*"[^>]*>\s*\$?([\d,]+)',
        ]
        for p in patterns:
            m = re.search(p, html, re.IGNORECASE)
            if m:
                return self._safe_price(m.group(1))
        errors.append("parse failed for condos.ca: list_price")
        return None

