import logging
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

import mysql.connector
import pytest
from flask import Flask, g
from PIL import Image

import app as app_module
from routes import shared_utils
from routes.Doctor_Portal import utils as doctor_utils
from utils import auth_helpers, directory_configs, logging_config, template_helpers


def _user(role=None, user_id=1, authenticated=True, **extra):
    data = {"is_authenticated": authenticated}
    if role is not None:
        data["user_type"] = role
    if user_id is not None:
        data["id"] = user_id
    data.update(extra)
    return SimpleNamespace(**data)


# ---------------------------------------------------------------------------
# app.py: routes, handlers, request hooks, configuration
# ---------------------------------------------------------------------------

def test_health_and_heartbeat_routes(client):
    assert client.get("/health").data == b"OK"
    resp = client.get(
        "/api/0/organizations/health-guide/heartbeat_check/123e4567-e89b-12d3-a456-426614174000"
    )
    assert resp.status_code == 200
    assert resp.get_json()["uuid"] == "123e4567-e89b-12d3-a456-426614174000"
    resp2 = client.get(
        "/api/0/organizations/health-guide/heartbeat_check/123e4567-e89b-12d3-a456-426614174000/"
    )
    assert resp2.status_code == 200


def test_404_handler_returns_json(client):
    resp = client.get("/definitely-not-a-route")
    assert resp.status_code == 404
    assert resp.get_json() == {"error": "Not Found"}


def test_exception_handler_returns_500_and_logs(app, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        app_module, "log_security_event", lambda **kwargs: captured.update(kwargs)
    )
    with app.test_request_context("/boom", method="GET"):
        body, code = app_module.handle_exception(ValueError("bad"))
    assert code == 500
    assert body == {"error": "Internal Server Error"}
    assert captured["event_type"] == "UNHANDLED_EXCEPTION"
    assert captured["details"]["path"] == "/boom"


def test_before_request_logging_sets_request_state(app):
    with app.test_request_context(
        "/x", headers={"X-Forwarded-For": "9.9.9.9"}, environ_base={"REMOTE_ADDR": "1.1.1.1"}
    ):
        app_module.before_request_logging()
        assert g.request_ip == "9.9.9.9"
        assert isinstance(g.start_time, float)


def test_after_request_logging_records_request(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "log_api_request", lambda **kw: calls.append(kw))
    client = app.test_client()
    resp = client.get("/health", headers={"X-Forwarded-For": "4.4.4.4"})
    assert resp.status_code == 200
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "GET"
    assert call["path"] == "/health"
    assert call["status_code"] == 200
    assert call["user_id"] is None
    assert call["ip_address"] == "4.4.4.4"
    assert call["duration_ms"] >= 0


def test_after_request_logging_includes_authenticated_user(client, login_as, monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "log_api_request", lambda **kw: calls.append(kw))
    login_as("doctor", user_id=22)
    client.get("/health")
    assert calls[0]["user_id"] == "22"


def test_after_request_logging_skips_when_no_start_time(app):
    with app.test_request_context("/health"):
        response = app.make_response(("OK", 200))
        result = app_module.after_request_logging(response)
        assert result is response


def test_app_configuration_defaults(app):
    assert app.config["MAX_CONTENT_LENGTH"] == 16 * 1024 * 1024
    assert app.config["SECRET_KEY"]
    assert app.config["UPLOAD_FOLDER_BASE"].endswith("static/uploads")


# ---------------------------------------------------------------------------
# utils/directory_configs.py
# ---------------------------------------------------------------------------

def test_configure_directories_creates_dirs_and_sets_config(tmp_path, monkeypatch):
    base = tmp_path / "uploads"
    monkeypatch.setattr(directory_configs, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(directory_configs, "UPLOAD_FOLDER_BASE", str(base))
    names = [
        "UPLOAD_FOLDER_PROFILE", "UPLOAD_FOLDER_DOCS", "UPLOAD_FOLDER_DEPARTMENTS",
        "UPLOAD_FOLDER_CONDITIONS", "UPLOAD_FOLDER_CONDITION_VIDEOS",
        "UPLOAD_FOLDER_ATTACHMENTS", "UPLOAD_FOLDER_PATIENT_REPORTS",
        "UPLOAD_FOLDER_VACCINE_CATEGORY_IMAGES",
    ]
    for name in names:
        monkeypatch.setattr(directory_configs, name, str(base / name.lower()))
    fake_app = Flask(__name__)
    directory_configs.configure_directories(fake_app)
    assert fake_app.config["STATIC_FOLDER_PATH_ABS"] == str(tmp_path / "static")
    assert fake_app.config["UPLOAD_FOLDER_BASE"] == str(base)
    assert base.is_dir()
    for name in names:
        assert (base / name.lower()).is_dir()
    assert fake_app.config["ALLOWED_IMAGE_EXTENSIONS"] == directory_configs.ALLOWED_IMAGE_EXTENSIONS


def test_configure_directories_handles_os_error(tmp_path, monkeypatch):
    base = tmp_path / "uploads"
    monkeypatch.setattr(directory_configs, "UPLOAD_FOLDER_BASE", str(base))
    for name in [
        "UPLOAD_FOLDER_PROFILE", "UPLOAD_FOLDER_DOCS", "UPLOAD_FOLDER_DEPARTMENTS",
        "UPLOAD_FOLDER_CONDITIONS", "UPLOAD_FOLDER_CONDITION_VIDEOS",
        "UPLOAD_FOLDER_ATTACHMENTS", "UPLOAD_FOLDER_PATIENT_REPORTS",
        "UPLOAD_FOLDER_VACCINE_CATEGORY_IMAGES",
    ]:
        monkeypatch.setattr(directory_configs, name, str(base / name.lower()))

    def boom(*args, **kwargs):
        raise OSError("no disk")

    monkeypatch.setattr(directory_configs.os, "makedirs", boom)
    fake_app = Flask(__name__)
    directory_configs.configure_directories(fake_app)  # must not raise
    assert fake_app.config["UPLOAD_FOLDER_BASE"] == str(base)


def test_get_relative_path_for_db(app):
    static_folder = app.static_folder
    abs_path = f"{static_folder}/uploads/foo.png"
    with app.app_context():
        assert directory_configs.get_relative_path_for_db(abs_path) == "uploads/foo.png"
        assert directory_configs.get_relative_path_for_db("/tmp/outside.png") is None


def test_get_relative_path_for_db_no_static_folder(app, monkeypatch):
    with app.app_context():
        monkeypatch.setattr(app, "static_folder", None, raising=False)
        assert directory_configs.get_relative_path_for_db("/tmp/x.png") is None


# ---------------------------------------------------------------------------
# utils/template_helpers.py
# ---------------------------------------------------------------------------

def test_get_current_year():
    assert template_helpers.get_current_year() == datetime.now().year


@pytest.mark.parametrize(
    "value,expected",
    [
        (timedelta(hours=9, minutes=5), "09:05 AM"),
        (timedelta(hours=14, minutes=30), "02:30 PM"),
        (time(14, 30), "02:30 PM"),
        ("plain", "plain"),
        (None, None),
        (timedelta(seconds=-30), "-1 day, 23:59:30"),
    ],
)
def test_format_timedelta_as_time(value, expected):
    assert template_helpers.format_timedelta_as_time(value) == expected


def test_format_timedelta_as_time_custom_format():
    assert template_helpers.format_timedelta_as_time(timedelta(hours=8, minutes=7), "%H:%M") == "08:07"
    assert template_helpers.format_timedelta_as_time(time(8, 7), "%H:%M") == "08:07"


@pytest.mark.parametrize(
    "status,expected",
    [
        (None, "secondary"),
        ("approved", "success"),
        (" APPROVED_USER_CREATED ", "success"),
        ("active", "success"),
        ("completed", "success"),
        ("confirmed", "success"),
        ("paid", "success"),
        ("pending", "warning"),
        ("scheduled", "warning"),
        ("rescheduled", "warning"),
        ("pending_payment", "warning"),
        ("processing", "warning"),
        ("rejected", "danger"),
        ("inactive", "danger"),
        ("suspended", "danger"),
        ("canceled", "danger"),
        ("no-show", "danger"),
        ("failed", "danger"),
        ("expired", "danger"),
        ("pending_info", "info"),
        ("info_requested", "info"),
        ("on_hold", "info"),
        ("whatever", "secondary"),
    ],
)
def test_map_status_to_badge_class(status, expected):
    assert template_helpers.map_status_to_badge_class(status) == expected


def test_register_template_helpers(app):
    template_helpers.register_template_helpers(app)
    assert app.jinja_env.filters["timedelta_to_time"] is template_helpers.format_timedelta_as_time
    assert app.jinja_env.filters["status_badge"] is template_helpers.map_status_to_badge_class
    for name in ["enumerate", "timedelta", "datetime", "date", "time", "get_current_year", "hasattr"]:
        assert name in app.jinja_env.globals


# ---------------------------------------------------------------------------
# utils/logging_config.py
# ---------------------------------------------------------------------------

def test_setup_logging_creates_handlers(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "LOG_DIR", str(tmp_path))
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    fake_app = Flask(__name__)
    try:
        logging_config.setup_logging(fake_app)
        assert fake_app.logger.level == logging.DEBUG
        handlers = fake_app.logger.handlers
        assert len(handlers) == 3
        file_handlers = [h for h in handlers if hasattr(h, "baseFilename")]
        names = sorted(Path(h.baseFilename).name for h in file_handlers)
        assert names == ["app.log", "error.log"]
        assert any(getattr(h, "level", None) == logging.ERROR for h in handlers)
    finally:
        for handler in list(fake_app.logger.handlers):
            handler.close()
        fake_app.logger.handlers.clear()


def test_log_user_activity_writes_file_and_logs(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(logging_config, "LOG_DIR", str(tmp_path))
    caplog.set_level(logging.INFO, logger="activity")
    logging_config.log_user_activity(7, "LOGIN", details={"x": 1}, ip_address="1.2.3.4")
    text = (tmp_path / "activity.log").read_text()
    assert "'user_id': 7" in text
    assert "'action': 'LOGIN'" in text
    assert "'x': 1" in text
    assert "'ip_address': '1.2.3.4'" in text
    assert any("USER_ACTIVITY" in rec.message for rec in caplog.records)


def test_log_security_event_writes_file_and_logs(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(logging_config, "LOG_DIR", str(tmp_path))
    caplog.set_level(logging.INFO, logger="security")
    logging_config.log_security_event("FAILED_LOGIN", user_id=3, ip_address="2.2.2.2")
    text = (tmp_path / "security.log").read_text()
    assert "'event_type': 'FAILED_LOGIN'" in text
    assert "'details': {}" in text
    assert any("SECURITY_EVENT" in rec.message for rec in caplog.records)


def test_log_api_request_formats_line(caplog):
    caplog.set_level(logging.INFO, logger="access")
    logging_config.log_api_request("GET", "/health", 200, 12.345, user_id=1, ip_address="1.1.1.1")
    assert any("GET /health 200 12.35ms" in rec.message for rec in caplog.records)


def test_log_database_query_formats_details(caplog):
    caplog.set_level(logging.INFO, logger="database")
    logging_config.log_database_query("SELECT", "users", 4.2, rows_affected=2, error="x")
    assert any("DB_QUERY" in rec.message and "'rows_affected': 2" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# utils/auth_helpers.py
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "user,expected",
    [
        (None, False),
        (_user("patient", authenticated=False), False),
        (_user("patient"), True),
        (_user("doctor"), False),
        (_user(None), False),
    ],
)
def test_auth_helpers_check_patient(user, expected):
    assert auth_helpers.check_patient_authorization(user) is expected


@pytest.mark.parametrize(
    "user,expected",
    [
        (None, False),
        (_user("doctor", authenticated=False), False),
        (_user("doctor"), True),
        (_user("patient"), False),
        (_user(None), False),
    ],
)
def test_auth_helpers_check_doctor(user, expected):
    assert auth_helpers.check_doctor_authorization(user) is expected


# ---------------------------------------------------------------------------
# routes/shared_utils.py
# ---------------------------------------------------------------------------

def test_resize_avatar_image_resizes_and_converts(tmp_path, app):
    path = tmp_path / "avatar.png"
    Image.new("RGBA", (300, 150), (255, 0, 0, 255)).save(path)
    with app.app_context():
        shared_utils.resize_avatar_image(str(path), size=64)
    with Image.open(path) as im:
        assert im.size == (64, 64)


def test_resize_avatar_image_handles_bad_file(tmp_path, app):
    path = tmp_path / "bad.png"
    path.write_text("not an image")
    with app.app_context():
        shared_utils.resize_avatar_image(str(path), size=64)
    assert path.read_text() == "not an image"


def test_check_provider_authorization():
    assert shared_utils.check_provider_authorization(None) is False
    assert shared_utils.check_provider_authorization(_user("doctor")) is True
    assert shared_utils.check_provider_authorization(_user("nutritionist")) is True
    assert shared_utils.check_provider_authorization(_user("patient")) is False
    assert shared_utils.check_provider_authorization(_user("doctor", authenticated=False)) is False


def test_check_doctor_authorization_shared():
    assert shared_utils.check_doctor_authorization(_user("doctor")) is True
    assert shared_utils.check_doctor_authorization(_user("nutritionist")) is False
    assert shared_utils.check_doctor_authorization(_user("doctor", authenticated=False)) is False
    assert shared_utils.check_doctor_authorization(None) is False


def test_get_provider_id_shared(app):
    assert shared_utils.get_provider_id(_user("doctor", user_id=5)) == 5
    assert shared_utils.get_provider_id(_user("doctor", user_id="6")) == 6
    with app.app_context():
        assert shared_utils.get_provider_id(None) is None
        assert shared_utils.get_provider_id(SimpleNamespace()) is None
        assert shared_utils.get_provider_id(_user("doctor", user_id=None)) is None
        assert shared_utils.get_provider_id(_user("doctor", user_id="abc")) is None


def test_route_modules_share_central_db_connection():
    import db as db_module
    import sys

    assert shared_utils.get_db_connection is db_module.get_db_connection
    for name, module in list(sys.modules.items()):
        if name.startswith("routes") and hasattr(module, "get_db_connection"):
            assert module.get_db_connection is db_module.get_db_connection, name


def test_shared_get_enum_values_parses_caches_and_handles_errors(app, fake_db, monkeypatch):
    monkeypatch.setattr(shared_utils, "get_db_connection", lambda: fake_db.new_connection(), raising=False)
    fake_db.on("COLUMN_TYPE", one=("enum('a','b','c')",))
    with app.app_context():
        assert shared_utils.get_enum_values("t", "c") == ["a", "b", "c"]
        assert shared_utils.get_enum_values("t", "c") == ["a", "b", "c"]
    assert len(fake_db.executed("COLUMN_TYPE")) == 1

    shared_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.on("COLUMN_TYPE", one=None)
    with app.app_context():
        assert shared_utils.get_enum_values("t", "missing") == []
    assert shared_utils.ENUM_CACHE["t_missing"] == []

    shared_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.error("COLUMN_TYPE", mysql.connector.Error("db down"))
    with app.app_context():
        assert shared_utils.get_enum_values("t", "err") == []
    assert "t_err" not in shared_utils.ENUM_CACHE

    shared_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert shared_utils.get_enum_values("t", "down") == []


def test_shared_get_all_simple_builds_query_and_handles_errors(app, fake_db, monkeypatch):
    monkeypatch.setattr(shared_utils, "get_db_connection", lambda: fake_db.new_connection(), raising=False)
    rows = [{"id": 1, "name": "Alpha"}]
    fake_db.on("FROM specializations", rows=rows)
    with app.app_context():
        assert shared_utils.get_all_simple(
            "specializations", "specialization_id", "name",
            where_clause="is_active = TRUE", order_by="name"
        ) == rows
    sql = fake_db.executed("FROM specializations")[0]
    assert "SELECT specialization_id, name" in sql
    assert "WHERE is_active = TRUE" in sql
    assert "ORDER BY name" in sql
    assert shared_utils.get_specializations() == rows

    fake_db.rules.clear()
    fake_db.error("FROM broken", mysql.connector.Error("boom"))
    with app.app_context():
        assert shared_utils.get_all_simple("broken", "id", "name") == []
    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert shared_utils.get_all_simple("x", "id", "name") == []


def test_get_all_provider_locations(app, fake_db, monkeypatch):
    monkeypatch.setattr(shared_utils, "get_db_connection", lambda: fake_db.new_connection(), raising=False)
    rows = [{"location_id": 1, "name": "Clinic"}]
    fake_db.on("FROM locations", rows=rows)
    with app.app_context():
        assert shared_utils.get_all_provider_locations(2) == rows
    sql = fake_db.executed("FROM locations")[0]
    assert "is_active = TRUE" in sql

    missing = mysql.connector.Error("missing table")
    missing.errno = 1146
    fake_db.rules.clear()
    fake_db.error("FROM locations", missing)
    with app.app_context():
        assert shared_utils.get_all_provider_locations(2) == []

    other = mysql.connector.Error("other")
    other.errno = 9999
    fake_db.rules.clear()
    fake_db.error("FROM locations", other)
    with app.app_context():
        assert shared_utils.get_all_provider_locations(2) == []

    fake_db.rules.clear()
    fake_db.error("FROM locations", ValueError("unexpected"))
    with app.app_context():
        assert shared_utils.get_all_provider_locations(2) == []

    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert shared_utils.get_all_provider_locations(2) == []


def test_get_appointment_duration():
    assert shared_utils.get_appointment_duration("initial") == 60
    assert shared_utils.get_appointment_duration("FOLLOW-UP") == 30
    assert shared_utils.get_appointment_duration("consultation") == 45
    assert shared_utils.get_appointment_duration("urgent") == 30
    assert shared_utils.get_appointment_duration("routine") == 20
    assert shared_utils.get_appointment_duration("telehealth") == 30
    assert shared_utils.get_appointment_duration("unknown") == 30
    assert shared_utils.get_appointment_duration(None) == 30


@pytest.mark.parametrize(
    "filename,allowed,expected",
    [
        ("photo.PNG", {"png"}, True),
        ("archive.tar.gz", {"gz"}, True),
        ("noext", {"png"}, False),
        ("", {"png"}, False),
        ("file.exe", {"png"}, False),
    ],
)
def test_allowed_file_shared(filename, allowed, expected):
    assert shared_utils.allowed_file(filename, allowed) is expected


def test_generate_secure_filename_shared():
    name = shared_utils.generate_secure_filename("My Photo.JPG")
    assert re.fullmatch(r"[0-9a-f]{32}\.jpg", name)
    plain = shared_utils.generate_secure_filename("README")
    assert re.fullmatch(r"[0-9a-f]{32}", plain)
    dotted = shared_utils.generate_secure_filename("a.b.c.PDF")
    assert re.fullmatch(r"[0-9a-f]{32}\.pdf", dotted)
    hidden = shared_utils.generate_secure_filename(".env")
    assert re.fullmatch(r"[0-9a-f]{32}\.env", hidden)


# ---------------------------------------------------------------------------
# routes/Doctor_Portal/utils.py
# ---------------------------------------------------------------------------

def test_doctor_utils_authorization_helpers():
    assert doctor_utils.check_doctor_authorization(None) is False
    assert doctor_utils.check_doctor_authorization(SimpleNamespace(is_authenticated=True)) is False
    assert doctor_utils.check_doctor_authorization(_user("doctor")) is True
    assert doctor_utils.check_doctor_authorization(_user("patient")) is False
    assert doctor_utils.check_doctor_authorization(_user("doctor", authenticated=False)) is False

    assert doctor_utils.check_provider_authorization(None) is False
    assert doctor_utils.check_provider_authorization(_user("doctor")) is True
    assert doctor_utils.check_provider_authorization(_user("nutritionist")) is False
    assert doctor_utils.check_provider_authorization(_user("doctor", authenticated=False)) is False


def test_can_modify_appointment(fake_db):
    fake_db.on("SELECT 1 FROM appointments", one={"1": 1})
    cursor = fake_db.new_connection().cursor()
    assert doctor_utils.can_modify_appointment(cursor, 1, 2) is True

    fake_db.rules.clear()
    fake_db.on("SELECT 1 FROM appointments", one=None)
    cursor = fake_db.new_connection().cursor()
    assert doctor_utils.can_modify_appointment(cursor, 1, 2) is False

    fake_db.rules.clear()
    fake_db.error("SELECT 1 FROM appointments", mysql.connector.Error("db"))
    cursor = fake_db.new_connection().cursor()
    assert doctor_utils.can_modify_appointment(cursor, 1, 2) is False


def test_check_doctor_or_dietitian_authorization_read_only():
    assert doctor_utils.check_doctor_or_dietitian_authorization(None) is False
    assert doctor_utils.check_doctor_or_dietitian_authorization(_user("patient")) is False
    assert doctor_utils.check_doctor_or_dietitian_authorization(_user("doctor", authenticated=False)) is False
    assert doctor_utils.check_doctor_or_dietitian_authorization(_user("doctor")) is True


def test_check_doctor_or_dietitian_authorization_requires_specialization(fake_db):
    user = _user("doctor", user_id=2)
    fake_db.on("specialization_name", one={"specialization_name": "Registered Dietitian"})
    assert doctor_utils.check_doctor_or_dietitian_authorization(user, require_dietitian_for_edit=True) is True

    fake_db.rules.clear()
    fake_db.on("specialization_name", one={"specialization_name": "Surgeon"})
    assert doctor_utils.check_doctor_or_dietitian_authorization(user, require_dietitian_for_edit=True) is False

    fake_db.rules.clear()
    fake_db.on("specialization_name", one=None)
    assert doctor_utils.check_doctor_or_dietitian_authorization(user, require_dietitian_for_edit=True) is False

    fake_db.rules.clear()
    fake_db.error("specialization_name", mysql.connector.Error("db"))
    assert doctor_utils.check_doctor_or_dietitian_authorization(user, require_dietitian_for_edit=True) is False

    fake_db.rules.clear()
    fake_db.available = False
    assert doctor_utils.check_doctor_or_dietitian_authorization(user, require_dietitian_for_edit=True) is False

    fake_db.rules.clear()
    fake_db.available = True
    assert doctor_utils.check_doctor_or_dietitian_authorization(_user("doctor", user_id="bad"), require_dietitian_for_edit=True) is False

    fake_db.error("specialization_name", ValueError("unexpected"))
    assert doctor_utils.check_doctor_or_dietitian_authorization(user, require_dietitian_for_edit=True) is False


def test_is_doctor_authorized_for_patient(fake_db):
    assert doctor_utils.is_doctor_authorized_for_patient(None, 1) is False
    assert doctor_utils.is_doctor_authorized_for_patient(1, None) is False

    fake_db.on("FROM appointments", one=(1,))
    assert doctor_utils.is_doctor_authorized_for_patient(1, 3) is True

    fake_db.rules.clear()
    fake_db.on("FROM appointments", one=None)
    assert doctor_utils.is_doctor_authorized_for_patient(1, 3) is False

    fake_db.rules.clear()
    fake_db.error("FROM appointments", mysql.connector.Error("db"))
    assert doctor_utils.is_doctor_authorized_for_patient(1, 3) is False

    fake_db.rules.clear()
    fake_db.error("FROM appointments", ValueError("unexpected"))
    assert doctor_utils.is_doctor_authorized_for_patient(1, 3) is False

    fake_db.rules.clear()
    fake_db.available = False
    assert doctor_utils.is_doctor_authorized_for_patient(1, 3) is False


def test_doctor_utils_get_provider_id():
    assert doctor_utils.get_provider_id(None) is None
    assert doctor_utils.get_provider_id(_user("doctor", user_id=4)) == 4
    assert doctor_utils.get_provider_id(_user("doctor", user_id="5")) == 5
    assert doctor_utils.get_provider_id(SimpleNamespace(user_id=6)) == 6
    assert doctor_utils.get_provider_id(SimpleNamespace()) is None
    assert doctor_utils.get_provider_id(SimpleNamespace(id="nope")) is None


def test_doctor_utils_get_enum_values(app, fake_db):
    fake_db.on("COLUMN_TYPE", one=("enum('x','y')",))
    with app.app_context():
        assert doctor_utils.get_enum_values("t", "c") == ["x", "y"]
        assert doctor_utils.get_enum_values("t", "c") == ["x", "y"]
    assert len(fake_db.executed("COLUMN_TYPE")) == 1

    doctor_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.on("COLUMN_TYPE", one=(b"enum('u','v')",))
    with app.app_context():
        assert doctor_utils.get_enum_values("t", "bytes") == ["u", "v"]

    doctor_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.on("COLUMN_TYPE", one=("varchar(10)",))
    with app.app_context():
        assert doctor_utils.get_enum_values("t", "varchar") == []
    assert doctor_utils.ENUM_CACHE["t_varchar"] == []

    doctor_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.on("COLUMN_TYPE", one=None)
    with app.app_context():
        assert doctor_utils.get_enum_values("t", "none") == []

    doctor_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.error("COLUMN_TYPE", mysql.connector.Error("db"))
    with app.app_context():
        assert doctor_utils.get_enum_values("t", "err") == []
    assert "t_err" not in doctor_utils.ENUM_CACHE

    doctor_utils.ENUM_CACHE.clear()
    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert doctor_utils.get_enum_values("t", "down") == []


def test_doctor_utils_get_all_simple(app, fake_db):
    rows = [{"id": 1, "name": "Dept"}]
    fake_db.on("FROM ", rows=rows)
    with app.app_context():
        result = doctor_utils.get_all_simple(
            "departments", "department_id", "name",
            where_clause="is_active = %s", order_by="name", params=(True,)
        )
    assert result == rows
    sql = fake_db.executed("AS name FROM")[0]
    assert "SELECT " in sql and " AS id, name AS name FROM " in sql
    assert "WHERE is_active = %s" in sql
    assert "ORDER BY name ASC" in sql

    with app.app_context():
        assert doctor_utils.get_all_simple("bad;table", "id", "name") == []

    fake_db.rules.clear()
    fake_db.error("FROM ", mysql.connector.Error("db"))
    with app.app_context():
        assert doctor_utils.get_all_simple("departments", "id", "name") == []

    fake_db.rules.clear()
    fake_db.error("FROM ", ValueError("unexpected"))
    with app.app_context():
        assert doctor_utils.get_all_simple("departments", "id", "name") == []

    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert doctor_utils.get_all_simple("departments", "id", "name") == []


def test_calculate_age():
    today = date.today()
    assert doctor_utils.calculate_age(date(today.year - 20, today.month, today.day)) == 20
    assert doctor_utils.calculate_age(datetime(today.year - 21, 1, 1)) == 21
    assert doctor_utils.calculate_age(f"{today.year - 30}-01-01") == 30
    assert doctor_utils.calculate_age(None) is None
    assert doctor_utils.calculate_age("not-a-date") is None
    assert doctor_utils.calculate_age(12345) is None


def test_doctor_utils_allowed_file_and_secure_filename():
    assert doctor_utils.allowed_file("A.JPG", {"jpg"}) is True
    assert doctor_utils.allowed_file("noext", {"jpg"}) is False
    assert doctor_utils.allowed_file(None, {"jpg"}) is False
    assert doctor_utils.allowed_file(123, {"jpg"}) is False

    name = doctor_utils.generate_secure_filename("Scan.PDF")
    assert re.fullmatch(r"[0-9a-f]{32}\.pdf", name)
    plain = doctor_utils.generate_secure_filename("file")
    assert re.fullmatch(r"[0-9a-f]{32}", plain)
    fallback = doctor_utils.generate_secure_filename(None)
    assert re.fullmatch(r"[0-9a-f]{32}\.unknown", fallback)


def test_doctor_utils_get_doctor_details(app, fake_db):
    assert doctor_utils.get_doctor_details(None) is None
    fields = {
        "user_id": 2, "username": "doc", "email": "d@x.com",
        "first_name": "D", "last_name": "Oc", "phone": "1", "country": "EG",
        "account_status": "active", "user_created_at": datetime(2024, 1, 1),
        "doctor_user_id": 2, "specialization_id": 1, "specialization_name": "GP",
        "license_number": "L", "license_state": "EG", "license_expiration": None,
        "npi_number": None, "medical_school": None, "graduation_year": None,
        "certifications": None, "accepting_new_patients": 1, "biography": None,
        "profile_photo_url": None, "clinic_address": None, "verification_status": "approved",
        "department_id": 1, "department_name": "General",
    }
    fake_db.on("FROM users u", one=fields)
    with app.app_context():
        assert doctor_utils.get_doctor_details(2) == fields

    fake_db.rules.clear()
    fake_db.on("FROM users u", one=None)
    with app.app_context():
        assert doctor_utils.get_doctor_details(2) is None

    fake_db.rules.clear()
    fake_db.error("FROM users u", mysql.connector.Error("db"))
    with app.app_context():
        assert doctor_utils.get_doctor_details(2) is None

    fake_db.rules.clear()
    fake_db.error("FROM users u", ValueError("unexpected"))
    with app.app_context():
        assert doctor_utils.get_doctor_details(2) is None

    fake_db.rules.clear()
    fake_db.available = False
    with app.app_context():
        assert doctor_utils.get_doctor_details(2) is None


@pytest.mark.parametrize(
    "value,expected",
    [
        (timedelta(hours=9, minutes=30), "09:30"),
        (time(8, 5), "08:05"),
        (time(20, 15), "20:15"),
        ("08:30", "08:30"),
        ("8", ""),
        (None, ""),
        (42, ""),
    ],
)
def test_doctor_utils_timedelta_to_time_filter(value, expected):
    assert doctor_utils.timedelta_to_time_filter(value) == expected


def test_doctor_utils_timedelta_to_time_filter_custom_format():
    assert doctor_utils.timedelta_to_time_filter(time(20, 15), "%I:%M %p") == "08:15 PM"

# ---------------------------------------------------------------------------
# db.py
# ---------------------------------------------------------------------------

def test_get_db_connection_success_defaults(monkeypatch):
    import db as db_module

    captured = {}
    connection = SimpleNamespace(is_connected=lambda: True)

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return connection

    monkeypatch.setattr(db_module.mysql.connector, "connect", fake_connect)
    for key in ["MYSQL_HOST", "MYSQL_DATABASE", "MYSQL_USER", "MYSQL_PASSWORD"]:
        monkeypatch.delenv(key, raising=False)
    assert db_module.get_db_connection() is connection
    assert captured == {
        "host": "127.0.0.1",
        "database": "Health_Guide",
        "user": "root",
        "password": "",
    }


def test_get_db_connection_uses_env_overrides(monkeypatch):
    import db as db_module

    captured = {}
    connection = SimpleNamespace(is_connected=lambda: True)

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return connection

    monkeypatch.setattr(db_module.mysql.connector, "connect", fake_connect)
    monkeypatch.setenv("MYSQL_HOST", "db")
    monkeypatch.setenv("MYSQL_DATABASE", "mydb")
    monkeypatch.setenv("MYSQL_USER", "u")
    monkeypatch.setenv("MYSQL_PASSWORD", "p")
    assert db_module.get_db_connection() is connection
    assert captured == {"host": "db", "database": "mydb", "user": "u", "password": "p"}


def test_get_db_connection_not_connected_returns_none(monkeypatch):
    import db as db_module

    connection = SimpleNamespace(is_connected=lambda: False)
    monkeypatch.setattr(db_module.mysql.connector, "connect", lambda **kwargs: connection)
    assert db_module.get_db_connection() is None


def test_get_db_connection_error_returns_none(monkeypatch, capsys):
    import db as db_module

    def boom(**kwargs):
        raise db_module.mysql.connector.Error("connect failed")

    monkeypatch.setattr(db_module.mysql.connector, "connect", boom)
    assert db_module.get_db_connection() is None
    assert "Error connecting to MySQL: connect failed" in capsys.readouterr().out


def test_generate_password_hash_script_output(capsys):
    import runpy
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "generate_password_hash.py"
    runpy.run_path(str(path), run_name="__main__")
    out = capsys.readouterr().out
    assert "Plain password: 123456789" in out
    assert "Hashed password: " in out
    assert "UPDATE users SET password = '" in out
    assert "WHERE username = 'Adham';" in out

