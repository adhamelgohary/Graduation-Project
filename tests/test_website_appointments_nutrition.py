"""Tests for routes/Website/appointments.py and routes/Website/nutrition.py."""

import os
from datetime import date, time, timedelta
from urllib.parse import parse_qs, urlparse

import mysql.connector
import pytest

import routes.Website.appointments as appt_mod
import routes.Website.nutrition as nutr_mod


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _location(response):
    return response.headers["Location"]


def _redirect_path(response):
    return urlparse(_location(response)).path


def _redirect_query(response):
    return parse_qs(urlparse(_location(response)).query)


def _doctor_row(**overrides):
    row = {
        "user_id": 2,
        "first_name": "Doc",
        "last_name": "Tor",
        "profile_photo_db_path": None,
        "specialization_name": "Cardiology",
        "department_name": "Cardiology Dept",
    }
    row.update(overrides)
    return row


def _future_date(days=7):
    return date.today() + timedelta(days=days)


def _valid_booking_form(**overrides):
    form = {
        "appointment_date": _future_date(30).isoformat(),
        "appointment_time": "10:00",
        "location_id": "5",
        "appointment_type_id": "1",
        "patient_phone": "1234567890",
        "reason": "Checkup",
        "day_of_week_db": "1",
    }
    form.update(overrides)
    return form


# ---------------------------------------------------------------------------
# appointments.py helper functions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "py_dow, db_dow",
    [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 0)],
)
def test_python_dow_to_db_dow(py_dow, db_dow):
    assert appt_mod.python_dow_to_db_dow(py_dow) == db_dow


@pytest.mark.parametrize(
    "db_dow, py_dow",
    [(0, 6), (1, 0), (2, 1), (3, 2), (4, 3), (5, 4), (6, 5)],
)
def test_db_dow_to_python_dow(db_dow, py_dow):
    assert appt_mod.db_dow_to_python_dow(db_dow) == py_dow


def test_get_doctor_details_connection_failure(app, fake_db):
    fake_db.available = False
    with app.test_request_context("/"):
        assert appt_mod.get_doctor_details_for_scheduling(2) is None
    assert fake_db.queries == []


def test_get_doctor_details_not_found(app, fake_db):
    with app.test_request_context("/"):
        assert appt_mod.get_doctor_details_for_scheduling(2) is None
    queries = fake_db.executed("JOIN doctors doc")
    assert len(queries) == 1
    assert "u.user_type = 'doctor'" in queries[0]
    assert fake_db.params_for("JOIN doctors doc") == [(2,)]


def test_get_doctor_details_default_avatar_when_no_photo(app, fake_db):
    fake_db.on("JOIN doctors doc", one=_doctor_row())
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_details_for_scheduling(2)
    assert result["first_name"] == "Doc"
    assert result["department_name"] == "Cardiology Dept"
    assert result["profile_photo_display_url"] == "/static/images/profile_pics/default_avatar.png"
    assert fake_db.connections[0].closed is True


def test_get_doctor_details_existing_photo(app, fake_db, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    photo = tmp_path / "uploads" / "doc.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"jpeg")
    fake_db.on("JOIN doctors doc", one=_doctor_row(profile_photo_db_path="uploads/doc.jpg"))
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_details_for_scheduling(2)
    assert result["profile_photo_display_url"] == "/static/uploads/doc.jpg"


def test_get_doctor_details_missing_photo_file_falls_back(app, fake_db, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    fake_db.on("JOIN doctors doc", one=_doctor_row(profile_photo_db_path="uploads/missing.jpg"))
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_details_for_scheduling(2)
    assert result["profile_photo_display_url"] == "/static/images/profile_pics/default_avatar.png"


def test_get_doctor_details_without_static_folder_uses_db_path(app, fake_db, monkeypatch):
    monkeypatch.setattr(app, "static_folder", None)
    fake_db.on("JOIN doctors doc", one=_doctor_row(profile_photo_db_path="uploads/doc.jpg"))
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_details_for_scheduling(2)
    assert result["profile_photo_display_url"] == "/static/uploads/doc.jpg"


def test_get_doctor_details_db_error_returns_none(app, fake_db):
    fake_db.error("JOIN doctors doc", mysql.connector.Error("boom"))
    with app.test_request_context("/"):
        assert appt_mod.get_doctor_details_for_scheduling(2) is None
    assert fake_db.connections[0].closed is True


def test_get_active_appointment_types_success(fake_db):
    rows = [
        {"type_id": 1, "type_name": "Consultation", "default_duration_minutes": 30},
        {"type_id": 2, "type_name": "Follow-up", "default_duration_minutes": 15},
    ]
    fake_db.on("FROM appointment_types", rows=rows)
    result = appt_mod.get_active_appointment_types()
    assert result == rows
    queries = fake_db.executed("FROM appointment_types")
    assert len(queries) == 1
    assert "is_active = TRUE" in queries[0]
    assert fake_db.connections[0].closed is True


def test_get_active_appointment_types_db_error_propagates_and_closes(fake_db):
    fake_db.error("FROM appointment_types", mysql.connector.Error("boom"))
    with pytest.raises(mysql.connector.Error):
        appt_mod.get_active_appointment_types()
    conn = fake_db.connections[0]
    assert conn.closed is True


def test_get_doctor_scheduling_setup_merges_and_filters_locations(app, fake_db):
    rows = [
        {"doctor_location_id": 10, "location_name": "Clinic A", "address": "1 St", "working_days_db_str": "3,1"},
        {"doctor_location_id": 10, "location_name": "Clinic A", "address": "1 St", "working_days_db_str": "5"},
        {"doctor_location_id": 11, "location_name": "Clinic B", "address": "2 St", "working_days_db_str": None},
        {"doctor_location_id": 12, "location_name": "Clinic C", "address": "3 St", "working_days_db_str": "0,1"},
        {"doctor_location_id": 13, "location_name": "Clinic D", "address": "4 St", "working_days_db_str": "x,y"},
    ]
    fake_db.on("FROM doctor_locations dl", rows=rows)
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_scheduling_setup(2)
    assert result == {
        "locations": [
            {"location_id": 10, "name": "Clinic A", "address": "1 St", "working_days_db": [3, 1, 5]},
            {"location_id": 12, "name": "Clinic C", "address": "3 St", "working_days_db": [0, 1]},
        ],
        "all_unique_working_days_db": [0, 1, 3, 5],
    }
    queries = fake_db.executed("FROM doctor_locations dl")
    assert len(queries) == 1
    assert "dl.is_active = TRUE" in queries[0]
    assert fake_db.params_for("FROM doctor_locations dl") == [(2,)]


def test_get_doctor_scheduling_setup_empty(app, fake_db):
    with app.test_request_context("/"):
        assert appt_mod.get_doctor_scheduling_setup(2) == {
            "locations": [],
            "all_unique_working_days_db": [],
        }


def test_get_doctor_scheduling_setup_connection_failure(app, fake_db):
    fake_db.available = False
    with app.test_request_context("/"):
        assert appt_mod.get_doctor_scheduling_setup(2) == {
            "locations": [],
            "all_unique_working_days_db": [],
        }


def test_get_doctor_scheduling_setup_db_error_returns_empty(app, fake_db):
    fake_db.error("FROM doctor_locations dl", mysql.connector.Error("boom"))
    with app.test_request_context("/"):
        assert appt_mod.get_doctor_scheduling_setup(2) == {
            "locations": [],
            "all_unique_working_days_db": [],
        }


@pytest.mark.parametrize(
    "start, end, duration, expected",
    [
        (time(9, 0), time(11, 0), 30, [time(9, 0), time(9, 30), time(10, 0), time(10, 30)]),
        (time(9, 0), time(11, 15), 30, [time(9, 0), time(9, 30), time(10, 0), time(10, 30)]),
        (timedelta(hours=9), timedelta(hours=10), 30, [time(9, 0), time(9, 30)]),
        (time(9, 0), time(10, 0), 60, [time(9, 0)]),
        (time(9, 0), time(9, 0), 30, []),
    ],
)
def test_generate_time_slots(start, end, duration, expected):
    assert appt_mod.generate_time_slots(start, end, duration) == expected


@pytest.mark.parametrize(
    "start, end",
    [
        ("09:00", time(10, 0)),
        (time(9, 0), "10:00"),
        (None, time(10, 0)),
    ],
)
def test_generate_time_slots_invalid_types(start, end):
    assert appt_mod.generate_time_slots(start, end, 30) == []


@pytest.mark.parametrize(
    "start, duration, expected",
    [
        (time(10, 0), 30, time(10, 30)),
        (time(10, 0), 45, time(10, 45)),
        ("10:00", 30, time(10, 30)),
        ("10:00:00", 30, time(10, 30)),
        (time(23, 30), 60, time(0, 30)),
    ],
)
def test_calculate_end_time(start, duration, expected):
    assert appt_mod.calculate_end_time(start, duration) == expected


def test_calculate_end_time_invalid_string_raises():
    with pytest.raises(ValueError):
        appt_mod.calculate_end_time("not-a-time", 30)


def test_calculate_end_time_invalid_type_logs_and_raises(app):
    with app.test_request_context("/"):
        with pytest.raises(ValueError, match="Invalid start time type"):
            appt_mod.calculate_end_time(123, 30)


@pytest.mark.parametrize(
    "value, expected",
    [
        (time(14, 5), "02:05 PM"),
        (time(0, 0), "12:00 AM"),
        (time(12, 30), "12:30 PM"),
        (timedelta(hours=9, minutes=5), "09:05 AM"),
        (timedelta(hours=25), "01:00 AM"),
        ("14:05:00", "02:05 PM"),
        ("14:05", "02:05 PM"),
        ("bad", "bad"),
        (None, "None"),
        (42, "42"),
    ],
)
def test_format_time_for_display(value, expected):
    assert appt_mod.format_time_for_display(value) == expected


def _register_slots_base(fake_db, avail_rows):
    fake_db.on("FROM doctor_location_availability", rows=avail_rows)


def _slot_date():
    target = _future_date(7)
    return target, target.isoformat(), appt_mod.python_dow_to_db_dow(target.weekday())


def test_get_doctor_available_slots_invalid_date(app, fake_db):
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, "not-a-date", 5)
    assert result == {"error": "Invalid date format.", "available_slots": [], "slot_count": 0}
    assert fake_db.queries == []


def test_get_doctor_available_slots_past_date(app, fake_db):
    past = (date.today() - timedelta(days=1)).isoformat()
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, past, 5)
    assert result == {
        "error": "Cannot fetch availability for past dates.",
        "available_slots": [],
        "slot_count": 0,
    }
    assert fake_db.queries == []


def test_get_doctor_available_slots_success(app, fake_db):
    target, date_str, db_dow = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(11, 0)}])
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result == {
        "available_slots": ["09:00", "09:30", "10:00", "10:30"],
        "slot_count": 4,
    }
    assert fake_db.params_for("FROM doctor_location_availability") == [(5, db_dow)]
    assert fake_db.params_for("SELECT start_time, end_time FROM appointments") == [(2, date_str, 5)]
    assert fake_db.connections[0].closed is True


def test_get_doctor_available_slots_timedelta_period(app, fake_db):
    _, date_str, _ = _slot_date()
    _register_slots_base(
        fake_db,
        [{"start_time": timedelta(hours=9), "end_time": timedelta(hours=10, minutes=30)}],
    )
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result["available_slots"] == ["09:00", "09:30", "10:00"]


def test_get_doctor_available_slots_custom_interval(app, fake_db, monkeypatch):
    _, date_str, _ = _slot_date()
    monkeypatch.setitem(app.config, "APPOINTMENT_SLOT_INTERVAL_MINUTES", 60)
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(12, 0)}])
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result["available_slots"] == ["09:00", "10:00", "11:00"]


def test_get_doctor_available_slots_no_base_periods(app, fake_db):
    _, date_str, _ = _slot_date()
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result == {"available_slots": [], "slot_count": 0}
    assert fake_db.executed("SELECT start_time, end_time FROM appointments") == []


def test_get_doctor_available_slots_removes_booked_slots(app, fake_db):
    _, date_str, _ = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(11, 0)}])
    fake_db.on(
        "SELECT start_time, end_time FROM appointments",
        rows=[{"start_time": timedelta(hours=9, minutes=30), "end_time": time(10, 0)}],
    )
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result["available_slots"] == ["09:00", "10:00", "10:30"]


def test_get_doctor_available_slots_full_day_unavailable_override(app, fake_db):
    _, date_str, _ = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(11, 0)}])
    fake_db.on(
        "FROM doctor_availability_overrides",
        rows=[{"start_time": None, "end_time": None, "is_unavailable": 1}],
    )
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result == {"available_slots": [], "slot_count": 0}
    assert fake_db.executed("FROM doctor_location_daily_caps") == []


def test_get_doctor_available_slots_range_unavailable_override(app, fake_db):
    _, date_str, _ = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(12, 0)}])
    fake_db.on(
        "FROM doctor_availability_overrides",
        rows=[{
            "start_time": timedelta(hours=9, minutes=30),
            "end_time": timedelta(hours=10, minutes=30),
            "is_unavailable": 1,
        }],
    )
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result["available_slots"] == ["09:00", "10:30", "11:00", "11:30"]


def test_get_doctor_available_slots_extra_available_override(app, fake_db):
    _, date_str, _ = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(10, 0)}])
    fake_db.on(
        "FROM doctor_availability_overrides",
        rows=[{
            "start_time": time(11, 0),
            "end_time": time(12, 0),
            "is_unavailable": 0,
        }],
    )
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result["available_slots"] == ["09:00", "09:30", "11:00", "11:30"]


def test_get_doctor_available_slots_daily_cap_reached(app, fake_db):
    _, date_str, db_dow = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(10, 0)}])
    fake_db.on("FROM doctor_location_daily_caps", one={"max_appointments": 2})
    fake_db.on("SELECT COUNT(*) as count FROM appointments", one={"count": 2})
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result == {"available_slots": [], "slot_count": 0}
    assert fake_db.params_for("FROM doctor_location_daily_caps") == [(2, 5, db_dow)]
    assert fake_db.params_for("SELECT COUNT(*) as count FROM appointments") == [(2, 5, date_str)]


def test_get_doctor_available_slots_daily_cap_not_reached(app, fake_db):
    _, date_str, _ = _slot_date()
    _register_slots_base(fake_db, [{"start_time": time(9, 0), "end_time": time(10, 0)}])
    fake_db.on("FROM doctor_location_daily_caps", one={"max_appointments": 2})
    fake_db.on("SELECT COUNT(*) as count FROM appointments", one={"count": 1})
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result["available_slots"] == ["09:00", "09:30"]


def test_get_doctor_available_slots_db_error(app, fake_db):
    _, date_str, _ = _slot_date()
    fake_db.error("FROM doctor_location_availability", mysql.connector.Error("boom"))
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result == {
        "error": "Could not retrieve slots.",
        "available_slots": [],
        "slot_count": 0,
    }
    assert fake_db.connections[0].closed is True


def test_get_doctor_available_slots_connection_none(app, fake_db):
    _, date_str, _ = _slot_date()
    fake_db.available = False
    with app.test_request_context("/"):
        result = appt_mod.get_doctor_available_slots(2, date_str, 5)
    assert result == {
        "error": "Could not retrieve slots.",
        "available_slots": [],
        "slot_count": 0,
    }


def test_get_upcoming_dates_invalid_day_returns_empty(monkeypatch):
    called = []

    def boom(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("should not be called")

    monkeypatch.setattr(appt_mod, "get_doctor_available_slots", boom)
    assert appt_mod.get_upcoming_dates_for_dow(2, -1, 5) == []
    assert appt_mod.get_upcoming_dates_for_dow(2, 7, 5) == []
    assert called == []


def test_get_upcoming_dates_missing_location_returns_empty(monkeypatch):
    monkeypatch.setattr(
        appt_mod,
        "get_doctor_available_slots",
        lambda *a, **k: pytest.fail("should not be called"),
    )
    assert appt_mod.get_upcoming_dates_for_dow(2, 1, None) == []


def test_get_upcoming_dates_builds_weekly_dates_and_status(monkeypatch):
    today = date.today()
    db_dow = 3  # Wednesday
    py_dow = appt_mod.db_dow_to_python_dow(db_dow)
    first = today + timedelta(days=(py_dow - today.weekday() + 7) % 7)
    calls = []

    def fake_slots(doctor_id, date_str, location_id):
        calls.append((doctor_id, date_str, location_id))
        return {"slot_count": 2 if len(calls) == 1 else 0}

    monkeypatch.setattr(appt_mod, "get_doctor_available_slots", fake_slots)
    result = appt_mod.get_upcoming_dates_for_dow(2, db_dow, 5, limit=3)
    expected_dates = [(first + timedelta(weeks=i)).isoformat() for i in range(3)]
    assert [r["date"] for r in result] == expected_dates
    assert [r["has_slots"] for r in result] == [True, False, False]
    assert [r["is_today"] for r in result] == [first == today, False, False]
    assert calls == [(2, d, 5) for d in expected_dates]


def test_get_upcoming_dates_default_limit_is_ten(monkeypatch):
    monkeypatch.setattr(
        appt_mod,
        "get_doctor_available_slots",
        lambda *a, **k: {"slot_count": 0},
    )
    result = appt_mod.get_upcoming_dates_for_dow(2, 1, 5)
    assert len(result) == 10


def _detail_row(**overrides):
    row = {
        "appointment_id": 10,
        "appointment_date": date(2025, 1, 6),
        "start_time": time(14, 30),
        "end_time": time(15, 0),
        "appointment_type_name": "Consultation",
        "status": "scheduled",
        "reason": "Checkup",
        "notes": None,
        "reschedule_count": 0,
        "patient_first_name": "Pat",
        "patient_last_name": "Ient",
        "patient_email": "pat@example.com",
        "patient_phone": "123",
        "doctor_id": 2,
        "doctor_first_name": "Doc",
        "doctor_last_name": "Tor",
        "doctor_profile_photo_db_path": None,
        "specialization_name": "Cardiology",
        "location_name": "Clinic A",
        "location_address": "1 St",
    }
    row.update(overrides)
    return row


def test_get_appointment_details_for_view_patient(app, fake_db):
    fake_db.on("LEFT JOIN appointment_types apt", one=_detail_row())
    with app.test_request_context("/"):
        result = appt_mod.get_appointment_details_for_view(10, 3, "patient")
    assert result["display_date"] == "Monday, January 06, 2025"
    assert result["display_start_time"] == "02:30 PM"
    assert result["display_end_time"] == "03:00 PM"
    assert result["doctor_full_name"] == "Dr. Doc Tor"
    assert result["patient_full_name"] == "Pat Ient"
    assert result["status_badge_class"] == "warning"
    assert result["doctor_profile_photo_display_url"] == "/static/images/profile_pics/default_avatar.png"
    query = fake_db.executed("LEFT JOIN appointment_types apt")[0]
    assert "AND a.patient_id = %s" in query
    assert fake_db.params_for("LEFT JOIN appointment_types apt") == [(10, 3)]


@pytest.mark.parametrize(
    "user_type, user_id, clause, params",
    [
        ("doctor", 2, "AND a.doctor_id = %s", (10, 2)),
        ("admin", 1, "", (10,)),
    ],
)
def test_get_appointment_details_for_view_role_filters(
    app, fake_db, user_type, user_id, clause, params
):
    fake_db.on("LEFT JOIN appointment_types apt", one=_detail_row())
    with app.test_request_context("/"):
        result = appt_mod.get_appointment_details_for_view(10, user_id, user_type)
    assert result["appointment_id"] == 10
    query = fake_db.executed("LEFT JOIN appointment_types apt")[0]
    if clause:
        assert clause in query
    else:
        assert "AND a.patient_id" not in query
        assert "AND a.doctor_id" not in query
    assert fake_db.params_for("LEFT JOIN appointment_types apt") == [params]


def test_get_appointment_details_for_view_unknown_role_skips_query(app, fake_db):
    with app.test_request_context("/"):
        assert appt_mod.get_appointment_details_for_view(10, 4, "nutritionist") is None
    assert fake_db.queries == []


def test_get_appointment_details_for_view_not_found(app, fake_db):
    with app.test_request_context("/"):
        assert appt_mod.get_appointment_details_for_view(999, 3, "patient") is None


def test_get_appointment_details_for_view_existing_photo(app, fake_db, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    photo = tmp_path / "uploads" / "doc.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"x")
    fake_db.on(
        "LEFT JOIN appointment_types apt",
        one=_detail_row(doctor_profile_photo_db_path="uploads/doc.jpg"),
    )
    with app.test_request_context("/"):
        result = appt_mod.get_appointment_details_for_view(10, 1, "admin")
    assert result["doctor_profile_photo_display_url"] == "/static/uploads/doc.jpg"


def test_get_appointment_details_for_view_db_error_returns_none(app, fake_db):
    fake_db.error("LEFT JOIN appointment_types apt", mysql.connector.Error("boom"))
    with app.test_request_context("/"):
        assert appt_mod.get_appointment_details_for_view(10, 1, "admin") is None


@pytest.mark.parametrize(
    "status, expected_category, expected_badge",
    [
        ("scheduled", "upcoming", "warning"),
        ("completed", "past", "success"),
        ("canceled", "past", "danger"),
        ("no-show", "past", "danger"),
        ("rescheduled", "past", "warning"),
    ],
)
def test_get_appointments_for_user_categorizes(app, fake_db, status, expected_category, expected_badge):
    fake_db.on(
        "JOIN users pat_user ON a.patient_id",
        rows=[{
            "appointment_id": 1,
            "appointment_date": _future_date(2),
            "start_time": time(9, 0),
            "status": status,
            "appointment_type_name": "Consult",
            "location_name": "Clinic",
            "doctor_profile_photo_db_path": None,
            "patient_profile_photo_db_path": None,
            "other_party_name": "Dr. Doc Tor",
            "context_info": "Cardiology",
        }],
    )
    with app.test_request_context("/"):
        rows = appt_mod.get_appointments_for_user(3, "patient")
    assert len(rows) == 1
    appt = rows[0]
    assert appt["category"] == expected_category
    assert appt["status_badge_class"] == expected_badge
    assert appt["display_date"] == _future_date(2).strftime("%Y-%m-%d")
    assert appt["display_time"] == "09:00 AM"
    assert appt["appointment_type_display"] == "Consult"
    assert appt["other_party_photo_display_url"] == "/static/images/profile_pics/default_avatar.png"


def test_get_appointments_for_user_today_scheduled_is_upcoming_and_past_is_past(app, fake_db):
    fake_db.on(
        "JOIN users pat_user ON a.patient_id",
        rows=[
            {
                "appointment_id": 1,
                "appointment_date": date.today(),
                "start_time": time(9, 0),
                "status": "scheduled",
                "appointment_type_name": None,
                "location_name": "Clinic",
                "doctor_profile_photo_db_path": None,
                "patient_profile_photo_db_path": None,
                "other_party_name": "Dr. Doc Tor",
                "context_info": "Cardiology",
            },
            {
                "appointment_id": 2,
                "appointment_date": date.today() - timedelta(days=1),
                "start_time": time(9, 0),
                "status": "scheduled",
                "appointment_type_name": "Consult",
                "location_name": "Clinic",
                "doctor_profile_photo_db_path": None,
                "patient_profile_photo_db_path": None,
                "other_party_name": "Dr. Doc Tor",
                "context_info": "Cardiology",
            },
        ],
    )
    with app.test_request_context("/"):
        rows = appt_mod.get_appointments_for_user(3, "patient")
    assert [r["category"] for r in rows] == ["upcoming", "past"]
    assert rows[0]["appointment_type_display"] == "N/A"


@pytest.mark.parametrize(
    "user_type, user_id, expected_params, where_clause",
    [
        ("patient", 3, ("patient", "patient", "patient", 3), "WHERE a.patient_id = %s"),
        ("doctor", 2, ("doctor", "doctor", "doctor", 2), "WHERE a.doctor_id = %s"),
        ("admin", 1, ("admin", "admin", "admin"), ""),
    ],
)
def test_get_appointments_for_user_query_filters(
    app, fake_db, user_type, user_id, expected_params, where_clause
):
    fake_db.on("JOIN users pat_user ON a.patient_id", rows=[])
    with app.test_request_context("/"):
        result = appt_mod.get_appointments_for_user(user_id, user_type)
    assert result == []
    query = fake_db.executed("JOIN users pat_user ON a.patient_id")[0]
    assert "ORDER BY a.appointment_date DESC" in query
    if where_clause:
        assert where_clause in query
    else:
        assert "WHERE a.patient_id" not in query
        assert "WHERE a.doctor_id" not in query
    assert fake_db.params_for("JOIN users pat_user ON a.patient_id") == [expected_params]


def test_get_appointments_for_user_unknown_role_skips_query(app, fake_db):
    with app.test_request_context("/"):
        assert appt_mod.get_appointments_for_user(4, "nutritionist") == []
    assert fake_db.queries == []


def test_get_appointments_for_user_photo_paths(app, fake_db, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    doc_photo = tmp_path / "uploads" / "doc.jpg"
    doc_photo.parent.mkdir(parents=True)
    doc_photo.write_bytes(b"x")
    fake_db.on(
        "JOIN users pat_user ON a.patient_id",
        rows=[{
            "appointment_id": 1,
            "appointment_date": _future_date(1),
            "start_time": time(9, 0),
            "status": "scheduled",
            "appointment_type_name": "Consult",
            "location_name": "Clinic",
            "doctor_profile_photo_db_path": "uploads/doc.jpg",
            "patient_profile_photo_db_path": "uploads/missing.jpg",
            "other_party_name": "Dr. Doc Tor",
            "context_info": "Cardiology",
        }],
    )
    with app.test_request_context("/"):
        patient_rows = appt_mod.get_appointments_for_user(3, "patient")
        patient_url = patient_rows[0]["other_party_photo_display_url"]
        doctor_rows = appt_mod.get_appointments_for_user(2, "doctor")
        doctor_url = doctor_rows[0]["other_party_photo_display_url"]
        admin_rows = appt_mod.get_appointments_for_user(1, "admin")
        admin_url = admin_rows[0]["other_party_photo_display_url"]
    assert patient_url == "/static/uploads/doc.jpg"
    assert doctor_url == "/static/images/profile_pics/default_avatar.png"
    assert admin_url == "/static/images/profile_pics/default_avatar.png"


def test_get_appointments_for_user_db_error_returns_empty(app, fake_db):
    fake_db.error("JOIN users pat_user ON a.patient_id", mysql.connector.Error("boom"))
    with app.test_request_context("/"):
        assert appt_mod.get_appointments_for_user(3, "patient") == []


# ---------------------------------------------------------------------------
# appointments.py routes
# ---------------------------------------------------------------------------

APPOINTMENT_PROTECTED_ROUTES = [
    ("GET", "/appointments/schedule/with/2"),
    ("GET", "/appointments/dates-for-day/2/1?location_id=5"),
    ("GET", "/appointments/availability/2/2030-01-01?location_id=5"),
    ("POST", "/appointments/schedule/confirm/2"),
    ("GET", "/appointments/my-appointments"),
    ("GET", "/appointments/10"),
    ("POST", "/appointments/10/cancel"),
    ("GET", "/appointments/10/reschedule/start"),
    ("POST", "/appointments/missed-appointment-followup/10"),
]


@pytest.mark.parametrize(("method", "url"), APPOINTMENT_PROTECTED_ROUTES)
def test_appointment_routes_require_login(client, method, url):
    response = client.open(url, method=method)
    assert response.status_code == 302
    assert "/login" in _location(response)


def _register_schedule_page_rules(fake_db, doctor_row=None, locations=None, types=None):
    if doctor_row is not None:
        fake_db.on("JOIN doctors doc", one=doctor_row)
    if locations is not None:
        fake_db.on("FROM doctor_locations dl", rows=locations)
    if types is not None:
        fake_db.on("FROM appointment_types", rows=types)


@pytest.mark.parametrize("role", ["admin", "doctor", "nutritionist"])
def test_schedule_with_doc_non_patient_denied(client, login_as, flashes, fake_db, role):
    login_as(role)
    response = client.get("/appointments/schedule/with/2")
    assert response.status_code == 302
    assert _location(response) == "http://localhost/doctors/list"
    assert ("danger", "Only patients can schedule appointments.") in flashes()
    assert fake_db.queries == []


def test_schedule_with_doc_doctor_not_found(client, login_as, flashes, fake_db):
    login_as("patient")
    response = client.get("/appointments/schedule/with/2")
    assert response.status_code == 302
    assert _location(response) == "http://localhost/doctors/list"
    assert ("danger", "Doctor not found.") in flashes()


def test_schedule_with_doc_renders_scheduling_form(client, login_as, fake_db, render_template_mock):
    login_as("patient")
    doctor_row = _doctor_row()
    locations = [
        {"doctor_location_id": 5, "location_name": "Clinic A", "address": "1 St", "working_days_db_str": "0,2"},
        {"doctor_location_id": 6, "location_name": "Clinic B", "address": "2 St", "working_days_db_str": "1"},
    ]
    types = [
        {"type_id": 1, "type_name": "Consultation", "default_duration_minutes": 30},
    ]
    _register_schedule_page_rules(fake_db, doctor_row=doctor_row, locations=locations, types=types)
    response = client.get("/appointments/schedule/with/2")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    render_template_mock.assert_called_once()
    args, kwargs = render_template_mock.call_args
    assert args[0] == "Website/Appointments/appointment_form.html"
    assert kwargs["doctor"]["user_id"] == 2
    assert kwargs["doctor"]["profile_photo_display_url"] == "/static/images/profile_pics/default_avatar.png"
    assert kwargs["scheduling_info"] == {
        "locations": [
            {"location_id": 5, "name": "Clinic A", "address": "1 St", "working_days_db": [0, 2]},
            {"location_id": 6, "name": "Clinic B", "address": "2 St", "working_days_db": [1]},
        ],
        "all_unique_working_days_db": [0, 1, 2],
    }
    assert kwargs["display_days_map"] == {"0": "Sunday", "1": "Monday", "2": "Tuesday"}
    assert kwargs["appointment_types"] == types
    assert kwargs["today_date_iso"] == date.today().isoformat()
    assert kwargs["is_reschedule"] is False
    assert kwargs["original_appointment_id"] is None
    assert kwargs["page_title"] == "Schedule Appointment"
    assert kwargs["form_data_initial"] == {
        "location_id": None,
        "day_of_week_db": None,
        "appointment_date": None,
        "appointment_time": None,
        "appointment_type_id": None,
        "patient_phone": "1234567890",
        "reason": "",
        "errors": [],
    }


def test_schedule_with_doc_reschedule_query_prefill(client, login_as, fake_db, render_template_mock):
    login_as("patient")
    _register_schedule_page_rules(
        fake_db,
        doctor_row=_doctor_row(),
        locations=[{"doctor_location_id": 5, "location_name": "Clinic A", "address": "1 St", "working_days_db_str": "2"}],
        types=[{"type_id": 1, "type_name": "Consultation", "default_duration_minutes": 30}],
    )
    response = client.get(
        "/appointments/schedule/with/2"
        "?original_appointment_id=7&location_id=5&day_db=2&date=2030-01-01"
        "&time=10:00&appointment_type_id=1&phone=555&reason=Pain&errors=one&errors=two"
    )
    assert response.status_code == 200
    _, kwargs = render_template_mock.call_args
    assert kwargs["is_reschedule"] is True
    assert kwargs["original_appointment_id"] == 7
    assert kwargs["page_title"] == "Reschedule Appointment"
    assert kwargs["form_data_initial"] == {
        "location_id": "5",
        "day_of_week_db": "2",
        "appointment_date": "2030-01-01",
        "appointment_time": "10:00",
        "appointment_type_id": "1",
        "patient_phone": "555",
        "reason": "Pain",
        "errors": ["one", "two"],
    }


def test_get_dates_for_day_requires_location(client, login_as, fake_db):
    login_as("patient")
    response = client.get("/appointments/dates-for-day/2/1")
    assert response.status_code == 400
    assert response.get_json() == {"error": "Location ID is required to fetch dates."}
    assert fake_db.queries == []


def test_get_dates_for_day_invalid_day(client, login_as, fake_db):
    login_as("patient")
    response = client.get("/appointments/dates-for-day/2/7?location_id=5")
    assert response.status_code == 404
    assert response.get_json() == {"error": "Invalid day specified."}
    assert fake_db.queries == []


def test_get_dates_for_day_no_dates_found(client, login_as, fake_db, monkeypatch):
    login_as("patient")
    calls = []

    def fake_upcoming(doctor_id, db_day, location_id, limit=10):
        calls.append((doctor_id, db_day, location_id, limit))
        return []

    monkeypatch.setattr(appt_mod, "get_upcoming_dates_for_dow", fake_upcoming)
    response = client.get("/appointments/dates-for-day/2/1?location_id=5")
    assert response.status_code == 404
    assert response.get_json() == {"error": "No upcoming dates found for this selection."}
    assert calls == [(2, 1, 5, 12)]


def test_get_dates_for_day_success(client, login_as, fake_db, monkeypatch):
    login_as("patient")
    dates = [{"date": "2030-01-01", "has_slots": True, "is_today": False}]
    calls = []

    def fake_upcoming(doctor_id, db_day, location_id, limit=10):
        calls.append((doctor_id, db_day, location_id, limit))
        return dates

    monkeypatch.setattr(appt_mod, "get_upcoming_dates_for_dow", fake_upcoming)
    response = client.get("/appointments/dates-for-day/2/1?location_id=5")
    assert response.status_code == 200
    assert response.get_json() == {"available_dates_with_status": dates}
    assert calls == [(2, 1, 5, 12)]


def test_get_availability_requires_location(client, login_as, fake_db):
    login_as("patient")
    response = client.get("/appointments/availability/2/2030-01-01")
    assert response.status_code == 400
    assert response.get_json() == {
        "error": "Location ID is required.",
        "available_slots": [],
        "slot_count": 0,
    }
    assert fake_db.queries == []


def test_get_availability_invalid_date(client, login_as, fake_db):
    login_as("patient")
    response = client.get("/appointments/availability/2/not-a-date?location_id=5")
    assert response.status_code == 400
    assert response.get_json() == {
        "error": "Invalid date format.",
        "available_slots": [],
        "slot_count": 0,
    }
    assert fake_db.queries == []


def test_get_availability_success(client, login_as, fake_db, monkeypatch):
    login_as("patient")
    calls = []

    def fake_available(doctor_id, date_str, location_id):
        calls.append((doctor_id, date_str, location_id))
        return {"available_slots": ["09:00"], "slot_count": 1}

    monkeypatch.setattr(appt_mod, "get_doctor_available_slots", fake_available)
    response = client.get("/appointments/availability/2/2030-01-01?location_id=5")
    assert response.status_code == 200
    assert response.get_json() == {"available_slots": ["09:00"], "slot_count": 1}
    assert calls == [(2, "2030-01-01", 5)]


def test_get_availability_past_date_passthrough(client, login_as, fake_db):
    login_as("patient")
    past = (date.today() - timedelta(days=1)).isoformat()
    response = client.get(f"/appointments/availability/2/{past}?location_id=5")
    assert response.status_code == 200
    assert response.get_json() == {
        "error": "Cannot fetch availability for past dates.",
        "available_slots": [],
        "slot_count": 0,
    }
    assert fake_db.queries == []


@pytest.mark.parametrize("role", ["admin", "doctor", "nutritionist"])
def test_schedule_confirm_non_patient_denied(client, login_as, flashes, fake_db, role):
    login_as(role)
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _location(response) == "http://localhost/doctors/list"
    assert ("danger", "Only patients can schedule appointments.") in flashes()
    assert fake_db.queries == []


def test_schedule_confirm_validation_missing_fields(client, login_as, flashes, fake_db):
    login_as("patient")
    response = client.post("/appointments/schedule/confirm/2", data={})
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    query = _redirect_query(response)
    assert query["errors"] == [
        "Location is required.",
        "Appointment type is required.",
        "Appointment date is required.",
        "Appointment time is required.",
        "Phone number is required.",
    ]
    messages = flashes()
    for message in query["errors"]:
        assert ("danger", message) in messages
    assert fake_db.queries == []


def test_schedule_confirm_validation_invalid_formats(client, login_as, flashes, fake_db):
    login_as("patient")
    form = _valid_booking_form(
        location_id="abc",
        appointment_type_id="xyz",
        appointment_date="2025-13-99",
        appointment_time="25:99",
        patient_phone="   ",
    )
    response = client.post("/appointments/schedule/confirm/2", data=form)
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    expected = [
        "Invalid location selected.",
        "Location is required.",
        "Invalid appointment type selected.",
        "Appointment type is required.",
        "Invalid date format for appointment.",
        "Invalid time format for appointment.",
        "Phone number is required.",
    ]
    assert _redirect_query(response)["errors"] == expected
    messages = flashes()
    for message in expected:
        assert ("danger", message) in messages
    assert fake_db.queries == []


def test_schedule_confirm_validation_past_date(client, login_as, flashes, fake_db):
    login_as("patient")
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    response = client.post(
        "/appointments/schedule/confirm/2",
        data=_valid_booking_form(appointment_date=yesterday),
    )
    assert response.status_code == 302
    assert _redirect_query(response)["errors"] == ["Cannot schedule appointments in the past."]
    assert ("danger", "Cannot schedule appointments in the past.") in flashes()
    assert fake_db.queries == []


def test_schedule_confirm_validation_preserves_reschedule_id(client, login_as, flashes, fake_db):
    login_as("patient")
    response = client.post(
        "/appointments/schedule/confirm/2",
        data={"original_appointment_id": "9"},
    )
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    query = _redirect_query(response)
    assert query["original_appointment_id"] == ["9"]
    assert "Original appointment ID" not in str(flashes())  # no informational flash


def test_schedule_confirm_invalid_original_appointment_id_ignored(client, login_as, fake_db, flashes):
    login_as("patient")
    response = client.post(
        "/appointments/schedule/confirm/2",
        data={"original_appointment_id": "not-an-int", "appointment_date": "bad"},
    )
    assert response.status_code == 302
    query = _redirect_query(response)
    assert "original_appointment_id" not in query
    assert "Invalid date format for appointment." in query["errors"]


def test_schedule_confirm_success(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.on("INSERT INTO appointments", lastrowid=42)
    form = _valid_booking_form()
    response = client.post("/appointments/schedule/confirm/2", data=form)
    assert response.status_code == 302
    assert _location(response) == "/appointments/42"
    assert ("success", "Appointment scheduled successfully!") in flashes()
    target_date = date.fromisoformat(form["appointment_date"])
    insert_params = fake_db.params_for("INSERT INTO appointments")
    assert insert_params == [(
        3,
        2,
        target_date,
        time(10, 0),
        time(10, 30),
        1,
        "Checkup",
        5,
        3,
        3,
        0,
    )]
    assert fake_db.executed("UPDATE users") == []
    assert fake_db.connections[0].commits == 1
    assert fake_db.params_for("SELECT default_duration_minutes FROM appointment_types") == [(1,)]
    assert fake_db.params_for("SELECT appointment_id FROM appointments") == [
        (2, 5, target_date, time(10, 30), time(10, 0))
    ]


def test_schedule_confirm_updates_phone_when_changed(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.on("INSERT INTO appointments", lastrowid=43)
    response = client.post(
        "/appointments/schedule/confirm/2",
        data=_valid_booking_form(patient_phone="999888777"),
    )
    assert response.status_code == 302
    assert _location(response) == "/appointments/43"
    assert fake_db.params_for("UPDATE users SET phone") == [("999888777", 3)]
    assert fake_db.connections[0].commits == 1


def test_schedule_confirm_reschedule_success_message(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.on("INSERT INTO appointments", lastrowid=42)
    response = client.post(
        "/appointments/schedule/confirm/2",
        data=_valid_booking_form(original_appointment_id="7"),
    )
    assert response.status_code == 302
    assert _location(response) == "/appointments/42"
    assert ("success", "Appointment successfully rescheduled! New Appointment ID: 42.") in flashes()


def test_schedule_confirm_invalid_appointment_type(client, login_as, flashes, fake_db):
    login_as("patient")
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    query = _redirect_query(response)
    assert query["appointment_type_id"] == ["1"]
    assert query["location_id"] == ["5"]
    assert ("danger", "Selected appointment type is invalid or inactive.") in flashes()
    assert fake_db.executed("INSERT INTO appointments") == []


def test_schedule_confirm_clash(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.on("SELECT appointment_id FROM appointments", one={"appointment_id": 1})
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    assert (
        "warning",
        "The selected time slot is no longer available. Please choose a different time.",
    ) in flashes()
    assert fake_db.executed("INSERT INTO appointments") == []


def test_schedule_confirm_daily_cap_reached(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.on("FROM doctor_location_daily_caps", one={"max_appointments": 2})
    fake_db.on("SELECT COUNT(*) as count FROM appointments", one={"count": 2})
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    assert (
        "warning",
        "The doctor's daily appointment cap for this location/day has been reached.",
    ) in flashes()
    assert fake_db.executed("INSERT INTO appointments") == []


def test_schedule_confirm_daily_cap_not_reached_inserts(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.on("FROM doctor_location_daily_caps", one={"max_appointments": 2})
    fake_db.on("SELECT COUNT(*) as count FROM appointments", one={"count": 1})
    fake_db.on("INSERT INTO appointments", lastrowid=44)
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _location(response) == "/appointments/44"
    assert fake_db.connections[0].commits == 1


def test_schedule_confirm_mysql_error_rolls_back(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.error("INSERT INTO appointments", mysql.connector.Error("boom"))
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    assert ("danger", "A database error occurred: boom. Please try again.") in flashes()
    conn = fake_db.connections[0]
    assert conn.rollbacks == 1
    assert conn.commits == 0


def test_schedule_confirm_unexpected_error_rolls_back(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("SELECT default_duration_minutes FROM appointment_types", one={"default_duration_minutes": 30})
    fake_db.error("INSERT INTO appointments", RuntimeError("kaboom"))
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    assert ("danger", "An unexpected error occurred. Please try again.") in flashes()
    conn = fake_db.connections[0]
    assert conn.rollbacks == 1
    assert conn.commits == 0


def test_schedule_confirm_connection_none_is_unexpected_error(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.available = False
    response = client.post("/appointments/schedule/confirm/2", data=_valid_booking_form())
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    assert ("danger", "An unexpected error occurred. Please try again.") in flashes()


def test_schedule_confirm_reschedule_invalid_type_redirects(
    client, login_as, fake_db, flashes
):
    login_as("patient")
    response = client.post(
        "/appointments/schedule/confirm/2",
        data=_valid_booking_form(original_appointment_id="7"),
    )
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    assert _redirect_query(response)["original_appointment_id"] == ["7"]
    assert ("danger", "Selected appointment type is invalid or inactive.") in flashes()
    conn = fake_db.connections[0]
    assert conn.rollbacks == 0
    assert conn.commits == 0


@pytest.mark.parametrize(
    ("role", "expected_uid", "expected_utype"),
    [("patient", 3, "patient"), ("doctor", 2, "doctor"), ("admin", 1, "admin")],
)
def test_view_my_appointments_splits_categories(
    client, login_as, render_template_mock, monkeypatch, role, expected_uid, expected_utype
):
    login_as(role)
    calls = []
    rows = [
        {"appointment_id": 1, "category": "upcoming"},
        {"appointment_id": 2, "category": "past"},
        {"appointment_id": 3, "category": "upcoming"},
    ]

    def fake_get(uid, utype):
        calls.append((uid, utype))
        return rows

    monkeypatch.setattr(appt_mod, "get_appointments_for_user", fake_get)
    response = client.get("/appointments/my-appointments")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "Website/Appointments/my_appointments.html"
    assert kwargs["upcoming_appointments"] == [rows[0], rows[2]]
    assert kwargs["past_appointments"] == [rows[1]]
    assert kwargs["user_type"] == expected_utype
    assert calls == [(expected_uid, expected_utype)]


def test_view_appointment_detail_not_found(client, login_as, flashes, monkeypatch):
    login_as("patient")
    calls = []

    def fake_get(appointment_id, user_id, user_type):
        calls.append((appointment_id, user_id, user_type))
        return None

    monkeypatch.setattr(appt_mod, "get_appointment_details_for_view", fake_get)
    response = client.get("/appointments/10")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/my-appointments"
    assert (
        "danger",
        "Appointment not found or you do not have permission to view it.",
    ) in flashes()
    assert calls == [(10, 3, "patient")]


def test_view_appointment_detail_renders(client, login_as, render_template_mock, monkeypatch):
    login_as("patient")
    appointment = {"appointment_id": 10, "display_date": "Monday"}
    monkeypatch.setattr(
        appt_mod,
        "get_appointment_details_for_view",
        lambda appointment_id, user_id, user_type: appointment,
    )
    response = client.get("/appointments/10")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "Website/Appointments/appointment_detail.html"
    assert kwargs["appointment"] is appointment


def test_cancel_appointment_not_found(client, login_as, flashes, fake_db):
    login_as("patient")
    response = client.post("/appointments/10/cancel")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/my-appointments"
    assert ("danger", "Appointment not found.") in flashes()


@pytest.mark.parametrize("role", ["patient", "doctor", "admin"])
def test_cancel_appointment_permission_denied(client, login_as, flashes, fake_db, role):
    user = login_as(role)
    other_patient_id = 3 if role == "patient" else user.id
    if role == "patient":
        other_patient_id = 99
    fake_db.on(
        "SELECT appointment_id, patient_id, doctor_id",
        one={"appointment_id": 10, "patient_id": other_patient_id, "doctor_id": 2, "status": "scheduled"},
    )
    response = client.post("/appointments/10/cancel")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/10"
    assert ("danger", "You do not have permission to cancel this appointment.") in flashes()
    assert fake_db.executed("UPDATE appointments") == []


@pytest.mark.parametrize("status", ["completed", "canceled", "no-show", "rescheduled"])
def test_cancel_appointment_non_cancelable_status(client, login_as, flashes, fake_db, status):
    login_as("patient")
    fake_db.on(
        "SELECT appointment_id, patient_id, doctor_id",
        one={"appointment_id": 10, "patient_id": 3, "doctor_id": 2, "status": status},
    )
    response = client.post("/appointments/10/cancel")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/10"
    assert ("warning", f"This appointment cannot be canceled (Status: {status}).") in flashes()
    assert fake_db.executed("UPDATE appointments") == []


@pytest.mark.parametrize("status", ["scheduled", "confirmed"])
def test_cancel_appointment_success(client, login_as, flashes, fake_db, status):
    login_as("patient")
    fake_db.on(
        "SELECT appointment_id, patient_id, doctor_id",
        one={"appointment_id": 10, "patient_id": 3, "doctor_id": 2, "status": status},
    )
    response = client.post("/appointments/10/cancel")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/my-appointments"
    assert ("success", "Appointment canceled successfully.") in flashes()
    assert fake_db.params_for("UPDATE appointments SET status = 'canceled'") == [(3, 10)]
    assert fake_db.connections[0].commits == 1


def test_cancel_appointment_db_error_rolls_back(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on(
        "SELECT appointment_id, patient_id, doctor_id",
        one={"appointment_id": 10, "patient_id": 3, "doctor_id": 2, "status": "scheduled"},
    )
    fake_db.error("UPDATE appointments SET status = 'canceled'", mysql.connector.Error("boom"))
    response = client.post("/appointments/10/cancel")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/my-appointments"
    assert ("danger", "Database error: boom") in flashes()
    conn = fake_db.connections[0]
    assert conn.rollbacks == 1
    assert conn.commits == 0


def _reschedule_original_row(**overrides):
    row = {
        "appointment_id": 10,
        "patient_id": 3,
        "doctor_id": 2,
        "status": "scheduled",
        "doctor_location_id": 5,
        "appointment_type_id": 1,
        "reason": "Checkup",
    }
    row.update(overrides)
    return row


def test_reschedule_start_not_found(client, login_as, flashes, fake_db):
    login_as("patient")
    response = client.get("/appointments/10/reschedule/start")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/my-appointments"
    assert ("danger", "Appointment not found.") in flashes()


@pytest.mark.parametrize(
    ("role", "row_overrides"),
    [
        ("patient", {"patient_id": 99}),
        ("doctor", {"patient_id": 2}),
        ("admin", {"patient_id": 1}),
    ],
)
def test_reschedule_start_permission_denied(
    client, login_as, flashes, fake_db, role, row_overrides
):
    login_as(role)
    fake_db.on("FROM appointments a", one=_reschedule_original_row(**row_overrides))
    response = client.get("/appointments/10/reschedule/start")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/10"
    assert ("danger", "You do not have permission to reschedule this appointment.") in flashes()
    assert fake_db.executed("UPDATE appointments") == []


@pytest.mark.parametrize("status", ["completed", "canceled", "no-show", "rescheduled"])
def test_reschedule_start_non_reschedulable_status(client, login_as, flashes, fake_db, status):
    login_as("patient")
    fake_db.on("FROM appointments a", one=_reschedule_original_row(status=status))
    response = client.get("/appointments/10/reschedule/start")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/10"
    assert ("warning", f"This appointment cannot be rescheduled (Status: {status}).") in flashes()
    assert fake_db.executed("UPDATE appointments") == []


def test_reschedule_start_success_redirects_to_scheduling(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("FROM appointments a", one=_reschedule_original_row())
    response = client.get("/appointments/10/reschedule/start")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/schedule/with/2"
    query = _redirect_query(response)
    assert query == {
        "original_appointment_id": ["10"],
        "location_id": ["5"],
        "appointment_type_id": ["1"],
        "reason": ["Checkup"],
        "phone": ["1234567890"],
    }
    assert (
        "info",
        "Original appointment marked for reschedule. Please book a new appointment time.",
    ) in flashes()
    assert fake_db.params_for("UPDATE appointments SET status = 'rescheduled'") == [(3, 10)]
    assert fake_db.connections[0].commits == 1


def test_reschedule_start_mysql_error_rolls_back(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("FROM appointments a", one=_reschedule_original_row())
    fake_db.error("UPDATE appointments SET status = 'rescheduled'", mysql.connector.Error("boom"))
    response = client.get("/appointments/10/reschedule/start")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/10"
    assert ("danger", "Database error: boom") in flashes()
    conn = fake_db.connections[0]
    assert conn.rollbacks == 1
    assert conn.commits == 0


def test_reschedule_start_unexpected_error_rolls_back(client, login_as, flashes, fake_db):
    login_as("patient")
    fake_db.on("FROM appointments a", one=_reschedule_original_row())
    fake_db.error("UPDATE appointments SET status = 'rescheduled'", RuntimeError("kaboom"))
    response = client.get("/appointments/10/reschedule/start")
    assert response.status_code == 302
    assert _redirect_path(response) == "/appointments/10"
    assert ("danger", "An unexpected error occurred.") in flashes()
    conn = fake_db.connections[0]
    assert conn.rollbacks == 1
    assert conn.commits == 0


@pytest.mark.parametrize("role", ["patient", "nutritionist"])
def test_flag_for_followup_unauthorized(client, login_as, fake_db, role):
    login_as(role)
    response = client.post("/appointments/missed-appointment-followup/10")
    assert response.status_code == 403
    assert response.get_json() == {"error": "Unauthorized"}
    assert fake_db.queries == []


@pytest.mark.parametrize("role", ["admin", "doctor"])
def test_flag_for_followup_not_eligible(client, login_as, fake_db, role):
    login_as(role)
    fake_db.on("SELECT status FROM appointments", one={"status": "scheduled"})
    response = client.post("/appointments/missed-appointment-followup/10")
    assert response.status_code == 400
    assert response.get_json() == {"error": "Appointment not eligible"}
    assert fake_db.executed("INSERT INTO appointment_followups") == []


def test_flag_for_followup_missing_appointment(client, login_as, fake_db):
    login_as("admin")
    response = client.post("/appointments/missed-appointment-followup/10")
    assert response.status_code == 400
    assert response.get_json() == {"error": "Appointment not eligible"}


@pytest.mark.parametrize("role", ["admin", "doctor"])
@pytest.mark.parametrize("status", ["no-show", "canceled"])
def test_flag_for_followup_success(client, login_as, fake_db, role, status):
    user = login_as(role)
    fake_db.on("SELECT status FROM appointments", one={"status": status})
    response = client.post(
        "/appointments/missed-appointment-followup/10",
        data={"notes": "Call patient"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"success": "Appointment flagged for follow-up"}
    assert fake_db.params_for("INSERT INTO appointment_followups") == [(10, "Call patient", user.id)]
    assert fake_db.connections[0].commits == 1


def test_flag_for_followup_default_notes(client, login_as, fake_db):
    login_as("admin")
    fake_db.on("SELECT status FROM appointments", one={"status": "no-show"})
    response = client.post("/appointments/missed-appointment-followup/10")
    assert response.status_code == 200
    assert fake_db.params_for("INSERT INTO appointment_followups") == [
        (10, "Needs follow-up for missed/canceled appointment.", 1)
    ]


def test_flag_for_followup_db_error_rolls_back(client, login_as, fake_db):
    login_as("admin")
    fake_db.on("SELECT status FROM appointments", one={"status": "no-show"})
    fake_db.error("INSERT INTO appointment_followups", mysql.connector.Error("boom"))
    response = client.post("/appointments/missed-appointment-followup/10")
    assert response.status_code == 500
    assert response.get_json() == {"error": "boom"}
    conn = fake_db.connections[0]
    assert conn.rollbacks == 1
    assert conn.commits == 0


# ---------------------------------------------------------------------------
# nutrition.py helper functions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        (None, ""),
        ("", ""),
        ("Low Fat & Sugar Free", "low-fat-and-sugar-free"),
        ("  Heart-Healthy  Diet!! ", "heart-healthy-diet"),
        ("High-Protein", "high-protein"),
        ("Diabetic Friendly 101", "diabetic-friendly-101"),
        ("Café Plan", "café-plan"),
    ],
)
def test_make_url_safe_name_nutrition(name, expected):
    assert nutr_mod.make_url_safe_name_nutrition(name) == expected


def _specialist_row(**overrides):
    row = {
        "user_id": 7,
        "first_name": "Nutri",
        "last_name": "Tion",
        "profile_photo_url": None,
        "specialization_name": "Clinical Nutrition",
        "biography": None,
    }
    row.update(overrides)
    return row


def test_get_nutrition_specialists_connection_none(fake_db):
    fake_db.available = False
    assert nutr_mod.get_nutrition_specialists() == []
    assert fake_db.queries == []


def test_get_nutrition_specialists_maps_photos_and_bios(fake_db, app, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    photo = tmp_path / "uploads" / "profiles" / "doc2.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"x")
    long_bio = "b" * 150
    exact_bio = "c" * 100
    rows = [
        _specialist_row(user_id=7, profile_photo_url=None, biography=None),
        _specialist_row(
            user_id=8,
            profile_photo_url="uploads/profiles/doc2.jpg",
            biography=long_bio,
        ),
        _specialist_row(
            user_id=9,
            profile_photo_url="uploads/profiles/missing.jpg",
            biography="short",
        ),
        _specialist_row(
            user_id=10,
            profile_photo_url=None,
            biography=exact_bio,
        ),
    ]
    fake_db.on("FROM users u", rows=rows)
    with app.test_request_context("/"):
        result = nutr_mod.get_nutrition_specialists()
    assert [r["user_id"] for r in result] == [7, 8, 9, 10]
    assert result[0]["profile_picture_url"] == "/static/images/profile_pics/default_avatar.png"
    assert result[0]["short_bio"] is None
    assert result[1]["profile_picture_url"] == "/static/uploads/profiles/doc2.jpg"
    assert result[1]["short_bio"] == "b" * 100 + "..."
    assert result[2]["profile_picture_url"] == "/static/images/profile_pics/default_avatar.png"
    assert result[2]["short_bio"] == "short"
    assert result[3]["short_bio"] == exact_bio
    queries = fake_db.executed("FROM users u")
    assert len(queries) == 1
    assert "d.department_id = %s" in queries[0]
    assert "LIMIT 4" in queries[0]
    assert fake_db.params_for("FROM users u") == [(21,)]
    assert fake_db.connections[0].closed is True


def test_get_nutrition_specialists_without_static_folder_uses_db_path(
    fake_db, app, monkeypatch
):
    monkeypatch.setattr(app, "static_folder", None)
    fake_db.on(
        "FROM users u",
        rows=[_specialist_row(profile_photo_url="uploads/profiles/doc.jpg")],
    )
    with app.test_request_context("/"):
        result = nutr_mod.get_nutrition_specialists()
    assert result[0]["profile_picture_url"] == "/static/uploads/profiles/doc.jpg"


def test_get_nutrition_specialists_db_error_returns_empty(fake_db):
    fake_db.error("FROM users u", mysql.connector.Error("boom"))
    assert nutr_mod.get_nutrition_specialists() == []
    assert fake_db.connections[0].closed is True


# ---------------------------------------------------------------------------
# nutrition.py routes
# ---------------------------------------------------------------------------


def test_nutrition_landing_page(client, monkeypatch, render_template_mock):
    specialists = [{"user_id": 7, "first_name": "Nutri"}]
    monkeypatch.setattr(nutr_mod, "get_nutrition_specialists", lambda: specialists)
    response = client.get("/nutrition/")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "nutrition_landing.html"
    assert kwargs["specialists"] == specialists


def test_list_diet_plans_success(client, fake_db, monkeypatch, render_template_mock):
    plans = [
        {"plan_id": 1, "plan_name": "Plan A", "description": "Desc", "plan_type": "standard",
         "calories": 1800, "protein_grams": 90, "carbs_grams": 200, "fat_grams": 60,
         "fiber_grams": 25, "sodium_mg": 1500, "target_conditions": "none"},
        {"plan_id": 2, "plan_name": "Plan B", "description": "Desc B", "plan_type": "medical",
         "calories": 1600, "protein_grams": 80, "carbs_grams": 180, "fat_grams": 50,
         "fiber_grams": 20, "sodium_mg": 1200, "target_conditions": "diabetes"},
    ]
    fake_db.on("FROM diet_plans", rows=[dict(p) for p in plans])
    specialists = [{"user_id": 7}]
    monkeypatch.setattr(nutr_mod, "get_nutrition_specialists", lambda: specialists)
    response = client.get("/nutrition/diet-plans")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "list_diet_plans.html"
    assert kwargs["specialists"] == specialists
    rendered_plans = kwargs["plans"]
    assert [p["plan_id"] for p in rendered_plans] == [1, 2]
    assert rendered_plans[0]["details_url"] == "/nutrition/diet-plan/1"
    assert rendered_plans[1]["details_url"] == "/nutrition/diet-plan/2"
    queries = fake_db.executed("FROM diet_plans")
    assert len(queries) == 1
    assert "is_public = 1" in queries[0]
    assert fake_db.params_for("FROM diet_plans") == [None]


def test_list_diet_plans_db_connection_failure_renders_empty(
    client, fake_db, monkeypatch, render_template_mock
):
    fake_db.available = False
    monkeypatch.setattr(
        nutr_mod,
        "get_nutrition_specialists",
        lambda: pytest.fail("should not be called when plan query raises first"),
    )
    response = client.get("/nutrition/diet-plans")
    assert response.status_code == 200
    args, kwargs = render_template_mock.call_args
    assert args[0] == "list_diet_plans.html"
    assert kwargs["plans"] == []
    assert kwargs["specialists"] == []
    assert fake_db.queries == []


def test_list_diet_plans_db_error_renders_empty(client, fake_db, render_template_mock):
    fake_db.error("FROM diet_plans", mysql.connector.Error("boom"))
    response = client.get("/nutrition/diet-plans")
    assert response.status_code == 200
    _, kwargs = render_template_mock.call_args
    assert kwargs["plans"] == []
    assert kwargs["specialists"] == []


def _plan_row(**overrides):
    row = {
        "plan_id": 1,
        "plan_name": "Diabetic Plan",
        "description": "A plan",
        "plan_type": "medical",
        "calories": 1800,
        "protein_grams": 90,
        "carbs_grams": 200,
        "fat_grams": 60,
        "fiber_grams": 25,
        "sodium_mg": 1500,
        "target_conditions": "diabetes",
        "creator_username": "nutritionist1",
    }
    row.update(overrides)
    return row


def test_plan_details_success_with_meal_time_conversions(
    client, fake_db, monkeypatch, render_template_mock
):
    fake_db.on("FROM diet_plans dp", one=_plan_row())
    meals = [
        {"meal_id": 101, "meal_name": "Breakfast", "meal_type": "breakfast",
         "description": "Oats", "calories": 400, "protein_grams": 20, "carbs_grams": 50,
         "fat_grams": 10, "fiber_grams": 5, "sodium_mg": 100,
         "time_of_day": timedelta(hours=8, minutes=30)},
        {"meal_id": 102, "meal_name": "Lunch", "meal_type": "lunch",
         "description": "Salad", "calories": 500, "protein_grams": 25, "carbs_grams": 60,
         "fat_grams": 15, "fiber_grams": 8, "sodium_mg": 200,
         "time_of_day": time(12, 15)},
        {"meal_id": 103, "meal_name": "Snack", "meal_type": "snack",
         "description": "Fruit", "calories": 100, "protein_grams": 2, "carbs_grams": 20,
         "fat_grams": 0, "fiber_grams": 3, "sodium_mg": 5,
         "time_of_day": None},
        {"meal_id": 104, "meal_name": "Other", "meal_type": "other",
         "description": "Misc", "calories": 50, "protein_grams": 1, "carbs_grams": 5,
         "fat_grams": 1, "fiber_grams": 0, "sodium_mg": 1,
         "time_of_day": "08:00"},
    ]
    fake_db.on("FROM diet_plan_meals", rows=meals)
    food_items = {
        101: [{"item_id": 1, "food_name": "Oats", "serving_size": "50g", "calories": 200}],
        102: [{"item_id": 2, "food_name": "Salad", "serving_size": "1 bowl", "calories": 300}],
        103: [],
        104: [],
    }
    for meal_id, items in food_items.items():
        fake_db.on(
            lambda sql, params, mid=meal_id: (
                "FROM diet_plan_food_items" in sql and params == (mid,)
            ),
            rows=items,
        )
    specialists = [{"user_id": 7}]
    monkeypatch.setattr(nutr_mod, "get_nutrition_specialists", lambda: specialists)
    response = client.get("/nutrition/diet-plan/1")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "plan_details.html"
    assert kwargs["plan"]["plan_id"] == 1
    assert kwargs["plan"]["creator_username"] == "nutritionist1"
    assert kwargs["specialists"] == specialists
    meal_data = kwargs["meal_data"]
    assert [m["meal_info"]["meal_id"] for m in meal_data] == [101, 102, 103, 104]
    assert meal_data[0]["meal_info"]["time_of_day_obj"] == time(8, 30, 0)
    assert meal_data[1]["meal_info"]["time_of_day_obj"] == time(12, 15)
    assert meal_data[2]["meal_info"]["time_of_day_obj"] is None
    assert meal_data[3]["meal_info"]["time_of_day_obj"] is None
    assert meal_data[0]["food_items_list"] == food_items[101]
    assert meal_data[1]["food_items_list"] == food_items[102]
    assert fake_db.params_for("FROM diet_plans dp") == [(1,)]
    assert fake_db.params_for("FROM diet_plan_meals") == [(1,)]
    assert fake_db.params_for("FROM diet_plan_food_items") == [(101,), (102,), (103,), (104,)]


def test_plan_details_not_found_returns_404(client, fake_db):
    response = client.get("/nutrition/diet-plan/999")
    assert response.status_code == 404
    assert response.get_json() == {"error": "Not Found"}


def test_plan_details_db_connection_failure_returns_500(client, fake_db):
    fake_db.available = False
    response = client.get("/nutrition/diet-plan/1")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Internal Server Error"}


def test_plan_details_db_error_on_meals_returns_500(client, fake_db):
    fake_db.on("FROM diet_plans dp", one=_plan_row())
    fake_db.error("FROM diet_plan_meals", mysql.connector.Error("boom"))
    response = client.get("/nutrition/diet-plan/1")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Internal Server Error"}


def test_food_search_page(client, fake_db, render_template_mock):
    response = client.get("/nutrition/food-search")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "food_search.html"
    assert kwargs == {}
    assert fake_db.queries == []


@pytest.mark.parametrize("url", [
    "/nutrition/api/food-library/search",
    "/nutrition/api/food-library/search?q=",
    "/nutrition/api/food-library/search?q=a",
    "/nutrition/api/food-library/search?q=%20a%20",
])
def test_api_search_food_library_rejects_short_query(client, fake_db, url):
    response = client.get(url)
    assert response.status_code == 400
    assert response.get_json() == {"error": "Query must be at least 2 characters long"}
    assert fake_db.queries == []


def test_api_search_food_library_success(client, fake_db):
    rows = [
        {"id": 1, "name": "Apple", "serving": "100g", "calories": 52,
         "protein_grams": 0.3, "carbs_grams": 14, "fat_grams": 0.2,
         "fiber_grams": 2.4, "sodium_mg": 1},
    ]
    fake_db.on("FROM food_item_library", rows=rows)
    response = client.get("/nutrition/api/food-library/search?q=ap")
    assert response.status_code == 200
    assert response.get_json() == rows
    query = fake_db.executed("FROM food_item_library")[0]
    assert "item_name LIKE %s" in query
    assert "is_active = 1" in query
    assert "LIMIT 20" in query
    assert fake_db.params_for("FROM food_item_library") == [("%ap%",)]


def test_api_search_food_library_connection_failure(client, fake_db):
    fake_db.available = False
    response = client.get("/nutrition/api/food-library/search?q=ap")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Error searching food items."}


def test_api_search_food_library_db_error(client, fake_db):
    fake_db.error("FROM food_item_library", mysql.connector.Error("boom"))
    response = client.get("/nutrition/api/food-library/search?q=ap")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Error searching food items."}
    assert fake_db.connections[0].closed is True


def _bot_payload(client, payload, state=None):
    response = client.post(
        "/nutrition/api/bot/chat",
        json={"payload": payload, "state": state if state is not None else {}},
    )
    assert response.status_code == 200
    return response.get_json()


GREETING = "Hello! I'm your Nutrition Bot. How can I assist you today?"
MAIN_MENU_OPTIONS = [
    {"label": "Suggest a Diet Plan", "payload": {"type": "action", "value": "suggest_plan_start"}},
    {"label": "Explain BMR", "payload": {"type": "action", "value": "explain_bmr"}},
    {"label": "Ask a General Question", "payload": {"type": "action", "value": "ask_general_question_prompt"}},
]


@pytest.mark.parametrize("text", ["hi", "hello", "menu", "start over", "HELLO"])
def test_api_bot_chat_greetings_reset_state(client, text):
    data = _bot_payload(
        client,
        {"type": "text_input", "value": text, "text": ""},
        state={"previous": True},
    )
    assert data == {
        "reply": GREETING,
        "options": MAIN_MENU_OPTIONS,
        "state": {},
    }


def test_api_bot_chat_explain_bmr(client):
    data = _bot_payload(
        client,
        {"type": "action", "value": "explain_bmr"},
        state={"previous": True},
    )
    assert data["reply"].startswith("BMR is your Basal Metabolic Rate")
    assert "Mifflin-St Jeor" in data["reply"]
    assert data["options"] == [
        {"label": "Suggest a Diet Plan", "payload": {"type": "action", "value": "suggest_plan_start"}},
        {"label": "Back to Main Menu", "payload": {"type": "action", "value": "start_over"}},
    ]
    assert data["state"] == {"previous": True}


def test_api_bot_chat_ask_general_question_prompt(client):
    data = _bot_payload(
        client,
        {"type": "action", "value": "ask_general_question_prompt"},
        state={"previous": True},
    )
    assert data["reply"] == (
        "Sure, what's your nutrition question? "
        "(I'll do my best to answer or guide you to resources)"
    )
    assert data["options"] == []
    assert data["state"] == {"previous": True, "awaiting": "general_question_text"}


def test_api_bot_chat_suggest_plan_start(client):
    data = _bot_payload(
        client,
        {"type": "action", "value": "suggest_plan_start"},
        state={"previous": True},
    )
    assert data["state"] == {"current_flow": "diet_plan", "step": "allergies", "allergies": []}
    assert data["reply"].startswith("Okay, I can help with diet plan suggestions!")
    labels = [o["label"] for o in data["options"]]
    assert labels == [
        "Dairy", "Nuts", "Peanuts", "Shellfish", "Fish", "Eggs",
        "Wheat/Gluten", "Soy", "Done with Allergies",
    ]
    assert data["options"][0]["payload"] == {"type": "select_allergy", "value": "dairy"}
    assert data["options"][-1]["payload"] == {"type": "action", "value": "collect_allergies_done"}


def test_api_bot_chat_select_allergy_adds(client):
    data = _bot_payload(
        client,
        {"type": "select_allergy", "value": "dairy"},
        state={"current_flow": "diet_plan", "step": "allergies"},
    )
    assert data["state"]["allergies"] == ["dairy"]
    assert data["reply"] == (
        "Okay, noted 'Dairy'. Any other allergies? Or click 'Done with Allergies'."
    )
    labels = [o["label"] for o in data["options"]]
    assert labels[0] == "✅ Dairy"
    assert labels[1] == "Nuts"
    assert labels[-1] == "Done with Allergies"


def test_api_bot_chat_select_allergy_removes(client):
    data = _bot_payload(
        client,
        {"type": "select_allergy", "value": "dairy"},
        state={"current_flow": "diet_plan", "step": "allergies", "allergies": ["dairy", "nuts"]},
    )
    assert data["state"]["allergies"] == ["nuts"]
    assert data["reply"] == (
        "Okay, 'Dairy' deselected. Any other allergies? Or click 'Done with Allergies'."
    )
    labels = [o["label"] for o in data["options"]]
    assert "Dairy" in labels
    assert "✅ Nuts" in labels


def test_api_bot_chat_collect_allergies_done(client):
    data = _bot_payload(
        client,
        {"type": "action", "value": "collect_allergies_done"},
        state={"current_flow": "diet_plan", "step": "allergies", "allergies": ["dairy", "nuts"]},
    )
    assert data["state"]["step"] == "weight_range"
    assert data["reply"] == (
        "Selected allergies: dairy, nuts.\n"
        "Now, what's your approximate weight range?"
    )
    labels = [o["label"] for o in data["options"]]
    assert labels == [
        "General / Not Sure", "40-55 kg", "56-76 kg", "77-90 kg", "90+ kg",
    ]
    assert data["options"][0]["payload"] == {"type": "select_weight", "value": "none"}


def test_api_bot_chat_collect_allergies_done_none(client):
    data = _bot_payload(
        client,
        {"type": "action", "value": "collect_allergies_done"},
        state={},
    )
    assert data["reply"].startswith("Selected allergies: None.")
    assert data["state"]["step"] == "weight_range"


@pytest.mark.parametrize(
    "value, expected_reply_line",
    [("56-76", "Okay, weight range: 56-76."), ("none", "Okay, weight range: General.")],
)
def test_api_bot_chat_select_weight(client, value, expected_reply_line):
    data = _bot_payload(
        client,
        {"type": "select_weight", "value": value},
        state={"allergies": ["dairy"]},
    )
    assert data["state"]["weight_range"] == value
    assert data["state"]["step"] == "health_condition"
    assert data["state"]["allergies"] == ["dairy"]
    assert data["reply"].startswith(
        expected_reply_line
        + "\nDo you have any specific health conditions to consider for your diet?"
    )
    labels = [o["label"] for o in data["options"]]
    assert labels == [
        "None / General Wellness", "Diabetes", "Hypertension",
        "Heart Disease", "Kidney Disease", "IBS",
    ]


def test_api_bot_chat_select_health_condition_recommends(client, monkeypatch):
    captured = []

    def fake_recs(data):
        captured.append(data)
        return {"plan_html": "<ul>recommendations</ul>"}

    monkeypatch.setattr(nutr_mod, "_get_diet_plan_recommendations", fake_recs)
    data = _bot_payload(
        client,
        {"type": "select_health_condition", "value": "heart"},
        state={"allergies": ["dairy", "nuts"], "weight_range": "56-76"},
    )
    assert captured == [
        {
            "allergies": ["dairy", "nuts"],
            "health_condition": "heart",
            "weight_range": "56-76",
        }
    ]
    assert data["reply"] == (
        "Here are some suggestions based on your input:\n"
        "Finding plans for:\n"
        "- Allergies: dairy, nuts\n"
        "- Weight Range: 56-76\n"
        "- Health Condition: Heart"
    )
    assert data["recommendation_html"] == "<ul>recommendations</ul>"
    assert data["options"] == [
        {"label": "Start Over", "payload": {"type": "action", "value": "start_over"}}
    ]
    assert data["state"] == {}


def test_api_bot_chat_select_health_condition_none_summary_uses_general_labels(
    client, monkeypatch
):
    monkeypatch.setattr(
        nutr_mod,
        "_get_diet_plan_recommendations",
        lambda data: {"plan_html": "<p>none</p>"},
    )
    data = _bot_payload(
        client,
        {"type": "select_health_condition", "value": "none"},
        state={"allergies": [], "weight_range": "none"},
    )
    assert data["reply"] == (
        "Here are some suggestions based on your input:\n"
        "Finding plans for:\n"
        "- Allergies: None\n"
        "- Weight Range: General\n"
        "- Health Condition: General Wellness"
    )


def test_api_bot_chat_select_health_condition_missing_html_fallback(client, monkeypatch):
    monkeypatch.setattr(
        nutr_mod,
        "_get_diet_plan_recommendations",
        lambda data: {},
    )
    data = _bot_payload(
        client,
        {"type": "select_health_condition", "value": "diabetes"},
        state={"allergies": [], "weight_range": "90+"},
    )
    assert data["recommendation_html"] == "<p>Could not fetch recommendations at this time.</p>"


def test_api_bot_chat_start_over(client):
    data = _bot_payload(
        client,
        {"type": "action", "value": "start_over"},
        state={"previous": True},
    )
    assert data == {
        "reply": "Okay, let's start over. How can I help you today?",
        "options": MAIN_MENU_OPTIONS,
        "state": {},
    }


@pytest.mark.parametrize(
    "question, expected_start",
    [
        ("How much protein do I need?", "Protein is essential for building"),
        ("Tell me about fiber", "Fiber aids digestion"),
        ("How many carbs should I eat?", "Carbohydrates are your body's main source of energy"),
        ("Explain carbohydrates", "Carbohydrates are your body's main source of energy"),
        ("What is a healthy breakfast?", "That's an interesting question!"),
    ],
)
def test_api_bot_chat_general_question_answers(client, question, expected_start):
    data = _bot_payload(
        client,
        {"type": "text_input", "text": question, "value": ""},
        state={"awaiting": "general_question_text", "extra": 1},
    )
    assert data["reply"].startswith(expected_start)
    assert data["state"] == {}
    assert [o["label"] for o in data["options"]] == [
        "Suggest a Diet Plan", "Explain BMR", "Ask Another Question", "Main Menu",
    ]


def test_api_bot_chat_text_input_without_value_works(client):
    response = client.post(
        "/nutrition/api/bot/chat",
        json={
            "payload": {"type": "text_input", "text": "How much protein do I need?"},
            "state": {"awaiting": "general_question_text"},
        },
    )
    assert response.status_code == 200
    data = response.get_json()
    assert data["reply"].startswith("Protein is essential")
    assert data["state"] == {}
    assert [o["label"] for o in data["options"]] == [
        "Suggest a Diet Plan", "Explain BMR", "Ask Another Question", "Main Menu",
    ]


def test_api_bot_chat_unknown_action_fallback(client):
    data = _bot_payload(
        client,
        {"type": "unknown", "value": "whatever"},
        state={"extra": 1},
    )
    assert data["reply"] == (
        "I'm not sure how to respond to that. You can ask me to 'Suggest a Diet Plan', "
        "'Explain BMR', or ask a general nutrition question. Or type 'menu' to see options."
    )
    assert data["options"] == [
        {"label": "Suggest a Diet Plan", "payload": {"type": "action", "value": "suggest_plan_start"}},
        {"label": "Explain BMR", "payload": {"type": "action", "value": "explain_bmr"}},
    ]
    assert data["state"] == {"extra": 1}


def test_get_diet_plan_recommendations_renders_plans(app, fake_db):
    plans = [
        {"plan_id": 1, "plan_name": "Diabetic Plan", "description": "A" * 120,
         "calories": 1800, "plan_type": "medical"},
        {"plan_id": 2, "plan_name": "Simple", "description": None,
         "calories": None, "plan_type": "weight_loss"},
    ]
    fake_db.on("FROM diet_plans dp", rows=plans)
    # Request context is needed for url_for(..., _external=True) in plan links.
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        result = nutr_mod._get_diet_plan_recommendations({})
    html = result["plan_html"]
    assert html.startswith("<ul class='bot-recommendation-list'>")
    assert html.endswith(
        "</ul><p class='bot-recommendation-footer'><em>Click plan name for details. "
        "Always verify ingredients.</em></p>"
    )
    assert "http://localhost/nutrition/diet-plan/1" in html
    assert "Diabetic Plan" in html
    assert "(Type: Medical, ~1800 cals)" in html
    assert "A" * 100 + "..." in html
    assert "(Type: Weight Loss, ~N/A cals)" in html
    assert fake_db.params_for("FROM diet_plans dp") == [(1800,)]
    query = fake_db.executed("FROM diet_plans dp")[0]
    assert "dp.is_public = 1" in query
    assert "LIMIT 3" in query


def test_get_diet_plan_recommendations_no_matches(app, fake_db):
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        result = nutr_mod._get_diet_plan_recommendations({})
    html = result["plan_html"]
    assert "Sorry, I couldn't find specific diet plans matching all your criteria." in html
    assert "http://localhost/nutrition/diet-plans" in html
    assert "full list of diet plans" in html


def test_get_diet_plan_recommendations_health_condition_filter(app, fake_db):
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        nutr_mod._get_diet_plan_recommendations({"health_condition": "Diabetes"})
    query = fake_db.executed("FROM diet_plans dp")[0]
    assert "LOWER(dp.target_conditions) LIKE %s" in query
    assert fake_db.params_for("FROM diet_plans dp") == [("%diabetes%", 1800)]


@pytest.mark.parametrize(
    "weight_range, expected_params",
    [
        ("40-55", (1200, 1800, 1500)),
        ("56-76", (1600, 2200, 1900)),
        ("77-90", (2000, 2800, 2400)),
        ("90+", (2500, 2800)),
        ("none", (1800,)),
        ("unknown", (1800,)),
    ],
)
def test_get_diet_plan_recommendations_weight_range_filters(
    app, fake_db, weight_range, expected_params
):
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        nutr_mod._get_diet_plan_recommendations({"weight_range": weight_range})
    query = fake_db.executed("FROM diet_plans dp")[0]
    assert fake_db.params_for("FROM diet_plans dp") == [expected_params]
    if expected_params != (1800,):
        assert "dp.calories >= %s" in query
    else:
        assert "dp.calories >= %s" not in query
    if weight_range == "90+":
        assert "dp.calories <= %s" not in query
    elif weight_range in {"40-55", "56-76", "77-90"}:
        assert "dp.calories <= %s" in query


def test_get_diet_plan_recommendations_allergy_filters(app, fake_db):
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        nutr_mod._get_diet_plan_recommendations({"allergies": ["Dairy", "Tree Nuts"]})
    query = fake_db.executed("FROM diet_plans dp")[0]
    assert query.count("NOT (LOWER(dp.plan_name) LIKE %s OR LOWER(dp.description) LIKE %s)") == 2
    assert fake_db.params_for("FROM diet_plans dp") == [
        ("%dairy%", "%dairy%", "%tree nuts%", "%tree nuts%", 1800)
    ]


def test_get_diet_plan_recommendations_combined_filters(app, fake_db):
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        nutr_mod._get_diet_plan_recommendations(
            {"allergies": ["Dairy"], "health_condition": "diabetes", "weight_range": "40-55"}
        )
    query = fake_db.executed("FROM diet_plans dp")[0]
    assert "LOWER(dp.target_conditions) LIKE %s" in query
    assert "dp.calories >= %s" in query
    assert "dp.calories <= %s" in query
    assert "NOT (LOWER(dp.plan_name) LIKE %s OR LOWER(dp.description) LIKE %s)" in query
    assert fake_db.params_for("FROM diet_plans dp") == [
        ("%diabetes%", 1200, 1800, "%dairy%", "%dairy%", 1500)
    ]


def test_get_diet_plan_recommendations_connection_failure(app, fake_db):
    fake_db.available = False
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        result = nutr_mod._get_diet_plan_recommendations({})
    assert result == {
        "plan_html": "<p class='bot-message error-message'>An error occurred while finding recommendations.</p>"
    }


def test_get_diet_plan_recommendations_db_error(app, fake_db):
    fake_db.error("FROM diet_plans dp", mysql.connector.Error("boom"))
    with app.test_request_context("/nutrition/api/bot/recommend_diet_plans", method="POST"):
        result = nutr_mod._get_diet_plan_recommendations({})
    assert result == {
        "plan_html": "<p class='bot-message error-message'>An error occurred while finding recommendations.</p>"
    }
    assert fake_db.connections[0].closed is True


def test_api_recommend_diet_plans_endpoint(client, monkeypatch):
    captured = []

    def fake_recs(data):
        captured.append(data)
        return {"plan_html": "<p>ok</p>"}

    monkeypatch.setattr(nutr_mod, "_get_diet_plan_recommendations", fake_recs)
    payload = {
        "allergies": ["dairy"],
        "health_condition": "diabetes",
        "weight_range": "56-76",
    }
    response = client.post("/nutrition/api/bot/recommend_diet_plans", json=payload)
    assert response.status_code == 200
    assert response.get_json() == {"plan_html": "<p>ok</p>"}
    assert captured == [payload]


def test_api_recommend_diet_plans_endpoint_get_not_allowed(client):
    response = client.get("/nutrition/api/bot/recommend_diet_plans")
    assert response.status_code == 405
    assert response.get_json() == {"error": "Method Not Allowed"}


def test_bmr_calculator_page(client, fake_db, render_template_mock):
    response = client.get("/nutrition/bmr-calculator")
    assert response.status_code == 200
    assert response.data == b"RENDERED"
    args, kwargs = render_template_mock.call_args
    assert args[0] == "bmr_calculator.html"
    assert kwargs == {}
    assert fake_db.queries == []
