import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from uctbook.libcal import GridQuery, LibCalError, _encode, parse_confirmation, parse_grid

SAST = ZoneInfo("Africa/Johannesburg")


def test_grid_body_matches_the_browser(fixture):
    """Field order and encoding are the canary for LibCal changing its API."""
    query = GridQuery(lid=5154, gid=33215, zone=7304, filters=[5005, 5006], page_size=18)
    body = _encode(query.body(date(2026, 10, 5), date(2026, 10, 6)))
    assert body == fixture("grid-request.txt").strip()


def test_parses_slots(fixture):
    page = parse_grid(json.loads(fixture("grid-kc-computers.json")), SAST)
    assert len(page.slots) == 414
    assert {s.seat_id for s in page.slots} == {165230, 165231, 165232}
    first = page.slots[0]
    assert first.start.tzinfo is SAST
    assert first.raw_start == "2026-10-05 08:00:00"
    assert len(first.checksum) == 32


def test_a_classname_means_not_bookable():
    payload = {
        "slots": [
            {
                "itemId": 1,
                "start": "2026-10-05 08:00:00",
                "end": "2026-10-05 08:05:00",
                "checksum": "x",
            },
            {
                "itemId": 1,
                "start": "2026-10-05 08:05:00",
                "end": "2026-10-05 08:10:00",
                "checksum": "y",
                "className": "s-lc-eq-checkout",
            },
        ]
    }
    slots = parse_grid(payload, SAST).slots
    assert [s.free for s in slots] == [True, False]


def test_fills_in_the_resource_id():
    payload = {
        "slots": [{"itemId": 165230, "start": "2026-10-05 08:00:00", "end": "2026-10-05 08:05:00"}]
    }
    slots = parse_grid(payload, SAST, {165230: 131384}).slots
    assert slots[0].eid == 131384


def test_window_end(fixture):
    page = parse_grid(json.loads(fixture("grid-window-end.json")), SAST)
    assert page.window_end is True
    assert page.slots == []


def test_malformed_slot_is_a_libcal_error():
    with pytest.raises(LibCalError):
        parse_grid({"slots": [{"itemId": "nope"}]}, SAST)
    with pytest.raises(LibCalError):
        parse_grid({"error": "maintenance"}, SAST)


def test_room_categories_ask_for_the_room_not_a_seat():
    """seat=1 on a room category is rejected with "Seat not found"."""
    rooms = GridQuery(lid=5154, gid=13236, seat_booking=False)
    body = _encode(rooms.body(date(2026, 9, 28), date(2026, 9, 29)))
    assert "seat=0" in body
    seats = GridQuery(lid=5154, gid=33215)
    assert "seat=1" in _encode(seats.body(date(2026, 9, 28), date(2026, 9, 29)))


def test_booking_payload_shape():
    """One JSON entry per five-minute slot, times echoed back as LibCal sent them."""
    from uctbook.libcal import bookings_json
    from uctbook.models import Block, Slot

    def slot(start, end, checksum):
        return Slot(
            seat_id=165248,
            eid=131384,
            start=datetime(2026, 9, 22, tzinfo=SAST),
            end=datetime(2026, 9, 22, tzinfo=SAST),
            checksum=checksum,
            free=True,
            raw_start=start,
            raw_end=end,
        )

    block = Block(
        key=165248,
        slots=(
            slot("2026-09-22 09:00:00", "2026-09-22 09:05:00", "aaa"),
            slot("2026-09-22 09:05:00", "2026-09-22 09:10:00", "bbb"),
        ),
    )
    assert json.loads(bookings_json(block, 5154)) == [
        {
            "lid": 5154,
            "eid": 131384,
            "seat_id": 165248,
            "start": "2026-09-22 09:00:00",
            "end": "2026-09-22 09:05:00",
            "checksum": "aaa",
        },
        {
            "lid": 5154,
            "eid": 131384,
            "seat_id": 165248,
            "start": "2026-09-22 09:05:00",
            "end": "2026-09-22 09:10:00",
            "checksum": "bbb",
        },
    ]


def test_confirmation_pulls_out_the_cancel_token_and_booking_id():
    html = (
        '<p>Your booking is confirmed. <a href="/equipment/cancel?id=3d03979feac4">Cancel</a></p>'
        "<p>Booking_165230.ics</p>"
    )
    confirmation = parse_confirmation(html)
    assert confirmation.cancel_token == "3d03979feac4"
    assert confirmation.booking_id == "165230"
    assert confirmation.checkin_code == ""


def test_confirmation_reads_a_checkin_code_when_the_page_has_one():
    html = "<p>Your check-in code: <strong>2CG</strong></p>"
    assert parse_confirmation(html).checkin_code == "2CG"


def test_confirmation_without_a_checkin_code_is_empty():
    """LibCal mails the code instead of returning it, so this is the common case."""
    html = "<p>Your booking is confirmed.</p>"
    assert parse_confirmation(html).checkin_code == ""


def _submit_with(status: int, text: str) -> None:
    import httpx

    from uctbook.libcal import BookingClient, Hold
    from uctbook.models import Block, Slot

    start = datetime(2026, 9, 22, 9, tzinfo=SAST)
    slot = Slot(165248, 131384, start, start, "aaa", True, "", "")
    transport = httpx.MockTransport(lambda request: httpx.Response(status, text=text))
    booker = BookingClient(SAST, httpx.Client(transport=transport))
    hold = Hold(session="1", action="/ajax/space/book", html="")
    booker.submit(hold, Block(key=165248, slots=(slot,)), 5154, {})


def test_submit_reads_the_daily_cap_from_an_http_500():
    from uctbook.libcal import CategoryFull

    with pytest.raises(CategoryFull):
        _submit_with(500, "<p>This booking exceeds the 240 minutes per day limit.</p>")


def test_a_banned_account_is_its_own_error():
    from uctbook.libcal import UserBanned

    with pytest.raises(UserBanned):
        _submit_with(403, "<p>User is banned</p>")
