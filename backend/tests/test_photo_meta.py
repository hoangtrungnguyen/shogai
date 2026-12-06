"""Photo time, device and place from EXIF / XMP metadata, and the offline place lookup."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from PIL import ExifTags, Image, PngImagePlugin
from PIL.TiffImagePlugin import IFDRational

from shogai.photo_meta import read_photo_details
from shogai.places import Place, nearest_place

NGUYEN_HUE = (10.77434, 106.70380)  # walking street, District 1, Ho Chi Minh City


def _dms(value: float) -> tuple[IFDRational, IFDRational, IFDRational]:
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    s = round(((value - d) * 60 - m) * 60 * 100)
    return IFDRational(d), IFDRational(m), IFDRational(s, 100)


def exif_bytes(make="Apple", model="iPhone 15 Pro", when="2024:03:12 14:05:33", offset="+07:00", position=NGUYEN_HUE):
    exif = Image.Exif()
    if make:
        exif[ExifTags.Base.Make] = make
    if model:
        exif[ExifTags.Base.Model] = model
    ifd = {}
    if when:
        ifd[ExifTags.Base.DateTimeOriginal] = when
    if offset:
        ifd[ExifTags.Base.OffsetTimeOriginal] = offset
    if ifd:
        exif[ExifTags.IFD.Exif] = ifd
    if position:
        lat, lon = position
        exif[ExifTags.IFD.GPSInfo] = {
            ExifTags.GPS.GPSLatitudeRef: "N" if lat >= 0 else "S",
            ExifTags.GPS.GPSLatitude: _dms(lat),
            ExifTags.GPS.GPSLongitudeRef: "E" if lon >= 0 else "W",
            ExifTags.GPS.GPSLongitude: _dms(lon),
        }
    return exif.tobytes()


def photo(tmp_path, name="photo.jpg", **kw):
    path = tmp_path / name
    Image.new("RGB", (32, 24), (180, 90, 40)).save(path, exif=exif_bytes(**kw))
    return path


def test_jpeg_time_device_and_place(tmp_path):
    d = read_photo_details(photo(tmp_path))

    assert d.taken == datetime(2024, 3, 12, 14, 5, 33, tzinfo=timezone(timedelta(hours=7)))
    assert d.device == "Apple iPhone 15 Pro"
    assert abs(d.lat - NGUYEN_HUE[0]) < 1e-4 and abs(d.lon - NGUYEN_HUE[1]) < 1e-4
    assert d.place_text() == "Quận Một, Ho Chi Minh City, Vietnam"
    assert d.taken_text() == "2024-03-12 14:05 (Tuesday, UTC+07:00)"


def test_heic_photo(tmp_path):
    d = read_photo_details(photo(tmp_path, "photo.heic"))

    assert d.device == "Apple iPhone 15 Pro"
    assert d.taken.date().isoformat() == "2024-03-12"
    assert d.place.name == "Quận Một"


def test_southern_and_western_positions(tmp_path):
    d = read_photo_details(photo(tmp_path, position=(-22.9519, -43.2105)))  # Christ the Redeemer, Rio

    assert d.lat < 0 and d.lon < 0
    assert d.place.country == "Brazil"


def test_note_section_prompt_and_frontmatter(tmp_path):
    d = read_photo_details(photo(tmp_path))

    md = "\n".join(d.markdown())
    assert md.startswith("## Photo details")
    assert "- **Taken:** 2024-03-12 14:05 (Tuesday, UTC+07:00)" in md
    assert "[map](https://www.google.com/maps/search/?api=1&query=10.77434,106.70380)" in md
    assert "- **Device:** Apple iPhone 15 Pro" in md

    prompt = d.prompt()
    assert "taken: 2024-03-12 14:05" in prompt and "Quận Một" in prompt
    assert "10.77" not in prompt  # the model gets the place name, never the exact position

    assert d.meta() == {
        "taken": "2024-03-12T14:05+07:00",
        "device": "Apple iPhone 15 Pro",
        "place": "Quận Một, Ho Chi Minh City, Vietnam",
        "latitude": 10.77434,
        "longitude": 106.7038,
    }


def test_screenshot_date_from_xmp(tmp_path):
    path = tmp_path / "shot.png"
    info = PngImagePlugin.PngInfo()
    info.add_itxt(
        "XML:com.adobe.xmp",
        '<x:xmpmeta><rdf:Description photoshop:DateCreated="2025-01-05T09:30:12" exif:UserComment="Screenshot"/></x:xmpmeta>',
    )
    Image.new("RGB", (10, 10)).save(path, pnginfo=info)

    d = read_photo_details(path)

    assert d.taken == datetime(2025, 1, 5, 9, 30, 12)
    assert d.device is None and not d.has_gps
    assert d.taken_text() == "2025-01-05 09:30 (Sunday)"


def test_no_metadata_means_no_details(tmp_path):
    path = tmp_path / "plain.png"
    Image.new("RGB", (10, 10)).save(path)

    d = read_photo_details(path)

    assert not d
    assert d.markdown() == [] and d.prompt() == "" and d.meta() == {}


def test_broken_file_never_raises(tmp_path):
    path = tmp_path / "broken.heic"
    path.write_bytes(b"not an image at all")

    assert not read_photo_details(path)


def test_placeholder_values_are_ignored(tmp_path):
    d = read_photo_details(photo(tmp_path, when="0000:00:00 00:00:00", offset="", position=(0.0, 0.0)))

    assert d.taken is None
    assert not d.has_gps and d.place is None
    assert d.device == "Apple iPhone 15 Pro"


def test_device_names(tmp_path):
    canon = read_photo_details(photo(tmp_path, "a.jpg", make="Canon", model="Canon EOS R6", position=None))
    samsung = read_photo_details(photo(tmp_path, "b.jpg", make="samsung", model="SM-S918B", position=None))

    assert canon.device == "Canon EOS R6"
    assert samsung.device == "Samsung SM-S918B"


def test_nearest_place_offline():
    hoan_kiem = nearest_place(21.0287, 105.8524)
    assert (hoan_kiem.name, hoan_kiem.region, hoan_kiem.country) == ("Hoàn Kiếm", "Ha Noi", "Vietnam")
    assert hoan_kiem.distance_km < 2

    assert nearest_place(10.0, -150.0) is None  # the middle of the Pacific
    assert nearest_place(95.0, 0.0) is None


def test_place_labels():
    assert Place("Hà Nội", "Ha Noi", "Vietnam", 1).label == "Hà Nội, Vietnam"  # region repeats the name
    assert Place("Đà Lạt", "Lam Dong", "Vietnam", 2).describe() == "Đà Lạt, Lam Dong, Vietnam"
    assert Place("Sa Pa", "Lao Cai", "Vietnam", 21.4).describe() == "about 21 km from Sa Pa, Lao Cai, Vietnam"
