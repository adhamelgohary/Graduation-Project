"""Tests for the doctor portal Dashboard, appointments, availability, and locations modules.

All tests use the shared pytest harness in tests/conftest.py.  The local
autouse fixture below augments the FakeConnection returned by the harness with
the real mysql.connector MySQLConnection.in_transaction / transaction-tracking
semantics, since several production routes branch on conn.in_transaction.

"""

from datetime import date, datetime, time, timedelta

import mysql.connector
import pytest

import routes.Doctor_Portal.appointment_management as appt_module
import routes.Doctor_Portal.availability_management as avail_module
import routes.Doctor_Portal.location_management as loc_module
from routes.Doctor_Portal.appointment_management import (
    ENUM_CACHE_APPT,
    get_all_appointment_types,
    get_appointment_details,
    get_enum_values_appt_specific,
    get_paginated_appointments,
    is_slot_available,
)
from routes.Doctor_Portal.availability_management import (
    add_or_update_location_daily_cap,
    check_location_weekly_slot_overlap,
    check_override_overlap,
    delete_location_daily_cap_by_details,
    get_all_provider_location_slots,
    get_all_provider_locations,
    get_location_daily_caps,
    get_overrides,
)
from routes.Doctor_Portal.location_management import (
    get_doctor_location_details,
    get_doctor_locations_list,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _transaction_shim(fake_db, monkeypatch):
    """Give harness FakeConnection instances mysql-connector transaction state."""
    original_new_connection = fake_db.new_connection

    def new_connection():
        conn = original_new_connection()
        if conn is not None:
            conn.in_transaction = False
            original_start = conn.start_transaction
            original_commit = conn.commit
            original_rollback = conn.rollback

            def start_transaction():
                original_start()
                conn.in_transaction = True

            def commit():
                original_commit()
                conn.in_transaction = False

            def rollback():
                original_rollback()
                conn.in_transaction = False

            conn.start_transaction = start_transaction
            conn.commit = commit
            conn.rollback = rollback
        return conn

    monkeypatch.setattr(fake_db, "new_connection", new_connection)
    return fake_db


def _cursor(fake_db, dictionary=True):
    conn = fake_db.new_connection()
    return conn.cursor(dictionary=dictionary)


def _rendered(mock):
    call = mock.call_args
    assert call is not None
    return call.args[0], call.kwargs


def _patch_provider_none(monkeypatch, module):
    monkeypatch.setattr(module, "get_provider_id", lambda user: None)


def _clear_flashes(client):
    with client.session_transaction() as sess:
        sess.pop("_flashes", None)


def _appointment_list_db(
    fake_db,
    *,
    items=None,
    total=0,
    appointment_types=None,
    locations=None,
    enum_str="enum('scheduled','confirmed','completed','canceled','no-show','rescheduled')",
    found_rows_row={"total": 0},
):
    if appointment_types is None:
        appointment_types = [
            {"id": 1, "name": "Consultation", "default_duration_minutes": 30}
        ]
    if locations is None:
        locations = [{"doctor_location_id": 10, "location_name": "Main Clinic"}]
    # Generic rules first; FakeDB resolves rules in reverse registration order.
    fake_db.on("FROM appointment_types", rows=appointment_types)
    fake_db.on(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        rows=locations,
    )
    fake_db.on("information_schema.COLUMNS", one=(enum_str,))
    fake_db.on("SELECT SQL_CALC_FOUND_ROWS", rows=items or [])
    fake_db.on("SELECT FOUND_ROWS()", one=found_rows_row)
    return {
        "appointment_types": appointment_types,
        "locations": locations,
    }


def _provider_locations_rows():
    return [
        {
            "doctor_location_id": 10,
            "location_name": "Main Clinic",
            "address": "1 Main St",
            "city": "Cairo",
            "state": "CA",
            "phone_number": "555-0100",
            "is_primary": 1,
        }
    ]


def _appointment_row(**overrides):
    row = {
        "appointment_id": 5,
        "patient_id": 3,
        "doctor_id": 2,
        "appointment_date": date(2025, 1, 15),
        "start_time": timedelta(hours=9, minutes=30),
        "end_time": timedelta(hours=10, minutes=15),
        "status": "scheduled",
        "reason": "Checkup",
        "notes": None,
        "doctor_location_id": 10,
        "created_at": None,
        "updated_at": None,
        "created_by": 2,
        "updated_by": None,
        "appointment_type_id": 1,
        "type_name": "Consultation",
        "patient_first_name": "Pat",
        "patient_last_name": "Ient",
        "doctor_first_name": "Doc",
        "doctor_last_name": "Tor",
        "location_name": "Main Clinic",
    }
    row.update(overrides)
    return row


def _reschedule_appointment_row(**overrides):
    row = {
        "appointment_id": 5,
        "patient_id": 3,
        "doctor_id": 2,
        "status": "scheduled",
        "appointment_date": date(2025, 1, 15),
        "start_time": timedelta(hours=9, minutes=15),
        "end_time": timedelta(hours=10, minutes=0),
        "reason": "Checkup",
        "notes": "old notes",
        "doctor_location_id": 10,
        "type_name": "Consultation",
        "default_duration_minutes": 45,
        "patient_first_name": "Pat",
        "patient_last_name": "Ient",
        "p_fname": "Pat",
        "p_lname": "Ient",
        "location_name": "Main Clinic",
    }
    row.update(overrides)
    return row


def _reschedule_db(fake_db, appointment=None):
    if appointment is None:
        appointment = _reschedule_appointment_row()
    fake_db.on(
        "SELECT a.*,",
        one=appointment,
    )
    fake_db.on(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        rows=[
            {
                "doctor_location_id": 10,
                "location_name": "Main Clinic",
                "address": "1 Main St",
                "city": "Cairo",
                "state": "CA",
                "phone_number": "555-0100",
                "is_primary": 1,
            }
        ],
    )
    return appointment


def _location_form(**overrides):
    data = {
        "location_name": "Downtown Clinic",
        "address": "1 Main St",
        "city": "Cairo",
        "state": "CA",
        "zip_code": "12345",
        "country": "USA",
        "phone_number": "555-1234",
        "is_primary": "on",
        "notes": "Parking in rear",
        "google_maps_link": "https://maps.example/downtown",
    }
    data.update(overrides)
    return data


def _location_row(**overrides):
    row = {
        "doctor_location_id": 9,
        "doctor_id": 2,
        "location_name": "Downtown Clinic",
        "address": "1 Main St",
        "city": "Cairo",
        "state": "CA",
        "zip_code": "12345",
        "country": "USA",
        "phone_number": "555-1234",
        "is_primary": 1,
        "notes": "Parking in rear",
        "google_maps_link": "https://maps.example/downtown",
        "is_active": 1,
        "created_at": datetime(2025, 1, 2, 3, 4, 5),
        "updated_at": datetime(2025, 2, 3, 4, 5, 6),
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Shared authentication / authorization coverage
# ---------------------------------------------------------------------------

ALL_PROTECTED_ROUTES = [
    ("GET", "/doctor/dashboard"),
    ("GET", "/portal/appointments/"),
    ("GET", "/portal/appointments/5"),
    ("POST", "/portal/appointments/5/cancel"),
    ("GET", "/portal/appointments/5/reschedule"),
    ("POST", "/portal/appointments/5/reschedule"),
    ("POST", "/portal/appointments/5/update_status"),
    ("POST", "/portal/appointments/5/update_notes"),
    ("GET", "/portal/availability/"),
    ("GET", "/portal/availability/weekly-schedule"),
    ("GET", "/portal/availability/daily-caps"),
    ("GET", "/portal/availability/date-overrides"),
    ("POST", "/portal/availability/weekly-schedule/add"),
    ("POST", "/portal/availability/weekly-schedule/delete/9"),
    ("POST", "/portal/availability/daily-caps/save"),
    ("POST", "/portal/availability/date-overrides/add"),
    ("POST", "/portal/availability/date-overrides/delete/9"),
    ("GET", "/portal/locations"),
    ("GET", "/portal/locations/new"),
    ("GET", "/portal/locations/9/edit"),
    ("POST", "/portal/locations/add"),
    ("POST", "/portal/locations/9/update"),
    ("POST", "/portal/locations/9/delete"),
]


@pytest.mark.parametrize("method,path", ALL_PROTECTED_ROUTES)
def test_all_doctor_portal_routes_require_login(client, method, path):
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


NON_DOCTOR_ABORT_ROUTES = [
    ("GET", "/portal/appointments/"),
    ("GET", "/portal/appointments/5"),
    ("POST", "/portal/appointments/5/cancel"),
    ("GET", "/portal/appointments/5/reschedule"),
    ("POST", "/portal/appointments/5/reschedule"),
    ("GET", "/portal/availability/weekly-schedule"),
    ("GET", "/portal/availability/daily-caps"),
    ("GET", "/portal/availability/date-overrides"),
    ("POST", "/portal/availability/weekly-schedule/add"),
    ("POST", "/portal/availability/weekly-schedule/delete/9"),
    ("POST", "/portal/availability/daily-caps/save"),
    ("POST", "/portal/availability/date-overrides/add"),
    ("POST", "/portal/availability/date-overrides/delete/9"),
    ("GET", "/portal/locations"),
    ("GET", "/portal/locations/new"),
    ("GET", "/portal/locations/9/edit"),
]


@pytest.mark.parametrize("role", ["admin", "patient", "nutritionist"])
@pytest.mark.parametrize("method,path", NON_DOCTOR_ABORT_ROUTES)
def test_non_doctor_is_forbidden_on_doctor_only_views(client, login_as, role, method, path):
    login_as(role)
    resp = client.open(path, method=method)
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Forbidden"}


@pytest.mark.parametrize("role", ["admin", "patient", "nutritionist"])
def test_dashboard_non_doctor_redirects_with_warning(client, login_as, flashes, role):
    login_as(role)
    resp = client.get("/doctor/dashboard")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert flashes() == [
        ("warning", "Access denied. You must be logged in as a doctor.")
    ]


@pytest.mark.parametrize("role", ["admin", "patient"])
def test_appointment_json_routes_reject_non_doctor(client, login_as, role):
    login_as(role)
    status_resp = client.post(
        "/portal/appointments/5/update_status", json={"status": "confirmed"}
    )
    assert status_resp.status_code == 403
    assert status_resp.get_json() == {
        "success": False,
        "message": "Authorization required.",
    }
    notes_resp = client.post(
        "/portal/appointments/5/update_notes", json={"notes": "hello"}
    )
    assert notes_resp.status_code == 403
    assert notes_resp.get_json() == {
        "success": False,
        "message": "Authorization required.",
    }


@pytest.mark.parametrize("role", ["admin", "patient"])
def test_location_json_delete_rejects_non_doctor(client, login_as, role):
    login_as(role)
    resp = client.post("/portal/locations/9/delete")
    assert resp.status_code == 403
    assert resp.get_json() == {"success": False, "message": "Access Denied."}


@pytest.mark.parametrize("role", ["admin", "patient"])
@pytest.mark.parametrize(
    "path", ["/portal/locations/add", "/portal/locations/9/update"]
)
def test_location_form_posts_reject_non_doctor_with_redirect(
    client, login_as, flashes, role, path
):
    login_as(role)
    resp = client.post(path, data={"location_name": "X", "address": "Y"})
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("danger", "Access Denied.")]


def test_availability_root_redirects_any_authenticated_user(client, login_as):
    login_as("patient")
    resp = client.get("/portal/availability/")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def _dashboard_db(fake_db, doctor_info=None, appointments=None):
    if doctor_info is None:
        doctor_info = {
            "user_id": 2,
            "username": "doctoruser",
            "first_name": "Doc",
            "last_name": "Tor",
            "specialization_name": "General Practice",
        }
    if appointments is None:
        appointments = [
            {
                "appointment_id": 5,
                "appointment_date": date(2099, 1, 15),
                "start_time": timedelta(hours=9),
                "end_time": timedelta(hours=9, minutes=30),
                "appointment_types": "Consultation",
                "status": "scheduled",
                "patient_first_name": "Pat",
                "patient_last_name": "Ient",
                "patient_user_id": 3,
            }
        ]
    fake_db.on("FROM users u", one=doctor_info)
    fake_db.on("FROM appointments a", rows=appointments)
    fake_db.on("SELECT COUNT(appointment_id) as count FROM appointments", one={"count": 2})
    fake_db.on("SELECT COUNT(DISTINCT patient_id)", one={"count": 7})
    fake_db.on("SELECT COUNT(cm.message_id)", one={"count": 3})
    return doctor_info, appointments


def test_dashboard_renders_all_data_for_doctor(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    doctor_info, appointments = _dashboard_db(fake_db)

    resp = client.get("/doctor/dashboard")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Dashboard.html"
    assert context == {
        "doctor_info": doctor_info,
        "upcoming_appointments": appointments,
        "patient_count": 7,
        "unread_messages": 3,
        "appointments_today_count": 2,
    }
    assert fake_db.params_for("FROM appointments a") == [(2,)]
    assert fake_db.params_for("SELECT COUNT(appointment_id)") == [(2,)]


def test_dashboard_handles_missing_doctor_profile_info(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    _dashboard_db(fake_db, doctor_info=None)
    # override the rule to explicitly return no doctor profile row
    fake_db.on("FROM users u", one=None)

    resp = client.get("/doctor/dashboard")

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["doctor_info"] is None
    assert context["patient_count"] == 7


def test_dashboard_db_connection_failure_flashes_and_renders_defaults(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.available = False

    resp = client.get("/doctor/dashboard")

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Database connection error. Cannot load dashboard data.")
    ]
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Dashboard.html"
    assert context == {
        "doctor_info": None,
        "upcoming_appointments": [],
        "patient_count": 0,
        "unread_messages": 0,
        "appointments_today_count": 0,
    }


def test_dashboard_mysql_error_flashes_and_still_renders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _dashboard_db(fake_db)
    fake_db.error("FROM appointments a", mysql.connector.Error("boom"))

    resp = client.get("/doctor/dashboard")

    assert resp.status_code == 200
    assert flashes() == [("danger", "An error occurred loading some dashboard data.")]
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Dashboard.html"
    assert context["doctor_info"] is not None
    assert context["upcoming_appointments"] == []
    assert context["patient_count"] == 0


def test_dashboard_unexpected_error_flashes_and_renders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.connect_error = RuntimeError("boom")

    resp = client.get("/doctor/dashboard")

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "An unexpected error occurred loading dashboard data.")
    ]
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Dashboard.html"
    assert context["patient_count"] == 0


def test_dashboard_missing_counts_default_to_zero(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    fake_db.on("FROM users u", one={"user_id": 2})
    fake_db.on("FROM appointments a", rows=[])
    fake_db.on("SELECT COUNT(appointment_id) as count FROM appointments", one=None)
    fake_db.on("SELECT COUNT(DISTINCT patient_id)", one=None)
    fake_db.on("SELECT COUNT(cm.message_id)", one=None)

    resp = client.get("/doctor/dashboard")

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["appointments_today_count"] == 0
    assert context["patient_count"] == 0
    assert context["unread_messages"] == 0


# ---------------------------------------------------------------------------
# appointment_management helpers
# ---------------------------------------------------------------------------

def test_get_enum_values_appt_specific_parses_and_caches(fake_db):
    fake_db.on(
        "information_schema.COLUMNS",
        one=("enum('scheduled','confirmed', 'three')",),
    )

    values = get_enum_values_appt_specific("appointments", "status")

    assert values == ["scheduled", "confirmed", "three"]
    assert ENUM_CACHE_APPT["appointments_status"] == values
    assert fake_db.params_for("information_schema.COLUMNS") == [
        ("Health_Guide", "appointments", "status")
    ]
    assert fake_db.connections[0].closed is True

    # second call is served from cache, no extra query
    assert get_enum_values_appt_specific("appointments", "status") == values
    assert len(fake_db.queries) == 1


def test_get_enum_values_appt_specific_non_enum_is_cached_empty(fake_db):
    fake_db.on("information_schema.COLUMNS", one=("varchar(20)",))

    assert get_enum_values_appt_specific("appointments", "notes") == []
    assert ENUM_CACHE_APPT["appointments_notes"] == []
    assert get_enum_values_appt_specific("appointments", "notes") == []
    assert len(fake_db.queries) == 1


def test_get_enum_values_appt_specific_missing_row_is_cached_empty(fake_db):
    fake_db.on("information_schema.COLUMNS", one=None)
    assert get_enum_values_appt_specific("appointments", "status") == []
    assert ENUM_CACHE_APPT["appointments_status"] == []


def test_get_enum_values_appt_specific_connection_none_returns_empty_not_cached(fake_db):
    fake_db.available = False
    assert get_enum_values_appt_specific("appointments", "status") == []
    assert "appointments_status" not in ENUM_CACHE_APPT


def test_get_enum_values_appt_specific_db_error_returns_empty_not_cached(fake_db):
    fake_db.error("information_schema.COLUMNS", mysql.connector.Error("boom"))
    assert get_enum_values_appt_specific("appointments", "status") == []
    assert "appointments_status" not in ENUM_CACHE_APPT


def test_get_all_appointment_types_returns_rows(fake_db):
    rows = [
        {"id": 1, "name": "Consultation", "default_duration_minutes": 30},
        {"id": 2, "name": "Follow-up", "default_duration_minutes": 15},
    ]
    fake_db.on("FROM appointment_types", rows=rows)

    result = get_all_appointment_types()

    assert result == rows
    assert "WHERE is_active = TRUE" in fake_db.executed("FROM appointment_types")[0]
    assert fake_db.connections[0].closed is True


def test_get_all_appointment_types_failure_branches_return_empty(fake_db):
    fake_db.available = False
    assert get_all_appointment_types() == []

    fake_db.available = True
    fake_db.error("FROM appointment_types", mysql.connector.Error("boom"))
    assert get_all_appointment_types() == []

    fake_db.error("FROM appointment_types", RuntimeError("unexpected"))
    assert get_all_appointment_types() == []


def _slot_rules(fake_db, *, override_block=False, conflict_count=0, avail_override=False, schedule=False):
    if override_block:
        fake_db.on("is_unavailable = TRUE", one={"blocked": 1})
    if conflict_count is not None:
        fake_db.on(
            "SELECT COUNT(appointment_id) as count FROM appointments",
            one={"count": conflict_count},
        )
    if avail_override:
        fake_db.on("is_unavailable = FALSE", one={"available": 1})
    if schedule:
        fake_db.on("FROM doctor_location_availability", one={"scheduled": 1})


def test_is_slot_available_validates_time_order_and_location():
    # pure validation branches do not execute any SQL
    class _NoQueryCursor:
        def execute(self, *args, **kwargs):
            raise AssertionError("execute should not be called")

        def fetchone(self):
            raise AssertionError("fetchone should not be called")

    cursor = _NoQueryCursor()
    assert is_slot_available(
        cursor, 2, 10, date(2025, 1, 5), time(10, 0), time(9, 0)
    ) == (False, "Start time must be before end time.")
    assert is_slot_available(
        cursor, 2, 10, date(2025, 1, 5), time(9, 0), time(9, 0)
    ) == (False, "Start time must be before end time.")
    assert is_slot_available(
        cursor, 2, None, date(2025, 1, 5), time(9, 0), time(10, 0)
    ) == (False, "Practice location is required to check availability.")


def test_is_slot_available_invalid_inputs_return_internal_error(fake_db):
    cursor = _cursor(fake_db)
    assert is_slot_available(
        cursor, 2, 10, "not-a-date", "09:00:00", "10:00:00"
    ) == (
        False,
        "An internal error occurred while checking availability. Please try again.",
    )
    assert is_slot_available(
        cursor, 2, "not-an-int", "2025-01-05", "09:00:00", "10:00:00"
    ) == (
        False,
        "An internal error occurred while checking availability. Please try again.",
    )
    assert fake_db.queries == []


def test_is_slot_available_blocked_by_override(fake_db):
    cursor = _cursor(fake_db)
    _slot_rules(fake_db, override_block=True)

    result = is_slot_available(
        cursor, 2, "10", date(2025, 1, 5), time(9, 0), time(10, 0)
    )

    assert result == (
        False,
        "Provider is unavailable at this time due to an override.",
    )
    assert len(fake_db.queries) == 1
    params = fake_db.params_for("is_unavailable = TRUE")[0]
    assert params["did"] == 2
    assert params["dlid"] == 10
    assert params["start"] == time(9, 0)
    assert params["end"] == time(10, 0)


def test_is_slot_available_detects_conflict_and_excludes_appointment(fake_db):
    cursor = _cursor(fake_db)
    _slot_rules(fake_db, conflict_count=2)

    result = is_slot_available(
        cursor,
        2,
        "10",
        "2025-01-05",
        "09:00:00",
        "10:00:00",
        exclude_appointment_id=99,
    )

    assert result == (
        False,
        "This time slot conflicts with another appointment at this location.",
    )
    conflict_sql = fake_db.executed("SELECT COUNT(appointment_id) as count FROM appointments")[0]
    assert "appointment_id != %(ex_id)s" in conflict_sql
    params = fake_db.params_for("SELECT COUNT(appointment_id) as count FROM appointments")[0]
    assert params["ex_id"] == 99
    assert params["date"] == date(2025, 1, 5)
    assert params["start"] == time(9, 0)


def test_is_slot_available_accepts_available_override(fake_db):
    cursor = _cursor(fake_db)
    _slot_rules(fake_db, conflict_count=0, avail_override=True)

    result = is_slot_available(
        cursor, 2, 10, date(2025, 1, 5), time(9, 0), time(10, 0)
    )

    assert result == (
        True,
        "Slot available due to a special availability override.",
    )
    assert "is_unavailable = FALSE" in fake_db.executed()[2]


@pytest.mark.parametrize(
    "appt_date, expected_dow",
    [
        (date(2025, 1, 5), 0),  # Sunday -> schema day 0
        (date(2025, 1, 6), 1),  # Monday -> schema day 1
    ],
)
def test_is_slot_available_uses_location_schedule_and_day_mapping(
    fake_db, appt_date, expected_dow
):
    cursor = _cursor(fake_db)
    _slot_rules(fake_db, conflict_count=0, schedule=True)

    result = is_slot_available(
        cursor, 2, 10, appt_date.isoformat(), "09:00:00", "10:00:00"
    )

    assert result == (
        True,
        "Slot available based on the location's standard schedule.",
    )
    params = fake_db.params_for("FROM doctor_location_availability")[0]
    assert params["dow"] == expected_dow
    assert params["dlid"] == 10
    assert params["start"] == time(9, 0)
    assert params["end"] == time(10, 0)


def test_is_slot_available_rejects_slot_outside_schedule(fake_db):
    cursor = _cursor(fake_db)
    _slot_rules(fake_db, conflict_count=0)

    result = is_slot_available(
        cursor, 2, 10, date(2025, 1, 5), time(9, 0), time(10, 0)
    )

    assert result == (
        False,
        "The selected time slot is outside the provider's scheduled availability for this location.",
    )
    assert len(fake_db.queries) == 4


def test_is_slot_available_catches_db_error(fake_db):
    cursor = _cursor(fake_db)
    fake_db.error("is_unavailable = TRUE", mysql.connector.Error("boom"))

    result = is_slot_available(
        cursor, 2, 10, date(2025, 1, 5), time(9, 0), time(10, 0)
    )

    assert result == (
        False,
        "An internal error occurred while checking availability. Please try again.",
    )


def test_is_slot_available_missing_conflict_row_returns_internal_error(fake_db):
    cursor = _cursor(fake_db)
    fake_db.on("SELECT COUNT(appointment_id) as count FROM appointments", one=None)

    result = is_slot_available(
        cursor, 2, 10, date(2025, 1, 5), time(9, 0), time(10, 0)
    )

    assert result == (
        False,
        "An internal error occurred while checking availability. Please try again.",
    )


def test_get_paginated_appointments_formats_rows_and_totals(fake_db):
    fake_db.on(
        "SELECT SQL_CALC_FOUND_ROWS",
        rows=[
            {
                "appointment_id": 5,
                "appointment_date": date(2025, 1, 15),
                "start_time": timedelta(hours=9, minutes=5),
                "end_time": timedelta(hours=10),
            },
            {
                "appointment_id": 6,
                "appointment_date": "not-a-date",
                "start_time": time(9, 0),
                "end_time": None,
                "type_name": "Follow-up",
                "location_name": "Branch",
            },
        ],
    )
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 25})

    result = get_paginated_appointments(2)

    assert result["total"] == 25
    assert len(result["items"]) == 2
    first, second = result["items"]
    assert first["type_name"] == "Unknown Type"
    assert first["location_name"] == "N/A"
    assert first["start_time_str"] == "09:05"
    assert first["end_time_str"] == "10:00"
    assert first["appointment_date_str"] == "2025-01-15"
    assert second["type_name"] == "Follow-up"
    assert second["location_name"] == "Branch"
    assert second["start_time_str"] == "09:00"
    assert second["end_time_str"] == "N/A"
    assert second["appointment_date_str"] == "N/A"
    sql = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS")[0]
    assert "WHERE a.doctor_id = %s" in sql
    assert "ORDER BY a.appointment_date, a.start_time ASC" in sql
    assert fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS") == [(2, 20, 0)]
    assert "SELECT FOUND_ROWS() as total" in fake_db.executed("FOUND_ROWS")[1]


@pytest.mark.parametrize(
    "sort_by, sort_dir, expected_order, expected_dir",
    [
        ("date", "ASC", "a.appointment_date, a.start_time", "ASC"),
        ("date", "desc", "a.appointment_date, a.start_time", "DESC"),
        ("patient", "ASC", "p_user.last_name", "ASC"),
        ("type", "ASC", "at.type_name", "ASC"),
        ("status", "ASC", "a.status", "ASC"),
        ("doctor", "ASC", "d_user.last_name", "ASC"),
        ("location", "DESC", "dl.location_name", "DESC"),
        ("unknown", "sideways", "a.appointment_date", "ASC"),
    ],
)
def test_get_paginated_appointments_sorting(
    fake_db, sort_by, sort_dir, expected_order, expected_dir
):
    fake_db.on("SELECT SQL_CALC_FOUND_ROWS", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})

    get_paginated_appointments(
        2, page=3, per_page=10, sort_by=sort_by, sort_dir=sort_dir
    )

    sql = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS")[0]
    assert f"ORDER BY {expected_order} {expected_dir}" in sql
    assert fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS") == [(2, 10, 20)]


def test_get_paginated_appointments_all_filters(fake_db):
    fake_db.on("SELECT SQL_CALC_FOUND_ROWS", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})

    get_paginated_appointments(
        2,
        page=2,
        per_page=5,
        search_term="john",
        sort_by="patient",
        sort_dir="DESC",
        filters={
            "start_date": "2025-01-01",
            "end_date": "2025-01-31",
            "status": ["scheduled", "confirmed"],
            "appointment_type_id": 4,
            "doctor_location_id": 10,
        },
    )

    sql = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS")[0]
    assert "a.appointment_date >= %s" in sql
    assert "a.appointment_date <= %s" in sql
    assert sql.count("LIKE %s") == 5
    assert "a.status IN (%s,%s)" in sql
    assert "a.appointment_type_id = %s" in sql
    assert "a.doctor_location_id = %s" in sql
    assert fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS") == [
        (
            2,
            "2025-01-01",
            "2025-01-31",
            "%john%",
            "%john%",
            "%john%",
            "%john%",
            "%john%",
            "scheduled",
            "confirmed",
            4,
            10,
            5,
            5,
        )
    ]


def test_get_paginated_appointments_ignores_empty_status_filter(fake_db):
    fake_db.on("SELECT SQL_CALC_FOUND_ROWS", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})

    get_paginated_appointments(2, filters={"status": [], "start_date": None})

    sql = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS")[0]
    assert "a.status IN" not in sql
    assert "a.appointment_date >=" not in sql
    assert fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS") == [(2, 20, 0)]


def test_get_paginated_appointments_handles_errors_and_missing_total(fake_db):
    fake_db.error("SELECT SQL_CALC_FOUND_ROWS", mysql.connector.Error("boom"))
    assert get_paginated_appointments(2) == {"items": [], "total": 0}

    fake_db.rules.clear()
    fake_db.on("SELECT SQL_CALC_FOUND_ROWS", rows=[{"appointment_date": None}])
    fake_db.on("SELECT FOUND_ROWS()", one=None)
    result = get_paginated_appointments(2)
    assert result["total"] == 0
    assert len(result["items"]) == 1

    fake_db.rules.clear()
    fake_db.available = False
    assert get_paginated_appointments(2) == {"items": [], "total": 0}


def test_get_appointment_details_formats_and_defaults(fake_db):
    today = date.today()
    dob = date(today.year - 30, today.month, today.day)
    fake_db.on(
        "WHERE a.appointment_id = %s AND a.doctor_id = %s",
        one={
            "appointment_id": 5,
            "status": "scheduled",
            "appointment_date": date(2025, 2, 3),
            "start_time": timedelta(hours=14, minutes=5),
            "end_time": timedelta(hours=14, minutes=50),
            "date_of_birth": dob,
        },
    )

    details = get_appointment_details(5, 2)

    assert details["type_name"] == "Unknown Type"
    assert details["default_duration_minutes"] == 30
    assert details["start_time_str"] == "14:05"
    assert details["end_time_str"] == "14:50"
    assert details["appointment_date_str"] == "2025-02-03"
    assert details["location_name"] == "N/A"
    assert details["location_address"] == "N/A"
    assert details["patient_age"] == 30
    assert fake_db.params_for("WHERE a.appointment_id = %s AND a.doctor_id = %s") == [(5, 2)]


def test_get_appointment_details_preserves_values_and_handles_no_dob(fake_db):
    fake_db.on(
        "WHERE a.appointment_id = %s AND a.doctor_id = %s",
        one={
            "appointment_id": 5,
            "appointment_date": "not-a-date",
            "start_time": time(9, 0),
            "end_time": None,
            "type_name": "Follow-up",
            "default_duration_minutes": 15,
            "location_name": "Branch",
            "location_address": "2 Side St",
            "date_of_birth": None,
        },
    )

    details = get_appointment_details(5, 2)

    assert details["type_name"] == "Follow-up"
    assert details["default_duration_minutes"] == 15
    assert details["start_time_str"] == "09:00"
    assert details["end_time_str"] == "N/A"
    assert details["appointment_date_str"] == "N/A"
    assert details["location_name"] == "Branch"
    assert details["location_address"] == "2 Side St"
    assert details["patient_age"] is None


def test_get_appointment_details_missing_or_errors_returns_none(fake_db):
    fake_db.on("WHERE a.appointment_id = %s AND a.doctor_id = %s", one=None)
    assert get_appointment_details(5, 2) is None

    fake_db.rules.clear()
    fake_db.error("WHERE a.appointment_id = %s AND a.doctor_id = %s", mysql.connector.Error("boom"))
    assert get_appointment_details(5, 2) is None

    fake_db.rules.clear()
    fake_db.available = False
    assert get_appointment_details(5, 2) is None


# ---------------------------------------------------------------------------
# appointment_management routes
# ---------------------------------------------------------------------------

def test_list_appointments_renders_default_upcoming_view(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    today = date.today()
    item = _appointment_row()
    setup = _appointment_list_db(
        fake_db,
        items=[item],
        total=3,
        found_rows_row={"total": 3},
    )

    resp = client.get("/portal/appointments/")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/appointment_list.html"
    assert context["appointments"] == [item]
    assert context["total_items"] == 3
    assert context["total_pages"] == 1
    assert context["search_term"] == ""
    assert context["current_page"] == 1
    assert context["sort_by"] == "date"
    assert context["sort_dir"] == "ASC"
    assert context["filter_statuses"] == []
    assert context["filter_type_id"] is None
    assert context["filter_location_id"] is None
    assert context["start_date_str"] == today.isoformat()
    assert context["end_date_str"] == ""
    assert context["view_mode"] == "upcoming"
    assert context["appointment_types"] == setup["appointment_types"]
    assert context["appointment_statuses"] == [
        "scheduled",
        "confirmed",
        "completed",
        "canceled",
        "no-show",
        "rescheduled",
    ]
    assert context["provider_locations"] == setup["locations"]
    assert context["valid_sort_columns"] == [
        "date",
        "patient",
        "type",
        "status",
        "doctor",
        "location",
    ]
    assert flashes() == []
    assert fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS") == [
        (2, today, 20, 0)
    ]


def test_list_appointments_warns_when_no_provider_locations(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _appointment_list_db(fake_db, items=[], total=0, locations=[], found_rows_row={"total": 0})

    resp = client.get("/portal/appointments/")

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["provider_locations"] == []
    assert flashes() == [
        (
            "info",
            "Warning: No practice locations found. Please add locations in settings to filter by them or create appointments.",
        )
    ]


@pytest.mark.parametrize(
    "query, expected_start, expected_end, expected_view",
    [
        ("?view=today&page=2", "TODAY", "TODAY", "today"),
        ("?view=week", "WEEK_START", "WEEK_END", "week"),
        ("?view=month", "MONTH_START", "MONTH_END", "month"),
        ("?view=past", None, "YESTERDAY", "past"),
        ("?view=custom&start_date=2025-03-01&end_date=2025-03-31", "2025-03-01", "2025-03-31", "custom"),
    ],
)
def test_list_appointments_date_view_modes(
    client,
    login_as,
    fake_db,
    render_template_mock,
    query,
    expected_start,
    expected_end,
    expected_view,
):
    login_as("doctor")
    _appointment_list_db(fake_db, items=[], total=0)
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)
    month_start = today.replace(day=1)
    next_month_start = (month_start + timedelta(days=32)).replace(day=1)
    month_end = next_month_start - timedelta(days=1)
    mapping = {
        "TODAY": today.isoformat(),
        "WEEK_START": week_start.isoformat(),
        "WEEK_END": week_end.isoformat(),
        "MONTH_START": month_start.isoformat(),
        "MONTH_END": month_end.isoformat(),
        "YESTERDAY": (today - timedelta(days=1)).isoformat(),
        None: "",
    }
    expected_start_str = mapping.get(expected_start, expected_start)
    expected_end_str = mapping.get(expected_end, expected_end) if expected_end else ""

    resp = client.get("/portal/appointments/" + query)

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["view_mode"] == expected_view
    assert context["start_date_str"] == expected_start_str
    assert context["end_date_str"] == expected_end_str
    params = fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS")[0]
    # provider id, optional start/end date objects, per_page, offset
    date_params = list(params[1:-2])
    expected_dates = []
    if expected_start_str:
        expected_dates.append(date.fromisoformat(expected_start_str))
    if expected_end_str:
        expected_dates.append(date.fromisoformat(expected_end_str))
    assert date_params == expected_dates


def test_list_appointments_custom_end_before_start_falls_back(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _appointment_list_db(fake_db, items=[], total=0)
    today = date.today()

    resp = client.get(
        "/portal/appointments/?view=custom&start_date=2025-03-31&end_date=2025-03-01"
    )

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["view_mode"] == "upcoming"
    assert context["start_date_str"] == today.isoformat()
    assert context["end_date_str"] == ""
    assert flashes() == [
        (
            "warning",
            "End date cannot be before start date for custom range. Showing upcoming.",
        )
    ]


def test_list_appointments_invalid_date_format_falls_back(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _appointment_list_db(fake_db, items=[], total=0)
    today = date.today()

    resp = client.get(
        "/portal/appointments/?view=custom&start_date=2025-13-40"
    )

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["view_mode"] == "upcoming"
    assert context["start_date_str"] == today.isoformat()
    entries = flashes()
    assert len(entries) == 1
    category, message = entries[0]
    assert category == "warning"
    assert message.startswith("Invalid date format or range:")
    assert message.endswith("Showing upcoming appointments.")


def test_list_appointments_search_filters_sort_and_pagination(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    _appointment_list_db(fake_db, items=[], total=41, found_rows_row={"total": 41})

    resp = client.get(
        "/portal/appointments/?page=2&search=+pat+&sort_by=patient&sort_dir=desc"
        "&status=scheduled&status=confirmed&appointment_type_id=4"
        "&doctor_location_id=10&view=custom&start_date=2025-01-01&end_date=2025-01-31"
    )

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["search_term"] == "pat"
    assert context["current_page"] == 2
    assert context["total_pages"] == 3
    assert context["sort_by"] == "patient"
    assert context["sort_dir"] == "DESC"
    assert context["filter_statuses"] == ["scheduled", "confirmed"]
    assert context["filter_type_id"] == 4
    assert context["filter_location_id"] == 10
    assert context["start_date_str"] == "2025-01-01"
    assert context["end_date_str"] == "2025-01-31"
    sql = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS")[0]
    assert "ORDER BY p_user.last_name DESC" in sql
    assert "a.status IN (%s,%s)" in sql
    assert fake_db.params_for("SELECT SQL_CALC_FOUND_ROWS") == [
        (
            2,
            date(2025, 1, 1),
            date(2025, 1, 31),
            "%pat%",
            "%pat%",
            "%pat%",
            "%pat%",
            "%pat%",
            "scheduled",
            "confirmed",
            4,
            10,
            20,
            20,
        )
    ]


def test_list_appointments_invalid_sort_and_zero_total(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    _appointment_list_db(fake_db, items=[], total=0, found_rows_row={"total": 0})

    resp = client.get("/portal/appointments/?sort_by=bogus&sort_dir=sideways&page=bad")

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["sort_by"] == "date"
    assert context["sort_dir"] == "ASC"
    assert context["current_page"] == 1
    assert context["total_pages"] == 0
    sql = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS")[0]
    assert "ORDER BY a.appointment_date, a.start_time ASC" in sql


@pytest.mark.parametrize(
    "method,path,expected_flash",
    [
        ("GET", "/portal/appointments/", "Provider information is missing. Please re-login or contact support."),
        ("GET", "/portal/appointments/5", "Could not identify provider."),
        ("GET", "/portal/appointments/5/reschedule", "Provider information missing."),
    ],
)
def test_appointment_views_with_missing_provider_id_redirect_to_login(
    client, login_as, monkeypatch, flashes, method, path, expected_flash
):
    login_as("doctor")
    _patch_provider_none(monkeypatch, appt_module)
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert flashes() == [("danger", expected_flash)]


def _view_details_row(**overrides):
    row = {
        "appointment_id": 5,
        "status": "scheduled",
        "appointment_date": date(2025, 2, 3),
        "start_time": timedelta(hours=14, minutes=5),
        "end_time": timedelta(hours=14, minutes=50),
        "date_of_birth": date(1990, 1, 1),
        "type_name": "Consultation",
        "default_duration_minutes": 30,
        "location_name": "Main Clinic",
        "location_address": "1 Main St",
    }
    row.update(overrides)
    return row


def test_view_appointment_renders_details_and_editability(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    row = _view_details_row()
    fake_db.on("WHERE a.appointment_id = %s AND a.doctor_id = %s", one=row)
    fake_db.on("information_schema.COLUMNS", one=("enum('scheduled','completed')",))

    resp = client.get("/portal/appointments/5")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/appointment_detail.html"
    assert context["appointment"]["type_name"] == "Consultation"
    assert context["appointment"]["start_time_str"] == "14:05"
    assert context["appointment"]["appointment_date_str"] == "2025-02-03"
    assert context["appointment"]["patient_age"] == date.today().year - 1990 - (
        (date.today().month, date.today().day) < (1, 1)
    )
    assert context["appointment_statuses"] == ["scheduled", "completed"]
    assert context["is_editable"] is True


@pytest.mark.parametrize("status", ["completed", "canceled", "no-show", "rescheduled"])
def test_view_appointment_terminal_status_not_editable(
    client, login_as, fake_db, render_template_mock, status
):
    login_as("doctor")
    fake_db.on(
        "WHERE a.appointment_id = %s AND a.doctor_id = %s",
        one=_view_details_row(status=status),
    )
    fake_db.on("information_schema.COLUMNS", one=("enum('scheduled','completed')",))

    resp = client.get("/portal/appointments/5")

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["is_editable"] is False


def test_view_appointment_not_found_redirects(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("WHERE a.appointment_id = %s AND a.doctor_id = %s", one=None)

    resp = client.get("/portal/appointments/5")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [("warning", "Appointment not found or access denied.")]


def test_view_appointment_db_error_treated_as_not_found(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.error(
        "WHERE a.appointment_id = %s AND a.doctor_id = %s",
        mysql.connector.Error("boom"),
    )

    resp = client.get("/portal/appointments/5")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [("warning", "Appointment not found or access denied.")]


def test_cancel_appointment_provider_missing_redirects_to_list_or_referrer(
    client, login_as, monkeypatch, flashes
):
    login_as("doctor")
    _patch_provider_none(monkeypatch, appt_module)

    resp = client.post("/portal/appointments/5/cancel")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [("danger", "Provider information missing.")]
    _clear_flashes(client)

    resp = client.post(
        "/portal/appointments/5/cancel",
        headers={"Referer": "/doctor/dashboard"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/doctor/dashboard"
    assert flashes() == [("danger", "Provider information missing.")]


def test_cancel_appointment_not_found(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on(
        "SELECT status, appointment_date FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one=None,
    )

    resp = client.post("/portal/appointments/5/cancel")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [("warning", "Appointment not found or access denied.")]
    assert fake_db.executed("UPDATE appointments") == []


@pytest.mark.parametrize("status", ["completed", "canceled", "no-show", "rescheduled"])
def test_cancel_appointment_rejects_terminal_status(
    client, login_as, fake_db, flashes, status
):
    login_as("doctor")
    fake_db.on(
        "SELECT status, appointment_date FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"status": status, "appointment_date": date(2025, 2, 3)},
    )

    resp = client.post("/portal/appointments/5/cancel")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [
        ("warning", f"Cannot cancel appointment: Current status is '{status}'.")
    ]
    assert fake_db.executed("UPDATE appointments") == []
    assert fake_db.connections[0].commits == 0


def test_cancel_appointment_success_commits_and_redirects(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT status, appointment_date FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"status": "scheduled", "appointment_date": date(2025, 2, 3)},
    )

    resp = client.post("/portal/appointments/5/cancel")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [("success", "Appointment canceled successfully.")]
    assert fake_db.params_for("UPDATE appointments") == [(2, 5)]
    conn = fake_db.connections[0]
    assert conn.commits == 1
    assert conn.rollbacks == 0
    assert conn.closed is True


def test_cancel_appointment_success_with_detail_referrer_redirects_to_custom_view(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT status, appointment_date FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"status": "scheduled", "appointment_date": date(2025, 2, 3)},
    )

    resp = client.post(
        "/portal/appointments/5/cancel",
        headers={"Referer": "/portal/appointments/5"},
    )

    assert resp.status_code == 302
    assert (
        resp.headers["Location"]
        == "/portal/appointments/?view=custom&start_date=2025-02-03&end_date=2025-02-03"
    )
    assert flashes() == [("success", "Appointment canceled successfully.")]


def test_cancel_appointment_update_rowcount_zero_rolls_back(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT status, appointment_date FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"status": "scheduled", "appointment_date": date(2025, 2, 3)},
    )
    fake_db.on("UPDATE appointments", rowcount=0)

    resp = client.post("/portal/appointments/5/cancel")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [
        (
            "warning",
            "Failed to cancel appointment. It might have been modified by another process.",
        )
    ]
    conn = fake_db.connections[0]
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_cancel_appointment_db_error_flashes_and_rolls_back(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT status, appointment_date FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"status": "scheduled", "appointment_date": date(2025, 2, 3)},
    )
    fake_db.error("UPDATE appointments", mysql.connector.Error("boom"))

    resp = client.post("/portal/appointments/5/cancel")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [
        ("danger", "An error occurred while canceling the appointment.")
    ]
    conn = fake_db.connections[0]
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_reschedule_get_renders_form_with_existing_appointment(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    appointment = _reschedule_db(
        fake_db, _reschedule_appointment_row(default_duration_minutes=None)
    )

    resp = client.get("/portal/appointments/5/reschedule")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/reschedule_appointment_form.html"
    assert context["appointment"]["appointment_date_str"] == "2025-01-15"
    assert context["appointment"]["start_time_str"] == "09:15"
    assert context["appointment"]["default_duration_minutes"] == 30
    assert context["locations"][0]["doctor_location_id"] == 10
    assert context["errors"] == []
    assert context["today_iso"] == date.today().isoformat()
    assert context["form_data"] == {}
    assert fake_db.params_for("SELECT a.*,") == [(5, 2)]
    assert fake_db.connections[0].closed is True


def test_reschedule_get_not_found_and_terminal_redirects(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)
    fake_db.on("SELECT a.*,", one=None)
    resp = client.get("/portal/appointments/5/reschedule")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [("warning", "Appointment not found or access denied.")]
    _clear_flashes(client)

    fake_db.on(
        "SELECT a.*,",
        one=_reschedule_appointment_row(status="completed"),
    )
    resp = client.get("/portal/appointments/5/reschedule")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/5"
    assert flashes() == [
        ("warning", "Cannot reschedule appointment: Status is 'completed'.")
    ]


def test_reschedule_get_db_error_redirects(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.error("SELECT a.*,", mysql.connector.Error("boom"))

    resp = client.get("/portal/appointments/5/reschedule")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/"
    assert flashes() == [
        ("danger", "An error occurred while loading the reschedule page.")
    ]


def test_reschedule_post_missing_fields_rerenders_with_errors(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)

    resp = client.post("/portal/appointments/5/reschedule", data={})

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/reschedule_appointment_form.html"
    assert context["errors"] == [
        "New practice location is required.",
        "Invalid new practice location selected.",
        "New appointment date and start time are required.",
    ]
    assert context["form_data"] == {}
    assert context["appointment"]["doctor_location_id"] is None
    assert context["appointment"]["appointment_date_str"] == "2025-01-15"
    assert context["appointment"]["start_time_str"] == "09:15"
    assert flashes() == [
        ("danger", "New practice location is required."),
        ("danger", "Invalid new practice location selected."),
        ("danger", "New appointment date and start time are required."),
    ]
    assert fake_db.executed("SELECT COUNT(appointment_id)") == []


@pytest.mark.parametrize("location_value", ["abc", "99"])
def test_reschedule_post_invalid_location_rerenders(
    client, login_as, fake_db, render_template_mock, flashes, location_value
):
    login_as("doctor")
    _reschedule_db(fake_db)

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": location_value,
            "appointment_date": "2099-01-02",
            "start_time": "10:00",
        },
    )

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["errors"] == ["Invalid new practice location selected."]
    assert flashes() == [("danger", "Invalid new practice location selected.")]
    assert fake_db.executed("SELECT COUNT(appointment_id)") == []


def test_reschedule_post_invalid_date_format_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "not-a-date",
            "start_time": "10:00",
        },
    )

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["errors"] == ["Invalid new date or time format."]
    assert context["appointment"]["appointment_date_str"] == "not-a-date"
    assert context["appointment"]["start_time_str"] == "10:00"
    assert context["appointment"]["doctor_location_id"] == 10
    assert flashes() == [("danger", "Invalid new date or time format.")]


def test_reschedule_post_past_date_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "2000-01-01",
            "start_time": "10:00",
        },
    )

    assert resp.status_code == 200
    _, context = _rendered(render_template_mock)
    assert context["errors"] == ["Cannot reschedule appointments into the past."]
    assert flashes() == [("danger", "Cannot reschedule appointments into the past.")]
    assert fake_db.executed("SELECT COUNT(appointment_id)") == []


def test_reschedule_post_slot_unavailable_rerenders_without_update(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)
    fake_db.on("is_unavailable = TRUE", one={"blocked": 1})

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "2099-01-02",
            "start_time": "10:00",
            "reason": "New reason",
        },
    )

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/reschedule_appointment_form.html"
    assert context["errors"] == []
    assert context["form_data"]["reason"] == "New reason"
    assert context["appointment"]["doctor_location_id"] == 10
    assert flashes() == [
        (
            "danger",
            "New slot is not available: Provider is unavailable at this time due to an override.",
        )
    ]
    assert fake_db.executed("UPDATE appointments") == []


def test_reschedule_post_success_updates_and_redirects(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db, _reschedule_appointment_row(default_duration_minutes=45))
    fake_db.on("SELECT COUNT(appointment_id) as count FROM appointments", one={"count": 0})
    fake_db.on("FROM doctor_location_availability", one={"available": 1})

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "2099-01-02",
            "start_time": "10:15",
            "reason": "  New reason  ",
            "notes": "   ",
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/appointments/5"
    assert flashes() == [("success", "Appointment rescheduled successfully.")]
    assert fake_db.params_for("UPDATE appointments") == [
        (
            date(2099, 1, 2),
            time(10, 15),
            time(11, 0),
            10,
            "New reason",
            None,
            2,
            5,
            2,
        )
    ]
    update_conn = fake_db.connections[-1]
    assert update_conn.commits == 1
    assert update_conn.rollbacks == 0
    sql = fake_db.executed("UPDATE appointments")[0]
    assert "status='confirmed'" in sql
    assert "reschedule_count = reschedule_count + 1" in sql


def test_reschedule_post_update_rowcount_zero_rolls_back(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)
    fake_db.on("SELECT COUNT(appointment_id) as count FROM appointments", one={"count": 0})
    fake_db.on("FROM doctor_location_availability", one={"available": 1})
    fake_db.on("UPDATE appointments", rowcount=0)

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "2099-01-02",
            "start_time": "10:15",
        },
    )

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/reschedule_appointment_form.html"
    assert context["errors"] == []
    assert flashes() == [
        (
            "warning",
            "Update failed. The appointment status might have changed or it no longer exists.",
        )
    ]
    update_conn = fake_db.connections[-1]
    assert update_conn.commits == 0
    assert update_conn.rollbacks == 1


def test_reschedule_post_update_db_error_rolls_back(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    _reschedule_db(fake_db)
    fake_db.on("SELECT COUNT(appointment_id) as count FROM appointments", one={"count": 0})
    fake_db.on("FROM doctor_location_availability", one={"available": 1})
    fake_db.error("UPDATE appointments", mysql.connector.Error("boom"))

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "2099-01-02",
            "start_time": "10:15",
        },
    )

    assert resp.status_code == 200
    template, _ = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/reschedule_appointment_form.html"
    assert flashes() == [
        ("danger", "A database error occurred. Please try again.")
    ]
    update_conn = fake_db.connections[-1]
    assert update_conn.commits == 0
    assert update_conn.rollbacks == 1


def test_reschedule_post_unexpected_error_flashes_and_rerenders(
    client, login_as, fake_db, render_template_mock, flashes, monkeypatch
):
    login_as("doctor")
    _reschedule_db(fake_db)
    monkeypatch.setattr(
        appt_module, "is_slot_available", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
    )

    resp = client.post(
        "/portal/appointments/5/reschedule",
        data={
            "doctor_location_id": "10",
            "appointment_date": "2099-01-02",
            "start_time": "10:15",
        },
    )

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/Appointments/reschedule_appointment_form.html"
    assert context["errors"] == []
    assert flashes() == [("danger", "An error occurred: boom")]
    assert fake_db.executed("UPDATE appointments") == []


def _update_status_setup(fake_db, *, current_status="scheduled", enum="enum('scheduled','confirmed','canceled','completed','no-show','rescheduled')"):
    fake_db.on("information_schema.COLUMNS", one=(enum,))
    fake_db.on(
        "SELECT status FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"status": current_status},
    )


def test_update_appointment_status_provider_missing_and_invalid_status(
    client, login_as, fake_db, monkeypatch
):
    login_as("doctor")
    original_get_provider_id = appt_module.get_provider_id
    _patch_provider_none(monkeypatch, appt_module)
    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})
    assert resp.status_code == 400
    assert resp.get_json() == {"success": False, "message": "Provider not found."}
    monkeypatch.setattr(appt_module, "get_provider_id", original_get_provider_id)

    _update_status_setup(fake_db)
    resp = client.post("/portal/appointments/5/update_status", json={})
    assert resp.status_code == 400
    assert resp.get_json() == {"success": False, "message": "Invalid status provided."}

    resp = client.post("/portal/appointments/5/update_status", json={"status": "bogus"})
    assert resp.status_code == 400
    assert resp.get_json() == {"success": False, "message": "Invalid status provided."}
    assert fake_db.executed("UPDATE appointments") == []


def test_update_appointment_status_not_found(client, login_as, fake_db):
    login_as("doctor")
    _update_status_setup(fake_db)
    fake_db.on(
        "SELECT status FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one=None,
    )

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 404
    assert resp.get_json() == {
        "success": False,
        "message": "Appointment not found or access denied.",
    }


def test_update_appointment_status_connection_none_returns_500(
    client, login_as, fake_db, monkeypatch
):
    login_as("doctor")
    monkeypatch.setitem(ENUM_CACHE_APPT, "appointments_status", ["confirmed"])
    fake_db.available = False

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "Database connection error.",
    }


def test_update_appointment_status_same_status_is_noop(client, login_as, fake_db):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="confirmed")

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 200
    assert resp.get_json() == {
        "success": True,
        "message": "Status is already set to the desired value.",
        "new_status": "confirmed",
    }
    assert fake_db.executed("UPDATE appointments") == []
    assert fake_db.connections[0].commits == 0


def test_update_appointment_status_terminal_to_non_terminal_rejected(
    client, login_as, fake_db
):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="canceled")

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 400
    assert resp.get_json() == {
        "success": False,
        "message": "Appointment status is 'canceled' and cannot be changed to a non-terminal state like 'confirmed'.",
    }
    assert fake_db.executed("UPDATE appointments") == []


def test_update_appointment_status_success_commits(client, login_as, fake_db):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="scheduled")

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 200
    assert resp.get_json() == {
        "success": True,
        "message": "Appointment status updated successfully.",
        "new_status": "confirmed",
    }
    assert fake_db.params_for("UPDATE appointments") == [
        ("confirmed", 2, 5, 2)
    ]
    update_conn = fake_db.connections[-1]
    assert update_conn.commits == 1
    assert update_conn.rollbacks == 0
    assert update_conn.closed is True


def test_update_appointment_status_terminal_to_terminal_allowed(
    client, login_as, fake_db
):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="canceled")

    resp = client.post("/portal/appointments/5/update_status", json={"status": "completed"})

    assert resp.status_code == 200
    assert resp.get_json()["success"] is True
    assert fake_db.connections[-1].commits == 1


def test_update_appointment_status_rowcount_zero_rolls_back(client, login_as, fake_db):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="scheduled")
    fake_db.on("UPDATE appointments", rowcount=0)

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 409
    assert resp.get_json() == {
        "success": False,
        "message": "Failed to update status. Appointment may not exist or conditions not met.",
    }
    update_conn = fake_db.connections[-1]
    assert update_conn.commits == 0
    assert update_conn.rollbacks == 1


def test_update_appointment_status_db_error_returns_500(client, login_as, fake_db):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="scheduled")
    fake_db.error("UPDATE appointments", mysql.connector.Error("boom"))

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "Database error: boom",
    }
    assert fake_db.connections[0].closed is True


def test_update_appointment_status_unexpected_error_returns_500(client, login_as, fake_db):
    login_as("doctor")
    _update_status_setup(fake_db, current_status="scheduled")
    fake_db.error("UPDATE appointments", RuntimeError("boom"))

    resp = client.post("/portal/appointments/5/update_status", json={"status": "confirmed"})

    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "A server error occurred while updating status.",
    }


def test_update_appointment_notes_provider_missing(client, login_as, monkeypatch):
    login_as("doctor")
    _patch_provider_none(monkeypatch, appt_module)

    resp = client.post("/portal/appointments/5/update_notes", json={"notes": "hello"})

    assert resp.status_code == 400
    assert resp.get_json() == {"success": False, "message": "Provider not found."}


def test_update_appointment_notes_not_found(client, login_as, fake_db):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one=None,
    )

    resp = client.post("/portal/appointments/5/update_notes", json={"notes": "hello"})

    assert resp.status_code == 404
    assert resp.get_json() == {
        "success": False,
        "message": "Appointment not found or access denied.",
    }
    assert fake_db.executed("UPDATE appointments") == []


def test_update_appointment_notes_updates_existing_appointment(
    client, login_as, fake_db
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        one={"exists": 1},
    )
    fake_db.on("UPDATE appointments", rowcount=1)

    resp = client.post("/portal/appointments/5/update_notes", json={"notes": "  new note  "})

    assert resp.status_code == 200
    assert resp.get_json() == {
        "success": True,
        "message": "Appointment notes updated successfully.",
    }
    assert fake_db.params_for("UPDATE appointments")[0] == ("new note", 2, 5)
    assert fake_db.connections[0].commits == 1
    assert fake_db.connections[0].rollbacks == 0


def test_update_appointment_notes_db_error_returns_500(client, login_as, fake_db):
    login_as("doctor")
    fake_db.error(
        "SELECT 1 FROM appointments WHERE appointment_id = %s AND doctor_id = %s",
        mysql.connector.Error("boom"),
    )

    resp = client.post("/portal/appointments/5/update_notes", json={"notes": "x"})

    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "A server error occurred while updating notes.",
    }


# ---------------------------------------------------------------------------
# availability_management helpers
# ---------------------------------------------------------------------------

def test_get_all_provider_locations_success_and_failure(fake_db):
    rows = _provider_locations_rows()
    fake_db.on(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        rows=rows,
    )

    assert get_all_provider_locations(2) == rows
    assert fake_db.params_for("SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations") == [(2,)]
    assert fake_db.connections[0].closed is True

    fake_db.available = False
    with pytest.raises(ConnectionError):
        get_all_provider_locations(2)

    fake_db.available = True
    fake_db.error("SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations", mysql.connector.Error("boom"))
    with pytest.raises(mysql.connector.Error):
        get_all_provider_locations(2)

    fake_db.error("SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations", RuntimeError("unexpected"))
    with pytest.raises(RuntimeError):
        get_all_provider_locations(2)


def test_get_all_provider_location_slots_formats_timedeltas(fake_db):
    fake_db.on(
        "FROM doctor_location_availability dla",
        rows=[
            {
                "location_availability_id": 1,
                "day_of_week": 1,
                "start_time": timedelta(hours=9, minutes=30),
                "end_time": timedelta(hours=12, minutes=5),
                "doctor_location_id": 10,
                "location_name": "Main",
                "address": "1 Main St",
                "city": "Cairo",
                "state": "CA",
            },
            {
                "location_availability_id": 2,
                "day_of_week": 2,
                "start_time": "13:00",
                "end_time": time(14, 0),
                "doctor_location_id": 10,
                "location_name": "Main",
            },
        ],
    )

    slots = get_all_provider_location_slots(2)

    assert slots[0]["start_time"] == "09:30"
    assert slots[0]["end_time"] == "12:05"
    assert slots[1]["start_time"] == "13:00"
    assert slots[1]["end_time"] == time(14, 0)
    assert fake_db.params_for("FROM doctor_location_availability dla") == [(2,)]


def test_get_all_provider_location_slots_failure_branches(fake_db):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        get_all_provider_location_slots(2)

    fake_db.available = True
    fake_db.error("FROM doctor_location_availability dla", mysql.connector.Error("boom"))
    with pytest.raises(mysql.connector.Error):
        get_all_provider_location_slots(2)


def test_get_overrides_formats_rows_and_location_fallbacks(fake_db):
    fake_db.on(
        "FROM doctor_availability_overrides dao",
        rows=[
            {
                "override_id": 1,
                "override_date": date(2025, 5, 1),
                "start_time": timedelta(hours=9),
                "end_time": timedelta(hours=17, minutes=30),
                "is_unavailable": 1,
                "reason": "Holiday",
                "doctor_location_id": None,
                "location_name": None,
            },
            {
                "override_id": 2,
                "override_date": date(2025, 5, 2),
                "start_time": "18:00",
                "end_time": None,
                "is_unavailable": 0,
                "reason": None,
                "doctor_location_id": 10,
                "location_name": "Main Clinic",
            },
            {
                "override_id": 3,
                "override_date": "not-a-date",
                "start_time": None,
                "end_time": None,
                "is_unavailable": 0,
                "reason": None,
                "doctor_location_id": 10,
                "location_name": None,
            },
        ],
    )

    overrides = get_overrides(2)

    assert overrides[0]["override_date"] == "2025-05-01"
    assert overrides[0]["start_time"] == "09:00"
    assert overrides[0]["end_time"] == "17:30"
    assert overrides[0]["location_name"] == "All Locations (General)"
    assert overrides[1]["start_time"] == "18:00"
    assert overrides[1]["end_time"] is None
    assert overrides[1]["location_name"] == "Main Clinic"
    assert overrides[2]["override_date"] == "not-a-date"
    assert overrides[2]["location_name"] is None
    assert fake_db.params_for("FROM doctor_availability_overrides dao") == [(2,)]


def test_get_overrides_date_filters_and_invalid_date_fallback(fake_db):
    fake_db.on("FROM doctor_availability_overrides dao", rows=[])

    get_overrides(2, "2025-05-01", "2025-05-31")
    sql = fake_db.executed("FROM doctor_availability_overrides dao")[0]
    assert "dao.override_date >= %s" in sql
    assert "dao.override_date <= %s" in sql
    assert fake_db.params_for("FROM doctor_availability_overrides dao")[0] == (
        2,
        date(2025, 5, 1),
        date(2025, 5, 31),
    )

    get_overrides(2, "bad-date", "2025-05-31")
    sql = fake_db.executed("FROM doctor_availability_overrides dao")[-1]
    assert "dao.override_date >=" not in sql
    assert "dao.override_date <=" not in sql
    assert fake_db.params_for("FROM doctor_availability_overrides dao")[-1] == (2,)


def test_get_overrides_failure_branches(fake_db):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        get_overrides(2)

    fake_db.available = True
    fake_db.error("FROM doctor_availability_overrides dao", mysql.connector.Error("boom"))
    with pytest.raises(mysql.connector.Error):
        get_overrides(2)

    fake_db.error("FROM doctor_availability_overrides dao", RuntimeError("unexpected"))
    with pytest.raises(RuntimeError):
        get_overrides(2)


def test_check_location_weekly_slot_overlap_true_false_and_exclude(fake_db):
    fake_db.on("SELECT 1 FROM doctor_location_availability", one={"exists": 1})
    assert check_location_weekly_slot_overlap(10, 2, "09:00", "10:00") is True
    assert fake_db.params_for("SELECT 1 FROM doctor_location_availability")[0] == (
        10,
        2,
        time(9, 0),
        time(10, 0),
    )

    check_location_weekly_slot_overlap(10, 2, "09:00", "10:00", exclude_id=7)
    sql = fake_db.executed("SELECT 1 FROM doctor_location_availability")[-1]
    assert "location_availability_id != %s" in sql
    assert fake_db.params_for("SELECT 1 FROM doctor_location_availability")[-1] == (
        10,
        2,
        time(9, 0),
        time(10, 0),
        7,
    )

    fake_db.rules.clear()
    assert check_location_weekly_slot_overlap(10, 2, "09:00", "10:00") is False


def test_check_location_weekly_slot_overlap_validation_and_errors_default_true(fake_db):
    assert check_location_weekly_slot_overlap(10, 2, "10:00", "09:00") is True
    assert check_location_weekly_slot_overlap(10, 2, "09:00", "09:00") is True
    assert check_location_weekly_slot_overlap(0, 2, "09:00", "10:00") is True
    assert check_location_weekly_slot_overlap(10, 2, "bad", "10:00") is True
    assert fake_db.queries == []

    fake_db.available = False
    assert check_location_weekly_slot_overlap(10, 2, "09:00", "10:00") is True

    fake_db.available = True
    fake_db.error("SELECT 1 FROM doctor_location_availability", mysql.connector.Error("boom"))
    assert check_location_weekly_slot_overlap(10, 2, "09:00", "10:00") is True

    fake_db.error("SELECT 1 FROM doctor_location_availability", RuntimeError("boom"))
    assert check_location_weekly_slot_overlap(10, 2, "09:00", "10:00") is True


def test_check_override_overlap_true_false_and_params(fake_db):
    fake_db.on("FROM doctor_availability_overrides dao", one={"exists": 1})
    assert (
        check_override_overlap(2, "2025-05-01", 10, "09:00", "10:00", exclude_id=3)
        is True
    )
    sql = fake_db.executed("FROM doctor_availability_overrides dao")[0]
    assert "override_id != %(exclude_id)s" in sql
    params = fake_db.params_for("FROM doctor_availability_overrides dao")[0]
    assert params["provider_id"] == 2
    assert params["override_date"] == date(2025, 5, 1)
    assert params["start_time"] == time(9, 0)
    assert params["end_time"] == time(10, 0)
    assert params["current_loc_id"] == 10
    assert params["exclude_id"] == 3

    assert check_override_overlap(2, "2025-05-01") is True
    params_full_day = fake_db.params_for("FROM doctor_availability_overrides dao")[-1]
    assert params_full_day["start_time"] == time.min
    assert params_full_day["end_time"] == time.max
    assert params_full_day["current_loc_id"] is None

    fake_db.rules.clear()
    assert check_override_overlap(2, "2025-05-01", 10, "09:00", "10:00") is False


def test_check_override_overlap_validation_and_errors_default_true(fake_db):
    assert check_override_overlap(2, "2025-05-01", 10, "10:00", "09:00") is True
    assert check_override_overlap(2, "2025-05-01", 10, "09:00", "09:00") is True
    assert check_override_overlap(2, "bad-date") is True
    assert check_override_overlap(2, "2025-05-01", "not-an-int") is True
    assert fake_db.queries == []

    fake_db.available = False
    assert check_override_overlap(2, "2025-05-01") is True

    fake_db.available = True
    fake_db.error("FROM doctor_availability_overrides dao", mysql.connector.Error("boom"))
    assert check_override_overlap(2, "2025-05-01") is True

    fake_db.error("FROM doctor_availability_overrides dao", RuntimeError("boom"))
    assert check_override_overlap(2, "2025-05-01") is True


def test_get_location_daily_caps_returns_empty_when_no_locations(fake_db):
    fake_db.on("SELECT doctor_location_id, location_name FROM doctor_locations", rows=[])

    assert get_location_daily_caps(2) == []
    assert fake_db.executed("FROM doctor_location_daily_caps cap") == []


def test_get_location_daily_caps_builds_seven_day_matrix(fake_db):
    fake_db.on(
        "SELECT doctor_location_id, location_name FROM doctor_locations",
        rows=[
            {"doctor_location_id": 10, "location_name": "Main"},
            {"doctor_location_id": 20, "location_name": "Branch"},
        ],
    )
    fake_db.on(
        "FROM doctor_location_daily_caps cap",
        rows=[
            {"cap_id": 1, "doctor_location_id": 10, "day_of_week": 0, "max_appointments": 4},
            {"cap_id": 2, "doctor_location_id": 20, "day_of_week": 6, "max_appointments": 8},
        ],
    )

    result = get_location_daily_caps(2)

    assert [entry["doctor_location_id"] for entry in result] == [10, 20]
    assert len(result[0]["caps"]) == 7
    assert result[0]["caps"][0] == {"cap_id": 1, "max_appointments": 4}
    assert result[0]["caps"][1] is None
    assert result[1]["caps"][6] == {"cap_id": 2, "max_appointments": 8}
    assert all(cap is None for i, cap in enumerate(result[1]["caps"]) if i != 6)
    assert fake_db.params_for("SELECT doctor_location_id, location_name FROM doctor_locations") == [(2,)]
    assert fake_db.params_for("FROM doctor_location_daily_caps cap") == [(2,)]


def test_get_location_daily_caps_failure_branches(fake_db):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        get_location_daily_caps(2)

    fake_db.available = True
    fake_db.error("SELECT doctor_location_id, location_name FROM doctor_locations", mysql.connector.Error("boom"))
    with pytest.raises(mysql.connector.Error):
        get_location_daily_caps(2)

    fake_db.on(
        "SELECT doctor_location_id, location_name FROM doctor_locations",
        rows=[{"doctor_location_id": 10, "location_name": "Main"}],
    )
    fake_db.error("FROM doctor_location_daily_caps cap", RuntimeError("unexpected"))
    with pytest.raises(RuntimeError):
        get_location_daily_caps(2)


@pytest.mark.parametrize(
    "args, expected_message",
    [
        ((2, 10, -1, 5), "Invalid day of the week (0-6)."),
        ((2, 10, 7, 5), "Invalid day of the week (0-6)."),
        ((2, 10, 1, -1), "Max appointments must be non-negative."),
        ((2, 0, 1, 5), "Valid Location ID is required."),
        ((2, -5, 1, 5), "Valid Location ID is required."),
    ],
)
def test_add_or_update_location_daily_cap_validation(fake_db, args, expected_message):
    result = add_or_update_location_daily_cap(*args)
    assert result == (False, expected_message, None)
    assert fake_db.queries == []


@pytest.mark.parametrize(
    "args",
    [
        (2, "abc", 1, 5),
        (2, 10, "abc", 5),
        (2, 10, 1, "abc"),
    ],
)
def test_add_or_update_location_daily_cap_non_integer_inputs_return_false(fake_db, args):
    success, message, cap = add_or_update_location_daily_cap(*args)
    assert success is False
    assert cap is None
    assert "invalid literal for int()" in message


def test_add_or_update_location_daily_cap_success(fake_db):
    fake_db.on(
        "SELECT location_name FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"location_name": "Main"},
    )
    fake_db.on(
        "SELECT cap_id, max_appointments FROM doctor_location_daily_caps",
        one={"cap_id": 5, "max_appointments": 12},
    )

    success, message, result_cap = add_or_update_location_daily_cap(2, "10", "1", "12")

    assert (success, message) == (True, "Daily appointment cap saved successfully.")
    assert result_cap == {
        "cap_id": 5,
        "doctor_location_id": 10,
        "location_name": "Main",
        "day_of_week": 1,
        "max_appointments": 12,
    }
    assert fake_db.params_for("SELECT location_name FROM doctor_locations") == [(10, 2)]
    assert fake_db.params_for("INSERT INTO doctor_location_daily_caps") == [(2, 10, 1, 12)]
    assert fake_db.params_for("SELECT cap_id, max_appointments FROM doctor_location_daily_caps") == [(2, 10, 1)]
    conn = fake_db.connections[0]
    assert conn.commits == 1
    assert conn.rollbacks == 0


def test_add_or_update_location_daily_cap_success_without_result_row(fake_db):
    fake_db.on(
        "SELECT location_name FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"location_name": "Main"},
    )
    fake_db.on(
        "SELECT cap_id, max_appointments FROM doctor_location_daily_caps",
        one=None,
    )

    success, message, result_cap = add_or_update_location_daily_cap(2, 10, 1, 12)

    assert success is True
    assert message == "Daily appointment cap saved successfully."
    assert result_cap is None


def test_add_or_update_location_daily_cap_invalid_location_rolls_back(fake_db):
    fake_db.on(
        "SELECT location_name FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one=None,
    )

    success, message, result_cap = add_or_update_location_daily_cap(2, 10, 1, 12)

    assert success is False
    assert result_cap is None
    assert message == "Invalid, inactive, or unauthorized Location ID: 10"
    conn = fake_db.connections[0]
    assert conn.commits == 0
    assert conn.rollbacks == 1
    assert fake_db.executed("INSERT INTO doctor_location_daily_caps") == []


def test_add_or_update_location_daily_cap_db_error_branches(fake_db):
    fake_db.on(
        "SELECT location_name FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"location_name": "Main"},
    )
    fake_db.error(
        "INSERT INTO doctor_location_daily_caps",
        mysql.connector.Error(errno=1452, msg="fk"),
    )

    success, message, result_cap = add_or_update_location_daily_cap(2, 10, 1, 12)

    assert (success, result_cap) == (False, None)
    assert message == "Invalid Location ID provided or referenced data missing."
    assert fake_db.connections[0].rollbacks == 1

    fake_db.rules.clear()
    fake_db.on(
        "SELECT location_name FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"location_name": "Main"},
    )
    fake_db.error(
        "INSERT INTO doctor_location_daily_caps",
        mysql.connector.Error(errno=9999, msg="boom"),
    )
    success, message, _ = add_or_update_location_daily_cap(2, 10, 1, 12)
    assert success is False
    assert message == "Database error: boom"


def test_add_or_update_location_daily_cap_connection_and_unexpected_errors(fake_db):
    fake_db.available = False
    success, message, result_cap = add_or_update_location_daily_cap(2, 10, 1, 12)
    assert (success, message, result_cap) == (False, "A database error occurred.", None)

    fake_db.available = True
    fake_db.error(
        "SELECT location_name FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        RuntimeError("boom"),
    )
    success, message, result_cap = add_or_update_location_daily_cap(2, 10, 1, 12)
    assert (success, message, result_cap) == (False, "An unexpected error occurred.", None)
    assert fake_db.connections[0].rollbacks == 1


@pytest.mark.parametrize(
    "args, expected_message",
    [
        ((2, -1, 1), "Valid Location ID is required."),
        ((2, 0, 1), "Valid Location ID is required."),
        ((2, 10, -1), "Invalid day of the week (0-6)."),
        ((2, 10, 7), "Invalid day of the week (0-6)."),
    ],
)
def test_delete_location_daily_cap_validation(fake_db, args, expected_message):
    assert delete_location_daily_cap_by_details(*args) == (False, expected_message)
    assert fake_db.queries == []


def test_delete_location_daily_cap_non_integer_inputs(fake_db):
    success, message = delete_location_daily_cap_by_details(2, "abc", 1)
    assert success is False
    assert "invalid literal for int()" in message

    success, message = delete_location_daily_cap_by_details(2, 10, "abc")
    assert success is False
    assert "invalid literal for int()" in message


def test_delete_location_daily_cap_success_and_no_rows(fake_db):
    success, message = delete_location_daily_cap_by_details(2, 10, 1)
    assert (success, message) == (
        True,
        "Daily cap for this day and location cleared.",
    )
    assert fake_db.params_for("DELETE FROM doctor_location_daily_caps") == [(2, 10, 1)]
    conn = fake_db.connections[0]
    assert conn.commits == 1
    assert conn.rollbacks == 0

    fake_db.rules.clear()
    fake_db.on("DELETE FROM doctor_location_daily_caps", rowcount=0)
    success, message = delete_location_daily_cap_by_details(2, 10, 1)
    assert (success, message) == (
        True,
        "No daily cap was set for this day and location to clear.",
    )
    assert fake_db.connections[-1].commits == 1


def test_delete_location_daily_cap_error_branches(fake_db):
    fake_db.error("DELETE FROM doctor_location_daily_caps", mysql.connector.Error("boom"))
    success, message = delete_location_daily_cap_by_details(2, 10, 1)
    assert success is False
    assert message == "Database error: boom"
    assert fake_db.connections[0].rollbacks == 1

    fake_db.rules.clear()
    fake_db.available = False
    success, message = delete_location_daily_cap_by_details(2, 10, 1)
    assert success is False
    assert message == "Database error: DB Connection failed."

    fake_db.available = True
    fake_db.error("DELETE FROM doctor_location_daily_caps", RuntimeError("boom"))
    success, message = delete_location_daily_cap_by_details(2, 10, 1)
    assert success is False
    assert message == "An unexpected error occurred."
    assert fake_db.connections[0].rollbacks == 1


# ---------------------------------------------------------------------------
# availability_management routes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "method,path,expected_location",
    [
        ("GET", "/portal/availability/weekly-schedule", "/doctor/dashboard"),
        ("GET", "/portal/availability/daily-caps", "/doctor/dashboard"),
        ("GET", "/portal/availability/date-overrides", "/doctor/dashboard"),
        ("POST", "/portal/availability/weekly-schedule/add", "/portal/availability/weekly-schedule"),
        ("POST", "/portal/availability/weekly-schedule/delete/9", "/portal/availability/weekly-schedule"),
        ("POST", "/portal/availability/daily-caps/save", "/portal/availability/daily-caps"),
        ("POST", "/portal/availability/date-overrides/add", "/portal/availability/date-overrides"),
        ("POST", "/portal/availability/date-overrides/delete/9", "/portal/availability/date-overrides"),
    ],
)
def test_availability_routes_require_provider_id(
    client, login_as, monkeypatch, flashes, method, path, expected_location
):
    login_as("doctor")
    _patch_provider_none(monkeypatch, avail_module)

    resp = client.open(path, method=method)

    assert resp.status_code == 302
    assert resp.headers["Location"] == expected_location
    assert flashes() == [("danger", "Provider account not configured.")]


def test_manage_weekly_schedule_renders_locations_and_formatted_slots(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        rows=_provider_locations_rows(),
    )
    fake_db.on(
        "FROM doctor_location_availability dla",
        rows=[
            {
                "location_availability_id": 1,
                "day_of_week": 1,
                "start_time": timedelta(hours=9),
                "end_time": timedelta(hours=12),
                "doctor_location_id": 10,
                "location_name": "Main Clinic",
                "address": "1 Main St",
                "city": "Cairo",
                "state": "CA",
            }
        ],
    )

    resp = client.get("/portal/availability/weekly-schedule")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "weekly_schedule.html"
    assert context["locations"] == _provider_locations_rows()
    assert context["weekly_slots"][0]["start_time"] == "09:00"
    assert context["weekly_slots"][0]["end_time"] == "12:00"
    assert context["days_of_week_map"] == {
        0: "Sunday",
        1: "Monday",
        2: "Tuesday",
        3: "Wednesday",
        4: "Thursday",
        5: "Friday",
        6: "Saturday",
    }
    assert context["csrf_token_form_field"] == ""
    assert flashes() == []


def test_manage_weekly_schedule_db_error_renders_empty(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.error(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        mysql.connector.Error("boom"),
    )

    resp = client.get("/portal/availability/weekly-schedule")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "weekly_schedule.html"
    assert context["locations"] == []
    assert context["weekly_slots"] == []
    assert flashes() == [
        ("danger", "Error loading weekly schedule data. Please try again later.")
    ]


def test_manage_daily_caps_renders_locations_and_caps(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        rows=_provider_locations_rows(),
    )
    fake_db.on(
        "SELECT doctor_location_id, location_name FROM doctor_locations",
        rows=[{"doctor_location_id": 10, "location_name": "Main Clinic"}],
    )
    fake_db.on(
        "FROM doctor_location_daily_caps cap",
        rows=[
            {"cap_id": 1, "doctor_location_id": 10, "day_of_week": 2, "max_appointments": 5}
        ],
    )

    resp = client.get("/portal/availability/daily-caps")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "daily_caps.html"
    assert context["locations"] == _provider_locations_rows()
    assert context["daily_caps_data"] == [
        {
            "doctor_location_id": 10,
            "location_name": "Main Clinic",
            "caps": [
                None,
                None,
                {"cap_id": 1, "max_appointments": 5},
                None,
                None,
                None,
                None,
            ],
        }
    ]
    assert context["days_of_week_map"][0] == "Sunday"
    assert context["csrf_token_form_field"] == ""
    assert flashes() == []


def test_manage_daily_caps_db_error_renders_empty(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.error(
        "SELECT doctor_location_id, location_name FROM doctor_locations",
        mysql.connector.Error("boom"),
    )

    resp = client.get("/portal/availability/daily-caps")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "daily_caps.html"
    assert context["locations"] == []
    assert context["daily_caps_data"] == []
    assert flashes() == [
        ("danger", "Error loading daily caps data. Please try again later.")
    ]


def test_manage_date_overrides_renders_formatted_overrides(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT doctor_location_id, location_name, address, city, state, phone_number, is_primary FROM doctor_locations",
        rows=_provider_locations_rows(),
    )
    fake_db.on(
        "FROM doctor_availability_overrides dao",
        rows=[
            {
                "override_id": 1,
                "override_date": date(2025, 5, 1),
                "start_time": timedelta(hours=9),
                "end_time": timedelta(hours=17),
                "is_unavailable": 1,
                "reason": "Holiday",
                "doctor_location_id": None,
                "location_name": None,
            }
        ],
    )

    resp = client.get("/portal/availability/date-overrides")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "date_overrides.html"
    assert context["locations"] == _provider_locations_rows()
    assert context["overrides"][0]["override_date"] == "2025-05-01"
    assert context["overrides"][0]["start_time"] == "09:00"
    assert context["overrides"][0]["end_time"] == "17:00"
    assert context["overrides"][0]["location_name"] == "All Locations (General)"
    assert context["csrf_token_form_field"] == ""
    assert flashes() == []


def test_manage_date_overrides_db_error_renders_empty(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.error("FROM doctor_availability_overrides dao", mysql.connector.Error("boom"))

    resp = client.get("/portal/availability/date-overrides")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "date_overrides.html"
    assert context["locations"] == []
    assert context["overrides"] == []
    assert flashes() == [
        ("danger", "Error loading date override data. Please try again later.")
    ]


def test_add_weekly_slot_missing_fields_and_invalid_day_and_times(
    client, login_as, fake_db, flashes
):
    login_as("doctor")

    resp = client.post("/portal/availability/weekly-schedule/add", data={})
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [
        ("danger", "Location, day, start and end times are required.")
    ]
    _clear_flashes(client)

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "7",
            "start_time": "09:00",
            "end_time": "10:00",
        },
    )
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("danger", "Invalid day of the week selected.")]
    _clear_flashes(client)

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "1",
            "start_time": "10:00",
            "end_time": "09:00",
        },
    )
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("danger", "Start time must be before end time.")]
    assert fake_db.queries == []


def test_add_weekly_slot_invalid_time_format_flashes_error(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "1",
            "start_time": "not-a-time",
            "end_time": "10:00",
        },
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("danger", "Invalid time format. Please use HH:MM.")]
    assert fake_db.queries == []


def test_add_weekly_slot_connection_none(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.available = False
    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "1",
            "start_time": "09:00",
            "end_time": "10:00",
        },
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("danger", "Database error: Could not add slot.")]


def test_add_weekly_slot_invalid_location_rolls_back(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one=None,
    )

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "1",
            "start_time": "09:00",
            "end_time": "10:00",
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("danger", "Invalid or unauthorized location selected.")]
    assert fake_db.executed("INSERT INTO doctor_location_availability") == []
    assert fake_db.connections[0].rollbacks == 1


def test_add_weekly_slot_overlap_rolls_back(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"exists": 1},
    )
    fake_db.on("SELECT 1 FROM doctor_location_availability", one={"exists": 1})

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "1",
            "start_time": "09:00",
            "end_time": "10:00",
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [
        (
            "warning",
            "This slot overlaps with an existing one for the selected location and day.",
        )
    ]
    assert fake_db.executed("INSERT INTO doctor_location_availability") == []
    assert sum(conn.rollbacks for conn in fake_db.connections) == 1


def test_add_weekly_slot_success_commits(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"exists": 1},
    )

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "2",
            "start_time": "09:00",
            "end_time": "12:00",
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("success", "Weekly slot added successfully.")]
    assert fake_db.params_for("INSERT INTO doctor_location_availability") == [
        (10, 2, "09:00", "12:00")
    ]
    conn = fake_db.connections[0]
    assert conn.commits == 1
    assert conn.rollbacks == 0
    assert conn.closed is True


def test_add_weekly_slot_db_error_rolls_back(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"exists": 1},
    )
    fake_db.error("INSERT INTO doctor_location_availability", mysql.connector.Error("boom"))

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "2",
            "start_time": "09:00",
            "end_time": "12:00",
        },
    )

    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error: boom")]
    assert fake_db.connections[0].rollbacks == 1


def test_add_weekly_slot_unexpected_error_rolls_back(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.error(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        RuntimeError("boom"),
    )

    resp = client.post(
        "/portal/availability/weekly-schedule/add",
        data={
            "doctor_location_id": "10",
            "day_of_week": "2",
            "start_time": "09:00",
            "end_time": "12:00",
        },
    )

    assert resp.status_code == 302
    assert flashes() == [
        ("danger", "An unexpected error occurred while adding the slot.")
    ]
    assert fake_db.connections[0].rollbacks == 1


def test_delete_weekly_slot_success_and_not_found(
    client, login_as, fake_db, flashes
):
    login_as("doctor")

    resp = client.post("/portal/availability/weekly-schedule/delete/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/weekly-schedule"
    assert flashes() == [("success", "Weekly slot deleted successfully.")]
    assert fake_db.params_for("DELETE dla FROM doctor_location_availability")[0] == (9, 2)
    assert fake_db.connections[0].commits == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.on("DELETE dla FROM doctor_location_availability", rowcount=0)
    resp = client.post("/portal/availability/weekly-schedule/delete/9")
    assert resp.status_code == 302
    assert flashes() == [
        ("warning", "Slot not found or you are not authorized to delete it.")
    ]
    assert fake_db.connections[-1].commits == 1


def test_delete_weekly_slot_error_branches(client, login_as, fake_db, flashes):
    login_as("doctor")

    fake_db.error("DELETE dla FROM doctor_location_availability", mysql.connector.Error("boom"))
    resp = client.post("/portal/availability/weekly-schedule/delete/9")
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error while deleting slot.")]
    assert fake_db.connections[-1].rollbacks == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.error("DELETE dla FROM doctor_location_availability", RuntimeError("boom"))
    resp = client.post("/portal/availability/weekly-schedule/delete/9")
    assert resp.status_code == 302
    assert flashes() == [("danger", "An unexpected error occurred.")]
    assert fake_db.connections[-1].rollbacks == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.available = False
    resp = client.post("/portal/availability/weekly-schedule/delete/9")
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error while deleting slot.")]


def test_save_daily_caps_success(client, login_as, monkeypatch, flashes):
    login_as("doctor")
    calls = []
    monkeypatch.setattr(
        avail_module,
        "get_all_provider_locations",
        lambda provider_id: [{"doctor_location_id": 10, "location_name": "Main"}],
    )

    def fake_add(provider_id, location_id, day, max_appts):
        calls.append(("add", provider_id, location_id, day, max_appts))
        return True, "saved", None

    def fake_delete(provider_id, location_id, day):
        calls.append(("delete", provider_id, location_id, day))
        return True, "cleared"

    monkeypatch.setattr(avail_module, "add_or_update_location_daily_cap", fake_add)
    monkeypatch.setattr(avail_module, "delete_location_daily_cap_by_details", fake_delete)

    resp = client.post(
        "/portal/availability/daily-caps/save",
        data={
            "cap_10_0": "4",
            "cap_10_1": "",
            "cap_10_2": "0",
            "cap_10_3": None,
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/daily-caps"
    assert flashes() == [("success", "Daily caps updated successfully.")]
    assert calls == [
        ("add", 2, 10, 0, 4),
        ("delete", 2, 10, 1),
        ("delete", 2, 10, 2),
    ]


def test_save_daily_caps_collects_errors(
    client, login_as, monkeypatch, flashes
):
    login_as("doctor")
    calls = []
    monkeypatch.setattr(
        avail_module,
        "get_all_provider_locations",
        lambda provider_id: [{"doctor_location_id": 10, "location_name": "Main"}],
    )

    def fake_add(provider_id, location_id, day, max_appts):
        calls.append(("add", day, max_appts))
        if day == 2:
            return False, "save failed", None
        return True, "ok", None

    def fake_delete(provider_id, location_id, day):
        calls.append(("delete", day))
        if day == 3:
            return False, "clear failed"
        return True, "ok"

    monkeypatch.setattr(avail_module, "add_or_update_location_daily_cap", fake_add)
    monkeypatch.setattr(avail_module, "delete_location_daily_cap_by_details", fake_delete)

    resp = client.post(
        "/portal/availability/daily-caps/save",
        data={
            "cap_10_0": "-1",
            "cap_10_1": "abc",
            "cap_10_2": "5",
            "cap_10_3": "0",
            "cap_10_4": "7",
        },
    )

    assert resp.status_code == 302
    assert flashes() == [
        (
            "danger",
            "Some errors occurred while updating daily caps: "
            "Location 'Main', Day 0: Cap must be non-negative.; "
            "Location 'Main', Day 1: Invalid cap value 'abc'.; "
            "Location 'Main', Day 2: save failed; "
            "Location 'Main', Day 3: clear failed",
        )
    ]
    assert calls == [
        ("add", 2, 5),
        ("delete", 3),
        ("add", 4, 7),
    ]


def test_save_daily_caps_outer_exception(
    client, login_as, monkeypatch, flashes
):
    login_as("doctor")

    def boom(provider_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(avail_module, "get_all_provider_locations", boom)

    resp = client.post("/portal/availability/daily-caps/save", data={})

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/daily-caps"
    assert flashes() == [
        ("danger", "An unexpected error occurred while saving caps.")
    ]


def test_add_override_validation_branches(client, login_as, fake_db, flashes):
    login_as("doctor")

    resp = client.post("/portal/availability/date-overrides/add", data={})
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/date-overrides"
    assert flashes() == [("danger", "Override date is required.")]
    _clear_flashes(client)

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={"override_date": "not-a-date"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Invalid override date format. Please use YYYY-MM-DD.")]
    _clear_flashes(client)

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={"override_date": "2025-05-01", "start_time": "bad", "end_time": "10:00"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Invalid time format. Please use HH:MM.")]
    _clear_flashes(client)

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={
            "override_date": "2025-05-01",
            "start_time": "10:00",
            "end_time": "09:00",
        },
    )
    assert flashes() == [("danger", "Start time must be before end time.")]
    _clear_flashes(client)

    for times in (
        {"start_time": "10:00", "end_time": ""},
        {"start_time": "", "end_time": "11:00"},
    ):
        resp = client.post(
            "/portal/availability/date-overrides/add",
            data={"override_date": "2025-05-01", **times},
        )
        assert flashes() == [
            (
                "warning",
                "Both start and end times are required for a partial day override, or leave both blank for a full day override.",
            )
        ]
        _clear_flashes(client)
    assert fake_db.queries == []


def test_add_override_invalid_location(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one=None,
    )

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={
            "override_date": "2025-05-01",
            "doctor_location_id": "5",
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/date-overrides"
    assert flashes() == [("danger", "Invalid or unauthorized location selected.")]
    assert fake_db.executed("INSERT INTO doctor_availability_overrides") == []
    assert fake_db.connections[0].closed is True


def test_add_override_overlap(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM doctor_availability_overrides dao", one={"exists": 1})

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={"override_date": "2025-05-01"},
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/date-overrides"
    assert flashes() == [
        (
            "warning",
            "This override overlaps with an existing one for the selected date and location scope.",
        )
    ]
    assert fake_db.executed("INSERT INTO doctor_availability_overrides") == []


def test_add_override_success_full_day(client, login_as, fake_db, flashes):
    login_as("doctor")

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={
            "override_date": "2025-05-01",
            "is_unavailable": "on",
            "reason": " Holiday ",
        },
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/date-overrides"
    assert flashes() == [("success", "Date override added successfully.")]
    assert fake_db.params_for("INSERT INTO doctor_availability_overrides") == [
        (2, None, "2025-05-01", None, None, True, "Holiday")
    ]
    conn = fake_db.connections[0]
    assert conn.commits == 1
    assert conn.rollbacks == 0


def test_add_override_success_partial_day_with_location(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        one={"exists": 1},
    )

    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={
            "override_date": "2025-05-02",
            "doctor_location_id": "8",
            "start_time": "09:00",
            "end_time": "12:00",
            "is_unavailable": "true",
            "reason": "",
        },
    )

    assert resp.status_code == 302
    assert flashes() == [("success", "Date override added successfully.")]
    assert fake_db.params_for("INSERT INTO doctor_availability_overrides") == [
        (2, 8, "2025-05-02", "09:00", "12:00", True, None)
    ]
    assert fake_db.connections[0].commits == 1


def test_add_override_db_and_unexpected_errors(client, login_as, fake_db, flashes):
    login_as("doctor")

    fake_db.error("INSERT INTO doctor_availability_overrides", mysql.connector.Error("boom"))
    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={"override_date": "2025-05-01"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error: boom")]
    assert fake_db.connections[0].rollbacks == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.error(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s AND is_active = TRUE",
        RuntimeError("boom"),
    )
    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={"override_date": "2025-05-01", "doctor_location_id": "5"},
    )
    assert resp.status_code == 302
    assert flashes() == [
        ("danger", "An unexpected error occurred while adding the override.")
    ]
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.available = False
    resp = client.post(
        "/portal/availability/date-overrides/add",
        data={"override_date": "2025-05-01"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error: Could not add override.")]


def test_delete_override_success_not_found_and_errors(
    client, login_as, fake_db, flashes
):
    login_as("doctor")

    resp = client.post("/portal/availability/date-overrides/delete/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/availability/date-overrides"
    assert flashes() == [("success", "Date override deleted successfully.")]
    assert fake_db.params_for("DELETE FROM doctor_availability_overrides") == [(9, 2)]
    assert fake_db.connections[-1].commits == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.on("DELETE FROM doctor_availability_overrides", rowcount=0)
    resp = client.post("/portal/availability/date-overrides/delete/9")
    assert resp.status_code == 302
    assert flashes() == [
        ("warning", "Override not found or you are not authorized to delete it.")
    ]
    assert fake_db.connections[-1].commits == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.error("DELETE FROM doctor_availability_overrides", mysql.connector.Error("boom"))
    resp = client.post("/portal/availability/date-overrides/delete/9")
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error while deleting override.")]
    assert fake_db.connections[-1].rollbacks == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.error("DELETE FROM doctor_availability_overrides", RuntimeError("boom"))
    resp = client.post("/portal/availability/date-overrides/delete/9")
    assert resp.status_code == 302
    assert flashes() == [("danger", "An unexpected error occurred.")]
    assert fake_db.connections[-1].rollbacks == 1
    _clear_flashes(client)

    fake_db.rules.clear()
    fake_db.available = False
    resp = client.post("/portal/availability/date-overrides/delete/9")
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error while deleting override.")]


# ---------------------------------------------------------------------------
# location_management helpers
# ---------------------------------------------------------------------------

def test_get_doctor_locations_list_formats_datetimes(fake_db):
    rows = [
        _location_row(
            created_at=datetime(2025, 1, 2, 3, 4, 5),
            updated_at=datetime(2025, 2, 3, 4, 5, 6),
        ),
        _location_row(
            doctor_location_id=10,
            created_at="already-a-string",
            updated_at=None,
        ),
    ]
    fake_db.on(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND is_active = TRUE ORDER BY is_primary DESC, location_name ASC",
        rows=rows,
    )

    result = get_doctor_locations_list(2)

    assert result[0]["created_at"] == "2025-01-02 03:04:05"
    assert result[0]["updated_at"] == "2025-02-03 04:05:06"
    assert result[1]["created_at"] == "already-a-string"
    assert result[1]["updated_at"] is None
    assert fake_db.params_for("SELECT * FROM doctor_locations") == [(2,)]
    assert fake_db.connections[0].closed is True


def test_get_doctor_locations_list_failure_branches(fake_db):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        get_doctor_locations_list(2)

    fake_db.available = True
    fake_db.error("SELECT * FROM doctor_locations", mysql.connector.Error("boom"))
    with pytest.raises(mysql.connector.Error):
        get_doctor_locations_list(2)

    fake_db.error("SELECT * FROM doctor_locations", RuntimeError("unexpected"))
    with pytest.raises(RuntimeError):
        get_doctor_locations_list(2)


def test_get_doctor_location_details_formats_datetime_and_not_found(fake_db):
    fake_db.on(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        one=_location_row(),
    )

    result = get_doctor_location_details(2, 9)

    assert result["created_at"] == "2025-01-02 03:04:05"
    assert result["updated_at"] == "2025-02-03 04:05:06"
    assert fake_db.params_for("SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s") == [(2, 9)]

    fake_db.rules.clear()
    fake_db.on(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        one=None,
    )
    assert get_doctor_location_details(2, 9) is None


def test_get_doctor_location_details_failure_branches(fake_db):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        get_doctor_location_details(2, 9)

    fake_db.available = True
    fake_db.error(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        mysql.connector.Error("boom"),
    )
    with pytest.raises(mysql.connector.Error):
        get_doctor_location_details(2, 9)

    fake_db.error(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        RuntimeError("unexpected"),
    )
    with pytest.raises(RuntimeError):
        get_doctor_location_details(2, 9)


# ---------------------------------------------------------------------------
# location_management routes
# ---------------------------------------------------------------------------

def test_manage_locations_page_renders_locations(
    client, login_as, fake_db, render_template_mock
):
    login_as("doctor")
    fake_db.on("SELECT * FROM doctor_locations WHERE doctor_id = %s AND is_active = TRUE ORDER BY", rows=[_location_row()])

    resp = client.get("/portal/locations")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/location_management.html"
    assert context["locations"][0]["created_at"] == "2025-01-02 03:04:05"


def test_manage_locations_page_db_error_renders_empty(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.error("SELECT * FROM doctor_locations WHERE doctor_id = %s AND is_active = TRUE ORDER BY", mysql.connector.Error("boom"))

    resp = client.get("/portal/locations")

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/location_management.html"
    assert context["locations"] == []
    assert flashes() == [
        ("danger", "Could not load location data. Please try again.")
    ]


def test_locations_provider_missing_branches(client, login_as, monkeypatch, flashes):
    login_as("doctor")
    _patch_provider_none(monkeypatch, loc_module)

    resp = client.get("/portal/locations")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/doctor/dashboard"
    assert flashes() == [
        ("danger", "Invalid user session or provider ID not found.")
    ]
    _clear_flashes(client)

    resp = client.get("/portal/locations/9/edit")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("danger", "Invalid user session.")]
    _clear_flashes(client)

    resp = client.post("/portal/locations/add", data={"location_name": "X", "address": "Y"})
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("danger", "Invalid session or provider ID missing.")]
    _clear_flashes(client)

    resp = client.post("/portal/locations/9/update", data={"location_name": "X", "address": "Y"})
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("danger", "Invalid session or provider ID missing.")]
    _clear_flashes(client)

    resp = client.post("/portal/locations/9/delete")
    assert resp.status_code == 401
    assert resp.get_json() == {
        "success": False,
        "message": "Invalid session or provider ID missing.",
    }


def test_add_location_page_renders_empty_form(
    client, login_as, render_template_mock
):
    login_as("doctor")
    resp = client.get("/portal/locations/new")
    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/add_location.html"
    assert context == {"location": {}}


def test_edit_location_page_success_and_not_found(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        one=_location_row(),
    )

    resp = client.get("/portal/locations/9/edit")
    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/edit_location.html"
    assert context["location"]["location_name"] == "Downtown Clinic"
    assert context["location"]["created_at"] == "2025-01-02 03:04:05"

    fake_db.on(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        one=None,
    )
    resp = client.get("/portal/locations/9/edit")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [
        (
            "warning",
            "Location not found or you are not authorized to edit it.",
        )
    ]


def test_edit_location_page_db_error_redirects(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.error(
        "SELECT * FROM doctor_locations WHERE doctor_id = %s AND doctor_location_id = %s AND is_active = TRUE",
        mysql.connector.Error("boom"),
    )

    resp = client.get("/portal/locations/9/edit")

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [
        ("danger", "Could not load location details for editing.")
    ]


@pytest.mark.parametrize(
    "data, expected_error",
    [
        ({}, "Location Name is required."),
        ({"location_name": "Only Name"}, "Address is required."),
    ],
)
def test_add_location_validation_rerenders_form(
    client, login_as, fake_db, render_template_mock, flashes, data, expected_error
):
    login_as("doctor")

    resp = client.post("/portal/locations/add", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/add_location.html"
    assert context == {"location": data, "error": expected_error}
    assert flashes() == [("danger", expected_error)]
    assert fake_db.queries == []


def test_add_location_success_with_primary_resets_others(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    data = _location_form()

    resp = client.post("/portal/locations/add", data=data)

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("success", "Location added successfully.")]
    assert fake_db.params_for("is_primary = FALSE WHERE doctor_id = %s") == [(2,)]
    assert fake_db.params_for("INSERT INTO doctor_locations") == [
        (
            2,
            "Downtown Clinic",
            "1 Main St",
            "Cairo",
            "CA",
            "12345",
            "USA",
            "555-1234",
            True,
            "Parking in rear",
            "https://maps.example/downtown",
        )
    ]
    conn = fake_db.connections[-1]
    assert conn.commits == 1
    assert conn.rollbacks == 0
    assert conn.closed is True


def test_add_location_success_defaults_without_primary(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    data = {"location_name": "Clinic", "address": "Addr"}

    resp = client.post("/portal/locations/add", data=data)

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("success", "Location added successfully.")]
    assert fake_db.executed("is_primary = FALSE WHERE doctor_id = %s") == []
    assert fake_db.params_for("INSERT INTO doctor_locations") == [
        (
            2,
            "Clinic",
            "Addr",
            None,
            None,
            None,
            "United States",
            None,
            False,
            None,
            None,
        )
    ]


def test_add_location_db_error_rolls_back_and_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    data = {"location_name": "Clinic", "address": "Addr"}
    fake_db.error("INSERT INTO doctor_locations", mysql.connector.Error("boom"))

    resp = client.post("/portal/locations/add", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/add_location.html"
    assert context == {"location": data, "error": "Database error."}
    assert flashes() == [
        ("danger", "Database error adding location. Please try again.")
    ]
    conn = fake_db.connections[-1]
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_add_location_connection_none_rerenders_db_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    data = {"location_name": "Clinic", "address": "Addr"}
    fake_db.available = False

    resp = client.post("/portal/locations/add", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/add_location.html"
    assert context == {"location": data, "error": "Database error."}
    assert flashes() == [
        ("danger", "Database error adding location. Please try again.")
    ]


def test_add_location_unexpected_error_rolls_back_and_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    data = _location_form()
    fake_db.error(
        "UPDATE doctor_locations SET is_primary = FALSE WHERE doctor_id = %s",
        RuntimeError("boom"),
    )

    resp = client.post("/portal/locations/add", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/add_location.html"
    assert context == {"location": data, "error": "Unexpected error."}
    assert flashes() == [
        ("danger", "An unexpected error occurred. Please try again.")
    ]
    assert fake_db.connections[-1].rollbacks == 1


@pytest.mark.parametrize(
    "data, expected_error",
    [
        ({}, "Location Name is required."),
        ({"location_name": "Only Name"}, "Address is required."),
    ],
)
def test_update_location_validation_rerenders_form(
    client, login_as, fake_db, render_template_mock, flashes, data, expected_error
):
    login_as("doctor")

    resp = client.post("/portal/locations/9/update", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/edit_location.html"
    assert context == {
        "location": {**data, "doctor_location_id": 9},
        "error": expected_error,
    }
    assert flashes() == [("danger", expected_error)]
    assert fake_db.queries == []


def test_update_location_not_authorized_rolls_back(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        one=None,
    )

    resp = client.post(
        "/portal/locations/9/update",
        data={"location_name": "Clinic", "address": "Addr"},
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [
        ("warning", "Location not found or not authorized for update.")
    ]
    assert fake_db.executed("UPDATE doctor_locations SET") == []
    conn = fake_db.connections[-1]
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_update_location_success_without_primary(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        one={"exists": 1},
    )

    resp = client.post(
        "/portal/locations/9/update",
        data={"location_name": "Clinic", "address": "Addr"},
    )

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("success", "Location updated successfully.")]
    assert (
        fake_db.executed("is_primary = FALSE WHERE doctor_id = %s AND doctor_location_id != %s")
        == []
    )
    assert fake_db.params_for("location_name = %s, address = %s") == [
        (
            "Clinic",
            "Addr",
            None,
            None,
            None,
            "United States",
            None,
            False,
            None,
            None,
            9,
            2,
        )
    ]
    conn = fake_db.connections[-1]
    assert conn.commits == 1
    assert conn.rollbacks == 0
    assert conn.closed is True


def test_update_location_success_with_primary(
    client, login_as, fake_db, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        one={"exists": 1},
    )
    data = _location_form()

    resp = client.post("/portal/locations/9/update", data=data)

    assert resp.status_code == 302
    assert resp.headers["Location"] == "/portal/locations"
    assert flashes() == [("success", "Location updated successfully.")]
    assert fake_db.params_for("is_primary = FALSE WHERE doctor_id = %s AND doctor_location_id != %s") == [
        (2, 9)
    ]
    assert fake_db.params_for("location_name = %s, address = %s") == [
        (
            "Downtown Clinic",
            "1 Main St",
            "Cairo",
            "CA",
            "12345",
            "USA",
            "555-1234",
            True,
            "Parking in rear",
            "https://maps.example/downtown",
            9,
            2,
        )
    ]
    assert fake_db.connections[-1].commits == 1


def test_update_location_db_error_rolls_back_and_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        one={"exists": 1},
    )
    data = {"location_name": "Clinic", "address": "Addr"}
    fake_db.error("location_name = %s, address = %s", mysql.connector.Error("boom"))

    resp = client.post("/portal/locations/9/update", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/edit_location.html"
    assert context == {
        "location": {**data, "doctor_location_id": 9},
        "error": "Database error.",
    }
    assert flashes() == [
        ("danger", "Database error updating location. Please try again.")
    ]
    conn = fake_db.connections[-1]
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_update_location_unexpected_error_rolls_back_and_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    data = {"location_name": "Clinic", "address": "Addr"}
    fake_db.error(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        RuntimeError("boom"),
    )

    resp = client.post("/portal/locations/9/update", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/edit_location.html"
    assert context == {
        "location": {**data, "doctor_location_id": 9},
        "error": "Unexpected error.",
    }
    assert flashes() == [
        ("danger", "An unexpected error occurred. Please try again.")
    ]
    assert fake_db.connections[-1].rollbacks == 1


def test_update_location_connection_none_rerenders(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("doctor")
    data = {"location_name": "Clinic", "address": "Addr"}
    fake_db.available = False

    resp = client.post("/portal/locations/9/update", data=data)

    assert resp.status_code == 200
    template, context = _rendered(render_template_mock)
    assert template == "Doctor_Portal/locations/edit_location.html"
    assert context == {
        "location": {**data, "doctor_location_id": 9},
        "error": "Database error.",
    }
    assert flashes() == [
        ("danger", "Database error updating location. Please try again.")
    ]


def test_delete_location_success(client, login_as, fake_db):
    login_as("doctor")

    resp = client.post("/portal/locations/9/delete")

    assert resp.status_code == 200
    assert resp.get_json() == {
        "success": True,
        "message": "Location deleted successfully.",
    }
    assert fake_db.params_for("DELETE FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s") == [
        (9, 2)
    ]
    conn = fake_db.connections[-1]
    assert conn.commits == 1
    assert conn.rollbacks == 0
    assert conn.closed is True


@pytest.mark.parametrize(
    "exists_row, expected_status",
    [
        ({"exists": 1}, 403),
        (None, 404),
    ],
)
def test_delete_location_not_found_or_not_authorized(
    client, login_as, fake_db, exists_row, expected_status
):
    login_as("doctor")
    fake_db.on(
        "DELETE FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        rowcount=0,
    )
    fake_db.on(
        "SELECT 1 FROM doctor_locations WHERE doctor_location_id = %s",
        one=exists_row,
    )

    resp = client.post("/portal/locations/9/delete")

    assert resp.status_code == expected_status
    assert resp.get_json() == {
        "success": False,
        "message": "Location not found or not authorized for deletion.",
    }
    conn = fake_db.connections[-1]
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_delete_location_fk_constraint_returns_409(client, login_as, fake_db):
    login_as("doctor")
    fake_db.error(
        "DELETE FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        mysql.connector.Error(errno=1451, msg="fk"),
    )

    resp = client.post("/portal/locations/9/delete")

    assert resp.status_code == 409
    assert resp.get_json() == {
        "success": False,
        "message": "Cannot delete location: it's currently in use (e.g., by appointments or availability schedules). Please update those records first.",
    }
    assert fake_db.connections[-1].rollbacks == 1


def test_delete_location_error_branches(client, login_as, fake_db):
    login_as("doctor")

    fake_db.error(
        "DELETE FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        mysql.connector.Error(errno=9999, msg="boom"),
    )
    resp = client.post("/portal/locations/9/delete")
    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "Database error deleting location.",
    }
    assert fake_db.connections[-1].rollbacks == 1

    fake_db.rules.clear()
    fake_db.error(
        "DELETE FROM doctor_locations WHERE doctor_location_id = %s AND doctor_id = %s",
        RuntimeError("boom"),
    )
    resp = client.post("/portal/locations/9/delete")
    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "An unexpected error occurred.",
    }
    assert fake_db.connections[-1].rollbacks == 1

    fake_db.rules.clear()
    fake_db.available = False
    resp = client.post("/portal/locations/9/delete")
    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "Database connection error.",
    }
