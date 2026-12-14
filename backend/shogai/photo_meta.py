"""When, where and on what device a photo was taken, read from the file's EXIF / XMP metadata.

Works for JPEG, PNG, WebP and HEIC / HEIF. Reading never fails an upload: a file without
metadata (most chat apps strip it) or with broken metadata simply has no details. The place name
comes from shogai.places, an offline list, so the GPS position is not sent anywhere to look it up.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pi_heif
from PIL import ExifTags, Image

from .places import Place, nearest_place

pi_heif.register_heif_opener()  # lets Pillow open .heic / .heif (decoding only)

log = logging.getLogger(__name__)

_EXIF_DATE = re.compile(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?")
_OFFSET = re.compile(r"^([+-])(\d{2}):?(\d{2})$")
_XMP_DATE = re.compile(
    r"(?:exif:DateTimeOriginal|photoshop:DateCreated|xmp:CreateDate)\s*(?:=\s*[\"']|>)\s*"
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)"
)


@dataclass
class PhotoDetails:
    taken: datetime | None = None  # the camera's local clock; tz-aware when the camera saved its UTC offset
    device: str | None = None  # e.g. "Apple iPhone 15 Pro"
    lat: float | None = None
    lon: float | None = None
    place: Place | None = None

    def __bool__(self) -> bool:
        return bool(self.taken or self.device or self.lat is not None)

    @property
    def has_gps(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def map_url(self) -> str | None:
        if not self.has_gps:
            return None
        return f"https://www.google.com/maps/search/?api=1&query={self.lat:.5f},{self.lon:.5f}"

    def taken_text(self) -> str:
        """"2024-03-12 14:05 (Tuesday, UTC+07:00)"."""
        if not self.taken:
            return ""
        extra = [self.taken.strftime("%A")]
        offset = self.taken.utcoffset()
        if offset is not None:
            minutes = int(offset.total_seconds() // 60)
            sign = "+" if minutes >= 0 else "-"
            extra.append(f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}")
        return f"{self.taken:%Y-%m-%d %H:%M} ({', '.join(extra)})"

    def place_text(self) -> str:
        if self.place:
            return self.place.describe()
        if self.has_gps:
            return f"{self.lat:.5f}, {self.lon:.5f}"
        return ""

    def markdown(self) -> list[str]:
        """The "Photo details" section of the source note (empty when the file has no metadata)."""
        if not self:
            return []
        lines = ["## Photo details", ""]
        if self.taken:
            lines.append(f"- **Taken:** {self.taken_text()}")
        if self.has_gps:
            lines.append(f"- **Place:** {self.place_text()} · [map]({self.map_url})")
        if self.device:
            lines.append(f"- **Device:** {self.device}")
        return lines + ["", "_Read from the photo file's metadata._", ""]

    def prompt(self) -> str:
        """Context for the vision model: the place name, never the exact position."""
        if not self:
            return ""
        lines = ["", "PHOTO DETAILS (read from the file's metadata, so reliable):"]
        if self.taken:
            lines.append(f"- taken: {self.taken_text()}")
        if self.place:
            lines.append(f"- place: {self.place.describe()} (where the photo was taken; not necessarily where anyone lives)")
        if self.device:
            lines.append(f"- device: {self.device}")
        if self.taken:
            lines.append("Use this date as `when` for observations about the moment shown.")
        return "\n".join(lines) + "\n"

    def meta(self) -> dict[str, Any]:
        """Frontmatter fields for the source note."""
        out: dict[str, Any] = {}
        if self.taken:
            out["taken"] = self.taken.isoformat(timespec="minutes")
        if self.device:
            out["device"] = self.device
        if self.has_gps:
            out["place"] = self.place_text()
            out["latitude"] = round(self.lat, 5)
            out["longitude"] = round(self.lon, 5)
        return out


def read_photo_details(path: Path) -> PhotoDetails:
    """Time, device and position from an image file; empty details when there are none."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            xmp = im.info.get("xmp") or im.info.get("XML:com.adobe.xmp") or b""
            details = PhotoDetails(
                taken=_taken(exif) or _xmp_taken(xmp),
                device=_device(exif),
            )
            position = _gps(exif)
    except Exception as exc:  # noqa: BLE001 — metadata is a bonus; never fail the upload over it
        log.info("No photo metadata (%s)", type(exc).__name__)  # neither the file's name nor the message: they name people
        return PhotoDetails()
    if position:
        details.lat, details.lon = position
        details.place = nearest_place(*position)
    return details


# ------------------------------------------------------------------ parsing

def _text(value: Any) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    return str(value or "").replace("\x00", "").strip()


def _parse_date(text: str, offset: str = "") -> datetime | None:
    m = _EXIF_DATE.search(text)
    if not m:
        return None
    try:
        taken = datetime(*(int(g or 0) for g in m.groups()))
    except ValueError:  # "0000:00:00 00:00:00" and other placeholders
        return None
    o = _OFFSET.match(offset.strip())
    if o:
        delta = timedelta(hours=int(o.group(2)), minutes=int(o.group(3)))
        taken = taken.replace(tzinfo=timezone(delta if o.group(1) == "+" else -delta))
    return taken


def _taken(exif: Image.Exif) -> datetime | None:
    ifd = exif.get_ifd(ExifTags.IFD.Exif)
    pairs = [
        (ifd.get(ExifTags.Base.DateTimeOriginal), ifd.get(ExifTags.Base.OffsetTimeOriginal)),
        (ifd.get(ExifTags.Base.DateTimeDigitized), ifd.get(ExifTags.Base.OffsetTimeDigitized)),
        (exif.get(ExifTags.Base.DateTime), ifd.get(ExifTags.Base.OffsetTime)),
    ]
    for when, offset in pairs:
        if when:
            taken = _parse_date(_text(when), _text(offset))
            if taken:
                return taken
    return None


def _xmp_taken(xmp: Any) -> datetime | None:
    """Screenshots (iOS PNGs) keep their capture time in XMP rather than EXIF."""
    m = _XMP_DATE.search(_text(xmp))
    if not m:
        return None
    try:
        return datetime.fromisoformat(m.group(1))
    except ValueError:
        return None


def _device(exif: Image.Exif) -> str | None:
    make = _text(exif.get(ExifTags.Base.Make))
    model = _text(exif.get(ExifTags.Base.Model))
    if make.islower():
        make = make.title()  # "samsung" -> "Samsung"
    if model.lower().startswith(make.lower()):
        make = ""  # "Canon" + "Canon EOS R6"
    return " ".join(p for p in (make, model) if p) or None


def _gps(exif: Image.Exif) -> tuple[float, float] | None:
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    lat = _degrees(gps.get(ExifTags.GPS.GPSLatitude), gps.get(ExifTags.GPS.GPSLatitudeRef), "S")
    lon = _degrees(gps.get(ExifTags.GPS.GPSLongitude), gps.get(ExifTags.GPS.GPSLongitudeRef), "W")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if abs(lat) < 1e-6 and abs(lon) < 1e-6:
        return None  # 0,0: a camera without a fix
    return lat, lon


def _degrees(value: Any, ref: Any, negative: str) -> float | None:
    """Degrees / minutes / seconds rationals -> signed decimal degrees."""
    try:
        d, m, s = (float(x) for x in value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    deg = d + m / 60 + s / 3600
    if not math.isfinite(deg):
        return None
    return -deg if _text(ref).upper().startswith(negative) else deg
