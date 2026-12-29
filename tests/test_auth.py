import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import mysql.connector
import pytest
from flask import session
from werkzeug.security import check_password_hash, generate_password_hash

from routes import login as login_mod
from routes import password_reset as reset_mod
from routes import register as register_mod


# ---------------------------------------------------------------------------
# routes/login.py: User model and helpers
# ---------------------------------------------------------------------------

def _user_dict(**overrides):
    data = {
        "user_id": 10,
        "username": "jdoe",
        "email": "jdoe@example.com",
        "password": "hash",
        "user_type": "patient",
        "account_status": "active",
        "first_name": "Jane",
        "last_name": "Doe",
        "profile_picture": "pic.png",
        "phone": "555",
        "doctor_verification_status": None,
    }
    data.update(overrides)
    return data


def test_user_model_properties():
    user = login_mod.User(_user_dict())
    assert user.id == 10
    assert user.get_id() == "10"
    assert user.is_active is True
    assert user.is_patient() is True
    assert user.is_doctor() is False
    assert user.is_admin() is False
    assert user.is_fully_verified_doctor is False
    assert user.doctor_needs_info is False

    doctor = login_mod.User(_user_dict(user_type="doctor", doctor_verification_status="approved"))
    assert doctor.is_doctor() is True
    assert doctor.is_fully_verified_doctor is True
    assert doctor.doctor_needs_info is False

    pending_doc = login_mod.User(_user_dict(user_type="doctor", doctor_verification_status="pending_info"))
    assert pending_doc.doctor_needs_info is True
    assert pending_doc.is_fully_verified_doctor is False

    admin = login_mod.User(_user_dict(user_type="admin", account_status="suspended"))
    assert admin.is_admin() is True
    assert admin.is_active is False


def test_load_user(app, fake_db, monkeypatch):
    monkeypatch.setattr(login_mod, "get_db_connection", fake_db.new_connection)
    with app.app_context():
        assert login_mod.load_user(None) is None
        assert login_mod.load_user("") is None
        assert login_mod.load_user("not-an-int") is None

        row = _user_dict(user_id=5, user_type="doctor", doctor_verification_status="approved")
        fake_db.on("FROM users u", one=row)
        user = login_mod.load_user("5")
        assert isinstance(user, login_mod.User)
        assert user.id == 5
        assert user.doctor_verification_status == "approved"

        fake_db.rules.clear()
        fake_db.on("FROM users u", one=None)
        assert login_mod.load_user("5") is None

        fake_db.rules.clear()
        fake_db.error("FROM users u", mysql.connector.Error("db"))
        assert login_mod.load_user("5") is None

        fake_db.rules.clear()
        fake_db.error("FROM users u", ValueError("bad"))
        assert login_mod.load_user("5") is None

        fake_db.rules.clear()
        fake_db.available = False
        assert login_mod.load_user("5") is None


def test_is_safe_url(app):
    with app.test_request_context("/login"):
        assert login_mod.is_safe_url(None) is False
        assert login_mod.is_safe_url("/dashboard") is True
        assert login_mod.is_safe_url("/patient/profile/dashboard") is True
        assert login_mod.is_safe_url("http://localhost/dashboard") is True
        assert login_mod.is_safe_url("https://evil.example/steal") is False
        assert login_mod.is_safe_url("//evil.example/steal") is False
        assert login_mod.is_safe_url("/login") is False
        assert login_mod.is_safe_url("/logout") is False
        assert login_mod.is_safe_url("/register") is False


def test_fully_verified_doctor_required_decorator(app, monkeypatch):
    monkeypatch.setattr(login_mod, "login_required", lambda f: f)
    called = []

    @login_mod.fully_verified_doctor_required
    def protected():
        called.append(True)
        return "secret"

    with app.test_request_context("/protected"):
        monkeypatch.setattr(login_mod, "current_user", SimpleNamespace(is_fully_verified_doctor=False))
        resp = protected()
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/doctor/dashboard")
        assert not called
        assert ("warning", "Full doctor verification required. Please complete your profile.") in session.get("_flashes", [])

    with app.test_request_context("/protected"):
        monkeypatch.setattr(login_mod, "current_user", SimpleNamespace(is_fully_verified_doctor=True))
        assert protected() == "secret"
        assert called == [True]


# ---------------------------------------------------------------------------
# routes/login.py: route
# ---------------------------------------------------------------------------

def _login_row(password="password123", **overrides):
    data = _user_dict(password=generate_password_hash(password), **overrides)
    return data


def test_login_get_renders_template_and_safe_next(client, render_template_mock):
    resp = client.get("/login")
    assert resp.status_code == 200
    render_template_mock.assert_called_once()
    args, kwargs = render_template_mock.call_args
    assert args[0] == "Login.html"
    assert kwargs["next"] is None

    render_template_mock.reset_mock()
    client.get("/login?next=/patient/profile/dashboard")
    assert render_template_mock.call_args.kwargs["next"] == "/patient/profile/dashboard"

    render_template_mock.reset_mock()
    client.get("/login?next=https://evil.example/x")
    assert render_template_mock.call_args.kwargs["next"] is None


@pytest.mark.parametrize(
    "role,location",
    [
        ("admin", "/admin/dashboard"),
        ("doctor", "/doctor/dashboard"),
        ("patient", "/patient/profile/"),
        ("nutritionist", "/"),
    ],
)
def test_login_authenticated_user_redirects(client, login_as, role, location):
    login_as(role)
    resp = client.get("/login")
    assert resp.status_code == 302
    assert resp.headers["Location"] == location


def test_login_authenticated_patient_honors_safe_next(client, login_as):
    login_as("patient")
    resp = client.get("/login?next=/patient/profile/dashboard")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/patient/profile/dashboard"


def test_login_post_missing_fields(client, render_template_mock, flashes):
    resp = client.post("/login", data={"identifier": "", "password": ""})
    assert resp.status_code == 200
    render_template_mock.assert_called_once()
    assert render_template_mock.call_args.args[0] == "Login.html"
    assert any("Please enter both identifier" in msg for _, msg in flashes())


def test_login_post_db_unavailable(client, fake_db, render_template_mock, flashes):
    fake_db.available = False
    resp = client.post("/login", data={"identifier": "a@b.com", "password": "x"})
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Login.html"
    assert any("Database connection error" in msg for _, msg in flashes())


def test_login_post_user_not_found(client, fake_db, render_template_mock, flashes):
    fake_db.on("FROM users u", one=None)
    resp = client.post("/login", data={"identifier": "a@b.com", "password": "x"})
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Login.html"
    assert any("Invalid credentials" in msg for _, msg in flashes())


def test_login_post_wrong_password(client, fake_db, render_template_mock, flashes):
    fake_db.on("FROM users u", one=_login_row())
    resp = client.post("/login", data={"identifier": "jdoe", "password": "wrong"})
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Login.html"
    assert any("Invalid credentials" in msg for _, msg in flashes())


@pytest.mark.parametrize(
    "role,location,flash_fragment",
    [
        ("admin", "/admin/dashboard", "Admin login successful!"),
        ("doctor", "/doctor/dashboard", "Doctor login successful!"),
        ("patient", "/patient/profile/", "Login successful!"),
        ("nutritionist", "/", "Login successful!"),
    ],
)
def test_login_post_success_redirects(client, fake_db, role, location, flash_fragment, flashes):
    verification = "approved" if role == "doctor" else None
    fake_db.on("FROM users u", one=_login_row(user_type=role, doctor_verification_status=verification))
    resp = client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert resp.status_code == 302
    assert resp.headers["Location"] == location
    assert any(msg == flash_fragment for _, msg in flashes())


def test_login_post_patient_honors_safe_next(client, fake_db):
    fake_db.on("FROM users u", one=_login_row(user_type="patient"))
    resp = client.post(
        "/login",
        data={"identifier": "jdoe", "password": "password123", "next": "/patient/profile/dashboard"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/patient/profile/dashboard"


def test_login_post_patient_ignores_unsafe_next(client, fake_db):
    fake_db.on("FROM users u", one=_login_row(user_type="patient"))
    resp = client.post(
        "/login",
        data={"identifier": "jdoe", "password": "password123", "next": "https://evil.example"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/patient/profile/"


def test_login_post_doctor_verification_flash_variants(client, fake_db, flashes):
    fake_db.on("FROM users u", one=_login_row(user_type="doctor", doctor_verification_status="pending_info"))
    client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert any("complete verification" in msg for _, msg in flashes())

    with client.session_transaction() as sess:
        sess.clear()
    fake_db.rules.clear()
    fake_db.on("FROM users u", one=_login_row(user_type="doctor", doctor_verification_status="pending"))
    client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert any("Account status: pending" in msg for _, msg in flashes())


@pytest.mark.parametrize(
    "status,message",
    [
        ("pending", "pending approval"),
        ("suspended", "suspended"),
        ("inactive", "currently inactive"),
        ("weird", "unusual status"),
    ],
)
def test_login_post_non_active_statuses(client, fake_db, render_template_mock, flashes, status, message):
    fake_db.on("FROM users u", one=_login_row(account_status=status))
    resp = client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Login.html"
    assert any(message in msg for _, msg in flashes())


def test_login_post_remember_flag(client, fake_db, monkeypatch):
    fake_db.on("FROM users u", one=_login_row(user_type="patient"))
    calls = []
    original_login_user = login_mod.login_user

    def spy(user, remember=False):
        calls.append(remember)
        return original_login_user(user, remember=remember)

    monkeypatch.setattr(login_mod, "login_user", spy)
    resp = client.post(
        "/login", data={"identifier": "jdoe", "password": "password123", "remember": "on"}
    )
    assert resp.status_code == 302
    assert calls == [True]


def test_login_post_db_error(client, fake_db, render_template_mock, flashes):
    fake_db.error("FROM users u", mysql.connector.Error("boom"))
    resp = client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Login.html"
    assert any("An error occurred during login" in msg for _, msg in flashes())


def test_login_post_key_error(client, fake_db, render_template_mock, flashes):
    bad_row = _login_row()
    del bad_row["username"]
    fake_db.on("FROM users u", one=bad_row)
    resp = client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert resp.status_code == 200
    assert any("configuration error" in msg for _, msg in flashes())


def test_login_post_unexpected_error(client, fake_db, render_template_mock, flashes):
    fake_db.error("FROM users u", ValueError("boom"))
    resp = client.post("/login", data={"identifier": "jdoe", "password": "password123"})
    assert resp.status_code == 200
    assert any("unexpected error" in msg.lower() for _, msg in flashes())


def test_logout_requires_login(client):
    resp = client.get("/logout")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_logout_logs_out_user(client, login_as, flashes):
    login_as("patient")
    resp = client.get("/logout")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/"
    assert any("logged out" in msg for _, msg in flashes())
    with client.session_transaction() as sess:
        assert "_user_id" not in sess


# ---------------------------------------------------------------------------
# routes/register.py
# ---------------------------------------------------------------------------

DEPARTMENTS = [{"department_id": 1, "name": "Cardiology"}]
SPECIALIZATIONS = [{"specialization_id": 10, "name": "Interventional", "department_id": 1}]


def _patient_form(**overrides):
    data = {
        "username": "newpatient",
        "email": "new@example.com",
        "password": "password123",
        "confirm_password": "password123",
        "first_name": "New",
        "last_name": "Patient",
        "user_type": "patient",
        "phone": "555",
        "country": "Egypt",
        "date_of_birth": "1990-01-01",
        "gender": "male",
    }
    data.update(overrides)
    return data


def _doctor_form(**overrides):
    data = {
        "username": "newdoctor",
        "email": "doc@example.com",
        "password": "password123",
        "confirm_password": "password123",
        "first_name": "New",
        "last_name": "Doctor",
        "user_type": "doctor",
        "phone": "555",
        "country": "Egypt",
        "department_id": "1",
        "specialization_id": "10",
        "license_number": "LIC1",
        "license_state": "CA",
        "license_expiration": "2999-01-01",
    }
    data.update(overrides)
    return data


def _setup_register_lookups(fake_db):
    fake_db.on("FROM departments", rows=DEPARTMENTS)
    fake_db.on("FROM specializations", rows=SPECIALIZATIONS)
    fake_db.on("SELECT user_id FROM users", one=None)
    fake_db.on("FROM pending_registrations", one=None)


@pytest.mark.parametrize(
    "email,expected",
    [
        ("a@b.co", True),
        ("first.last+tag@sub.example.com", True),
        ("bad", False),
        ("bad@", False),
        ("@example.com", False),
        ("a@b", False),
        ("", False),
    ],
)
def test_is_valid_email(email, expected):
    assert register_mod.is_valid_email(email) is expected


def test_get_departments(app, fake_db):
    fake_db.on("FROM departments", rows=DEPARTMENTS)
    with app.app_context():
        assert register_mod.get_departments() == DEPARTMENTS
    fake_db.rules.clear()
    fake_db.error("FROM departments", mysql.connector.Error("db"))
    with app.app_context():
        assert register_mod.get_departments() == []
    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert register_mod.get_departments() == []


def test_get_specializations(app, fake_db):
    fake_db.on("FROM specializations", rows=SPECIALIZATIONS)
    with app.app_context():
        assert register_mod.get_specializations() == SPECIALIZATIONS
        assert register_mod.get_specializations(department_id=1) == SPECIALIZATIONS
    params = fake_db.params_for("FROM specializations")
    assert params[0] == ()
    assert params[1] == (1,)
    fake_db.rules.clear()
    fake_db.error("FROM specializations", mysql.connector.Error("db"))
    with app.app_context():
        assert register_mod.get_specializations(1) == []
    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert register_mod.get_specializations() == []


def test_get_specializations_for_department_route(client, fake_db):
    fake_db.on("FROM specializations", rows=SPECIALIZATIONS)
    resp = client.get("/get_specializations_for_department/1")
    assert resp.status_code == 200
    assert resp.get_json() == [{"specialization_id": 10, "name": "Interventional"}]
    resp0 = client.get("/get_specializations_for_department/0")
    assert resp0.status_code == 400
    assert resp0.get_json() == {"error": "Department ID is required"}


def test_register_get(client, fake_db, render_template_mock, flashes):
    fake_db.on("FROM departments", rows=DEPARTMENTS)
    resp = client.get("/register")
    assert resp.status_code == 200
    args, kwargs = render_template_mock.call_args
    assert args[0] == "Register.html"
    assert kwargs["departments"] == DEPARTMENTS
    assert kwargs["form_data"] == {}
    assert flashes() == []


def test_register_get_without_departments_warns(client, fake_db, render_template_mock, flashes):
    fake_db.available = False
    resp = client.get("/register")
    assert resp.status_code == 200
    assert any("Could not load departments" in msg for _, msg in flashes())


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"username": ""}, "fill in all required common fields"),
        ({"email": "bad-email"}, "valid email address"),
        ({"password": "", "confirm_password": ""}, "Password and confirmation are required"),
        ({"confirm_password": "different"}, "Passwords do not match"),
        ({"password": "short", "confirm_password": "short"}, "at least 8 characters"),
        ({"date_of_birth": ""}, "Date of Birth is required"),
        ({"date_of_birth": "2999-01-01"}, "Date of Birth must be in the past"),
        ({"date_of_birth": "01-01-1990"}, "Invalid Date of Birth format"),
        ({"gender": ""}, "Gender is required"),
        ({"user_type": ""}, "select an account type"),
        ({"user_type": "admin"}, "Invalid user type selected"),
    ],
)
def test_register_patient_validation_errors(client, fake_db, render_template_mock, flashes, overrides, message):
    _setup_register_lookups(fake_db)
    resp = client.post("/register", data=_patient_form(**overrides))
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Register.html"
    assert any(message in msg for _, msg in flashes())


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"department_id": ""}, "Department is required"),
        ({"department_id": "abc"}, "Invalid department ID format"),
        ({"department_id": "99"}, "Invalid department selected"),
        ({"specialization_id": ""}, "Specialization is required"),
        ({"specialization_id": "abc"}, "Invalid specialization ID format"),
        ({"specialization_id": "11"}, "Invalid specialization selected for the chosen department"),
        ({"license_number": ""}, "License Number is required"),
        ({"license_state": ""}, "License State is required"),
        ({"license_expiration": ""}, "License Expiration Date is required"),
        ({"license_expiration": "2000-01-01"}, "License Expiration Date cannot be in the past"),
        ({"license_expiration": "bad-date"}, "Invalid License Expiration Date format"),
    ],
)
def test_register_doctor_validation_errors(client, fake_db, render_template_mock, flashes, overrides, message):
    fake_db.on("FROM departments", rows=DEPARTMENTS)
    fake_db.on("FROM specializations", rows=SPECIALIZATIONS + [
        {"specialization_id": 11, "name": "Other", "department_id": 2}
    ])
    resp = client.post("/register", data=_doctor_form(**overrides))
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Register.html"
    assert any(message in msg for _, msg in flashes())


def test_register_patient_success(client, fake_db, render_template_mock, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("INSERT INTO users", lastrowid=42)
    fake_db.on("UPDATE patients", rowcount=1)
    resp = client.post("/register", data=_patient_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert not render_template_mock.called
    assert any("Registration successful" in msg for _, msg in flashes())
    conn = fake_db.connections[-1]
    assert conn.commits == 1
    assert conn.autocommit is True
    insert_params = fake_db.params_for("INSERT INTO users")[0]
    assert insert_params[0] == "newpatient"
    assert insert_params[1] == "new@example.com"
    assert insert_params[2] != "password123"
    assert check_password_hash(insert_params[2], "password123")
    assert fake_db.params_for("UPDATE patients")[0][-1] == 42


def test_register_patient_with_insurance_provider(client, fake_db, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("INSERT INTO users", lastrowid=42)
    fake_db.on("FROM insurance_providers", one={"id": 7})
    fake_db.on("UPDATE patients", rowcount=1)
    resp = client.post(
        "/register",
        data=_patient_form(insurance_provider="Acme", insurance_policy_number="P1", insurance_group_number="G1"),
    )
    assert resp.status_code == 302
    update_params = fake_db.params_for("UPDATE patients")[0]
    assert update_params[2] == 7
    assert update_params[3] == "P1"
    assert update_params[4] == "G1"


def test_register_patient_insurance_provider_not_found_still_succeeds(client, fake_db, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("INSERT INTO users", lastrowid=42)
    fake_db.on("FROM insurance_providers", one=None)
    fake_db.on("UPDATE patients", rowcount=1)
    resp = client.post("/register", data=_patient_form(insurance_provider="Unknown"))
    assert resp.status_code == 302
    assert any("Registration successful" in msg for _, msg in flashes())


def test_register_patient_update_rowcount_zero_warns(client, fake_db, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("INSERT INTO users", lastrowid=42)
    fake_db.on("UPDATE patients", rowcount=0)
    resp = client.post("/register", data=_patient_form())
    assert resp.status_code == 302
    msgs = [msg for _, msg in flashes()]
    assert any("Registration successful" in msg for msg in msgs)
    assert any("issue updating patient-specific details" in msg for msg in msgs)


def test_register_duplicate_existing_user(client, fake_db, render_template_mock, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("SELECT user_id FROM users", one={"user_id": 1})
    resp = client.post("/register", data=_patient_form())
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Register.html"
    assert any("already exists" in msg for _, msg in flashes())


def test_register_duplicate_pending_user(client, fake_db, render_template_mock, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("FROM pending_registrations", one={"id": 3})
    resp = client.post("/register", data=_patient_form())
    assert resp.status_code == 200
    assert any("pending approval" in msg for _, msg in flashes())


def test_register_doctor_success(client, fake_db, render_template_mock, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("INSERT INTO pending_registrations", lastrowid=9)
    resp = client.post("/register", data=_doctor_form())
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login"
    assert any("submitted for approval" in msg for _, msg in flashes())
    conn = fake_db.connections[-1]
    assert conn.commits == 1
    assert conn.autocommit is True
    params = fake_db.params_for("INSERT INTO pending_registrations")[0]
    assert params[4] != "password123"
    assert check_password_hash(params[4], "password123")
    assert params[8] == 1
    assert params[9] == 10


def test_register_doctor_insert_missing_id_errors(client, fake_db, render_template_mock, flashes):
    _setup_register_lookups(fake_db)
    fake_db.on("INSERT INTO pending_registrations", lastrowid=0)
    resp = client.post("/register", data=_doctor_form())
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Register.html"
    assert any("An error occurred" in msg for _, msg in flashes())


def test_register_db_error_rolls_back(client, fake_db, render_template_mock, flashes):
    _setup_register_lookups(fake_db)
    fake_db.error("INSERT INTO users", mysql.connector.Error("insert failed"))
    resp = client.post("/register", data=_patient_form())
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Register.html"
    assert any("insert failed" in msg for _, msg in flashes())
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1
    assert conn.autocommit is True


def test_register_db_unavailable(client, fake_db, render_template_mock, flashes):
    fake_db.available = False
    resp = client.post("/register", data=_patient_form())
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "Register.html"
    assert any("Database connection failed" in msg for _, msg in flashes())


# ---------------------------------------------------------------------------
# routes/password_reset.py
# ---------------------------------------------------------------------------

def _call_view(app, func, path, method="GET", data=None, *args, **kwargs):
    with app.test_request_context(path, method=method, data=data):
        result = func(*args, **kwargs)
        flashes = list(session.get("_flashes", []))
    response = app.make_response(result)
    return response, flashes


def test_send_reset_email_without_mail(app, monkeypatch):
    monkeypatch.setattr(reset_mod, "mail", None)
    with app.test_request_context("/"):
        assert reset_mod.send_reset_email("u@example.com", "tok") is False
        assert any("server configuration issue" in msg for _, msg in session.get("_flashes", []))


def _reset_app():
    from flask import Flask
    local_app = Flask(__name__)
    local_app.secret_key = "reset-test"
    local_app.register_blueprint(reset_mod.password_reset_bp)
    local_app.extensions["mail"] = SimpleNamespace(default_sender="noreply@test.local")
    return local_app


def test_send_reset_email_success(monkeypatch):
    mail = MagicMock()
    monkeypatch.setattr(reset_mod, "mail", mail)
    with _reset_app().test_request_context("/"):
        assert reset_mod.send_reset_email("u@example.com", "tok123") is True
    mail.send.assert_called_once()
    message = mail.send.call_args.args[0]
    assert message.recipients == ["u@example.com"]
    assert "reset_password/tok123" in message.body
    assert "60 minutes" in message.body


def test_send_reset_email_failure(monkeypatch):
    mail = MagicMock()
    mail.send.side_effect = RuntimeError("smtp down")
    monkeypatch.setattr(reset_mod, "mail", mail)
    with _reset_app().test_request_context("/"):
        assert reset_mod.send_reset_email("u@example.com", "tok") is False
        assert any("error occurred while trying to send" in msg for _, msg in session.get("_flashes", []))


def test_request_reset_get(app, render_template_mock):
    resp, flashes = _call_view(app, reset_mod.request_reset_route, "/request_reset")
    assert resp.status_code == 200
    args, kwargs = render_template_mock.call_args
    assert args[0] == "request_reset.html"
    assert kwargs["form_data"] == {}


def test_request_reset_missing_email(app, render_template_mock):
    resp, flashes = _call_view(
        app, reset_mod.request_reset_route, "/request_reset", method="POST", data={"email": "  "}
    )
    assert resp.status_code == 200
    assert any("Please enter your email address" in msg for _, msg in flashes)


def test_request_reset_user_found_updates_token_and_sends_email(app, fake_db, monkeypatch):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    sent = {}
    monkeypatch.setattr(
        reset_mod, "send_reset_email", lambda email, token: sent.update(email=email, token=token) or True
    )
    resp, flashes = _call_view(
        app, reset_mod.request_reset_route, "/request_reset", method="POST", data={"email": "U@Example.com "}
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert sent["email"] == "u@example.com"
    assert len(sent["token"]) >= 32
    params = fake_db.params_for("UPDATE users")[0]
    assert params[0] == sent["token"]
    assert isinstance(params[1], datetime)
    assert params[2] == 5
    assert fake_db.connections[-1].commits == 1
    assert any("If an account with that email exists" in msg for _, msg in flashes)


def test_request_reset_user_not_found_same_response(app, fake_db):
    fake_db.on("FROM users", one=None)
    resp, flashes = _call_view(
        app, reset_mod.request_reset_route, "/request_reset", method="POST", data={"email": "nobody@example.com"}
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert fake_db.executed("UPDATE users") == []
    assert any("If an account with that email exists" in msg for _, msg in flashes)


def test_request_reset_db_failure_redirects_with_flash(app, fake_db):
    fake_db.error("FROM users", mysql.connector.Error("db down"))
    resp, flashes = _call_view(
        app, reset_mod.request_reset_route, "/request_reset", method="POST",
        data={"email": "u@example.com"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/request_reset")
    assert any("error occurred processing your request" in msg for _, msg in flashes)
    assert fake_db.connections[-1].rollbacks >= 1


def test_request_reset_connection_failure_redirects_with_flash(app, fake_db):
    fake_db.available = False
    resp, flashes = _call_view(
        app, reset_mod.request_reset_route, "/request_reset", method="POST",
        data={"email": "u@example.com"},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/request_reset")
    assert any("error occurred processing your request" in msg for _, msg in flashes)


def test_reset_password_invalid_token_redirects(app, fake_db, render_template_mock):
    fake_db.on("FROM users", one=None)
    resp, flashes = _call_view(app, reset_mod.reset_password_route, "/reset_password/badtoken", token="badtoken")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert any("Invalid or expired password reset link" in msg for _, msg in flashes)
    assert not render_template_mock.called


def test_reset_password_valid_token_get(app, fake_db, render_template_mock):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    resp, flashes = _call_view(app, reset_mod.reset_password_route, "/reset_password/tok", token="tok")
    assert resp.status_code == 200
    args, kwargs = render_template_mock.call_args
    assert args[0] == "reset_password.html"
    assert kwargs["token"] == "tok"
    assert kwargs["form_data"] == {}


@pytest.mark.parametrize(
    "password,confirm,message",
    [
        ("", "", "Please enter and confirm your new password"),
        ("password123", "different", "Passwords do not match"),
        ("short", "short", "at least 8 characters"),
    ],
)
def test_reset_password_validation_errors(app, fake_db, render_template_mock, password, confirm, message):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    resp, flashes = _call_view(
        app, reset_mod.reset_password_route, "/reset_password/tok", method="POST",
        data={"password": password, "confirm_password": confirm}, token="tok",
    )
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "reset_password.html"
    assert any(message in msg for _, msg in flashes)


def test_reset_password_success(app, fake_db, flashes_holder=None):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    fake_db.on("UPDATE users", rowcount=1)
    resp, flashes = _call_view(
        app, reset_mod.reset_password_route, "/reset_password/tok", method="POST",
        data={"password": "newpassword123", "confirm_password": "newpassword123"}, token="tok",
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert any("successfully reset" in msg for _, msg in flashes)
    params = fake_db.params_for("UPDATE users")[0]
    assert params[0] != "newpassword123"
    assert check_password_hash(params[0], "newpassword123")
    assert params[1] == 5
    assert params[2] == "tok"
    conn = fake_db.connections[-1]
    assert conn.transactions == 1
    assert conn.commits == 1


def test_reset_password_rowcount_zero_rolls_back(app, fake_db):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    fake_db.on("UPDATE users", rowcount=0)
    resp, flashes = _call_view(
        app, reset_mod.reset_password_route, "/reset_password/tok", method="POST",
        data={"password": "newpassword123", "confirm_password": "newpassword123"}, token="tok",
    )
    assert resp.status_code == 302
    assert any("Could not reset password" in msg for _, msg in flashes)
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1
    assert conn.commits == 0


def test_reset_password_update_db_error(app, fake_db, render_template_mock):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    fake_db.error("UPDATE users", mysql.connector.Error("update failed"))
    resp, flashes = _call_view(
        app, reset_mod.reset_password_route, "/reset_password/tok", method="POST",
        data={"password": "newpassword123", "confirm_password": "newpassword123"}, token="tok",
    )
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "reset_password.html"
    assert any("database error occurred while updating" in msg for _, msg in flashes)
    assert fake_db.connections[-1].rollbacks == 1


def test_reset_password_update_unexpected_error(app, fake_db, render_template_mock):
    fake_db.on("FROM users", one={"user_id": 5, "email": "u@example.com"})
    fake_db.error("UPDATE users", ValueError("boom"))
    resp, flashes = _call_view(
        app, reset_mod.reset_password_route, "/reset_password/tok", method="POST",
        data={"password": "newpassword123", "confirm_password": "newpassword123"}, token="tok",
    )
    assert resp.status_code == 200
    assert render_template_mock.call_args.args[0] == "reset_password.html"
    assert any("unexpected error occurred while updating" in msg for _, msg in flashes)
    assert fake_db.connections[-1].rollbacks == 1


def test_reset_password_token_check_db_error(app, fake_db):
    fake_db.error("FROM users", mysql.connector.Error("db down"))
    resp, flashes = _call_view(app, reset_mod.reset_password_route, "/reset_password/tok", token="tok")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert any("error occurred verifying the reset link" in msg for _, msg in flashes)


def test_reset_password_token_check_unexpected_error(app, fake_db):
    fake_db.error("FROM users", ValueError("boom"))
    resp, flashes = _call_view(app, reset_mod.reset_password_route, "/reset_password/tok", token="tok")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert any("unexpected error occurred" in msg for _, msg in flashes)


def test_reset_password_connection_failure(app, fake_db):
    fake_db.available = False
    resp, flashes = _call_view(app, reset_mod.reset_password_route, "/reset_password/tok", token="tok")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    assert any("error occurred verifying the reset link" in msg for _, msg in flashes)


def test_password_reset_blueprint_registered_on_app(app):
    assert "password_reset" in app.blueprints
    assert "password_reset.request_reset_route" in app.view_functions
    assert "password_reset.reset_password_route" in app.view_functions
