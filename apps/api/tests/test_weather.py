"""
Tests for the rainfall input: grid arithmetic, parsing, and district lookup.

Everything here is pure. The one thing these cannot check is whether the
archive's numbers mean what we think they mean -- that is what
`python -m app.services.weather.check` does, against the live server.
"""

from __future__ import annotations

import urllib.error
from datetime import date

import pytest

from app.services.ingestion.http_client import FetchError
from app.services.model.dataset import district_key
from app.services.weather.imerg import (
    LAT_ORIGIN,
    LON_ORIGIN,
    Grid,
    ImergClient,
    MonthDirectoryMissing,
    check_alignment,
    district_rainfall,
    filenames_in_listing,
    grid_index,
    http_status,
    month_may_be_unopened,
    parse_ascii,
)
from app.services.weather.points import DistrictPoint, coverage, load_points

# A real response from the archive (2025-06-01, cells [2800:2802][1138:1141]),
# with one value replaced by the fill value to exercise the missing case.
SAMPLE_ASCII = """Dataset: 3B-DAY-L.MS.MRG.3IMERG.20250601-S000000-E235959.V07B.nc4
precipitation.lat, 23.85, 23.95, 24.05, 24.15
precipitation.precipitation[precipitation.time=16583][precipitation.lon=100.05], 0.76, 1.51, 1.505, 1.91
precipitation.precipitation[precipitation.time=16583][precipitation.lon=100.15], 0.535, -9999.9, 1.245, 1.28
precipitation.precipitation[precipitation.time=16583][precipitation.lon=100.25], 0.735, 0.84, 1.165, 1.245
"""


def test_grid_index_puts_a_coordinate_in_the_right_cell():
    # Cell centres sit at -179.95, -179.85, ...: the cell starting at 92.0
    # holds everything from 92.0 up to but not including 92.1.
    assert grid_index(92.05, LON_ORIGIN) == grid_index(92.0, LON_ORIGIN)
    assert grid_index(92.15, LON_ORIGIN) == grid_index(92.05, LON_ORIGIN) + 1
    assert grid_index(24.05, LAT_ORIGIN) == 1140
    assert grid_index(0.0, LAT_ORIGIN) == 900


def test_parse_ascii_reads_values_with_their_coordinates():
    parsed = parse_ascii(SAMPLE_ASCII)
    assert parsed.rows[0] == [0.76, 1.51, 1.505, 1.91]
    assert len(parsed.rows) == 3
    assert parsed.lons == [100.05, 100.15, 100.25]
    assert parsed.lats == [23.85, 23.95, 24.05, 24.15]


def test_the_cells_received_must_be_the_cells_requested():
    parsed = parse_ascii(SAMPLE_ASCII)
    check_alignment(parsed, lon_start=2800, lat_start=1138)  # what was asked for
    with pytest.raises(Exception) as exc:
        check_alignment(parsed, lon_start=2801, lat_start=1138)  # one cell out
    assert "misaligned" in str(exc.value)


def test_parse_ascii_refuses_a_response_with_no_data():
    with pytest.raises(Exception) as exc:
        parse_ascii("Error { code = 500; message = \"service unavailable\"; };")
    assert "OPeNDAP" in str(exc.value)


def test_grid_reports_missing_cells_as_missing_not_zero():
    grid = Grid(values=parse_ascii(SAMPLE_ASCII).rows, lon_start=100, lat_start=50)
    assert grid.cell(100, 50) == 0.76
    assert grid.cell(101, 51) is None  # the -9999.9 fill value
    assert grid.cell(999, 999) is None  # outside the fetched rectangle


def test_district_rainfall_averages_the_cells_in_the_box():
    grid = Grid(values=[[1.0, 3.0], [5.0, 7.0]], lon_start=0, lat_start=0)
    # A box small enough to land in one cell, placed on the first cell.
    point = DistrictPoint(
        key="x",
        name="X",
        lon=LON_ORIGIN + 0.05,
        lat=LAT_ORIGIN + 0.05,
        half_lon=0.04,
        half_lat=0.04,
    )
    assert district_rainfall(grid, point) == 1.0

    wider = DistrictPoint(
        key="x", name="X",
        lon=LON_ORIGIN + 0.1, lat=LAT_ORIGIN + 0.1, half_lon=0.1, half_lat=0.1,
    )
    assert district_rainfall(grid, wider) == pytest.approx((1.0 + 3.0 + 5.0 + 7.0) / 4)


def test_district_rainfall_is_none_when_every_cell_is_missing():
    grid = Grid(values=[[-9999.9]], lon_start=0, lat_start=0)
    point = DistrictPoint(
        key="x", name="X",
        lon=LON_ORIGIN + 0.05, lat=LAT_ORIGIN + 0.05, half_lon=0.01, half_lat=0.01,
    )
    assert district_rainfall(grid, point) is None


def test_filenames_are_read_from_the_listing_because_the_version_moves():
    html = (
        '<a href="3B-DAY-L.MS.MRG.3IMERG.20250601-S000000-E235959.V07B.nc4">a</a>'
        '<a href="3B-DAY-L.MS.MRG.3IMERG.20260919-S000000-E235959.V07C.nc4">b</a>'
        '<a href="3B-DAY-L.MS.MRG.3IMERG.20260919-S000000-E235959.V07C.nc4.xml">c</a>'
    )
    found = filenames_in_listing(html)
    assert found["20250601"].endswith("V07B.nc4")
    assert found["20260919"].endswith("V07C.nc4")


def test_every_district_the_report_names_has_a_rainfall_point():
    """The join that makes rainfall usable at all.

    The districts here are the ones the DRIMS reports actually name, spelled
    as the model keys them. A miss means that district would silently train
    with no rainfall, so it is a test rather than a log line.
    """
    report_districts = [
        "Cachar", "Dima Hasao", "Hailakandi", "Karimganj",
        "bajali", "baksa", "barpeta", "biswanath", "bongaigaon", "charaideo",
        "chirang", "darrang", "dhemaji", "dibrugarh", "goalpara", "golaghat",
        "hojai", "jorhat", "kamrup", "kamrupm", "karbianglong",
        "karbianglongwest", "kokrajhar", "lakhimpur", "majuli", "morigaon",
        "nagaon", "nalbari", "sivasagar", "sonitpur", "southsalmara",
        "tamulpur", "tinsukia", "udalguri",
    ]
    matched, unmatched = coverage(report_districts)
    assert unmatched == []
    assert len(matched) == len(report_districts)


def test_points_are_inside_assam():
    for point in load_points().values():
        assert 24.0 <= point.lat <= 28.2, point
        assert 89.5 <= point.lon <= 96.2, point
        assert 0.1 <= point.half_lat <= 1.0, point
        assert 0.1 <= point.half_lon <= 1.0, point


def test_a_name_that_lost_a_letter_to_the_page_margin_is_repaired():
    # 2025-10-06 prints "D hemaji"; the D never reached the text layer.
    assert district_key("hemaji") == district_key("Dhemaji") == "dhemaji"
    # Real districts with similar names stay separate.
    assert district_key("Kamrup") != district_key("Kamrup (M)")


# --- The month boundary -------------------------------------------------
#
# NASA creates a month's directory along with the first file published into
# it, so for a few hours on the 1st of every month the directory itself
# 404s. That used to surface as a hard `failed` run, while the very same
# fact one level down -- directory present, day's file not in it yet -- was
# a calm `no_data`. The watcher duly alerted on the 2nd of October, November
# and December 2026 for a condition that fixed itself the same day.


def _fetch_error(status: int) -> FetchError:
    """A FetchError carrying a real HTTPError, the way PoliteClient raises it."""
    cause = urllib.error.HTTPError(
        url="https://example.invalid/", code=status, msg="x", hdrs=None, fp=None
    )
    try:
        raise FetchError(f"https://example.invalid/ returned HTTP {status}") from cause
    except FetchError as exc:
        return exc


def test_the_status_is_read_from_the_error_not_matched_in_its_text():
    """A substring search would find the 404 sitting in this URL."""
    assert http_status(_fetch_error(404)) == 404
    assert http_status(_fetch_error(500)) == 500

    cause = urllib.error.HTTPError(
        url="https://example.invalid/archive/404/", code=500, msg="x", hdrs=None, fp=None
    )
    try:
        raise FetchError("https://example.invalid/archive/404/ failed") from cause
    except FetchError as exc:
        assert http_status(exc) == 500

    assert http_status(FetchError("no HTTP status behind this one")) is None


def test_a_month_still_running_may_have_no_directory_yet():
    today = date(2026, 12, 2)
    assert month_may_be_unopened(date(2026, 12, 1), today) is True
    assert month_may_be_unopened(date(2026, 12, 2), today) is True


def test_a_month_well_under_way_must_have_its_directory_too():
    """The bound that keeps a moved dataset path loud instead of quiet."""
    assert month_may_be_unopened(date(2026, 12, 1), date(2026, 12, 4)) is False
    assert month_may_be_unopened(date(2026, 12, 1), date(2026, 12, 20)) is False


def test_a_month_already_over_must_have_its_directory():
    """Otherwise the path moved or the dataset was withdrawn -- a real failure."""
    today = date(2026, 12, 2)
    assert month_may_be_unopened(date(2026, 11, 30), today) is False
    assert month_may_be_unopened(date(2025, 12, 1), today) is False


def test_a_404_on_the_month_directory_is_raised_as_its_own_error(monkeypatch):
    monkeypatch.setenv("EARTHDATA_USERNAME", "test-user")
    monkeypatch.setenv("EARTHDATA_PASSWORD", "test-password")

    class Missing:
        def fetch(self, url):
            raise _fetch_error(404)

    client = ImergClient(client=Missing())
    with pytest.raises(MonthDirectoryMissing) as caught:
        client.filename_for(date(2026, 12, 1))
    assert (caught.value.year, caught.value.month) == (2026, 12)


def test_any_other_failure_on_the_listing_stays_a_plain_fetch_error(monkeypatch):
    """A 500 is the archive being broken, not a month that has not started."""
    monkeypatch.setenv("EARTHDATA_USERNAME", "test-user")
    monkeypatch.setenv("EARTHDATA_PASSWORD", "test-password")

    class Broken:
        def fetch(self, url):
            raise _fetch_error(500)

    client = ImergClient(client=Broken())
    with pytest.raises(FetchError) as caught:
        client.filename_for(date(2026, 12, 1))
    assert not isinstance(caught.value, MonthDirectoryMissing)


def _ingest_outcome(day, today, monkeypatch):
    """Run ingest_one_day against a client that finds no month directory.

    start_run and finish_run both commit, and the table they commit to is the
    one the watcher reads -- so they are stubbed rather than handed a database
    to write test rows into. The clock is fixed too: the branch under test
    asks what day it is, so a test that used the real one would start failing
    partway through every month.
    """
    from app.services.weather import ingest as weather_ingest

    class FixedDate(date):
        @classmethod
        def today(cls):
            return today

    recorded = {}
    monkeypatch.setattr(weather_ingest, "date", FixedDate)
    monkeypatch.setattr(weather_ingest, "start_run", lambda db, **kw: object())

    def record(db, run, *, status, error=None, **kw):
        recorded["status"], recorded["error"] = status, error

    monkeypatch.setattr(weather_ingest, "finish_run", record)

    class NoDirectory:
        def grid_for(self, day, box):
            raise MonthDirectoryMissing(day.year, day.month, "https://example.invalid/")

    result = weather_ingest.ingest_one_day(None, NoDirectory(), day)
    assert result["status"] == recorded["status"]
    return recorded


def test_the_month_that_has_not_opened_yet_is_no_data_not_a_failure(monkeypatch):
    """The 1st of the month, asked for on the 2nd, before the first file lands."""
    recorded = _ingest_outcome(date(2026, 12, 1), date(2026, 12, 2), monkeypatch)
    assert recorded["status"] == "no_data"
    assert "not published yet" in recorded["error"]


def test_a_month_long_finished_with_no_directory_is_still_a_failure(monkeypatch):
    """The path moved or the dataset was withdrawn. Someone needs to know."""
    recorded = _ingest_outcome(date(2025, 12, 1), date(2026, 12, 2), monkeypatch)
    assert recorded["status"] == "failed"
    assert "MonthDirectoryMissing" in recorded["error"]


def test_a_month_still_missing_days_later_is_a_failure_not_a_quiet_source(monkeypatch):
    """The regression this bound exists for.

    A dataset whose path moved 404s every month, the current one included. If
    that stayed `no_data` it would read to the watcher as a source with
    nothing to say -- a note, not an alert -- while the no_data window quietly
    dropped the days underneath it.
    """
    recorded = _ingest_outcome(date(2026, 12, 1), date(2026, 12, 9), monkeypatch)
    assert recorded["status"] == "failed"
