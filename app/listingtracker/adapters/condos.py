"""Adapter for condos.ca listings."""

from __future__ import annotations

import re
import logging
from typing import Optional

from listingtracker.adapters.base import UNIT_PATTERN, SiteAdapter, split_unit
from listingtracker.models import Status

logger = logging.getLogger(__name__)

# An ad for one room in a shared home: "Each Room Is Rented Separately", "One (1) Room Available"
ROOM_FOR_RENT = re.compile(
    r"\brooms? (?:is |are )?(?:rented|leased) (?:out )?(?:separately|individually)"
    r"|\broom (?:for|to) (?:rent|lease)\b|\b(?:one|1|\w+ \(\d\)) rooms? (?:is |are )?available"
    r"|\bshared (?:kitchen|living|accommodations?|house|home|washroom|bathroom)\b"
    r"|\brooms? in (?:a |the )?(?:shared |student )?(?:house|home|townhouse)\b"
    r"|\brental for (?:1|one) ?bedroom only\b|\blease is for (?:the )?bedroom\b|\bonly the (?:\w+ )?bedroom\b"
    r"|\b(?:prime|primary|master|private) bedroom (?:is )?(?:for (?:lease|rent)|available)\b"
    r"|\bshare (?:an |the )?(?:open-concept |modern )?kitchen\b", re.I)
# Or a unit named for its room: "Room A - 33 Lurcook St", "93 (Rm 1) - 1760 Simcoe Street N"
ROOM_IN_TITLE = re.compile(r"\b(?:room|rm)\b", re.I)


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
        record = self._own_record(html, url)
        if record:
            result.update(self._from_record(record))
            if result.get("is_rental"):
                result.update(self._rental_terms(record, result.get("fee_includes")))
        if self._detect_power_of_sale(html):
            result["power_of_sale"] = True
        result["parse_errors"] = "; ".join(errors) if errors else None
        return result

    @staticmethod
    def _own_record(html: str, url: str = "") -> Optional[dict]:
        """The listing's own data, which the page carries as JSON ("message":"success","data":{…});
        None when the page has none or it's another home's (its MLS number isn't the link's)."""
        import json
        i = html.find('"message":"success","data":{')
        if i < 0:
            return None
        try:
            record, _ = json.JSONDecoder().raw_decode(html, html.index("{", i + 10))
        except ValueError:
            return None
        link_mls = re.search(r"-([A-Z]?\d{7,})/?$", url or "")
        if not isinstance(record, dict) or (link_mls and record.get("mls_number") != link_mls.group(1)):
            return None
        return record

    @staticmethod
    def _from_record(rec: dict) -> dict:
        """The listing's details from its own data, by the app's field names. Only what the data
        gives: the text patterns' readings stay for the rest."""
        from datetime import date
        out = {}

        def num(v, kind=float):
            try:
                return kind(float(v)) if v not in (None, "") else None
            except (TypeError, ValueError):
                return None

        if num(rec.get("asking_price")):
            out["list_price"] = num(rec["asking_price"])
        if num(rec.get("maintenance_fee")):
            out["maintenance_fee"] = num(rec["maintenance_fee"])
        if num(rec.get("tax")):
            out["taxes_annual"] = num(rec["tax"])
        beds = str(rec.get("bed_type") or "").strip()
        if beds.lower() == "studio":
            out["beds"] = 0
        elif re.match(r"\d", beds):  # "1+1" is a bedroom and a den
            out["beds"] = int(re.match(r"\d+", beds).group())
        if num(rec.get("bathrooms"), int):
            out["baths"] = num(rec["bathrooms"], int)
        if num(rec.get("sqft_min"), int) or num(rec.get("sqft_max"), int):
            out["sqft_min"], out["sqft_max"] = num(rec.get("sqft_min"), int), num(rec.get("sqft_max"), int)
        if rec.get("brokerage"):
            out["broker"] = rec["brokerage"]
        if rec.get("exposure"):
            out["exposure"] = rec["exposure"]
        # condos.ca labels any balcony or patio "Balcony, Patio"; has_balcony says whether there's one
        if rec.get("has_balcony") is not None:
            out["outdoor_space"] = out["balcony"] = "Balcony or patio" if rec["has_balcony"] else "None"
        kind = (rec.get("locker_type") or "").strip()
        if rec.get("has_locker"):
            out["locker"] = kind if kind and kind != "None" else "Yes"
        elif rec.get("has_locker") == 0:
            out["locker"] = "None"
        spots = num(rec.get("parking_spots"), int)
        if spots is not None:
            kind = (rec.get("parking_type") or "").strip()
            out["parking"] = ("None" if spots == 0 else f"{spots} space{'s' if spots != 1 else ''}"
                              + (f", {kind}" if kind and kind not in ("None", "Other") else ""))
        if rec.get("date_available"):
            out["possession_date"] = rec["date_available"]  # "Flexible", "Immediate", "60-89 days", a date
        if rec.get("ensuite_laundry") is not None:
            out["ensuite_laundry"] = "Yes" if rec["ensuite_laundry"] else "No"
        listed = str(rec.get("entry_date") or "")[:10]
        if re.match(r"\d{4}-\d{2}-\d{2}$", listed):
            out["list_date"] = listed  # when it went on MLS: days on market count from here
            out["days_on_market"] = max(0, (date.today() - date.fromisoformat(listed)).days)
        age = str(rec.get("building_age") or "").strip()
        if age.isdigit():  # a range ("0-5") gives no year
            year = int(listed[:4]) if listed else date.today().year
            out["year_built"] = year - int(age)
        return out

    @staticmethod
    def _rental_terms(rec: dict, listed: Optional[str]) -> dict:
        """A rental's terms from its own data: furnished, pets, and what the rent includes (with the
        page's own list, "listed")."""
        out = {}
        for field, key in (("furnished", "furnished"), ("pets", "pets_permitted")):
            value = str(rec.get(key) or "").strip()
            if value and value.lower() not in ("unknown", "null"):
                out[field] = {"Restrict": "Restrictions"}.get(value, value)
        names = [n for n, k in (("Heat", "heat_inc"), ("Hydro", "hydro_inc"), ("Water", "water_inc"),
                                ("Parking", "parking_included")) if str(rec.get(k) or "0") not in ("0", "")]
        names += [n.strip() for n in (listed or "").split(",") if n.strip() and n.strip() not in names
                  and n.strip().lower() != "none"]
        if names or any(k in rec for k in ("hydro_inc", "water_inc")):
            out["fee_includes"] = ", ".join(names) or "None"
        # condos.ca has no field for it: the ad or the unit's name says so
        if ROOM_FOR_RENT.search(str(rec.get("ad_text") or "")) or ROOM_IN_TITLE.search(str(rec.get("title") or "")):
            out["portion"] = "Room in a shared home"
        return out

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

