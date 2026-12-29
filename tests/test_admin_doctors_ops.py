import datetime
import io
import os
import re
from types import SimpleNamespace

import mysql.connector
import pytest

import routes.Admin_Portal.Appointments as appointments_mod
import routes.Admin_Portal.Dashboard as dashboard_mod
import routes.Admin_Portal.Doctors_Management as dm
import routes.Admin_Portal.Registiration_Approval_System as ras
import routes.Admin_Portal.search_users as search_mod
from routes.login import User


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def ctx(app):
    with app.app_context():
        yield


def _render_call(mock):
    assert mock.call_count == 1
    return mock.call_args.args[0], mock.call_args.kwargs


def _bad_admin_user(user_id="abc"):
    return User({
        "user_id": user_id,
        "username": "adminuser",
        "email": "admin@example.com",
        "user_type": "admin",
        "account_status": "active",
        "first_name": "Admin",
        "last_name": "User",
    })


def _basic_user(user_id=2, user_type="doctor"):
    return {
        "user_id": user_id,
        "username": "druser",
        "first_name": "Dee",
        "last_name": "Ray",
        "user_type": user_type,
    }


def _doctor_detail(**overrides):
    data = {
        "user_id": 2,
        "username": "druser",
        "first_name": "Dee",
        "last_name": "Ray",
        "email": "dr@example.com",
        "phone": "555",
        "account_status": "active",
        "user_type": "doctor",
        "user_created_at": datetime.datetime(2020, 1, 1, 9, 0),
        "user_updated_at": datetime.datetime(2020, 1, 2, 9, 0),
        "license_number": "LIC1",
        "license_state": "NY",
        "license_expiration": datetime.date(2030, 1, 2),
        "npi_number": "NPI1",
        "medical_school": "Med U",
        "graduation_year": 2015,
        "certifications": "Board",
        "biography": "Bio",
        "clinic_address": "1 Main St",
        "accepting_new_patients": 1,
        "verification_status": "approved",
        "approval_date": datetime.date(2020, 2, 2),
        "specialization_id": 20,
        "specialization_name": "Cardio",
        "department_id": 10,
        "department_name": "Medicine",
        "profile_photo_url": "uploads/profile/p.png",
    }
    data.update(overrides)
    return data


def _register_doctor_details(fake_db, doctor=True, documents=None):
    if doctor is not False:
        doc = _doctor_detail() if doctor is True else doctor
        fake_db.on(
            "WHERE u.user_id = %s AND u.user_type = 'doctor'",
            one=doc,
        )
    fake_db.on("FROM doctor_documents WHERE doctor_id", rows=documents or [])


def _register_doctor_list(fake_db, total=0, rows=None):
    fake_db.on("as total", one={"total": total})
    fake_db.on("LIMIT %s OFFSET %s", rows=rows or [])


def _register_step2_lookup(fake_db, user_type="doctor", present=True, with_details=None):
    if present:
        fake_db.on(
            "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
            one=_basic_user(user_type=user_type),
        )
    fake_db.on(
        "FROM specializations ORDER BY name",
        rows=[{"specialization_id": 20, "name": "Cardio", "department_id": 10}],
    )
    fake_db.on(
        "FROM departments ORDER BY name",
        rows=[{"department_id": 10, "name": "Medicine"}],
    )
    if with_details is not None:
        fake_db.on(
            "WHERE u.user_id = %s AND u.user_type = 'doctor'",
            one=with_details,
        )
        fake_db.on("FROM doctor_documents WHERE doctor_id", rows=[])


def _step2_form(**overrides):
    form = {
        "department_id": "10",
        "specialization_id": "20",
        "license_number": "LIC1",
        "license_state": "NY",
        "license_expiration": "2030-01-02",
        "npi_number": "1234567890",
        "medical_school": "Med U",
        "graduation_year": "2015",
        "certifications": "Board",
        "biography": "Bio",
        "clinic_address": "1 Main St",
        "accepting_new_patients": "on",
    }
    form.update(overrides)
    return form


def _edit_form(**overrides):
    form = {
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane@example.com",
        "phone": "555",
        "account_status": "active",
        "verification_status": "approved",
        "department_id": "10",
        "specialization_id": "20",
        "license_number": "LIC1",
        "license_state": "NY",
        "license_expiration": "2030-01-02",
        "npi_number": "123",
        "medical_school": "Med U",
        "graduation_year": "2015",
        "certifications": "Board",
        "biography": "Bio",
        "clinic_address": "1 Main St",
        "accepting_new_patients": "on",
    }
    form.update(overrides)
    return form


def _enum_literal(values):
    return "enum(" + ",".join("'" + v + "'" for v in values) + ")"


def _register_edit_enums(
    fake_db,
    account_values=("active", "inactive", "suspended", "pending"),
    verification_values=("pending", "approved", "rejected", "pending_info"),
):
    fake_db.on(
        lambda sql, params: "INFORMATION_SCHEMA.COLUMNS" in sql and params[2] == "account_status",
        one=(_enum_literal(account_values),),
    )
    fake_db.on(
        lambda sql, params: "INFORMATION_SCHEMA.COLUMNS" in sql and params[2] == "verification_status",
        one=(_enum_literal(verification_values),),
    )


def _register_edit_common(
    fake_db,
    doctor=True,
    spec_rows=None,
    dept_rows=None,
    documents=None,
    account_values=("active", "inactive", "suspended", "pending"),
    verification_values=("pending", "approved", "rejected", "pending_info"),
):
    _register_edit_enums(fake_db, account_values=account_values, verification_values=verification_values)
    fake_db.on(
        "FROM specializations ORDER BY name",
        rows=spec_rows if spec_rows is not None else [
            {"specialization_id": 20, "name": "Cardio", "department_id": 10},
        ],
    )
    fake_db.on(
        "FROM departments ORDER BY name",
        rows=dept_rows if dept_rows is not None else [
            {"department_id": 10, "name": "Medicine"},
        ],
    )
    _register_doctor_details(fake_db, doctor=doctor, documents=documents)


def _register_step2_submit_base(fake_db):
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=_basic_user(),
    )
    fake_db.on(
        "FROM specializations ORDER BY name",
        rows=[{"specialization_id": 20, "name": "Cardio", "department_id": 10}],
    )
    fake_db.on(
        "FROM departments ORDER BY name",
        rows=[{"department_id": 10, "name": "Medicine"}],
    )


def _registration_row(**overrides):
    row = {
        "id": 7,
        "first_name": "New",
        "last_name": "Doc",
        "email": "newdoc@example.com",
        "username": "newdoc",
        "specialization_name": "Cardio",
        "department_name": "Medicine",
        "license_number": "LIC1",
        "license_state": "NY",
        "license_expiration": datetime.date(2030, 1, 2),
        "date_submitted": datetime.datetime(2025, 1, 1, 10, 0),
        "status": "pending",
        "date_processed": None,
        "user_id": None,
    }
    row.update(overrides)
    return row


def _pending_reg(**overrides):
    row = {
        "id": 7,
        "username": "newdoc",
        "email": "newdoc@example.com",
        "password": "hashedpw",
        "first_name": "New",
        "last_name": "Doc",
        "phone": "555",
        "country": "Egypt",
        "department_id": 10,
        "specialization_id": 20,
        "license_number": "LIC1",
        "license_state": "NY",
        "license_expiration": datetime.date(2030, 1, 2),
    }
    row.update(overrides)
    return row


def _register_reg_list(fake_db, total=0, rows=None, stats_rows=None):
    fake_db.on("SELECT COUNT(pr.id) as total", one={"total": total})
    fake_db.on("LIMIT %s OFFSET %s", rows=rows or [])
    fake_db.on(
        "SELECT status, COUNT(*) as count FROM pending_registrations",
        rows=stats_rows or [],
    )


def _register_approve_rules(
    fake_db,
    reg=None,
    duplicate=False,
    insert_lastrowid=77,
    update_doctor_rowcount=1,
    update_pending_rowcount=1,
):
    if reg is not None:
        fake_db.on("pr.password", one=reg)
    fake_db.on(
        "SELECT user_id FROM users WHERE email = %s OR username = %s",
        one={"user_id": 3} if duplicate else None,
    )
    fake_db.on("INSERT INTO users", lastrowid=insert_lastrowid)
    fake_db.on("UPDATE doctors", rowcount=update_doctor_rowcount)
    fake_db.on("UPDATE pending_registrations", rowcount=update_pending_rowcount)


def _register_reject_rules(fake_db, reg_info=None, update_rowcount=1):
    if reg_info is not None:
        fake_db.on("SELECT id, username, email, status, user_id", one=reg_info)
    fake_db.on("UPDATE pending_registrations", rowcount=update_rowcount)


def _dashboard_lists():
    return {
        "user_type_distribution": [{"user_type": "doctor", "count": 12}],
        "appointment_status_stats": [{"status": "scheduled", "count": 6}],
        "monthly_appointments": [{"month": "2025-01", "count": 9}],
        "appointments": [{"appointment_id": 1, "patient_name": "P User", "doctor_name": "D User"}],
        "newest_users": [{"user_id": 3, "name": "New User", "user_type": "patient"}],
    }


def _register_dashboard(fake_db, counts=None, lists=None):
    counts = counts or {}
    lists = lists or {}
    fake_db.on("count(user_id) as count from doctors", one={"count": counts.get("total_doctors", 0)})
    fake_db.on("count(user_id) as count from patients", one={"count": counts.get("total_patients", 0)})
    fake_db.on("date(appointment_date) = curdate()", one={"count": counts.get("appointments_today", 0)})
    fake_db.on("status = 'scheduled'", one={"count": counts.get("pending_appointment_approvals", 0)})
    fake_db.on("verification_status = 'pending'", one={"count": counts.get("pending_doctor_verification", 0)})
    fake_db.on("account_status = 'active'", one={"count": counts.get("active_users", 0)})
    fake_db.on("group by user_type", rows=lists.get("user_type_distribution", []))
    fake_db.on("group by status", rows=lists.get("appointment_status_stats", []))
    fake_db.on("date_format(appointment_date", rows=lists.get("monthly_appointments", []))
    fake_db.on("from appointments a", rows=lists.get("appointments", []))
    fake_db.on("from users u order by u.created_at", rows=lists.get("newest_users", []))


def _is_summary_type_query(sql, params):
    s = sql.lower()
    return (
        "coalesce(at.type_name" in s
        and "where a.appointment_date between" in s
        and "a.status = 'canceled'" not in s
    )


def _is_cancellation_type_query(sql, params):
    s = sql.lower()
    return "a.status = 'canceled'" in s and "group by at.type_name" in s


def _is_cancellation_doctor_query(sql, params):
    s = sql.lower()
    return "a.status = 'canceled'" in s and "group by a.doctor_id" in s


def _register_summary_report_rules(fake_db, status_rows=None, type_rows=None):
    fake_db.on(
        "SELECT status, COUNT(*) as count FROM appointments WHERE appointment_date BETWEEN",
        rows=status_rows or [],
    )
    fake_db.on(_is_summary_type_query, rows=type_rows or [])


def _register_user_search(fake_db, total=0, rows=None):
    fake_db.on("SELECT COUNT(user_id) as total", one={"total": total})
    fake_db.on(
        "ORDER BY user_type ASC, last_name ASC, first_name ASC",
        rows=rows or [],
    )


# ---------------------------------------------------------------------------
# Doctors_Management.py - helpers
# ---------------------------------------------------------------------------

def test_generate_secure_filesystem_name_sanitizes_and_preserves_extension():
    name = dm.generate_secure_filesystem_name("../evil report.PDF")
    prefix, rest = name.split("_", 1)
    assert re.fullmatch(r"[0-9a-f]{32}", prefix)
    assert rest == "evil_report.PDF"


def test_generate_secure_filesystem_name_empty_becomes_file():
    name = dm.generate_secure_filesystem_name("")
    prefix, rest = name.split("_", 1)
    assert re.fullmatch(r"[0-9a-f]{32}", prefix)
    assert rest == "file"


def test_generate_secure_filesystem_name_only_dots_becomes_file():
    name = dm.generate_secure_filesystem_name("....")
    assert re.fullmatch(r"[0-9a-f]{32}_file", name)


def test_generate_secure_filesystem_name_truncates_long_base():
    name = dm.generate_secure_filesystem_name("a" * 150 + ".pdf")
    assert name.split("_", 1)[1] == "a" * 100 + ".pdf"


def test_generate_secure_filesystem_name_is_unique():
    first = dm.generate_secure_filesystem_name("report.pdf")
    second = dm.generate_secure_filesystem_name("report.pdf")
    assert first != second


def test_generate_secure_filesystem_name_without_extension():
    name = dm.generate_secure_filesystem_name("README")
    assert name.split("_", 1)[1] == "README"


@pytest.mark.parametrize(
    "email",
    [
        "user@example.com",
        "first.last+tag@sub.domain.co",
        "USER_1@EXAMPLE.ORG",
    ],
)
def test_is_valid_email_accepts(email):
    assert dm.is_valid_email(email) is True


@pytest.mark.parametrize(
    "email",
    [
        None,
        "",
        "plain",
        "user@",
        "@example.com",
        "user@domain",
        "user@domain.c",
        "user @example.com",
        "user@dom ain.com",
    ],
)
def test_is_valid_email_rejects(email):
    assert dm.is_valid_email(email) is False


@pytest.mark.parametrize(
    "user_id,expected",
    [
        ("42", 42),
        (7, 7),
        (None, None),
        ("", None),
        ("abc", None),
    ],
)
def test_get_current_user_id_int(monkeypatch, user_id, expected):
    monkeypatch.setattr(dm, "current_user", SimpleNamespace(id=user_id))
    assert dm.get_current_user_id_int() == expected


def test_get_current_user_id_int_missing_id_attribute(monkeypatch):
    monkeypatch.setattr(dm, "current_user", SimpleNamespace())
    assert dm.get_current_user_id_int() is None


def test_get_enum_values_parses_enum(fake_db, ctx):
    fake_db.on(
        "INFORMATION_SCHEMA.COLUMNS",
        one=("enum('license','certification','other')",),
    )
    assert dm.get_enum_values("doctor_documents", "document_type") == [
        "license", "certification", "other",
    ]
    assert fake_db.params_for("INFORMATION_SCHEMA.COLUMNS") == [
        ("Health_Guide", "doctor_documents", "document_type"),
    ]
    assert fake_db.connections[0].closed is True


def test_get_enum_values_non_enum_column_uses_defaults(fake_db, ctx):
    fake_db.on("INFORMATION_SCHEMA.COLUMNS", one=("varchar(50)",))
    assert dm.get_enum_values("users", "account_status") == dm.DEFAULT_ACCOUNT_STATUSES
    assert dm.get_enum_values("doctors", "verification_status") == dm.DEFAULT_VERIFICATION_STATUSES
    assert dm.get_enum_values("doctor_documents", "document_type") == dm.VALID_DOCUMENT_TYPES
    assert dm.get_enum_values("unknown", "column") == []


def test_get_enum_values_missing_row_uses_defaults(fake_db, ctx):
    assert dm.get_enum_values("users", "account_status") == dm.DEFAULT_ACCOUNT_STATUSES
    assert dm.get_enum_values("doctors", "verification_status") == dm.DEFAULT_VERIFICATION_STATUSES
    assert dm.get_enum_values("doctor_documents", "document_type") == dm.VALID_DOCUMENT_TYPES
    assert dm.get_enum_values("unknown", "column") == []


def test_get_enum_values_db_error_uses_defaults(fake_db, ctx):
    fake_db.error("INFORMATION_SCHEMA.COLUMNS", mysql.connector.Error(errno=9999, msg="enum fail"))
    assert dm.get_enum_values("users", "account_status") == dm.DEFAULT_ACCOUNT_STATUSES
    assert dm.get_enum_values("doctors", "verification_status") == dm.DEFAULT_VERIFICATION_STATUSES
    assert dm.get_enum_values("doctor_documents", "document_type") == dm.VALID_DOCUMENT_TYPES
    assert dm.get_enum_values("other", "other") == []
    assert all(conn.closed for conn in fake_db.connections)


def test_get_enum_values_connection_unavailable_uses_defaults(fake_db, ctx):
    fake_db.available = False
    assert dm.get_enum_values("users", "account_status") == dm.DEFAULT_ACCOUNT_STATUSES
    assert dm.get_enum_values("doctors", "verification_status") == dm.DEFAULT_VERIFICATION_STATUSES
    assert dm.get_enum_values("doctor_documents", "document_type") == dm.VALID_DOCUMENT_TYPES
    assert dm.get_enum_values("other", "other") == []


def test_get_enum_values_without_database_name_uses_defaults(monkeypatch, ctx):
    class StubConnection:
        database = None

        def __init__(self):
            self.closed = False

        def is_connected(self):
            return not self.closed

        def cursor(self, **kwargs):
            raise AssertionError("cursor must not be used without a database name")

        def close(self):
            self.closed = True

    connection = StubConnection()
    monkeypatch.setattr(dm, "get_db_connection", lambda: connection)
    assert dm.get_enum_values("users", "account_status") == dm.DEFAULT_ACCOUNT_STATUSES
    assert dm.get_enum_values("doctors", "verification_status") == dm.DEFAULT_VERIFICATION_STATUSES
    assert dm.get_enum_values("doctor_documents", "document_type") == dm.VALID_DOCUMENT_TYPES
    assert dm.get_enum_values("other", "other") == []
    assert connection.closed is True


def test_get_enum_values_without_database_name_falls_back_to_config(monkeypatch, app, ctx):
    monkeypatch.setitem(app.config, "MYSQL_DB", "ConfiguredDB")

    class StubCursor:
        def __init__(self):
            self.executed = None
            self.closed = False

        def execute(self, sql, params=None):
            self.executed = (sql, params)

        def fetchone(self):
            return ("enum('one','two')",)

        def close(self):
            self.closed = True

    class StubConnection:
        database = None

        def __init__(self):
            self.cursor_obj = StubCursor()
            self.closed = False

        def is_connected(self):
            return not self.closed

        def cursor(self, **kwargs):
            return self.cursor_obj

        def close(self):
            self.closed = True

    connection = StubConnection()
    monkeypatch.setattr(dm, "get_db_connection", lambda: connection)
    assert dm.get_enum_values("users", "account_status") == ["one", "two"]
    assert connection.cursor_obj.executed[1] == ("ConfiguredDB", "users", "account_status")
    assert connection.cursor_obj.closed is True
    assert connection.closed is True


def test_get_all_specializations_success(fake_db, ctx):
    rows = [{"specialization_id": 1, "name": "Cardio", "department_id": 10}]
    fake_db.on("FROM specializations ORDER BY name", rows=rows)
    assert dm.get_all_specializations() == rows
    assert "FROM specializations ORDER BY name" in fake_db.executed()[0]
    assert fake_db.connections[0].closed is True


def test_get_all_specializations_error_returns_empty(fake_db, ctx):
    fake_db.error("FROM specializations ORDER BY name", mysql.connector.Error(errno=9999, msg="spec fail"))
    assert dm.get_all_specializations() == []
    assert fake_db.connections[0].closed is True


def test_get_all_specializations_connection_unavailable(fake_db, ctx):
    fake_db.available = False
    assert dm.get_all_specializations() == []


def test_get_all_departments_success(fake_db, ctx):
    rows = [{"department_id": 10, "name": "Medicine"}]
    fake_db.on("FROM departments ORDER BY name", rows=rows)
    assert dm.get_all_departments() == rows
    assert fake_db.connections[0].closed is True


def test_get_all_departments_error_returns_empty(fake_db, ctx):
    fake_db.error("FROM departments ORDER BY name", mysql.connector.Error(errno=9999, msg="dept fail"))
    assert dm.get_all_departments() == []
    assert fake_db.connections[0].closed is True


def test_get_all_departments_connection_unavailable(fake_db, ctx):
    fake_db.available = False
    assert dm.get_all_departments() == []


def test_get_doctor_details_success_formats_fields(fake_db, ctx):
    doctor = _doctor_detail()
    documents = [{"document_id": 1, "document_type": "license", "file_name": "lic.pdf"}]
    _register_doctor_details(fake_db, doctor=doctor, documents=documents)
    result = dm.get_doctor_details(2)
    assert result is not None
    assert result["user_id"] == 2
    assert result["license_expiration_formatted"] == "2030-01-02"
    assert result["profile_photo_url"] == "uploads/profile/p.png"
    assert result["documents"] == documents
    assert fake_db.params_for("WHERE u.user_id = %s AND u.user_type = 'doctor'") == [(2,)]
    assert fake_db.params_for("FROM doctor_documents WHERE doctor_id") == [(2,)]
    assert fake_db.connections[0].closed is True


def test_get_doctor_details_empty_photo_and_no_expiration(fake_db, ctx):
    doctor = _doctor_detail(profile_photo_url="", license_expiration=None)
    _register_doctor_details(fake_db, doctor=doctor)
    result = dm.get_doctor_details(2)
    assert result["profile_photo_url"] is None
    assert result["license_expiration_formatted"] == ""
    assert result["documents"] == []


def test_get_doctor_details_not_found(fake_db, ctx):
    assert dm.get_doctor_details(999) is None
    assert len(fake_db.executed()) == 1
    assert fake_db.connections[0].closed is True


def test_get_doctor_details_db_error_returns_none(fake_db, ctx):
    fake_db.error(
        "WHERE u.user_id = %s AND u.user_type = 'doctor'",
        mysql.connector.Error(errno=9999, msg="detail fail"),
    )
    assert dm.get_doctor_details(2) is None
    assert fake_db.connections[0].closed is True


def test_get_doctor_details_document_query_error_returns_none(fake_db, ctx):
    _register_doctor_details(fake_db, doctor=_doctor_detail())
    fake_db.error("FROM doctor_documents WHERE doctor_id", mysql.connector.Error(errno=9999, msg="docs fail"))
    assert dm.get_doctor_details(2) is None
    assert fake_db.connections[0].closed is True


def test_get_doctor_details_connection_unavailable(fake_db, ctx):
    fake_db.available = False
    assert dm.get_doctor_details(2) is None


def test_get_user_basic_info_success(fake_db, ctx):
    user = _basic_user()
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=user,
    )
    assert dm.get_user_basic_info(2, "doctor") == user
    assert fake_db.params_for("SELECT user_id, username, first_name, last_name, user_type") == [(2,)]
    assert fake_db.connections[0].closed is True


def test_get_user_basic_info_type_mismatch_returns_none(fake_db, ctx):
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=_basic_user(user_type="patient"),
    )
    assert dm.get_user_basic_info(2, "doctor") is None


def test_get_user_basic_info_not_found(fake_db, ctx):
    assert dm.get_user_basic_info(2) is None


def test_get_user_basic_info_db_error_returns_none(fake_db, ctx):
    fake_db.error(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        mysql.connector.Error(errno=9999, msg="basic fail"),
    )
    assert dm.get_user_basic_info(2) is None


def test_get_user_basic_info_connection_unavailable(fake_db, ctx):
    fake_db.available = False
    assert dm.get_user_basic_info(2) is None


# ---------------------------------------------------------------------------
# Doctors_Management.py - authorization
# ---------------------------------------------------------------------------

DOCTOR_ROUTES = [
    ("GET", "/admin/doctors"),
    ("GET", "/admin/doctors/view/2"),
    ("GET", "/admin/doctors/add/step1"),
    ("POST", "/admin/doctors/add/step1"),
    ("GET", "/admin/doctors/add/step2/2"),
    ("POST", "/admin/doctors/add/step2/submit/2"),
    ("GET", "/admin/doctors/edit/2"),
    ("POST", "/admin/doctors/edit/2"),
    ("POST", "/admin/doctors/upload-document/2"),
    ("POST", "/admin/doctors/delete-document/3"),
    ("GET", "/admin/doctors/delete/2/confirm"),
    ("POST", "/admin/doctors/delete/2"),
]


@pytest.mark.parametrize("method,path", DOCTOR_ROUTES)
def test_doctor_routes_require_login(client, method, path):
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


@pytest.mark.parametrize("role", ["patient", "doctor"])
@pytest.mark.parametrize("method,path", DOCTOR_ROUTES)
def test_doctor_routes_deny_non_admin(client, login_as, flashes, role, method, path):
    login_as(role)
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert flashes() == [("danger", "Access denied")]


# ---------------------------------------------------------------------------
# Doctors_Management.py - index
# ---------------------------------------------------------------------------

def test_doctors_index_success_defaults(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    rows = [{"user_id": 2, "first_name": "Dee", "last_name": "Ray"}]
    _register_doctor_list(fake_db, total=3, rows=rows)
    resp = client.get("/admin/doctors")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Doctors/view_doctors.html"
    assert kwargs == {
        "doctors": rows,
        "page": 1,
        "total_pages": 1,
        "total_items": 3,
        "search_term": "",
        "sort_by": "last_name",
        "sort_order": "asc",
    }
    assert fake_db.params_for("as total") == [()]
    assert fake_db.params_for("LIMIT %s OFFSET %s") == [(10, 0)]
    assert fake_db.executed("ORDER BY u.last_name asc")
    assert fake_db.connections[0].closed is True


def test_doctors_index_search_pagination_and_sort(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_doctor_list(fake_db, total=25, rows=[])
    resp = client.get("/admin/doctors?q=cardio&page=2&sort_by=specialization&sort_order=DESC")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["search_term"] == "cardio"
    assert kwargs["page"] == 2
    assert kwargs["total_pages"] == 3
    assert kwargs["total_items"] == 25
    assert kwargs["sort_by"] == "specialization"
    assert kwargs["sort_order"] == "desc"
    like_params = tuple(["%cardio%"] * 9)
    assert fake_db.params_for("as total") == [like_params]
    assert fake_db.params_for("LIMIT %s OFFSET %s") == [like_params + (10, 10)]
    assert fake_db.executed("ORDER BY s.name desc")


@pytest.mark.parametrize(
    "sort_by,expected_column",
    [
        ("first_name", "u.first_name"),
        ("last_name", "u.last_name"),
        ("email", "u.email"),
        ("specialization", "s.name"),
        ("specialization_name", "s.name"),
        ("department", "dep.name"),
        ("department_name", "dep.name"),
        ("license_number", "d.license_number"),
        ("verification_status", "d.verification_status"),
        ("created_at", "u.created_at"),
        ("account_status", "u.account_status"),
        ("not_a_column", "u.last_name"),
    ],
)
def test_doctors_index_sort_column_mapping(
    client, login_as, fake_db, render_template_mock, sort_by, expected_column
):
    login_as("admin")
    _register_doctor_list(fake_db, total=0, rows=[])
    client.get(f"/admin/doctors?sort_by={sort_by}")
    assert fake_db.executed(f"ORDER BY {expected_column} asc")


def test_doctors_index_invalid_sort_order_defaults_to_asc(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_doctor_list(fake_db, total=0, rows=[])
    client.get("/admin/doctors?sort_order=sideways")
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["sort_order"] == "asc"
    assert fake_db.executed("ORDER BY u.last_name asc")


def test_doctors_index_mysql_error_flashes_and_renders_defaults(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error("as total", mysql.connector.Error(errno=9999, msg="list boom"))
    resp = client.get("/admin/doctors")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error fetching doctors: 9999: list boom")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Doctors/view_doctors.html"
    assert kwargs["doctors"] == []
    assert kwargs["total_items"] == 0
    assert kwargs["total_pages"] == 0
    assert fake_db.connections[0].closed is True


def test_doctors_index_connection_unavailable_flashes(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.get("/admin/doctors")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error fetching doctors: DB connection failed")]
    assert render_template_mock.call_count == 1


# ---------------------------------------------------------------------------
# Doctors_Management.py - view_doctor
# ---------------------------------------------------------------------------

def test_view_doctor_not_found_redirects(client, login_as, fake_db, render_template_mock, flashes):
    login_as("admin")
    resp = client.get("/admin/doctors/view/999")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor not found.")]
    render_template_mock.assert_not_called()


def test_view_doctor_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    doctor = _doctor_detail()
    documents = [{"document_id": 1, "document_type": "license", "file_name": "lic.pdf"}]
    _register_doctor_details(fake_db, doctor=doctor, documents=documents)
    fake_db.on("INFORMATION_SCHEMA.COLUMNS", one=("enum('license','certification','identity')",))
    resp = client.get("/admin/doctors/view/2")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Doctors/doctor_details.html"
    rendered_doctor = kwargs["doctor"]
    assert rendered_doctor["user_id"] == 2
    assert rendered_doctor["license_expiration_formatted"] == "2030-01-02"
    assert rendered_doctor["documents"] == documents
    assert kwargs["valid_document_types"] == ["license", "certification", "identity"]
    assert kwargs["max_upload_size_display"] == "16"


def test_view_doctor_enum_fallback_and_unset_max_size(
    client, login_as, fake_db, render_template_mock, monkeypatch, app
):
    login_as("admin")
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", None)
    _register_doctor_details(fake_db, doctor=_doctor_detail())
    fake_db.on("INFORMATION_SCHEMA.COLUMNS", one=("varchar(20)",))
    resp = client.get("/admin/doctors/view/2")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["valid_document_types"] == dm.VALID_DOCUMENT_TYPES
    assert kwargs["max_upload_size_display"] == "Not Set"


def test_view_doctor_enum_db_error_uses_default_types(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_doctor_details(fake_db, doctor=_doctor_detail())
    fake_db.error("INFORMATION_SCHEMA.COLUMNS", mysql.connector.Error(errno=9999, msg="enum fail"))
    resp = client.get("/admin/doctors/view/2")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["valid_document_types"] == dm.VALID_DOCUMENT_TYPES


def test_view_doctor_details_db_error_reports_not_found(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error(
        "WHERE u.user_id = %s AND u.user_type = 'doctor'",
        mysql.connector.Error(errno=9999, msg="details fail"),
    )
    resp = client.get("/admin/doctors/view/2")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Error loading doctor details.")]
    render_template_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Doctors_Management.py - add_doctor_step1
# ---------------------------------------------------------------------------

def test_add_doctor_step1_get_renders_empty_form(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    resp = client.get("/admin/doctors/add/step1")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "add_doctor_step1.html"
    assert kwargs == {"form_data": {}}
    assert fake_db.queries == []


@pytest.mark.parametrize(
    "form,expected_errors,preserved_username",
    [
        ({}, [
            "All fields including password are required for Step 1.",
            "Invalid email format.",
        ], None),
        (
            {
                "username": "doc",
                "email": "doc@example.com",
                "first_name": "Dee",
                "last_name": "Ray",
                "password": "password1",
                "confirm_password": "password2",
            },
            ["Passwords do not match."],
            "doc",
        ),
        (
            {
                "username": "doc",
                "email": "doc@example.com",
                "first_name": "Dee",
                "last_name": "Ray",
                "password": "short",
                "confirm_password": "short",
            },
            ["Password must be at least 8 characters."],
            "doc",
        ),
        (
            {
                "username": "doc",
                "email": "not-an-email",
                "first_name": "Dee",
                "last_name": "Ray",
                "password": "password1",
                "confirm_password": "password1",
            },
            ["Invalid email format."],
            "doc",
        ),
    ],
)
def test_add_doctor_step1_validation_errors(
    client, login_as, fake_db, render_template_mock, flashes,
    form, expected_errors, preserved_username,
):
    login_as("admin")
    resp = client.post("/admin/doctors/add/step1", data=form)
    assert resp.status_code == 200
    assert flashes() == [("danger", e) for e in expected_errors]
    template, kwargs = _render_call(render_template_mock)
    assert template == "add_doctor_step1.html"
    assert kwargs["form_data"]["password"] == ""
    assert kwargs["form_data"]["confirm_password"] == ""
    if preserved_username:
        assert kwargs["form_data"]["username"] == preserved_username
    assert fake_db.queries == []


@pytest.mark.parametrize(
    "phone_value,expected_phone",
    [
        (" 555 ", "555"),
        ("   ", None),
    ],
)
def test_add_doctor_step1_success(
    client, login_as, fake_db, render_template_mock, flashes,
    phone_value, expected_phone,
):
    from werkzeug.security import check_password_hash

    login_as("admin")
    fake_db.on("INSERT INTO users", lastrowid=42)
    form = {
        "username": " docuser ",
        "email": " DOC@Example.COM ",
        "first_name": " Jane ",
        "last_name": " Doe ",
        "phone": phone_value,
        "password": "password123",
        "confirm_password": "password123",
    }
    resp = client.post("/admin/doctors/add/step1", data=form)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/add/step2/42"
    assert flashes() == [
        ("info", "Step 1 complete: Doctor user account created. Now add professional details."),
    ]
    render_template_mock.assert_not_called()
    insert_params = fake_db.params_for("INSERT INTO users")[0]
    assert insert_params[0] == "docuser"
    assert insert_params[1] == "doc@example.com"
    assert check_password_hash(insert_params[2], "password123")
    assert insert_params[3:6] == ("Jane", "Doe", expected_phone)
    assert isinstance(insert_params[6], datetime.datetime)
    assert insert_params[7] == insert_params[6]
    insert_sql = fake_db.executed("INSERT INTO users")[0]
    assert "'doctor'" in insert_sql
    assert "'pending'" in insert_sql
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_add_doctor_step1_duplicate_user(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.on(
        "SELECT user_id FROM users WHERE email = %s OR username = %s",
        one={"user_id": 9},
    )
    form = {
        "username": "docuser",
        "email": "doc@example.com",
        "first_name": "Dee",
        "last_name": "Ray",
        "password": "password123",
        "confirm_password": "password123",
    }
    resp = client.post("/admin/doctors/add/step1", data=form)
    assert resp.status_code == 200
    assert flashes() == [("danger", "Email or Username already exists.")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "add_doctor_step1.html"
    assert kwargs["form_data"]["username"] == "docuser"
    assert kwargs["form_data"]["password"] == ""
    assert fake_db.executed("INSERT INTO users") == []
    connection = fake_db.connections[0]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_add_doctor_step1_mysql_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error("INSERT INTO users", mysql.connector.Error(errno=1062, msg="duplicate"))
    form = {
        "username": "docuser",
        "email": "doc@example.com",
        "first_name": "Dee",
        "last_name": "Ray",
        "password": "password123",
        "confirm_password": "password123",
    }
    resp = client.post("/admin/doctors/add/step1", data=form)
    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error: 1062: duplicate")]
    assert render_template_mock.call_count == 1
    connection = fake_db.connections[0]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_add_doctor_step1_unexpected_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error("INSERT INTO users", RuntimeError("boom"))
    form = {
        "username": "docuser",
        "email": "doc@example.com",
        "first_name": "Dee",
        "last_name": "Ray",
        "password": "password123",
        "confirm_password": "password123",
    }
    resp = client.post("/admin/doctors/add/step1", data=form)
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error: boom")]
    assert render_template_mock.call_count == 1
    connection = fake_db.connections[0]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_add_doctor_step1_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    form = {
        "username": "docuser",
        "email": "doc@example.com",
        "first_name": "Dee",
        "last_name": "Ray",
        "password": "password123",
        "confirm_password": "password123",
    }
    resp = client.post("/admin/doctors/add/step1", data=form)
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error: DB connection failed")]
    assert render_template_mock.call_count == 1
    assert fake_db.connections == []


# ---------------------------------------------------------------------------
# Doctors_Management.py - add_doctor_step2_form
# ---------------------------------------------------------------------------

def test_add_doctor_step2_form_user_not_found(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=None,
    )
    resp = client.get("/admin/doctors/add/step2/2")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor user account not found or invalid.")]
    render_template_mock.assert_not_called()
    assert fake_db.executed("FROM specializations ORDER BY name") == []


def test_add_doctor_step2_form_rejects_wrong_user_type(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=_basic_user(user_type="patient"),
    )
    resp = client.get("/admin/doctors/add/step2/2")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor user account not found or invalid.")]
    render_template_mock.assert_not_called()


def test_add_doctor_step2_form_success_with_existing_details(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    details = {
        "user_id": 2,
        "specialization_id": 20,
        "department_id": 10,
        "profile_photo_url": None,
        "license_expiration": None,
    }
    _register_step2_lookup(fake_db, with_details=details)
    resp = client.get("/admin/doctors/add/step2/2")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "add_doctor_step2.html"
    assert kwargs["user"] == _basic_user()
    assert kwargs["form_data"] == {"specialization_id": 20, "department_id": 10}
    assert kwargs["current_year"] == datetime.datetime.now().year
    assert kwargs["specializations"] == [
        {"specialization_id": 20, "name": "Cardio", "department_id": 10},
    ]
    assert kwargs["departments"] == [{"department_id": 10, "name": "Medicine"}]


def test_add_doctor_step2_form_success_without_existing_details(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_step2_lookup(fake_db)
    resp = client.get("/admin/doctors/add/step2/2")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["form_data"] == {"specialization_id": None, "department_id": None}


# ---------------------------------------------------------------------------
# Doctors_Management.py - add_doctor_step2_submit
# ---------------------------------------------------------------------------

def _assert_no_doctor_mutations(fake_db):
    mutations = [
        sql for sql in fake_db.executed()
        if sql.lstrip().upper().startswith(("UPDATE", "INSERT"))
    ]
    assert mutations == []


def test_add_doctor_step2_submit_success_activates_user(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin", user_id=7)
    _register_step2_submit_base(fake_db)
    fake_db.on("UPDATE users SET account_status", rowcount=1)
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [
        ("success", "Doctor professional details saved successfully. User account is now active."),
    ]
    render_template_mock.assert_not_called()
    doctor_update = fake_db.params_for("UPDATE doctors SET")[0]
    assert doctor_update == (
        10, 20, "LIC1", "NY", "2030-01-02", 1, "1234567890",
        "Med U", 2015, "Board", "Bio", "1 Main St", 2,
    )
    doctor_sql = fake_db.executed("UPDATE doctors SET")[0]
    assert "verification_status = 'pending_info'" in doctor_sql
    assert fake_db.params_for("UPDATE users SET account_status") == [(2,)]
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params[0] == 2
    assert audit_params[1] == (
        "Doctor details added/updated by admin (Step 2). Rows: 1. User account activated."
    )
    assert audit_params[2:] == (7, 2)
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_add_doctor_step2_submit_success_without_activation(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin", user_id=7)
    _register_step2_submit_base(fake_db)
    fake_db.on("UPDATE users SET account_status", rowcount=0)
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 302
    assert flashes() == [("success", "Doctor professional details saved successfully.")]
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params[1] == "Doctor details added/updated by admin (Step 2). Rows: 1."
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.closed is True


def test_add_doctor_step2_submit_minimal_fields(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin", user_id=7)
    _register_step2_submit_base(fake_db)
    fake_db.on("UPDATE users SET account_status", rowcount=1)
    form = {
        "department_id": "10",
        "specialization_id": "20",
        "license_number": "LIC1",
        "license_state": "NY",
        "license_expiration": "2030-01-02",
    }
    resp = client.post("/admin/doctors/add/step2/submit/2", data=form)
    assert resp.status_code == 302
    assert fake_db.params_for("UPDATE doctors SET")[0] == (
        10, 20, "LIC1", "NY", "2030-01-02", 0,
        None, None, None, None, None, None, 2,
    )
    assert ("success", "Doctor professional details saved successfully. User account is now active.") in flashes()


def test_add_doctor_step2_submit_skips_audit_with_non_numeric_admin(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as(_bad_admin_user())
    _register_step2_submit_base(fake_db)
    fake_db.on("UPDATE users SET account_status", rowcount=1)
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 302
    assert flashes() == [
        ("success", "Doctor professional details saved successfully. User account is now active."),
    ]
    assert fake_db.executed("INSERT INTO audit_log") == []
    assert fake_db.connections[-1].commits == 1


@pytest.mark.parametrize(
    "missing_field",
    ["department_id", "specialization_id", "license_number", "license_state", "license_expiration"],
)
def test_add_doctor_step2_submit_missing_required_fields(
    client, login_as, fake_db, render_template_mock, flashes, missing_field
):
    login_as("admin")
    _register_step2_submit_base(fake_db)
    form = _step2_form()
    form.pop(missing_field)
    resp = client.post("/admin/doctors/add/step2/submit/2", data=form)
    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Department, Specialization, License Number, State, and Expiration are required."),
    ]
    template, kwargs = _render_call(render_template_mock)
    assert template == "add_doctor_step2.html"
    assert kwargs["form_data"] == form
    assert kwargs["user"] == _basic_user()
    _assert_no_doctor_mutations(fake_db)


def test_add_doctor_step2_submit_invalid_id_formats(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_step2_submit_base(fake_db)
    form = _step2_form(
        department_id="x",
        specialization_id="y",
        graduation_year="notyear",
    )
    resp = client.post("/admin/doctors/add/step2/submit/2", data=form)
    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Invalid Department ID format."),
        ("danger", "Invalid Specialization ID format."),
        ("danger", "Invalid Graduation Year format."),
    ]
    assert render_template_mock.call_count == 1
    _assert_no_doctor_mutations(fake_db)


def test_add_doctor_step2_submit_duplicate_npi(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_step2_submit_base(fake_db)
    fake_db.on(
        "SELECT user_id FROM doctors WHERE npi_number = %s AND user_id != %s",
        one={"user_id": 99},
    )
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "NPI number already exists for another doctor.")]
    assert render_template_mock.call_count == 1
    assert fake_db.params_for("SELECT user_id FROM doctors WHERE npi_number") == [("1234567890", 2)]
    assert fake_db.executed("UPDATE doctors SET") == []
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_add_doctor_step2_submit_fk_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_step2_submit_base(fake_db)
    fake_db.error(
        "UPDATE doctors SET",
        mysql.connector.Error(errno=1452, msg="foreign key"),
    )
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Invalid Department or Specialization selected.")]
    assert render_template_mock.call_count == 1
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_add_doctor_step2_submit_other_mysql_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_step2_submit_base(fake_db)
    fake_db.error(
        "UPDATE doctors SET",
        mysql.connector.Error(errno=9999, msg="db down"),
    )
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error: 9999: db down")]
    assert fake_db.connections[-1].rollbacks == 1


def test_add_doctor_step2_submit_audit_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_step2_submit_base(fake_db)
    fake_db.error("INSERT INTO audit_log", RuntimeError("audit down"))
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error: Failed to add audit log: audit down")]
    assert render_template_mock.call_count == 1
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_add_doctor_step2_submit_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes, monkeypatch
):
    login_as("admin")
    monkeypatch.setattr(dm, "get_user_basic_info", lambda user_id, expected_type="doctor": _basic_user())
    fake_db.available = False
    resp = client.post("/admin/doctors/add/step2/submit/2", data=_step2_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error: DB connection failed")]
    assert render_template_mock.call_count == 1
    assert fake_db.connections == []


# ---------------------------------------------------------------------------
# Doctors_Management.py - edit_doctor
# ---------------------------------------------------------------------------

def test_edit_doctor_get_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    _register_edit_common(
        fake_db,
        account_values=("active", "pending"),
        verification_values=("pending", "approved"),
        documents=[{"document_id": 1, "document_type": "license", "file_name": "lic.pdf"}],
    )
    resp = client.get("/admin/doctors/edit/2")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Doctors/edit_doctor.html"
    assert kwargs["doctor"]["user_id"] == 2
    assert kwargs["doctor"]["license_expiration_formatted"] == "2030-01-02"
    assert kwargs["doctor"]["documents"] == [
        {"document_id": 1, "document_type": "license", "file_name": "lic.pdf"},
    ]
    assert kwargs["form_data"] == kwargs["doctor"]
    assert "new_password" not in kwargs["doctor"]
    assert "confirm_password" not in kwargs["doctor"]
    assert kwargs["current_year"] == datetime.datetime.now().year
    assert kwargs["account_statuses"] == ["active", "pending"]
    assert kwargs["verification_statuses"] == ["pending", "approved"]
    assert kwargs["specializations"] == [
        {"specialization_id": 20, "name": "Cardio", "department_id": 10},
    ]
    assert kwargs["departments"] == [{"department_id": 10, "name": "Medicine"}]


def test_edit_doctor_get_not_found(client, login_as, fake_db, render_template_mock, flashes):
    login_as("admin")
    _register_edit_common(fake_db, doctor=False)
    resp = client.get("/admin/doctors/edit/999")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor not found.")]
    render_template_mock.assert_not_called()
    assert fake_db.executed("INFORMATION_SCHEMA.COLUMNS")
    assert fake_db.executed("FROM specializations ORDER BY name")


def test_edit_doctor_get_details_db_error_reports_not_found(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db, doctor=False)
    fake_db.error(
        "WHERE u.user_id = %s AND u.user_type = 'doctor'",
        mysql.connector.Error(errno=9999, msg="detail fail"),
    )
    resp = client.get("/admin/doctors/edit/2")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Error loading doctor details.")]
    render_template_mock.assert_not_called()


def test_edit_doctor_post_success(client, login_as, fake_db, render_template_mock, flashes):
    login_as("admin", user_id=7)
    _register_edit_common(fake_db)
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("success", "Doctor updated successfully")]
    render_template_mock.assert_not_called()
    assert fake_db.params_for("SELECT user_id FROM users WHERE email") == [("jane@example.com", 2)]
    assert fake_db.params_for("SELECT user_id FROM doctors WHERE npi_number") == [("123", 2)]
    user_sql = fake_db.executed("UPDATE users SET")[0]
    assert "password = %s" not in user_sql
    assert fake_db.params_for("UPDATE users SET") == [
        ("Jane", "Doe", "jane@example.com", "555", "active", 2),
    ]
    assert fake_db.params_for("UPDATE doctors SET")[0] == (
        10, 20, "LIC1", "NY", "2030-01-02", 1, "123",
        "Med U", 2015, "Board", "Bio", "1 Main St", "approved", 2,
    )
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params[0] == 2
    assert audit_params[1] == "Doctor ID 2 updated. User rows: 1, Doctor rows: 1."
    assert audit_params[2:] == (7, 2)
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_edit_doctor_post_password_change(
    client, login_as, fake_db, render_template_mock, flashes
):
    from werkzeug.security import check_password_hash

    login_as("admin", user_id=7)
    _register_edit_common(fake_db)
    form = _edit_form(new_password="newpassword", confirm_password="newpassword")
    resp = client.post("/admin/doctors/edit/2", data=form)
    assert resp.status_code == 302
    assert flashes() == [("success", "Doctor updated successfully (Password Changed)")]
    update_params = fake_db.params_for("UPDATE users SET")[0]
    assert update_params[0:5] == ("Jane", "Doe", "jane@example.com", "555", "active")
    assert check_password_hash(update_params[5], "newpassword")
    assert update_params[6] == 2
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params[1].endswith(" Password changed.")
    assert fake_db.connections[-1].commits == 1


def test_edit_doctor_post_no_changes(client, login_as, fake_db, render_template_mock, flashes):
    login_as("admin", user_id=7)
    _register_edit_common(fake_db)
    fake_db.on("UPDATE users SET", rowcount=0)
    fake_db.on("UPDATE doctors SET", rowcount=0)
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("info", "No changes detected.")]
    assert fake_db.executed("INSERT INTO audit_log") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0


def test_edit_doctor_post_validation_empty_form(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    resp = client.post("/admin/doctors/edit/2", data={})
    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Name, Email, Statuses, Department, Specialization, and License details are required."),
        ("danger", "Invalid account status."),
        ("danger", "Invalid verification status."),
        ("danger", "Invalid email format."),
    ]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Doctors/edit_doctor.html"
    assert kwargs["doctor"]["user_id"] == 2
    assert kwargs["doctor"]["new_password"] == ""
    assert kwargs["doctor"]["confirm_password"] == ""
    assert kwargs["doctor"]["accepting_new_patients"] == 0
    assert kwargs["doctor"]["license_expiration_formatted"] == "2030-01-02"
    assert kwargs["doctor"]["documents"] == []
    assert "UPDATE users SET" not in fake_db.executed()
    assert "UPDATE doctors SET" not in fake_db.executed()


def test_edit_doctor_post_invalid_statuses_and_email(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    form = _edit_form(account_status="bogus", verification_status="also_bogus", email="bad")
    resp = client.post("/admin/doctors/edit/2", data=form)
    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Invalid account status."),
        ("danger", "Invalid verification status."),
        ("danger", "Invalid email format."),
    ]


def test_edit_doctor_post_invalid_id_formats(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    form = _edit_form(department_id="x", specialization_id="y", graduation_year="z")
    resp = client.post("/admin/doctors/edit/2", data=form)
    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Invalid Department ID."),
        ("danger", "Invalid Specialization ID."),
        ("danger", "Invalid Graduation Year."),
    ]


@pytest.mark.parametrize(
    "password_fields,expected_error",
    [
        ({"new_password": "newpass1"}, "Confirm Password is required to change password."),
        ({"confirm_password": "newpass1"}, "New Password is required to change password."),
        ({"new_password": "newpass1", "confirm_password": "newpass2"}, "New passwords do not match."),
        ({"new_password": "short", "confirm_password": "short"}, "New password must be at least 8 characters."),
    ],
)
def test_edit_doctor_post_password_validation(
    client, login_as, fake_db, render_template_mock, flashes,
    password_fields, expected_error,
):
    login_as("admin")
    _register_edit_common(fake_db)
    resp = client.post("/admin/doctors/edit/2", data=_edit_form(**password_fields))
    assert resp.status_code == 200
    assert flashes() == [("danger", expected_error)]
    assert "UPDATE users SET" not in fake_db.executed()
    assert render_template_mock.call_count == 1


@pytest.mark.parametrize(
    "spec_id,dept_id,expected_spec,expected_dept",
    [
        ("20", "10", "Cardio", "Medicine"),
        ("999", "999", "Unknown", "Unknown"),
    ],
)
def test_edit_doctor_post_lookup_names_for_redisplay(
    client, login_as, fake_db, render_template_mock, flashes,
    spec_id, dept_id, expected_spec, expected_dept,
):
    login_as("admin")
    _register_edit_common(fake_db)
    form = _edit_form(
        email="bad",
        specialization_id=spec_id,
        department_id=dept_id,
    )
    resp = client.post("/admin/doctors/edit/2", data=form)
    assert resp.status_code == 200
    assert flashes() == [("danger", "Invalid email format.")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["form_data"]["specialization_name"] == expected_spec
    assert kwargs["form_data"]["department_name"] == expected_dept


def test_edit_doctor_post_email_conflict(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    fake_db.on(
        "SELECT user_id FROM users WHERE email = %s AND user_id != %s",
        one={"user_id": 9},
    )
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/edit/2"
    assert flashes() == [("danger", "Email already in use.")]
    assert "UPDATE users SET" not in fake_db.executed()
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0
    assert render_template_mock.call_count == 0


def test_edit_doctor_post_npi_conflict(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    fake_db.on(
        "SELECT user_id FROM doctors WHERE npi_number = %s AND user_id != %s",
        one={"user_id": 8},
    )
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/edit/2"
    assert flashes() == [("danger", "NPI already in use.")]
    assert "UPDATE users SET" not in fake_db.executed()
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_edit_doctor_post_mysql_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    fake_db.error("UPDATE users SET", mysql.connector.Error(errno=9999, msg="upd fail"))
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error updating doctor: 9999: upd fail")]
    assert render_template_mock.call_count == 1
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_edit_doctor_post_audit_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_edit_common(fake_db)
    fake_db.error("INSERT INTO audit_log", RuntimeError("audit down"))
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error updating doctor: Audit log failed: audit down")]
    assert render_template_mock.call_count == 1
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_edit_doctor_post_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes, monkeypatch
):
    login_as("admin")
    _register_edit_common(fake_db)
    fake_db.available = False
    monkeypatch.setattr(dm, "get_doctor_details", lambda doctor_id, with_error=False: (_doctor_detail(), None) if with_error else _doctor_detail())
    resp = client.post("/admin/doctors/edit/2", data=_edit_form())
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error updating doctor: DB connection failed")]
    assert render_template_mock.call_count == 1


# ---------------------------------------------------------------------------
# Doctors_Management.py - upload_doctor_document
# ---------------------------------------------------------------------------

def _upload_rules(fake_db, doctor_present=True, doc_types=("license", "certification")):
    if doctor_present:
        fake_db.on(
            "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
            one=_basic_user(),
        )
    fake_db.on("INFORMATION_SCHEMA.COLUMNS", one=(_enum_literal(doc_types),))


def _upload_post(client, filename="report.pdf", content=b"%PDF-1.4 data",
                 document_type="license", doctor_id=2):
    data = {"document_type": document_type}
    if filename is not None:
        data["document"] = (io.BytesIO(content), filename)
    return client.post(
        f"/admin/doctors/upload-document/{doctor_id}",
        data=data,
        content_type="multipart/form-data",
    )


def test_upload_doctor_document_doctor_not_found(
    client, login_as, fake_db, flashes
):
    login_as("admin")
    _upload_rules(fake_db, doctor_present=False)
    resp = _upload_post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor not found.")]
    assert fake_db.executed("INFORMATION_SCHEMA.COLUMNS") == []
    assert fake_db.executed("INSERT INTO doctor_documents") == []


@pytest.mark.parametrize("mode", ["missing", "empty"])
def test_upload_doctor_document_no_file_selected(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes, mode
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", tmp_path)
    _upload_rules(fake_db)
    filename = None if mode == "missing" else ""
    resp = _upload_post(client, filename=filename)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("danger", "No file selected.")]
    assert fake_db.executed("INFORMATION_SCHEMA.COLUMNS") == []


@pytest.mark.parametrize("doc_type", ["bogus", ""])
def test_upload_doctor_document_invalid_document_type(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes, doc_type
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(tmp_path))
    _upload_rules(fake_db)
    resp = _upload_post(client, document_type=doc_type)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("danger", "Invalid document type. Valid types: license, certification")]
    assert list(tmp_path.iterdir()) == []
    assert fake_db.executed("INSERT INTO doctor_documents") == []


@pytest.mark.parametrize("filename", ["virus.exe", "noext", "report.pdf.exe"])
def test_upload_doctor_document_invalid_extension(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes, filename
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(tmp_path))
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    _upload_rules(fake_db)
    resp = _upload_post(client, filename=filename)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("danger", "Invalid file type. Allowed: pdf")]
    assert list(tmp_path.iterdir()) == []
    assert fake_db.executed("INSERT INTO doctor_documents") == []


def test_upload_doctor_document_success(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes
):
    login_as("admin", user_id=7)
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(tmp_path))
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    _upload_rules(fake_db)
    fake_db.on("INSERT INTO doctor_documents", lastrowid=55)
    recorded_paths = []

    def fake_relative(abs_path):
        recorded_paths.append(abs_path)
        return "uploads/doctor_docs/" + os.path.basename(abs_path)

    monkeypatch.setattr(dm, "get_relative_path_for_db", fake_relative)
    content = b"%PDF-1.4 data"
    resp = _upload_post(client, filename="Report Final.PDF", content=content)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("success", "Document uploaded successfully.")]
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    saved = files[0]
    assert re.fullmatch(r"[0-9a-f]{32}_Report_Final\.PDF", saved.name)
    assert saved.read_bytes() == content
    assert recorded_paths == [str(saved)]
    doc_params = fake_db.params_for("INSERT INTO doctor_documents")[0]
    assert doc_params == (
        2, "license", "Report_Final.PDF",
        f"uploads/doctor_docs/{saved.name}", len(content),
    )
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params == (2, "Admin uploaded license: Report_Final.PDF", 7, 55)
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_upload_doctor_document_missing_upload_folder_config(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", None)
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    _upload_rules(fake_db)
    resp = _upload_post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [
        ("danger", "Error uploading document: UPLOAD_FOLDER_DOCS not configured in app.config."),
    ]
    assert list(tmp_path.iterdir()) == []
    assert fake_db.executed("INSERT INTO doctor_documents") == []


def test_upload_doctor_document_relative_path_failure_cleans_file(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(tmp_path))
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    _upload_rules(fake_db)
    monkeypatch.setattr(dm, "get_relative_path_for_db", lambda abs_path: None)
    resp = _upload_post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [
        ("danger", "Error uploading document: Could not generate DB storage path for uploaded document."),
    ]
    assert list(tmp_path.iterdir()) == []
    assert fake_db.executed("INSERT INTO doctor_documents") == []


def test_upload_doctor_document_db_insert_error_cleans_file(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(tmp_path))
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    _upload_rules(fake_db)
    monkeypatch.setattr(
        dm, "get_relative_path_for_db",
        lambda abs_path: "uploads/doctor_docs/" + os.path.basename(abs_path),
    )
    fake_db.error(
        "INSERT INTO doctor_documents",
        mysql.connector.Error(errno=9999, msg="doc fail"),
    )
    resp = _upload_post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("danger", "Error uploading document: 9999: doc fail")]
    assert list(tmp_path.iterdir()) == []
    assert fake_db.connections[-1].rollbacks == 1
    assert fake_db.connections[-1].commits == 0


def test_upload_doctor_document_connection_failure_cleans_file(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes
):
    login_as("admin")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(tmp_path))
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    monkeypatch.setattr(dm, "get_user_basic_info", lambda user_id, expected_type="doctor": _basic_user())
    monkeypatch.setattr(dm, "get_enum_values", lambda table, column: ["license"])
    monkeypatch.setattr(
        dm, "get_relative_path_for_db",
        lambda abs_path: "uploads/doctor_docs/" + os.path.basename(abs_path),
    )
    fake_db.available = False
    resp = _upload_post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    assert flashes() == [("danger", "Error uploading document: DB Connection failed.")]
    assert list(tmp_path.iterdir()) == []


def test_upload_doctor_document_makedirs_error(
    client, login_as, fake_db, monkeypatch, tmp_path, app, flashes
):
    login_as("admin")
    blocker = tmp_path / "not_a_directory"
    blocker.write_bytes(b"blocker")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", str(blocker))
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf"})
    _upload_rules(fake_db)
    resp = _upload_post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/2"
    flash_list = flashes()
    assert len(flash_list) == 1
    assert flash_list[0][0] == "danger"
    assert flash_list[0][1].startswith("Error uploading document:")
    assert blocker.read_bytes() == b"blocker"
    assert fake_db.executed("INSERT INTO doctor_documents") == []


# ---------------------------------------------------------------------------
# Doctors_Management.py - delete_doctor_document
# ---------------------------------------------------------------------------

def _write_static_file(tmp_path, relative_path):
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"content")
    return path


def _register_doc_delete(
    fake_db,
    stored_path="uploads/doctor_docs/doc.pdf",
    doctor_id=5,
    file_name="doc.pdf",
    rowcount=1,
):
    fake_db.on(
        "SELECT dd.doctor_id, dd.file_path",
        one={
            "doctor_id": doctor_id,
            "file_path": stored_path,
            "file_name": file_name,
            "user_type": "doctor",
        },
    )
    fake_db.on(
        "DELETE FROM doctor_documents WHERE document_id = %s",
        rowcount=rowcount,
    )


def test_delete_doctor_document_success_removes_file(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin", user_id=7)
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    target = _write_static_file(tmp_path, "uploads/doctor_docs/doc.pdf")
    _register_doc_delete(fake_db)
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/5"
    assert flashes() == [("success", "Document deleted successfully (Record and File).")]
    assert not target.exists()
    assert fake_db.params_for("DELETE FROM doctor_documents WHERE document_id") == [(9,)]
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params == (5, "Admin deleted doc: doc.pdf", 7, 9)
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_delete_doctor_document_file_missing(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    _register_doc_delete(fake_db)
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/5"
    assert flashes() == [("warning", "Document record deleted, but file not found on disk.")]
    assert fake_db.connections[-1].commits == 1


@pytest.mark.parametrize("stored_path", [None, ""])
def test_delete_doctor_document_no_stored_path(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes, stored_path
):
    login_as("admin")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    _register_doc_delete(fake_db, stored_path=stored_path)
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/5"
    assert flashes() == [("info", "Document record deleted. No file path was stored.")]
    assert fake_db.connections[-1].commits == 1


def test_delete_doctor_document_delete_rowcount_zero(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    _register_doc_delete(fake_db, rowcount=0)
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/5"
    assert flashes() == [("warning", "Document record not found or already deleted.")]
    assert fake_db.executed("INSERT INTO audit_log") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 0


def test_delete_doctor_document_not_found(client, login_as, fake_db, flashes):
    login_as("admin")
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [
        ("danger", "Document not found or does not belong to a doctor."),
    ]
    assert fake_db.executed("DELETE FROM doctor_documents") == []
    assert fake_db.connections[-1].commits == 0


def test_delete_doctor_document_db_error(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    target = _write_static_file(tmp_path, "uploads/doctor_docs/doc.pdf")
    _register_doc_delete(fake_db)
    fake_db.error(
        "DELETE FROM doctor_documents WHERE document_id = %s",
        mysql.connector.Error(errno=9999, msg="del fail"),
    )
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/5"
    assert flashes() == [("danger", "Error deleting document: 9999: del fail")]
    assert target.exists()
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_delete_doctor_document_file_removal_error(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    target = _write_static_file(tmp_path, "uploads/doctor_docs/doc.pdf")
    _register_doc_delete(fake_db)

    def broken_remove(path):
        raise OSError("denied")

    monkeypatch.setattr(dm.os, "remove", broken_remove)
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors/view/5"
    assert flashes() == [("warning", "Record deleted, but error deleting file: denied")]
    assert target.exists()
    assert fake_db.connections[-1].commits == 1


def test_delete_doctor_document_connection_unavailable(
    client, login_as, fake_db, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.post("/admin/doctors/delete-document/9")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Error deleting document: DB Connection failed.")]
    assert fake_db.connections == []


# ---------------------------------------------------------------------------
# Doctors_Management.py - delete_doctor_confirmation
# ---------------------------------------------------------------------------

def test_delete_doctor_confirmation_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    user = _basic_user()
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=user,
    )
    resp = client.get("/admin/doctors/delete/2/confirm")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "delete_doctor_confirmation.html"
    assert kwargs == {"doctor": user}
    assert fake_db.params_for("SELECT user_id, username, first_name, last_name, user_type") == [(2,)]


def test_delete_doctor_confirmation_not_found(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    resp = client.get("/admin/doctors/delete/2/confirm")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor not found.")]
    render_template_mock.assert_not_called()


def test_delete_doctor_confirmation_wrong_user_type(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.on(
        "SELECT user_id, username, first_name, last_name, user_type FROM users WHERE user_id",
        one=_basic_user(user_type="patient"),
    )
    resp = client.get("/admin/doctors/delete/2/confirm")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Doctor not found.")]
    render_template_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Doctors_Management.py - delete_doctor
# ---------------------------------------------------------------------------

def _register_doctor_delete(
    fake_db,
    doctor_row=True,
    doc_rows=None,
    delete_rowcount=1,
):
    if doctor_row is not False:
        row = {"username": "drjane", "profile_photo_url": "uploads/profile/photo.png"}
        if isinstance(doctor_row, dict):
            row = doctor_row
        fake_db.on("SELECT u.username, d.profile_photo_url FROM users u JOIN doctors d", one=row)
    fake_db.on(
        "SELECT file_path FROM doctor_documents WHERE doctor_id = %s",
        rows=doc_rows if doc_rows is not None else [],
    )
    fake_db.on(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'doctor'",
        rowcount=delete_rowcount,
    )


def test_delete_doctor_success_removes_files_commits_and_audits(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin", user_id=7)
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    photo = _write_static_file(tmp_path, "uploads/profile/photo.png")
    doc_a = _write_static_file(tmp_path, "uploads/docs/a.pdf")
    doc_b = _write_static_file(tmp_path, "uploads/docs/b.docx")
    _register_doctor_delete(
        fake_db,
        doc_rows=[
            {"file_path": "uploads/docs/a.pdf"},
            {"file_path": None},
            {"file_path": "uploads/docs/b.docx"},
            {"file_path": ""},
        ],
    )
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("success", "Doctor 'drjane' and associated data deleted successfully.")]
    assert not photo.exists()
    assert not doc_a.exists()
    assert not doc_b.exists()
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params == (
        5,
        "Admin initiated deletion of doctor account drjane (ID: 5). "
        "Profile photo 'uploads/profile/photo.png' to be deleted. "
        "2 documents to be deleted.",
        7,
        5,
    )
    assert fake_db.params_for("DELETE FROM users WHERE user_id = %s AND user_type = 'doctor'") == [(5,)]
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_delete_doctor_without_audit_id_still_deletes(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as(_bad_admin_user())
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    doc_a = _write_static_file(tmp_path, "uploads/docs/a.pdf")
    _register_doctor_delete(
        fake_db,
        doctor_row={"username": "drjane", "profile_photo_url": None},
        doc_rows=[{"file_path": "uploads/docs/a.pdf"}],
    )
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert flashes() == [("success", "Doctor 'drjane' and associated data deleted successfully.")]
    assert fake_db.executed("INSERT INTO audit_log") == []
    assert not doc_a.exists()
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0


def test_delete_doctor_missing_files_still_reports_success(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    _register_doctor_delete(
        fake_db,
        doctor_row={"username": "drjane", "profile_photo_url": "uploads/profile/missing.png"},
        doc_rows=[{"file_path": "uploads/docs/missing.pdf"}],
    )
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert flashes() == [("success", "Doctor 'drjane' and associated data deleted successfully.")]
    assert fake_db.connections[-1].commits == 1


def test_delete_doctor_not_found(client, login_as, fake_db, flashes):
    login_as("admin", user_id=7)
    _register_doctor_delete(fake_db, doctor_row=False)
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [
        ("danger", "Doctor user not found for deletion."),
        ("danger", "Error deleting doctor: User not found"),
    ]
    assert fake_db.executed("DELETE FROM users") == []
    assert fake_db.executed("INSERT INTO audit_log") == []
    assert fake_db.connections[-1].commits == 0


def test_delete_doctor_delete_rowcount_zero_rolls_back(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin", user_id=7)
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    doc_a = _write_static_file(tmp_path, "uploads/docs/a.pdf")
    _register_doctor_delete(
        fake_db,
        doc_rows=[{"file_path": "uploads/docs/a.pdf"}],
        delete_rowcount=0,
    )
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [
        ("warning", "Doctor user (ID: 5) not found or not a doctor. No user deleted."),
    ]
    assert doc_a.exists()
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    # Audit insert is executed before the DELETE but rolled back with the transaction.
    assert fake_db.executed("INSERT INTO audit_log")


def test_delete_doctor_db_error_on_delete(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin", user_id=7)
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    doc_a = _write_static_file(tmp_path, "uploads/docs/a.pdf")
    _register_doctor_delete(fake_db, doc_rows=[{"file_path": "uploads/docs/a.pdf"}])
    fake_db.error(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'doctor'",
        mysql.connector.Error(errno=9999, msg="del fail"),
    )
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Error deleting doctor: 9999: del fail")]
    assert doc_a.exists()
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_delete_doctor_audit_error_aborts_deletion(
    client, login_as, fake_db, app, monkeypatch, tmp_path, flashes
):
    login_as("admin", user_id=7)
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    doc_a = _write_static_file(tmp_path, "uploads/docs/a.pdf")
    _register_doctor_delete(fake_db, doc_rows=[{"file_path": "uploads/docs/a.pdf"}])
    fake_db.error("INSERT INTO audit_log", mysql.connector.Error(errno=9999, msg="audit fail"))
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Error deleting doctor: 9999: audit fail")]
    assert doc_a.exists()
    assert fake_db.executed("DELETE FROM users") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_delete_doctor_connection_unavailable(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.available = False
    resp = client.post("/admin/doctors/delete/5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/doctors"
    assert flashes() == [("danger", "Error deleting doctor: DB Connection failed.")]
    assert fake_db.connections == []

# ---------------------------------------------------------------------------
# Registiration_Approval_System.py - helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "user_id,expected",
    [
        ("42", 42),
        (7, 7),
        (None, None),
        ("", None),
        ("abc", None),
    ],
)
def test_registration_get_current_user_id(monkeypatch, ctx, user_id, expected):
    monkeypatch.setattr(ras, "current_user", SimpleNamespace(id=user_id))
    assert ras.get_current_user_id() == expected


def test_registration_get_current_user_id_missing_attribute(monkeypatch):
    monkeypatch.setattr(ras, "current_user", SimpleNamespace())
    assert ras.get_current_user_id() is None


# ---------------------------------------------------------------------------
# Registiration_Approval_System.py - authorization
# ---------------------------------------------------------------------------

REGISTRATION_ROUTES = [
    ("GET", "/admin/registrations/doctors", "Access denied"),
    ("GET", "/admin/registrations/doctors/view/7", "Access denied"),
    ("POST", "/admin/registrations/doctors/approve/7", "Access denied."),
    ("POST", "/admin/registrations/doctors/reject/7", "Access denied"),
]


@pytest.mark.parametrize("method,path,message", REGISTRATION_ROUTES)
def test_registration_routes_require_login(client, method, path, message):
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


@pytest.mark.parametrize("role", ["patient", "doctor"])
@pytest.mark.parametrize("method,path,message", REGISTRATION_ROUTES)
def test_registration_routes_deny_non_admin(
    client, login_as, flashes, role, method, path, message
):
    login_as(role)
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert flashes() == [("danger", message)]


# ---------------------------------------------------------------------------
# Registiration_Approval_System.py - index
# ---------------------------------------------------------------------------

def test_registration_index_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    rows = [_registration_row(), _registration_row(id=8)]
    stats_rows = [
        {"status": "pending", "count": 2},
        {"status": "approved_user_created", "count": 1},
        {"status": "approved", "count": 1},
        {"status": "rejected", "count": 3},
        {"status": "other", "count": 4},
    ]
    _register_reg_list(fake_db, total=16, rows=rows, stats_rows=stats_rows)
    resp = client.get("/admin/registrations/doctors")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Registrations/manage_registrations.html"
    assert kwargs["registrations"] == rows
    assert kwargs["stats"] == {"pending": 2, "approved": 2, "rejected": 3, "other": 4, "all": 11}
    assert kwargs["page"] == 1
    assert kwargs["total_pages"] == 2
    assert kwargs["per_page"] == 15
    assert kwargs["total_items"] == 16
    assert kwargs["search_term"] == ""
    assert kwargs["current_status"] == "pending"
    assert kwargs["sort_by"] == "date_submitted"
    assert kwargs["sort_order"] == "desc"
    assert kwargs["registration_type"] == "Doctor"
    assert kwargs["allowed_statuses"] == ras.ALLOWED_STATUS_FILTERS
    assert fake_db.params_for("SELECT COUNT(pr.id) as total") == [("pending",)]
    assert fake_db.params_for("LIMIT %s OFFSET %s") == [("pending", 15, 0)]
    count_sql = fake_db.executed("SELECT COUNT(pr.id) as total")[0]
    assert "pr.status = %s" in count_sql
    assert fake_db.executed("ORDER BY pr.date_submitted desc")
    assert fake_db.executed("SELECT status, COUNT(*) as count FROM pending_registrations")
    assert fake_db.connections[0].closed is True


@pytest.mark.parametrize(
    "status_arg,expected_status,expected_params,expected_clause",
    [
        ("approved", "approved", (), "pr.status IN ('approved', 'approved_user_created')"),
        ("all", "all", (), None),
        ("bogus", "pending", ("pending",), "pr.status = %s"),
    ],
)
def test_registration_index_status_filter(
    client, login_as, fake_db, render_template_mock,
    status_arg, expected_status, expected_params, expected_clause,
):
    login_as("admin")
    _register_reg_list(fake_db, total=0, rows=[], stats_rows=[])
    resp = client.get(f"/admin/registrations/doctors?status={status_arg}")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["current_status"] == expected_status
    assert kwargs["stats"] == {"pending": 0, "approved": 0, "rejected": 0, "all": 0}
    assert kwargs["total_pages"] == 0
    count_sql = fake_db.executed("SELECT COUNT(pr.id) as total")[0]
    assert fake_db.params_for("SELECT COUNT(pr.id) as total") == [expected_params]
    assert fake_db.params_for("LIMIT %s OFFSET %s") == [expected_params + (15, 0)]
    if expected_clause is None:
        assert "pr.status = %s" not in count_sql
        assert "pr.status IN" not in count_sql
    else:
        assert expected_clause in count_sql


def test_registration_index_search_sort_and_pagination(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_reg_list(fake_db, total=31, rows=[], stats_rows=[])
    resp = client.get(
        "/admin/registrations/doctors?q=heart&page=3&sort_by=specialization&sort_order=ASC"
    )
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["search_term"] == "heart"
    assert kwargs["page"] == 3
    assert kwargs["total_pages"] == 3
    assert kwargs["total_items"] == 31
    assert kwargs["sort_by"] == "specialization_id"
    assert kwargs["sort_order"] == "asc"
    like_params = tuple(["%heart%"] * 7)
    assert fake_db.params_for("SELECT COUNT(pr.id) as total") == [("pending",) + like_params]
    assert fake_db.params_for("LIMIT %s OFFSET %s") == [("pending",) + like_params + (15, 30)]
    assert fake_db.executed("ORDER BY pr.specialization_id asc")


@pytest.mark.parametrize(
    "sort_by,expected_column",
    [
        ("specialization", "specialization_id"),
        ("department", "department_id"),
        ("last_name", "last_name"),
        ("email", "email"),
        ("username", "username"),
        ("department_id", "department_id"),
        ("specialization_id", "specialization_id"),
        ("status", "status"),
        ("date_processed", "date_processed"),
        ("user_id", "user_id"),
        ("date_submitted", "date_submitted"),
        ("not_a_column", "date_submitted"),
    ],
)
def test_registration_index_sort_column_mapping(
    client, login_as, fake_db, render_template_mock, sort_by, expected_column
):
    login_as("admin")
    _register_reg_list(fake_db, total=0, rows=[], stats_rows=[])
    client.get(f"/admin/registrations/doctors?sort_by={sort_by}")
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["sort_by"] == expected_column
    assert fake_db.executed(f"ORDER BY pr.{expected_column} desc")


def test_registration_index_invalid_sort_order_defaults_to_desc(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_reg_list(fake_db, total=0, rows=[], stats_rows=[])
    client.get("/admin/registrations/doctors?sort_order=sideways")
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["sort_order"] == "desc"
    assert fake_db.executed("ORDER BY pr.date_submitted desc")


def test_registration_index_mysql_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error(
        "SELECT COUNT(pr.id) as total",
        mysql.connector.Error(errno=9999, msg="reg list fail"),
    )
    resp = client.get("/admin/registrations/doctors")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error fetching doctor registrations: 9999: reg list fail")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Registrations/manage_registrations.html"
    assert kwargs["registrations"] == []
    assert kwargs["stats"] == {}
    assert kwargs["page"] == 1
    assert kwargs["total_pages"] == 0
    assert kwargs["total_items"] == 0
    assert kwargs["current_status"] == "pending"
    assert kwargs["sort_by"] == "date_submitted"
    assert kwargs["sort_order"] == "desc"
    assert fake_db.connections[0].closed is True


def test_registration_index_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.get("/admin/registrations/doctors")
    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred: Database connection failed")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Registrations/manage_registrations.html"
    assert kwargs["registrations"] == []
    assert kwargs["stats"] == {}
    assert kwargs["total_pages"] == 0


def test_registration_index_stats_query_error_keeps_fetched_rows(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    rows = [_registration_row(), _registration_row(id=8)]
    fake_db.on("SELECT COUNT(pr.id) as total", one={"total": 20})
    fake_db.on("LIMIT %s OFFSET %s", rows=rows)
    fake_db.error(
        "SELECT status, COUNT(*) as count FROM pending_registrations",
        mysql.connector.Error(errno=9999, msg="stats fail"),
    )
    resp = client.get("/admin/registrations/doctors")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error fetching doctor registrations: 9999: stats fail")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["registrations"] == rows
    assert kwargs["stats"] == {}
    assert kwargs["total_items"] == 20
    assert kwargs["total_pages"] == 2


# ---------------------------------------------------------------------------
# Registiration_Approval_System.py - view_registration
# ---------------------------------------------------------------------------

def test_view_registration_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    row = _registration_row(
        phone="555",
        country="Egypt",
        user_type_requested="doctor",
        status="approved",
        processed_by=1,
        processed_by_name="Admin User",
        linked_account_status="active",
        doctor_verification_status="approved",
    )
    fake_db.on("FROM pending_registrations pr", one=row)
    resp = client.get("/admin/registrations/doctors/view/7")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Registrations/view_registration.html"
    assert kwargs == {"registration": row, "registration_type": "Doctor"}
    assert fake_db.params_for("FROM pending_registrations pr") == [(7,)]
    assert "pr.user_type_requested = 'doctor'" in fake_db.executed("FROM pending_registrations pr")[0]
    assert fake_db.connections[0].closed is True


def test_view_registration_not_found(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    resp = client.get("/admin/registrations/doctors/view/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors"
    assert flashes() == [("danger", "Doctor registration record not found.")]
    render_template_mock.assert_not_called()


def test_view_registration_mysql_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error(
        "FROM pending_registrations pr",
        mysql.connector.Error(errno=9999, msg="view fail"),
    )
    resp = client.get("/admin/registrations/doctors/view/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors"
    assert flashes() == [("danger", "Error fetching doctor registration details: 9999: view fail")]
    render_template_mock.assert_not_called()


def test_view_registration_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.get("/admin/registrations/doctors/view/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors"
    assert flashes() == [("danger", "An unexpected error occurred: Database connection failed")]
    render_template_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Registiration_Approval_System.py - approve_registration
# ---------------------------------------------------------------------------

def test_approve_registration_missing_admin_id(
    client, login_as, fake_db, flashes
):
    login_as(_bad_admin_user())
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [("danger", "Could not identify performing admin. Action aborted.")]
    assert fake_db.queries == []


def test_approve_registration_not_found_pending(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=None)
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors"
    assert flashes() == [
        ("warning", "Doctor registration not found in 'pending' state, or already processed."),
    ]
    assert fake_db.executed("INSERT INTO users") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True
    assert connection.autocommit is True


@pytest.mark.parametrize("password_value", [None, ""])
def test_approve_registration_missing_password(
    client, login_as, fake_db, flashes, password_value
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg(password=password_value))
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "Critical error: Pending registration is missing a password. Cannot approve."),
    ]
    assert fake_db.executed("INSERT INTO users") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_approve_registration_missing_department(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg(department_id=None))
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "Critical error: Pending registration is missing department information. Cannot approve."),
    ]
    assert fake_db.executed("INSERT INTO users") == []
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_approve_registration_duplicate_user(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg(), duplicate=True)
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        (
            "danger",
            "Cannot approve: Username 'newdoc' or Email 'newdoc@example.com' already exists in users table.",
        ),
    ]
    assert fake_db.executed("INSERT INTO users") == []
    assert fake_db.params_for("SELECT user_id FROM users WHERE email = %s OR username = %s") == [
        ("newdoc@example.com", "newdoc"),
    ]
    connection = fake_db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


@pytest.mark.parametrize(
    "include_country,include_phone,expected_country,expected_phone",
    [
        (True, True, "Egypt", "555"),
        (False, False, "United States", None),
    ],
)
def test_approve_registration_success(
    client, login_as, fake_db, render_template_mock, flashes,
    include_country, include_phone, expected_country, expected_phone,
):
    login_as("admin", user_id=7)
    reg = _pending_reg()
    if not include_country:
        reg.pop("country")
    if not include_phone:
        reg.pop("phone")
    _register_approve_rules(fake_db, reg=reg)
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors?status=approved"
    assert flashes() == [
        ("success", "Doctor 'newdoc' approved and user account activated successfully."),
    ]
    render_template_mock.assert_not_called()
    assert fake_db.params_for("pr.password") == [(7,)]
    insert_user_params = fake_db.params_for("INSERT INTO users")[0]
    assert insert_user_params[0:7] == (
        "newdoc", "newdoc@example.com", "hashedpw", "New", "Doc",
        expected_phone, expected_country,
    )
    assert isinstance(insert_user_params[7], datetime.datetime)
    assert insert_user_params[8] == insert_user_params[7]
    insert_sql = fake_db.executed("INSERT INTO users")[0]
    assert "'doctor'" in insert_sql
    assert "'active'" in insert_sql
    assert fake_db.params_for("UPDATE doctors")[0] == (
        20, 10, "LIC1", "NY", datetime.date(2030, 1, 2), 77,
    )
    update_doctor_sql = fake_db.executed("UPDATE doctors")[0]
    assert "verification_status = 'approved'" in update_doctor_sql
    assert "approval_date = CURRENT_TIMESTAMP" in update_doctor_sql
    assert fake_db.params_for("UPDATE pending_registrations")[0] == (
        "approved_user_created", 77, 7, 7,
    )
    assert "WHERE id = %s AND status = 'pending'" in fake_db.executed("UPDATE pending_registrations")[0]
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params == (
        77,
        "doctor_registration_approved",
        "Approved doctor registration; User account ACTIVATED (ID: 77). "
        "Doctor details updated. (Reg ID: 7)",
        7,
        "users",
        77,
    )
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_approve_registration_zero_user_id_rolls_back(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg(), insert_lastrowid=0)
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        (
            "danger",
            "An unexpected error occurred during approval: "
            "Failed to get new user ID after insert into users table..",
        ),
    ]
    assert fake_db.executed("UPDATE doctors") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_approve_registration_doctor_update_rowcount_zero(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg(), update_doctor_rowcount=0)
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "Critical Error: Could not find or update the doctor profile. Approval aborted."),
    ]
    assert fake_db.executed("UPDATE pending_registrations") == []
    assert fake_db.executed("INSERT INTO audit_log") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_approve_registration_pending_update_rowcount_zero(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg(), update_pending_rowcount=0)
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        (
            "danger",
            "An unexpected error occurred during approval: "
            "Failed to update pending registration status to 'approved_user_created'..",
        ),
    ]
    assert fake_db.executed("INSERT INTO audit_log") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_approve_registration_mysql_error_on_insert(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg())
    fake_db.error("INSERT INTO users", mysql.connector.Error(errno=9999, msg="approve fail"))
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "Database error during approval: 9999: approve fail."),
    ]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_approve_registration_audit_error(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    _register_approve_rules(fake_db, reg=_pending_reg())
    fake_db.error("INSERT INTO audit_log", mysql.connector.Error(errno=9999, msg="audit fail"))
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "Database error during approval: 9999: audit fail."),
    ]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_approve_registration_connection_unavailable(
    client, login_as, fake_db, flashes
):
    login_as("admin", user_id=7)
    fake_db.available = False
    resp = client.post("/admin/registrations/doctors/approve/7")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "An unexpected error occurred during approval: Database connection failed."),
    ]
    assert fake_db.connections == []


# ---------------------------------------------------------------------------
# Registiration_Approval_System.py - reject_registration
# ---------------------------------------------------------------------------

def test_reject_registration_success(client, login_as, fake_db, render_template_mock, flashes):
    login_as("admin", user_id=7)
    reg_info = {
        "id": 7,
        "username": "newdoc",
        "email": "newdoc@example.com",
        "status": "pending",
        "user_id": None,
    }
    _register_reject_rules(fake_db, reg_info=reg_info)
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "  incomplete docs  "},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors?status=rejected"
    assert flashes() == [("success", "Doctor registration rejected successfully.")]
    render_template_mock.assert_not_called()
    assert fake_db.params_for("SELECT id, username, email, status, user_id") == [(7,)]
    update_params = fake_db.params_for("UPDATE pending_registrations")[0]
    assert update_params == (7, "incomplete docs", 7)
    update_sql = fake_db.executed("UPDATE pending_registrations")[0]
    assert "status = 'rejected'" in update_sql
    audit_params = fake_db.params_for("INSERT INTO audit_log")[0]
    assert audit_params == (
        None,
        "doctor_registration_rejected",
        "Rejected doctor registration. Reason: incomplete docs (Reg ID: 7, User: newdoc)",
        7,
        "pending_registrations",
        7,
    )
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


@pytest.mark.parametrize(
    "form",
    [
        {},
        {"rejection_reason": "   "},
    ],
)
def test_reject_registration_requires_reason(
    client, login_as, fake_db, flashes, form
):
    login_as("admin", user_id=7)
    resp = client.post("/admin/registrations/doctors/reject/7", data=form)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [("danger", "Rejection reason is required.")]
    assert fake_db.queries == []


def test_reject_registration_missing_admin_id(client, login_as, fake_db, flashes):
    login_as(_bad_admin_user())
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "bad docs"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [("danger", "Could not identify performing admin. Action aborted.")]
    assert fake_db.queries == []


def test_reject_registration_not_found_pending(client, login_as, fake_db, flashes):
    login_as("admin", user_id=7)
    _register_reject_rules(fake_db, reg_info=None)
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "bad docs"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors"
    assert flashes() == [
        ("warning", "Registration not found in 'pending' state, or already processed."),
    ]
    assert fake_db.executed("UPDATE pending_registrations") == []
    assert fake_db.executed("INSERT INTO audit_log") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_reject_registration_update_rowcount_zero(client, login_as, fake_db, flashes):
    login_as("admin", user_id=7)
    reg_info = {
        "id": 7,
        "username": "newdoc",
        "email": "newdoc@example.com",
        "status": "pending",
        "user_id": None,
    }
    _register_reject_rules(fake_db, reg_info=reg_info, update_rowcount=0)
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "bad docs"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [
        ("danger", "Failed to update registration status during rejection (record might have changed)."),
    ]
    assert fake_db.executed("INSERT INTO audit_log") == []
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_reject_registration_mysql_error_on_select(client, login_as, fake_db, flashes):
    login_as("admin", user_id=7)
    fake_db.error(
        "SELECT id, username, email, status, user_id",
        mysql.connector.Error(errno=9999, msg="rej fail"),
    )
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "bad docs"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [("danger", "Database error rejecting registration: 9999: rej fail")]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_reject_registration_audit_error(client, login_as, fake_db, flashes):
    login_as("admin", user_id=7)
    reg_info = {
        "id": 7,
        "username": "newdoc",
        "email": "newdoc@example.com",
        "status": "pending",
        "user_id": None,
    }
    _register_reject_rules(fake_db, reg_info=reg_info)
    fake_db.error("INSERT INTO audit_log", mysql.connector.Error(errno=9999, msg="audit fail"))
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "bad docs"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [("danger", "Database error rejecting registration: 9999: audit fail")]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_reject_registration_connection_unavailable(client, login_as, fake_db, flashes):
    login_as("admin", user_id=7)
    fake_db.available = False
    resp = client.post(
        "/admin/registrations/doctors/reject/7",
        data={"rejection_reason": "bad docs"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/registrations/doctors/view/7"
    assert flashes() == [("danger", "An unexpected error occurred: Database connection failed")]
    assert fake_db.connections == []


# ---------------------------------------------------------------------------
# Dashboard.py
# ---------------------------------------------------------------------------

def test_dashboard_requires_login(client):
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


@pytest.mark.parametrize("role", ["patient", "doctor", "nutritionist"])
def test_dashboard_denies_non_admin(client, login_as, fake_db, flashes, role):
    login_as(role)
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert flashes() == [("danger", "Access denied. Admin privileges required.")]
    assert fake_db.queries == []


def test_dashboard_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    counts = {
        "total_doctors": 12,
        "total_patients": 34,
        "appointments_today": 5,
        "pending_appointment_approvals": 6,
        "pending_doctor_verification": 7,
        "active_users": 88,
    }
    lists = _dashboard_lists()
    _register_dashboard(fake_db, counts=counts, lists=lists)
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Dashboard.html"
    assert kwargs == {**counts, **lists}
    assert len(fake_db.queries) == 11
    connection = fake_db.connections[0]
    assert connection.closed is True
    assert connection.commits == 0
    assert connection.rollbacks == 0


def test_dashboard_missing_counts_default_to_zero(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    fake_db.on("count(user_id) as count from doctors", one={"count": 4})
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Dashboard.html"
    assert kwargs["total_doctors"] == 4
    assert kwargs["total_patients"] == 0
    assert kwargs["appointments_today"] == 0
    assert kwargs["pending_appointment_approvals"] == 0
    assert kwargs["pending_doctor_verification"] == 0
    assert kwargs["active_users"] == 0
    assert kwargs["user_type_distribution"] == []
    assert kwargs["appointment_status_stats"] == []
    assert kwargs["monthly_appointments"] == []
    assert kwargs["appointments"] == []
    assert kwargs["newest_users"] == []


def test_dashboard_connection_unavailable_renders_defaults(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Database connection error. Please try again later.")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Dashboard.html"
    assert kwargs == {
        "total_doctors": 0,
        "total_patients": 0,
        "appointments_today": 0,
        "pending_appointment_approvals": 0,
        "pending_doctor_verification": 0,
        "active_users": 0,
        "user_type_distribution": [],
        "appointment_status_stats": [],
        "monthly_appointments": [],
        "appointments": [],
        "newest_users": [],
    }
    assert fake_db.queries == []


def test_dashboard_query_error_renders_partial_data(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.on("count(user_id) as count from doctors", one={"count": 12})
    fake_db.error(
        "count(user_id) as count from patients",
        mysql.connector.Error(errno=9999, msg="dash fail"),
    )
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "An error occurred while loading dashboard data. Please try again later."),
    ]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Dashboard.html"
    assert kwargs["total_doctors"] == 12
    assert kwargs["total_patients"] == 0
    assert kwargs["appointments_today"] == 0
    assert kwargs["user_type_distribution"] == []
    assert kwargs["appointments"] == []
    assert fake_db.connections[0].closed is True
    assert len(fake_db.queries) == 2


# ---------------------------------------------------------------------------
# Appointments.py - helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "user,expected",
    [
        (SimpleNamespace(is_authenticated=True, user_type="admin"), True),
        (SimpleNamespace(is_authenticated=True, user_type="doctor"), False),
        (SimpleNamespace(is_authenticated=False, user_type="admin"), False),
        (SimpleNamespace(user_type="admin"), False),
        (SimpleNamespace(is_authenticated=True), False),
        (None, False),
    ],
)
def test_is_admin(monkeypatch, user, expected):
    monkeypatch.setattr(appointments_mod, "current_user", user)
    assert appointments_mod.is_admin() is expected


def test_get_appointment_types_all(fake_db, ctx):
    rows = [{"type_id": 1, "type_name": "Checkup", "is_active": 1}]
    fake_db.on("FROM appointment_types", rows=rows)
    assert appointments_mod.get_appointment_types(active_only=False) == rows
    sql = fake_db.executed("FROM appointment_types")[0]
    assert "WHERE is_active = TRUE" not in sql
    assert "ORDER BY type_name" in sql
    assert fake_db.connections[0].closed is True


def test_get_appointment_types_active_only(fake_db, ctx):
    rows = [{"type_id": 1, "type_name": "Checkup", "is_active": 1}]
    fake_db.on("FROM appointment_types", rows=rows)
    assert appointments_mod.get_appointment_types(active_only=True) == rows
    sql = fake_db.executed("FROM appointment_types")[0]
    assert "WHERE is_active = TRUE ORDER BY type_name" in sql
    assert fake_db.connections[0].closed is True


def test_get_appointment_types_empty_returns_empty_list(fake_db, ctx):
    assert appointments_mod.get_appointment_types() == []


def test_get_appointment_types_connection_unavailable(fake_db, ctx):
    fake_db.available = False
    assert appointments_mod.get_appointment_types() == []


def test_get_appointment_types_mysql_error_returns_empty(fake_db, ctx):
    fake_db.error(
        "FROM appointment_types",
        mysql.connector.Error(errno=9999, msg="types boom"),
    )
    assert appointments_mod.get_appointment_types() == []
    assert fake_db.connections[0].closed is True


# ---------------------------------------------------------------------------
# Appointments.py - authorization
# ---------------------------------------------------------------------------

APPOINTMENT_ROUTES = [
    ("GET", "/admin/appointments/config/types"),
    ("POST", "/admin/appointments/config/types"),
    ("GET", "/admin/appointments/reports"),
]


@pytest.mark.parametrize("method,path", APPOINTMENT_ROUTES)
@pytest.mark.parametrize("role", [None, "patient", "doctor"])
def test_appointment_routes_require_admin(client, login_as, fake_db, flashes, method, path, role):
    if role is not None:
        login_as(role)
    resp = client.open(path, method=method)
    assert resp.status_code == 302
    assert resp.headers["Location"].startswith("/login")
    assert "next=" in resp.headers["Location"]
    assert flashes() == [("danger", "Access denied. Administrator privileges required.")]
    assert fake_db.queries == []


# ---------------------------------------------------------------------------
# Appointments.py - configure_appointment_types
# ---------------------------------------------------------------------------

def test_configure_types_get_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    rows = [{"type_id": 1, "type_name": "Checkup", "is_active": 1}]
    fake_db.on("FROM appointment_types", rows=rows)
    resp = client.get("/admin/appointments/config/types")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/appointments/config_types.html"
    assert kwargs == {"types": rows}
    sql = fake_db.executed("FROM appointment_types")[0]
    assert "WHERE is_active = TRUE" not in sql
    assert fake_db.connections[0].closed is True


def test_configure_types_get_db_error_renders_empty(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    fake_db.error(
        "FROM appointment_types",
        mysql.connector.Error(errno=9999, msg="types boom"),
    )
    resp = client.get("/admin/appointments/config/types")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/appointments/config_types.html"
    assert kwargs == {"types": []}


@pytest.mark.parametrize(
    "data,expected_flash",
    [
        (
            {"action": "add", "type_name": "   ", "default_duration_minutes": "30"},
            "Type Name is required.",
        ),
        (
            {"action": "add", "type_name": "Checkup", "default_duration_minutes": "abc"},
            "Duration must be a number.",
        ),
        (
            {"action": "update", "type_id": "abc", "type_name": "Checkup", "default_duration_minutes": "30"},
            "Invalid Type ID format.",
        ),
        (
            {"action": "add", "type_name": "Checkup", "default_duration_minutes": "0"},
            "Default Duration must be a positive number.",
        ),
        (
            {"action": "add", "type_name": "Checkup", "default_duration_minutes": "-5"},
            "Default Duration must be a positive number.",
        ),
        (
            {"action": "add", "type_name": "Checkup", "default_duration_minutes": ""},
            "Default Duration must be a positive number.",
        ),
    ],
)
def test_configure_types_post_validation_errors(
    client, login_as, fake_db, render_template_mock, flashes, data, expected_flash
):
    login_as("admin")
    resp = client.post("/admin/appointments/config/types", data=data)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/appointments/config/types"
    assert flashes() == [("danger", expected_flash)]
    assert fake_db.queries == []
    assert fake_db.connections == []


def test_configure_types_add_success(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.on("INSERT INTO appointment_types", lastrowid=1)
    resp = client.post(
        "/admin/appointments/config/types",
        data={
            "action": "add",
            "type_name": " Checkup ",
            "default_duration_minutes": "30",
            "description": " Annual ",
            "is_active": "on",
        },
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/appointments/config/types"
    assert flashes() == [("success", "Appointment type 'Checkup' added.")]
    assert fake_db.params_for("INSERT INTO appointment_types") == [
        ("Checkup", 30, "Annual", True),
    ]
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True
    assert connection.autocommit is True


def test_configure_types_add_success_optional_fields_default(
    client, login_as, fake_db, flashes
):
    login_as("admin")
    fake_db.on("INSERT INTO appointment_types", lastrowid=1)
    resp = client.post(
        "/admin/appointments/config/types",
        data={
            "action": "add",
            "type_name": "Followup",
            "default_duration_minutes": "15",
        },
    )
    assert resp.status_code == 302
    assert flashes() == [("success", "Appointment type 'Followup' added.")]
    assert fake_db.params_for("INSERT INTO appointment_types") == [
        ("Followup", 15, None, False),
    ]


def test_configure_types_update_success(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.on("UPDATE appointment_types", rowcount=1)
    resp = client.post(
        "/admin/appointments/config/types",
        data={
            "action": "update",
            "type_id": "3",
            "type_name": "Checkup",
            "default_duration_minutes": "45",
            "description": "Desc",
            "is_active": "on",
        },
    )
    assert resp.status_code == 302
    assert flashes() == [("success", "Type 'Checkup' updated.")]
    assert fake_db.params_for("UPDATE appointment_types") == [
        ("Checkup", 45, "Desc", True, 3),
    ]
    connection = fake_db.connections[-1]
    assert connection.commits == 1
    assert connection.closed is True


def test_configure_types_update_no_changes(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.on("UPDATE appointment_types", rowcount=0)
    resp = client.post(
        "/admin/appointments/config/types",
        data={
            "action": "update",
            "type_id": "3",
            "type_name": "Checkup",
            "default_duration_minutes": "45",
        },
    )
    assert resp.status_code == 302
    assert flashes() == [("warning", "No changes or type not found.")]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 0


def test_configure_types_update_missing_type_id(client, login_as, fake_db, flashes):
    login_as("admin")
    resp = client.post(
        "/admin/appointments/config/types",
        data={
            "action": "update",
            "type_name": "Checkup",
            "default_duration_minutes": "30",
        },
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Type ID missing for update action.")]
    assert fake_db.executed("UPDATE appointment_types") == []
    assert fake_db.connections == []


def test_configure_types_invalid_action(client, login_as, fake_db, flashes):
    login_as("admin")
    resp = client.post(
        "/admin/appointments/config/types",
        data={
            "action": "delete",
            "type_id": "3",
            "type_name": "Checkup",
            "default_duration_minutes": "30",
        },
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Invalid action specified.")]
    assert fake_db.executed("INSERT INTO appointment_types") == []
    assert fake_db.executed("UPDATE appointment_types") == []
    assert fake_db.connections == []


def test_configure_types_duplicate_name(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.error(
        "INSERT INTO appointment_types",
        mysql.connector.Error(errno=1062, msg="Duplicate entry"),
    )
    resp = client.post(
        "/admin/appointments/config/types",
        data={"action": "add", "type_name": "Checkup", "default_duration_minutes": "30"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Type name 'Checkup' already exists.")]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_configure_types_other_mysql_error(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.error(
        "INSERT INTO appointment_types",
        mysql.connector.Error(errno=9999, msg="bad db"),
    )
    resp = client.post(
        "/admin/appointments/config/types",
        data={"action": "add", "type_name": "Checkup", "default_duration_minutes": "30"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error: bad db")]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_configure_types_unexpected_error(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.error("INSERT INTO appointment_types", RuntimeError("boom"))
    resp = client.post(
        "/admin/appointments/config/types",
        data={"action": "add", "type_name": "Checkup", "default_duration_minutes": "30"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "An unexpected error occurred: boom")]
    connection = fake_db.connections[-1]
    assert connection.commits == 0
    assert connection.rollbacks == 1


def test_configure_types_connection_unavailable(client, login_as, fake_db, flashes):
    login_as("admin")
    fake_db.available = False
    resp = client.post(
        "/admin/appointments/config/types",
        data={"action": "add", "type_name": "Checkup", "default_duration_minutes": "30"},
    )
    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error: DB Connection failed")]
    assert fake_db.connections == []


# ---------------------------------------------------------------------------
# Appointments.py - view_reports
# ---------------------------------------------------------------------------

REPORT_ARGS = "report_date_from=2025-01-01&report_date_to=2025-01-31"
EXPECTED_DATES = (datetime.date(2025, 1, 1), datetime.date(2025, 1, 31))


def test_reports_summary_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    status_rows = [{"status": "completed", "count": 4}]
    type_rows = [{"type_name": "Checkup", "count": 2}]
    _register_summary_report_rules(fake_db, status_rows=status_rows, type_rows=type_rows)
    resp = client.get(f"/admin/appointments/reports?type=summary&{REPORT_ARGS}")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/reports/appointment_reports.html"
    assert kwargs == {
        "report_data": {
            "status_summary": status_rows,
            "type_summary": type_rows,
            "report_title": "Summary Report (2025-01-01 to 2025-01-31)",
        },
        "report_type": "summary",
        "report_date_from": "2025-01-01",
        "report_date_to": "2025-01-31",
    }
    assert len(fake_db.queries) == 2
    assert all(params == EXPECTED_DATES for _, params in fake_db.queries)
    assert fake_db.connections[0].closed is True


def test_reports_default_type_and_dates(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    _register_summary_report_rules(fake_db)
    today = datetime.date.today()
    date_from = (today - datetime.timedelta(days=30)).isoformat()
    date_to = today.isoformat()
    resp = client.get("/admin/appointments/reports")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_type"] == "summary"
    assert kwargs["report_date_from"] == date_from
    assert kwargs["report_date_to"] == date_to
    assert kwargs["report_data"]["report_title"] == f"Summary Report ({date_from} to {date_to})"
    expected = (today - datetime.timedelta(days=30), today)
    assert all(params == expected for _, params in fake_db.queries)


def test_reports_invalid_type_falls_back_to_summary(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    status_rows = [{"status": "completed", "count": 1}]
    _register_summary_report_rules(fake_db, status_rows=status_rows)
    resp = client.get(f"/admin/appointments/reports?type=bogus&{REPORT_ARGS}")
    assert resp.status_code == 200
    assert flashes() == [("warning", "Invalid report type requested. Showing summary.")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_type"] == "summary"
    assert kwargs["report_data"]["status_summary"] == status_rows
    assert kwargs["report_data"]["report_title"] == "Summary Report (2025-01-01 to 2025-01-31)"
    assert fake_db.executed("SELECT status, COUNT(*) as count FROM appointments")


def test_reports_cancellation_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    type_rows = [{"type_name": "Checkup", "count": 3}]
    doctor_rows = [{"doctor_name": "Dr. Dee Ray", "count": 2}]
    fake_db.on(_is_cancellation_type_query, rows=type_rows)
    fake_db.on(_is_cancellation_doctor_query, rows=doctor_rows)
    resp = client.get(f"/admin/appointments/reports?type=CANCELLATION&{REPORT_ARGS}")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_type"] == "cancellation"
    assert kwargs["report_data"] == {
        "cancellation_by_type": type_rows,
        "cancellation_by_doctor": doctor_rows,
        "report_title": "Cancellation Report (2025-01-01 to 2025-01-31)",
    }
    assert len(fake_db.queries) == 2
    assert all(params == EXPECTED_DATES for _, params in fake_db.queries)


def test_reports_utilization_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    rows = [{"doctor_name": "Dr. Dee Ray", "month": "2025-01", "appointment_count": 2}]
    fake_db.on("count(a.appointment_id) as appointment_count", rows=rows)
    resp = client.get(f"/admin/appointments/reports?type=utilization&{REPORT_ARGS}")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_type"] == "utilization"
    assert kwargs["report_data"] == {
        "utilization_by_doctor_month_type": rows,
        "report_title": "Utilization Report (2025-01-01 to 2025-01-31)",
    }
    assert len(fake_db.queries) == 1
    assert fake_db.queries[0][1] == EXPECTED_DATES


def test_reports_no_show_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    rows = [{"doctor_name": "Dr. Dee Ray", "no_show_count": 1, "no_show_rate": 25.0}]
    fake_db.on("no_show_rate", rows=rows)
    resp = client.get(f"/admin/appointments/reports?type=no-show&{REPORT_ARGS}")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_type"] == "no-show"
    assert kwargs["report_data"] == {
        "no_show_rate_by_doctor": rows,
        "report_title": "No-Show Report (2025-01-01 to 2025-01-31)",
    }
    assert len(fake_db.queries) == 1
    assert fake_db.queries[0][1] == EXPECTED_DATES


def test_reports_swaps_reversed_dates(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_summary_report_rules(fake_db)
    resp = client.get(
        "/admin/appointments/reports?type=summary&report_date_from=2025-02-01&report_date_to=2025-01-01"
    )
    assert resp.status_code == 200
    assert flashes() == [
        ("info", "Report 'Date From' was after 'Date To'; dates have been swapped."),
    ]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_date_from"] == "2025-01-01"
    assert kwargs["report_date_to"] == "2025-02-01"
    assert kwargs["report_data"]["report_title"] == "Summary Report (2025-01-01 to 2025-02-01)"
    expected = (datetime.date(2025, 1, 1), datetime.date(2025, 2, 1))
    assert all(params == expected for _, params in fake_db.queries)


def test_reports_invalid_date_format(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    today = datetime.date.today()
    date_from = (today - datetime.timedelta(days=30)).isoformat()
    date_to = today.isoformat()
    resp = client.get(
        "/admin/appointments/reports?type=summary&report_date_from=2025/01/01&report_date_to=2025-01-31"
    )
    assert resp.status_code == 200
    assert flashes() == [("danger", "Invalid date format. Please use YYYY-MM-DD.")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/reports/appointment_reports.html"
    assert kwargs["report_data"] == {"error": "Invalid date format provided."}
    assert kwargs["report_type"] == "summary"
    assert kwargs["report_date_from"] == date_from
    assert kwargs["report_date_to"] == date_to
    assert fake_db.queries == []
    assert fake_db.connections == []


def test_reports_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.get(f"/admin/appointments/reports?type=summary&{REPORT_ARGS}")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error generating report: DB connection failed for reports")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_data"] == {"error": "DB connection failed for reports"}
    assert kwargs["report_type"] == "summary"
    assert kwargs["report_date_from"] == "2025-01-01"
    assert kwargs["report_date_to"] == "2025-01-31"
    assert fake_db.queries == []


def test_reports_mysql_query_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error(
        "SELECT status, COUNT(*) as count FROM appointments",
        mysql.connector.Error(errno=9999, msg="query failed"),
    )
    resp = client.get(f"/admin/appointments/reports?type=summary&{REPORT_ARGS}")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error generating report: query failed")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_data"] == {"error": "9999: query failed"}
    assert fake_db.connections[0].closed is True


def test_reports_unexpected_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.error(
        "SELECT status, COUNT(*) as count FROM appointments",
        RuntimeError("unexpected boom"),
    )
    resp = client.get(f"/admin/appointments/reports?type=summary&{REPORT_ARGS}")
    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred: unexpected boom")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["report_data"] == {"error": "unexpected boom"}


# ---------------------------------------------------------------------------
# search_users.py
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("role", [None, "patient", "doctor"])
def test_search_users_requires_admin(client, login_as, fake_db, flashes, role):
    if role is not None:
        login_as(role)
    resp = client.get("/admin/search/users")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert flashes() == [("danger", "Access denied.")]
    assert fake_db.queries == []


def test_search_users_default_success(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    rows = [{"user_id": 2, "username": "druser", "user_type": "doctor"}]
    _register_user_search(fake_db, total=20, rows=rows)
    resp = client.get("/admin/search/users")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Search/search_page.html"
    assert kwargs == {
        "users": rows,
        "page": 1,
        "total_pages": 2,
        "per_page": 15,
        "total_items": 20,
        "search_term": "",
        "executed_search": False,
    }
    assert fake_db.params_for("SELECT COUNT(user_id) as total") == [()]
    assert fake_db.params_for("ORDER BY user_type ASC") == [(15, 0)]
    count_sql = fake_db.executed("SELECT COUNT(user_id) as total")[0]
    assert "WHERE 1=1" in count_sql
    assert "first_name LIKE %s" not in count_sql
    assert fake_db.connections[0].closed is True
    # no "no users found" flash when search was not executed
    with client.session_transaction() as sess:
        assert list(sess.get("_flashes", [])) == []


def test_search_users_with_query_and_page(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    rows = [{"user_id": 3, "username": "alice"}]
    _register_user_search(fake_db, total=20, rows=rows)
    resp = client.get("/admin/search/users?q=%20alice%20&page=2")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["users"] == rows
    assert kwargs["page"] == 2
    assert kwargs["total_pages"] == 2
    assert kwargs["total_items"] == 20
    assert kwargs["search_term"] == "alice"
    assert kwargs["executed_search"] is True
    like_params = tuple(["%alice%"] * 7)
    assert fake_db.params_for("SELECT COUNT(user_id) as total") == [like_params]
    assert fake_db.params_for("ORDER BY user_type ASC") == [like_params + (15, 15)]
    count_sql = fake_db.executed("SELECT COUNT(user_id) as total")[0]
    assert "first_name LIKE %s OR last_name LIKE %s" in count_sql
    assert "phone LIKE %s OR user_type LIKE %s OR account_status LIKE %s" in count_sql


@pytest.mark.parametrize(
    "total,requested_page,expected_page,expected_total_pages,expected_offset",
    [
        (20, 99, 2, 2, 15),
        (0, 3, 1, 0, 0),
        (15, 1, 1, 1, 0),
    ],
)
def test_search_users_page_clamping(
    client, login_as, fake_db, render_template_mock,
    total, requested_page, expected_page, expected_total_pages, expected_offset,
):
    login_as("admin")
    _register_user_search(fake_db, total=total, rows=[])
    resp = client.get(f"/admin/search/users?page={requested_page}")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["page"] == expected_page
    assert kwargs["total_pages"] == expected_total_pages
    assert kwargs["total_items"] == total
    assert fake_db.params_for("ORDER BY user_type ASC") == [(15, expected_offset)]


def test_search_users_no_results_flash(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_user_search(fake_db, total=0, rows=[])
    resp = client.get("/admin/search/users?q=missing")
    assert resp.status_code == 200
    assert flashes() == [("info", "No users found matching search.")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["users"] == []
    assert kwargs["search_term"] == "missing"
    assert kwargs["executed_search"] is True
    assert kwargs["total_items"] == 0
    assert kwargs["total_pages"] == 0


def test_search_users_defaults_when_count_row_missing(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    resp = client.get("/admin/search/users")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["users"] == []
    assert kwargs["page"] == 1
    assert kwargs["total_pages"] == 0
    assert kwargs["total_items"] == 0
    assert kwargs["search_term"] == ""
    assert kwargs["executed_search"] is False
    with client.session_transaction() as sess:
        assert list(sess.get("_flashes", [])) == []


def test_search_users_invalid_page_argument_defaults_to_one(
    client, login_as, fake_db, render_template_mock
):
    login_as("admin")
    _register_user_search(fake_db, total=0, rows=[])
    resp = client.get("/admin/search/users?page=abc")
    assert resp.status_code == 200
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["page"] == 1
    assert fake_db.params_for("ORDER BY user_type ASC") == [(15, 0)]


def test_search_users_mysql_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_user_search(fake_db, total=20, rows=[{"user_id": 2}])
    fake_db.error(
        "SELECT COUNT(user_id) as total",
        mysql.connector.Error(errno=9999, msg="search boom"),
    )
    resp = client.get("/admin/search/users?q=x")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error during user search.")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Admin_Portal/Search/search_page.html"
    assert kwargs["users"] == []
    assert kwargs["page"] == 1
    assert kwargs["total_pages"] == 0
    assert kwargs["total_items"] == 0
    assert kwargs["search_term"] == "x"
    assert kwargs["executed_search"] is False
    assert fake_db.connections[0].closed is True


def test_search_users_connection_unavailable(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    fake_db.available = False
    resp = client.get("/admin/search/users?q=x&page=2")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error during user search.")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["users"] == []
    assert kwargs["page"] == 2
    assert kwargs["total_pages"] == 0
    assert kwargs["total_items"] == 0
    assert kwargs["search_term"] == "x"
    assert kwargs["executed_search"] is False
    assert fake_db.connections == []


def test_search_users_data_query_error(
    client, login_as, fake_db, render_template_mock, flashes
):
    login_as("admin")
    _register_user_search(fake_db, total=20, rows=[{"user_id": 2}])
    fake_db.error(
        "ORDER BY user_type ASC",
        RuntimeError("data boom"),
    )
    resp = client.get("/admin/search/users?q=x")
    assert resp.status_code == 200
    assert flashes() == [("danger", "Error during user search.")]
    _, kwargs = _render_call(render_template_mock)
    assert kwargs["users"] == []
    assert kwargs["executed_search"] is False
    assert kwargs["total_items"] == 0
    assert kwargs["total_pages"] == 0

