import io
import json
import re
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import mysql.connector
import pytest
from werkzeug.datastructures import FileStorage, MultiDict
from werkzeug.security import generate_password_hash, check_password_hash

from routes.Doctor_Portal import (
    disease_management as dm,
    patients_management as pm,
    messaging as msg,
    settings_management as sm,
)
from routes.Doctor_Portal.utils import calculate_age


# ---------------------------------------------------------------------------
# Shared fixtures / helpers
# ---------------------------------------------------------------------------

class TxConnection:
    """Wrap FakeConnection and emulate mysql-connector's in_transaction flag."""

    def __init__(self, inner):
        self._inner = inner
        self.in_transaction = False

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def start_transaction(self):
        self.in_transaction = True
        return self._inner.start_transaction()

    def commit(self):
        self.in_transaction = False
        return self._inner.commit()

    def rollback(self):
        self.in_transaction = False
        return self._inner.rollback()

    def close(self):
        self.in_transaction = False
        return self._inner.close()


@pytest.fixture(autouse=True)
def _wrap_db_connections(fake_db, monkeypatch):
    """Wrap every connection returned to the four modules under test."""
    for mod in (dm, pm, msg, sm):
        original = mod.get_db_connection

        def make_wrapper(original=original):
            def wrapper():
                conn = original()
                if conn is None:
                    return None
                return TxConnection(conn)
            return wrapper

        monkeypatch.setattr(mod, "get_db_connection", make_wrapper())
    return fake_db


@pytest.fixture
def upload_env(tmp_path, monkeypatch, app):
    static = tmp_path / "static"
    uploads = static / "uploads"
    folders = {
        "UPLOAD_FOLDER_BASE": uploads,
        "UPLOAD_FOLDER_PROFILE": uploads / "profile_pics",
        "UPLOAD_FOLDER_DOCS": uploads / "doctor_docs",
        "UPLOAD_FOLDER_CONDITIONS": uploads / "condition_images",
        "UPLOAD_FOLDER_CONDITION_VIDEOS": uploads / "condition_videos",
        "UPLOAD_FOLDER_ATTACHMENTS": uploads / "chat_attachments",
    }
    for key, path in folders.items():
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setitem(app.config, key, str(path))
    monkeypatch.setitem(app.config, "STATIC_FOLDER", str(static))
    monkeypatch.setitem(app.config, "STATIC_FOLDER_PATH_ABS", str(static))
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", {"png", "jpg", "jpeg", "gif", "webp"})
    monkeypatch.setitem(app.config, "ALLOWED_VIDEO_EXTENSIONS", {"mp4", "mov", "avi", "wmv", "mkv", "webm"})
    monkeypatch.setitem(app.config, "ALLOWED_DOC_EXTENSIONS", {"pdf", "png", "jpg", "jpeg", "doc", "docx"})
    monkeypatch.setitem(
        app.config,
        "ALLOWED_ATTACHMENT_EXTENSIONS",
        {"png", "jpg", "jpeg", "gif", "webp", "pdf", "doc", "docx", "txt",
         "xls", "xlsx", "ppt", "pptx", "mp4", "mov"},
    )
    monkeypatch.setattr(app, "static_folder", str(static))
    return SimpleNamespace(
        static=static,
        uploads=uploads,
        profile=folders["UPLOAD_FOLDER_PROFILE"],
        docs=folders["UPLOAD_FOLDER_DOCS"],
        conditions=folders["UPLOAD_FOLDER_CONDITIONS"],
        videos=folders["UPLOAD_FOLDER_CONDITION_VIDEOS"],
        attachments=folders["UPLOAD_FOLDER_ATTACHMENTS"],
    )


@pytest.fixture
def app_ctx(app):
    with app.app_context():
        yield


def make_file(filename, content=b"data", content_type="application/octet-stream"):
    return FileStorage(io.BytesIO(content), filename=filename, content_type=content_type)


def assert_redirect(resp, location, code=302):
    assert resp.status_code == code
    actual = resp.headers["Location"]
    assert actual == location or actual.endswith(location), (actual, location)


def assert_login_redirect(resp, code=302):
    assert resp.status_code == code
    assert "/login" in resp.headers["Location"]


def assert_forbidden(resp):
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Forbidden"}


def assert_rendered(mock, template_name):
    assert mock.called
    assert mock.call_args.args[0] == template_name
    return mock.call_args.kwargs


# ---------------------------------------------------------------------------
# disease_management.py helpers
# ---------------------------------------------------------------------------

def test_dm_check_doctor_authorization():
    assert dm.check_doctor_authorization(SimpleNamespace(is_authenticated=True, user_type="doctor"))
    assert not dm.check_doctor_authorization(SimpleNamespace(is_authenticated=True, user_type="patient"))
    assert not dm.check_doctor_authorization(SimpleNamespace(is_authenticated=False, user_type="doctor"))
    assert not dm.check_doctor_authorization(SimpleNamespace(is_authenticated=True))


def test_dm_get_enum_values_parses_enum(fake_db, app_ctx):
    fake_db.on("SHOW COLUMNS", one={"Type": "enum('low','high',' medium ')"})
    assert dm.get_enum_values("conditions", "urgency_level") == ["low", "high", "medium"]
    query = fake_db.queries[0][0]
    assert "conditions" in query and "urgency_level" in query


def test_dm_get_enum_values_escapes_identifiers(fake_db, app_ctx):
    tick = chr(96)
    dm.get_enum_values("tab" + tick + "le", "col'umn")
    query = fake_db.queries[0][0]
    assert "tab" + tick * 2 + "le" in query
    assert "col''umn" in query


@pytest.mark.parametrize("one", [None, {}, {"Type": "varchar(20)"}])
def test_dm_get_enum_values_returns_empty_for_non_enum(fake_db, app_ctx, one):
    fake_db.on("SHOW COLUMNS", one=one)
    assert dm.get_enum_values("conditions", "urgency_level") == []


def test_dm_get_enum_values_db_error_returns_empty(fake_db, app_ctx):
    fake_db.error("SHOW COLUMNS", mysql.connector.Error("boom"))
    assert dm.get_enum_values("conditions", "urgency_level") == []


def test_dm_get_enum_values_no_connection_returns_empty(fake_db, app_ctx):
    fake_db.available = False
    assert dm.get_enum_values("conditions", "urgency_level") == []


@pytest.mark.parametrize("table,id_col,name_col", [
    ("bad-table", "id", "name"),
    ("good", "bad col", "name"),
    ("good", "id", "name;drop"),
])
def test_dm_get_all_simple_rejects_invalid_identifiers(fake_db, app_ctx, table, id_col, name_col):
    assert dm.get_all_simple(table, id_col, name_col) == []
    assert fake_db.queries == []


def test_dm_get_all_simple_success_orders_by_name(fake_db, app_ctx):
    rows = [{"department_id": 1, "name": "Cardiology"}]
    fake_db.on("departments", rows=rows)
    assert dm.get_all_simple("departments", "department_id", "name") == rows
    query, params = fake_db.queries[0]
    assert "SELECT" in query and "departments" in query and "department_id" in query
    assert "ORDER BY" in query and "ASC" in query
    assert params is None


def test_dm_get_all_simple_without_ordering(fake_db, app_ctx):
    fake_db.on("departments", rows=[])
    dm.get_all_simple("departments", "department_id", "name", order_by_name=False)
    query = fake_db.queries[0][0]
    assert "ORDER BY" not in query


def test_dm_get_all_simple_db_error_returns_empty(fake_db, app_ctx):
    fake_db.error("departments", mysql.connector.Error("boom"))
    assert dm.get_all_simple("departments", "department_id", "name") == []


@pytest.mark.parametrize("helper,table,id_col", [
    (dm.get_all_departments, "departments", "department_id"),
    (dm.get_all_testing_types, "testing_types", "testing_type_id"),
    (dm.get_all_diagnosis_types, "diagnosis_types", "diagnosis_type_id"),
    (dm.get_all_specializations, "specializations", "specialization_id"),
])
def test_dm_simple_list_wrappers(fake_db, app_ctx, helper, table, id_col):
    fake_db.on(table, rows=[{"id": 1, "name": "X"}])
    assert helper() == [{"id": 1, "name": "X"}]
    query = fake_db.queries[0][0]
    assert table in query and id_col in query


def test_dm_get_specializations_for_department_empty_id_no_query(fake_db, app_ctx):
    assert dm.get_specializations_for_department(None) == []
    assert dm.get_specializations_for_department(0) == []
    assert fake_db.queries == []


def test_dm_get_specializations_for_department_success(fake_db, app_ctx):
    rows = [{"specialization_id": 2, "name": "Cardio"}]
    fake_db.on("FROM specializations WHERE department_id", rows=rows)
    assert dm.get_specializations_for_department(4) == rows
    query, params = fake_db.queries[0]
    assert "department_id = %s" in query and "ORDER BY name ASC" in query
    assert params == (4,)


def test_dm_get_specializations_for_department_db_error(fake_db, app_ctx):
    fake_db.error("FROM specializations WHERE department_id", mysql.connector.Error("boom"))
    assert dm.get_specializations_for_department(4) == []


def test_dm_get_doctor_details_success(fake_db, app_ctx):
    row = {"department_id": 1, "department_name": "Cardiology"}
    fake_db.on("FROM doctors d", one=row)
    assert dm.get_doctor_details(2) == row
    query, params = fake_db.queries[0]
    assert "FROM doctors d" in query and "WHERE d.user_id = %s" in query
    assert params == (2,)


def test_dm_get_doctor_details_error_returns_none(fake_db, app_ctx):
    fake_db.error("FROM doctors d", mysql.connector.Error("boom"))
    assert dm.get_doctor_details(2) is None


def test_dm_get_paginated_diseases_defaults(fake_db, app_ctx):
    items = [{"condition_id": 1, "condition_name": "Flu"}]
    fake_db.on("FROM conditions c", rows=items)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 3})
    result = dm.get_paginated_diseases()
    assert result == {"items": items, "total": 3}
    query, params = fake_db.queries[0]
    assert "WHERE c.is_active = TRUE" in query
    assert "ORDER BY c.condition_name ASC" in query
    assert "LIMIT %s OFFSET %s" in query
    assert params == (15, 0)


def test_dm_get_paginated_diseases_search_filters_sort_and_page(fake_db, app_ctx):
    fake_db.on("FROM conditions c", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})
    result = dm.get_paginated_diseases(
        page=3, per_page=5, search_term="flu", sort_by="dept", sort_dir="desc",
        filters={"urgency": "high", "type": "infectious"},
        doctor_department_id=7, doctor_specialization_id=9,
    )
    assert result == {"items": [], "total": 0}
    query, params = fake_db.queries[0]
    assert "ORDER BY d.name DESC" in query
    assert "AND c.department_id = %s" in query
    assert "AND c.urgency_level = %s" in query
    assert "AND c.condition_type = %s" in query
    assert "c.specialization_id = %s" not in query
    assert params == (7, *([f"%flu%"] * 10), "high", "infectious", 5, 10)


def test_dm_get_paginated_diseases_invalid_sort_falls_back(fake_db, app_ctx):
    fake_db.on("FROM conditions c", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})
    dm.get_paginated_diseases(sort_by="nonsense", sort_dir="sideways")
    query = fake_db.queries[0][0]
    assert "ORDER BY c.condition_name ASC" in query


def test_dm_get_paginated_diseases_db_error_returns_default(fake_db, app_ctx):
    fake_db.error("FROM conditions c", mysql.connector.Error("boom"))
    assert dm.get_paginated_diseases() == {"items": [], "total": 0}


def test_dm_get_disease_details_full_success(fake_db, app_ctx):
    condition = {"condition_id": 5, "department_id": 2, "condition_name": "Flu"}
    doctors = [{"doctor_user_id": 2, "first_name": "A", "last_name": "B"}]
    fake_db.on("FROM conditions c", one=condition)
    fake_db.on("FROM doctors doc", rows=doctors)
    result = dm.get_disease_details_full(5)
    assert result == {"condition": condition, "associated_doctors": doctors}
    assert fake_db.params_for("FROM conditions c")[0] == (5,)
    assert fake_db.params_for("FROM doctors doc")[0] == (2,)


def test_dm_get_disease_details_full_not_found(fake_db, app_ctx):
    fake_db.on("FROM conditions c", one=None)
    assert dm.get_disease_details_full(5) is None
    assert not fake_db.executed("FROM doctors doc")


def test_dm_get_disease_details_full_without_department(fake_db, app_ctx):
    fake_db.on("FROM conditions c", one={"condition_id": 5, "department_id": None})
    assert dm.get_disease_details_full(5) == {
        "condition": {"condition_id": 5, "department_id": None},
        "associated_doctors": [],
    }
    assert not fake_db.executed("FROM doctors doc")


def test_dm_get_disease_details_full_error_returns_none(fake_db, app_ctx):
    fake_db.error("FROM conditions c", mysql.connector.Error("boom"))
    assert dm.get_disease_details_full(5) is None


def test_dm_get_disease_details_basic(fake_db, app_ctx):
    row = {"condition_id": 1}
    fake_db.on("SELECT * FROM conditions", one=row)
    assert dm.get_disease_details_basic(1) == row
    assert fake_db.params_for("SELECT * FROM conditions")[0] == (1,)


def test_dm_get_disease_details_basic_errors_return_none(fake_db, app_ctx):
    fake_db.error("SELECT * FROM conditions", mysql.connector.Error("boom"))
    assert dm.get_disease_details_basic(1) is None
    fake_db.available = False
    assert dm.get_disease_details_basic(1) is None


def test_dm_allowed_file_generic_branches(app, app_ctx, monkeypatch):
    monkeypatch.delitem(app.config, "TEST_EXTS", raising=False)
    assert dm._allowed_file_generic("a.png", "TEST_EXTS") is False
    monkeypatch.setitem(app.config, "TEST_EXTS", set())
    assert dm._allowed_file_generic("a.png", "TEST_EXTS") is False
    monkeypatch.setitem(app.config, "TEST_EXTS", {"png", "jpg"})
    assert dm._allowed_file_generic("a.PNG", "TEST_EXTS") is True
    assert dm._allowed_file_generic("a.gif", "TEST_EXTS") is False
    assert dm._allowed_file_generic("noext", "TEST_EXTS") is False
    assert dm._allowed_file_generic("", "TEST_EXTS") is False


def test_dm_save_file_generic_config_errors(app, app_ctx, monkeypatch):
    monkeypatch.delitem(app.config, "UPLOAD_FOLDER_CONDITIONS", raising=False)
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", {"png"})
    assert dm._save_file_generic(make_file("x.png"), "UPLOAD_FOLDER_CONDITIONS",
                                 "ALLOWED_IMAGE_EXTENSIONS") == (
        None, "Server config error: 'UPLOAD_FOLDER_CONDITIONS' not set."
    )


def test_dm_save_file_generic_no_file_and_bad_type(upload_env, app_ctx):
    assert dm._save_file_generic(None, "UPLOAD_FOLDER_CONDITIONS",
                                 "ALLOWED_IMAGE_EXTENSIONS") == (None, "No file selected.")
    assert dm._save_file_generic(make_file(""), "UPLOAD_FOLDER_CONDITIONS",
                                 "ALLOWED_IMAGE_EXTENSIONS") == (None, "No file selected.")
    db_path, err = dm._save_file_generic(make_file("x.txt"), "UPLOAD_FOLDER_CONDITIONS",
                                         "ALLOWED_IMAGE_EXTENSIONS")
    assert db_path is None and err.startswith("File type not allowed. Allowed:")
    assert "png" in err


def test_dm_save_file_generic_success(upload_env, app_ctx):
    db_path, err = dm._save_file_generic(
        make_file("../My Photo.PNG", b"img"), "UPLOAD_FOLDER_CONDITIONS", "ALLOWED_IMAGE_EXTENSIONS"
    )
    assert err is None
    assert db_path.startswith("uploads/condition_images/")
    filename = db_path.rsplit("/", 1)[1]
    assert re.match(r"^\d{20}_My_Photo\.png$", filename)
    saved = upload_env.conditions / filename
    assert saved.exists() and saved.read_bytes() == b"img"


def test_dm_save_file_generic_cleans_up_when_base_missing(upload_env, app, app_ctx, monkeypatch):
    monkeypatch.delitem(app.config, "UPLOAD_FOLDER_BASE", raising=False)
    db_path, err = dm._save_file_generic(
        make_file("x.png", b"img"), "UPLOAD_FOLDER_CONDITIONS", "ALLOWED_IMAGE_EXTENSIONS"
    )
    assert db_path is None
    assert "UPLOAD_FOLDER_BASE not configured" in err
    assert list(upload_env.conditions.iterdir()) == []


def test_dm_delete_file_generic_branches(upload_env, app, app_ctx, monkeypatch):
    assert dm._delete_file_generic(None) == (False, "No filename provided.")
    monkeypatch.delitem(app.config, "STATIC_FOLDER_PATH_ABS", raising=False)
    assert dm._delete_file_generic("uploads/x.png") == (False, "Server configuration error (static path).")
    monkeypatch.setitem(app.config, "STATIC_FOLDER_PATH_ABS", str(upload_env.static))
    assert dm._delete_file_generic("../secret") == (False, "Invalid file path.")
    assert dm._delete_file_generic("uploads/missing.png") == (False, "File not found on server.")


def test_dm_delete_file_generic_success(upload_env, app_ctx):
    target = upload_env.conditions / "gone.png"
    target.write_bytes(b"x")
    assert dm._delete_file_generic("uploads/condition_images/gone.png") == (
        True, "File deleted successfully."
    )
    assert not target.exists()


def test_dm_delete_file_generic_os_error(upload_env, app_ctx, monkeypatch):
    target = upload_env.conditions / "gone.png"
    target.write_bytes(b"x")

    def boom(path):
        raise OSError("disk")

    monkeypatch.setattr(dm.os, "remove", boom)
    ok, message = dm._delete_file_generic("uploads/condition_images/gone.png")
    assert ok is False and message == "Error during file deletion: disk"


def test_dm_save_delete_condition_wrappers(upload_env, app_ctx):
    path, err = dm.save_condition_image(make_file("a.gif", b"g"))
    assert err is None and path.endswith(".gif")
    assert dm.delete_condition_image(path) == (True, "File deleted successfully.")

    path, err = dm.save_condition_video(make_file("a.mp4", b"v"))
    assert err is None and path.endswith(".mp4")
    assert dm.delete_condition_video(path) == (True, "File deleted successfully.")


# ---------------------------------------------------------------------------
# disease_management.py routes
# ---------------------------------------------------------------------------

def _disease_doctor(fake_db, dept=4, dept_name="Cardiology", spec=9, spec_name="EP"):
    fake_db.on("FROM doctors d", one={
        "department_id": dept,
        "department_name": dept_name,
        "specialization_id": spec,
        "specialization_name": spec_name,
    })


def _disease_enums(fake_db):
    fake_db.on("LIKE 'urgency_level'", one={"Type": "enum('low','high')"})
    fake_db.on("LIKE 'condition_type'", one={"Type": "enum('infectious','chronic')"})
    fake_db.on("LIKE 'gender_relevance'", one={"Type": "enum('all','male','female')"})


def _edit_condition_rules(fake_db, dept=4, spec=9, name="Flu"):
    fake_db.on("SELECT * FROM conditions", one={
        "condition_id": 5,
        "condition_name": name,
        "department_id": dept,
        "specialization_id": spec,
    })
    if dept is not None:
        fake_db.on("SELECT name FROM departments", one={"name": "Cardiology"})
    if spec is not None:
        fake_db.on("SELECT name FROM specializations", one={"name": "EP"})
    _disease_enums(fake_db)


def test_dm_list_diseases_requires_login(client, fake_db):
    resp = client.get("/doctor/diseases/")
    assert_login_redirect(resp)


def test_dm_list_diseases_non_doctor_aborts(client, login_as, fake_db):
    login_as("patient")
    resp = client.get("/doctor/diseases/")
    assert_forbidden(resp)


def test_dm_list_diseases_success_context(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    items = [{"condition_id": 1, "condition_name": "Flu"}]
    fake_db.on("FROM conditions c", rows=items)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 16})
    _disease_enums(fake_db)
    resp = client.get("/doctor/diseases/?page=1")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Diseases/disease_list.html")
    assert ctx["diseases"] == items
    assert ctx["search_term"] == ""
    assert ctx["current_page"] == 1
    assert ctx["total_pages"] == 2
    assert ctx["sort_by"] == "name"
    assert ctx["sort_dir"] == "ASC"
    assert ctx["filters"] == {}
    assert ctx["doctor_display_name"] == "Department: Cardiology (Your Specialization: EP)"
    assert ctx["urgency_levels"] == ["low", "high"]
    assert ctx["condition_types"] == ["infectious", "chronic"]
    assert ctx["valid_sort_columns"] is dm.VALID_SORT_COLUMNS
    assert ctx["request_args"]["page"] == "1"
    params = fake_db.params_for("FROM conditions c")[0]
    assert params == (4, 15, 0)


def test_dm_list_diseases_success_without_specialization(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db, spec=None, spec_name=None)
    fake_db.on("FROM conditions c", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})
    _disease_enums(fake_db)
    resp = client.get("/doctor/diseases/")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["doctor_display_name"] == "Department: Cardiology"
    assert ctx["total_pages"] == 0


def test_dm_list_diseases_incomplete_department_flashes(client, login_as, fake_db, render_template_mock, flashes):
    login_as("doctor")
    fake_db.on("FROM doctors d", one={"department_id": 1, "department_name": "N/A"})
    fake_db.on("FROM conditions c", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})
    _disease_enums(fake_db)
    resp = client.get("/doctor/diseases/")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["doctor_display_name"] == "Your Assigned Area (Department Setup Incomplete)"
    assert ("warning", "Your department information is incomplete. Please contact an administrator.") in flashes()


def test_dm_list_diseases_missing_doctor_details(client, login_as, fake_db, render_template_mock, flashes):
    login_as("doctor")
    _disease_enums(fake_db)
    resp = client.get("/doctor/diseases/")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["doctor_display_name"] == "All Conditions"
    assert ("warning", "Could not retrieve your department details.") in flashes()
    params = fake_db.params_for("FROM conditions c")[0]
    assert params == (15, 0)


def test_dm_list_diseases_query_args_and_fallbacks(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    fake_db.on("FROM conditions c", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 10})
    _disease_enums(fake_db)
    resp = client.get(
        "/doctor/diseases/?page=2&search=flu&sort_by=bogus&sort_dir=sideways"
        "&filter_urgency=high&filter_type=chronic"
    )
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["current_page"] == 2
    assert ctx["search_term"] == "flu"
    assert ctx["sort_by"] == "name"
    assert ctx["sort_dir"] == "ASC"
    assert ctx["filters"] == {"urgency": "high", "type": "chronic"}
    assert ctx["total_pages"] == 1
    params = fake_db.params_for("FROM conditions c")[0]
    assert params == (4, *([f"%flu%"] * 10), "high", "chronic", 15, 15)


def test_dm_list_diseases_db_error_still_renders(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    fake_db.error("FROM conditions c", mysql.connector.Error("boom"))
    _disease_enums(fake_db)
    resp = client.get("/doctor/diseases/")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["diseases"] == []
    assert ctx["total_pages"] == 0


def test_dm_view_disease_non_doctor_and_success(client, login_as, fake_db, render_template_mock):
    login_as("patient")
    assert_forbidden(client.get("/doctor/diseases/5"))

    login_as("doctor")
    _disease_enums(fake_db)
    condition = {"condition_id": 5, "department_id": 2}
    doctors = [{"doctor_user_id": 2, "first_name": "A", "last_name": "B"}]
    fake_db.on("FROM conditions c", one=condition)
    fake_db.on("FROM doctors doc", rows=doctors)
    resp = client.get("/doctor/diseases/5")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Diseases/disease_detail.html")
    assert ctx["details"] == {"condition": condition, "associated_doctors": doctors}


def test_dm_view_disease_not_found(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    resp = client.get("/doctor/diseases/5")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("warning", "Condition not found or is inactive.") in flashes()
    assert not render_template_mock.called


def test_dm_add_disease_get(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db, spec=None, spec_name=None)
    _disease_enums(fake_db)
    fake_db.on("testing_types", rows=[{"id": 1, "name": "Blood test"}])
    fake_db.on("diagnosis_types", rows=[{"id": 2, "name": "Clinical"}])
    resp = client.get("/doctor/diseases/add")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Diseases/disease_form.html")
    assert ctx["form_title"] == "Add New Condition"
    assert ctx["form_action"] == "/doctor/diseases/add"
    assert ctx["disease"] == {"department_id": 4, "specialization_id": None}
    assert ctx["departments"] == [{"department_id": 4, "name": "Cardiology"}]
    assert ctx["specializations_for_form"] == []
    assert ctx["testing_types"] == [{"id": 1, "name": "Blood test"}]
    assert ctx["diagnosis_types"] == [{"id": 2, "name": "Clinical"}]
    assert ctx["fixed_dept_name"] == "Cardiology"
    assert ctx["fixed_spec_name"] is None


def test_dm_add_disease_requires_department(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    fake_db.on("FROM doctors d", one={"department_id": None, "department_name": "Cardiology"})
    resp = client.get("/doctor/diseases/add")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("warning", "You must be assigned to a department to add conditions. Please contact an administrator.") in flashes()
    assert not render_template_mock.called


def test_dm_add_disease_post_validation_errors(client, login_as, fake_db, render_template_mock, flashes):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    resp = client.post("/doctor/diseases/add", data={
        "condition_name": "   ",
        "urgency_level": "not-valid",
        "gender_relevance": "not-valid",
    })
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Diseases/disease_form.html")
    assert ctx["errors"] == [
        "Condition Name is required.",
        "Valid Urgency Level required.",
        "Valid Gender Relevance required.",
    ]
    assert ctx["disease"]["department_id"] == 4
    assert ctx["disease"]["specialization_id"] == 9
    assert not fake_db.executed("INSERT INTO conditions")
    for message in ctx["errors"]:
        assert ("danger", message) in flashes()


def _valid_disease_form(**overrides):
    data = {
        "condition_name": "Flu",
        "description": " desc ",
        "icd_code": "J10",
        "urgency_level": "low",
        "condition_type": "infectious",
        "age_relevance": "all",
        "gender_relevance": "all",
        "specialist_type": "GP",
        "self_treatable": "on",
        "typical_duration": "7 days",
        "educational_content": "edu",
        "overview": "ov",
        "causes_text": "cause",
        "complications_text": "comp",
        "testing_details": "test",
        "diagnosis_details": "diag",
        "testing_type_id": "3",
        "diagnosis_type_id": "4",
        "regular_symptoms_text": "rs",
        "emergency_symptoms_text": "es",
        "risk_factors_text": "rf",
        "treatment_protocols_text": "tp",
    }
    data.update(overrides)
    return data


def test_dm_add_disease_post_success(client, login_as, fake_db, flashes):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    fake_db.on("INSERT INTO conditions", lastrowid=42)
    resp = client.post("/doctor/diseases/add", data=_valid_disease_form())
    assert_redirect(resp, "/doctor/diseases/42")
    assert ("success", "Condition 'Flu' added under Cardiology - EP.") in flashes()
    params = fake_db.params_for("INSERT INTO conditions")[0]
    assert params == (
        "Flu", "desc", "J10", "low", "infectious", "all", "all", "GP", True,
        "7 days", "edu", "ov", "cause", "comp", "test", "diag", None, None,
        3, 4, 4, 9, "rs", "es", "rf", "tp",
    )
    conn = fake_db.connections[-1]
    assert conn.commits == 1
    assert conn.transactions == 1


def test_dm_add_disease_post_uploads_image_and_video(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    fake_db.on("INSERT INTO conditions", lastrowid=7)
    resp = client.post("/doctor/diseases/add", data={
        **_valid_disease_form(),
        "disease_image": make_file("photo.png", b"image", "image/png"),
        "condition_video": make_file("clip.mp4", b"video", "video/mp4"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/doctor/diseases/7")
    params = fake_db.params_for("INSERT INTO conditions")[0]
    image_path, video_path = params[16], params[17]
    assert image_path.startswith("uploads/condition_images/")
    assert video_path.startswith("uploads/condition_videos/")
    assert (upload_env.static / image_path).exists()
    assert (upload_env.static / video_path).exists()
    assert ("success", "Condition 'Flu' added under Cardiology - EP.") in flashes()


def test_dm_add_disease_validation_failure_cleans_uploaded_image(client, login_as, fake_db, upload_env, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    resp = client.post("/doctor/diseases/add", data={
        **_valid_disease_form(condition_name=""),
        "disease_image": make_file("photo.png", b"image", "image/png"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["errors"] == ["Condition Name is required."]
    assert list(upload_env.conditions.iterdir()) == []
    assert not fake_db.executed("INSERT INTO conditions")


def test_dm_add_disease_invalid_upload_extensions(client, login_as, fake_db, upload_env, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    resp = client.post("/doctor/diseases/add", data={
        **_valid_disease_form(),
        "disease_image": make_file("bad.txt", b"x", "text/plain"),
        "condition_video": make_file("bad.exe", b"x", "application/octet-stream"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    errors = render_template_mock.call_args.kwargs["errors"]
    assert len(errors) == 2
    assert errors[0].startswith("Image Error: File type not allowed.")
    assert errors[1].startswith("Video Error: File type not allowed.")
    assert not fake_db.executed("INSERT INTO conditions")
    assert list(upload_env.conditions.iterdir()) == []
    assert list(upload_env.videos.iterdir()) == []


def test_dm_add_disease_insert_returns_no_id(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    fake_db.on("INSERT INTO conditions", lastrowid=0)
    resp = client.post("/doctor/diseases/add", data=_valid_disease_form())
    assert resp.status_code == 200
    assert ("danger", "DB/File error: Failed to insert condition.") in flashes()
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1
    assert conn.commits == 0
    assert render_template_mock.call_args.args[0] == "Doctor_Portal/Diseases/disease_form.html"


def test_dm_add_disease_insert_db_error(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)
    fake_db.error("INSERT INTO conditions", mysql.connector.Error("boom"))
    resp = client.post("/doctor/diseases/add", data=_valid_disease_form())
    assert resp.status_code == 200
    assert ("danger", "DB/File error: boom") in flashes()
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1


def test_dm_add_disease_unexpected_error(client, login_as, fake_db, monkeypatch, flashes, render_template_mock):
    login_as("doctor")
    _disease_doctor(fake_db)
    _disease_enums(fake_db)

    def boom(file_storage):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(dm, "save_condition_image", boom)
    resp = client.post("/doctor/diseases/add", data={
        **_valid_disease_form(),
        "disease_image": make_file("photo.png", b"image", "image/png"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert ("danger", "Unexpected error.") in flashes()
    assert render_template_mock.call_args.args[0] == "Doctor_Portal/Diseases/disease_form.html"


def test_dm_edit_disease_get_success(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    resp = client.get("/doctor/diseases/5/edit")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Diseases/disease_form.html")
    assert ctx["form_title"] == "Edit: Flu"
    assert ctx["form_action"] == "/doctor/diseases/5/edit"
    assert ctx["disease"]["condition_id"] == 5
    assert ctx["fixed_dept_name"] == "Cardiology"
    assert ctx["fixed_spec_name"] == "EP"
    assert ctx["is_edit"] is True
    assert ctx["departments"] == [{"department_id": 4, "name": "Cardiology"}]
    assert ctx["specializations_for_form"] == [{"specialization_id": 9, "name": "EP"}]


def test_dm_edit_disease_get_not_found(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    resp = client.get("/doctor/diseases/5/edit")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("warning", "Condition not found or is inactive.") in flashes()
    assert not render_template_mock.called


def test_dm_edit_disease_name_lookup_failure_uses_defaults(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    fake_db.on("SELECT * FROM conditions", one={
        "condition_id": 5, "condition_name": "Flu",
        "department_id": 4, "specialization_id": 9,
    })
    fake_db.error("SELECT name FROM departments", mysql.connector.Error("boom"))
    _disease_enums(fake_db)
    resp = client.get("/doctor/diseases/5/edit")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["fixed_dept_name"] == "N/A"
    assert ctx["fixed_spec_name"] == "General (No Specific Specialization)"
    assert not fake_db.executed("SELECT name FROM specializations")


def test_dm_edit_disease_get_without_spec_or_dept(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    _edit_condition_rules(fake_db, dept=None, spec=None)
    resp = client.get("/doctor/diseases/5/edit")
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["fixed_dept_name"] == "N/A"
    assert ctx["fixed_spec_name"] == "General (No Specific Specialization)"
    assert ctx["specializations_for_form"] == []
    assert not fake_db.executed("SELECT name FROM departments")
    assert not fake_db.executed("SELECT name FROM specializations")


def test_dm_edit_disease_post_success(client, login_as, fake_db, flashes):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    fake_db.on("UPDATE conditions", rowcount=1)
    resp = client.post("/doctor/diseases/5/edit", data=_valid_disease_form(condition_name="Flu2"))
    assert_redirect(resp, "/doctor/diseases/5")
    assert ("success", "Condition 'Flu2' updated.") in flashes()
    params = fake_db.params_for("UPDATE conditions")[0]
    assert params[0] == "Flu2"
    assert params[20] == 4
    assert params[21] == 9
    assert params[26] == 5
    conn = fake_db.connections[-1]
    assert conn.commits == 1 and conn.transactions == 1


def test_dm_edit_disease_post_missing_name(client, login_as, fake_db, render_template_mock, flashes):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    resp = client.post("/doctor/diseases/5/edit", data={"condition_name": "  "})
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["errors"] == ["Condition Name required."]
    assert ctx["disease"]["condition_id"] == 5
    assert ctx["disease"]["department_id"] == 4
    assert ctx["disease"]["specialization_id"] == 9
    assert ctx["is_edit"] is True
    assert ("danger", "Condition Name required.") in flashes()
    assert not fake_db.executed("UPDATE conditions")


def test_dm_edit_disease_post_delete_image_success(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    old_file = upload_env.conditions / "old.png"
    old_file.write_bytes(b"old")
    fake_db.on("UPDATE conditions", rowcount=1)
    resp = client.post("/doctor/diseases/5/edit", data={
        **_valid_disease_form(condition_name="Flu2"),
        "current_condition_image_filename": "uploads/condition_images/old.png",
        "delete_image": "on",
    })
    assert_redirect(resp, "/doctor/diseases/5")
    assert not old_file.exists()
    params = fake_db.params_for("UPDATE conditions")[0]
    assert params[16] is None
    assert ("success", "Condition 'Flu2' updated.") in flashes()


def test_dm_edit_disease_post_delete_image_missing_file(client, login_as, fake_db, upload_env, render_template_mock, flashes):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    resp = client.post("/doctor/diseases/5/edit", data={
        **_valid_disease_form(),
        "current_condition_image_filename": "uploads/condition_images/missing.png",
        "delete_image": "on",
    })
    assert resp.status_code == 200
    ctx = render_template_mock.call_args.kwargs
    assert ctx["errors"] == ["Failed to delete current image: File not found on server."]
    assert ("danger", "Failed to delete current image: File not found on server.") in flashes()
    assert not fake_db.executed("UPDATE conditions")


def test_dm_edit_disease_post_delete_video_success(client, login_as, fake_db, upload_env):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    old_file = upload_env.videos / "old.mp4"
    old_file.write_bytes(b"old")
    fake_db.on("UPDATE conditions", rowcount=1)
    resp = client.post("/doctor/diseases/5/edit", data={
        **_valid_disease_form(),
        "current_condition_video_filename": "uploads/condition_videos/old.mp4",
        "delete_video": "on",
    })
    assert_redirect(resp, "/doctor/diseases/5")
    assert not old_file.exists()
    assert fake_db.params_for("UPDATE conditions")[0][17] is None


def test_dm_edit_disease_post_upload_new_image_and_update_error_cleans_up(
    client, login_as, fake_db, upload_env, flashes, render_template_mock
):
    login_as("doctor")
    _edit_condition_rules(fake_db)
    fake_db.error("UPDATE conditions", mysql.connector.Error("boom"))
    resp = client.post("/doctor/diseases/5/edit", data={
        **_valid_disease_form(),
        "disease_image": make_file("new.png", b"new", "image/png"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert ("danger", "DB/File error.") in flashes()
    assert list(upload_env.conditions.iterdir()) == []
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1
    assert render_template_mock.call_args.args[0] == "Doctor_Portal/Diseases/disease_form.html"


def test_dm_edit_disease_unexpected_error(client, login_as, fake_db, monkeypatch, flashes, render_template_mock):
    login_as("doctor")
    monkeypatch.setattr(dm, "get_disease_details_basic", lambda cid: {
        "condition_id": cid, "condition_name": "Flu", "department_id": 4, "specialization_id": 9,
    })
    fake_db.connect_error = RuntimeError("boom")
    resp = client.post("/doctor/diseases/5/edit", data=_valid_disease_form())
    assert resp.status_code == 200
    assert ("danger", "Error.") in flashes()
    assert render_template_mock.call_args.args[0] == "Doctor_Portal/Diseases/disease_form.html"


def test_dm_delete_disease_success(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT * FROM conditions", one={"condition_id": 5})
    fake_db.on("UPDATE conditions", rowcount=1)
    resp = client.post("/doctor/diseases/5/delete")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("success", "Condition successfully deactivated.") in flashes()
    assert fake_db.params_for("UPDATE conditions")[0] == (5,)
    conn = fake_db.connections[-1]
    assert conn.commits == 1 and conn.transactions == 1


def test_dm_delete_disease_not_found(client, login_as, fake_db, flashes):
    login_as("doctor")
    resp = client.post("/doctor/diseases/5/delete")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("warning", "Condition not found or already inactive/deleted.") in flashes()
    assert not fake_db.executed("UPDATE conditions")


def test_dm_delete_disease_zero_rowcount_rolls_back(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT * FROM conditions", one={"condition_id": 5})
    fake_db.on("UPDATE conditions", rowcount=0)
    resp = client.post("/doctor/diseases/5/delete")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("warning", "Condition not found or could not be deactivated.") in flashes()
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1 and conn.commits == 0


def test_dm_delete_disease_db_error_journals_rollback(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT * FROM conditions", one={"condition_id": 5})
    fake_db.error("UPDATE conditions", mysql.connector.Error("boom"))
    resp = client.post("/doctor/diseases/5/delete")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("danger", "Error deactivated condition.") in flashes()
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1


def test_dm_delete_disease_connection_error_redirects_with_flash(
    client, login_as, fake_db, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(dm, "get_disease_details_basic", lambda cid: {"condition_id": cid})
    fake_db.connect_error = mysql.connector.Error("boom")
    resp = client.post("/doctor/diseases/5/delete")
    assert_redirect(resp, "/doctor/diseases/")
    assert ("danger", "Error deactivated condition.") in flashes()


def test_dm_serve_condition_image_and_video(client, upload_env, monkeypatch):
    image = upload_env.conditions / "pic.png"
    image.write_bytes(b"PNGDATA")
    video = upload_env.videos / "clip.mp4"
    video.write_bytes(b"VIDEODATA")

    resp = client.get("/doctor/diseases/images/uploads/condition_images/pic.png")
    assert resp.status_code == 200 and resp.data == b"PNGDATA"
    resp = client.get("/doctor/diseases/videos/uploads/condition_videos/clip.mp4")
    assert resp.status_code == 200 and resp.data == b"VIDEODATA"

    resp = client.get("/doctor/diseases/images/uploads/condition_images/missing.png")
    assert resp.status_code == 404


def test_dm_serve_condition_files_missing_static_config_500(client, app, upload_env, monkeypatch):
    monkeypatch.delitem(app.config, "STATIC_FOLDER_PATH_ABS", raising=False)
    resp = client.get("/doctor/diseases/images/uploads/condition_images/pic.png")
    assert resp.status_code == 500


def test_dm_serve_condition_file_traversal_rejected(client, upload_env):
    resp = client.get("/doctor/diseases/images/..%2F..%2Fsecret.txt")
    assert resp.status_code == 400
    assert resp.get_json() == {"error": "Bad Request"}


def test_dm_serve_condition_file_unexpected_error(client, upload_env, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(dm, "send_from_directory", boom)
    resp = client.get("/doctor/diseases/images/uploads/condition_images/pic.png")
    assert resp.status_code == 500


def test_dm_api_specializations_requires_login_and_doctor(client, login_as, fake_db):
    resp = client.get("/doctor/diseases/api/departments/4/specializations")
    assert_login_redirect(resp)

    login_as("patient")
    resp = client.get("/doctor/diseases/api/departments/4/specializations")
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Unauthorized"}


def test_dm_api_specializations_success_and_db_error(client, login_as, fake_db, monkeypatch):
    login_as("doctor")
    rows = [{"specialization_id": 2, "name": "Cardio"}]
    fake_db.on("FROM specializations WHERE department_id", rows=rows)
    resp = client.get("/doctor/diseases/api/departments/4/specializations")
    assert resp.status_code == 200
    assert resp.get_json() == {"specializations": rows}
    assert fake_db.params_for("FROM specializations WHERE department_id")[0] == (4,)

    fake_db.error("FROM specializations WHERE department_id", mysql.connector.Error("boom"))
    resp = client.get("/doctor/diseases/api/departments/4/specializations")
    assert resp.status_code == 200
    assert resp.get_json() == {"specializations": []}


# ---------------------------------------------------------------------------
# patients_management.py helpers
# ---------------------------------------------------------------------------

def test_pm_get_patients_for_doctor_no_id_and_db_down(fake_db, app_ctx):
    assert pm.get_patients_for_doctor(None) == []
    assert fake_db.queries == []
    fake_db.available = False
    assert pm.get_patients_for_doctor(2) == []


def test_pm_get_patients_for_doctor_success(fake_db, app_ctx, monkeypatch):
    monkeypatch.setattr(pm, "calculate_age", lambda dob: 42)
    rows = [{"user_id": 5, "first_name": "A", "last_name": "B", "date_of_birth": date(1990, 1, 1)}]
    fake_db.on("FROM users u JOIN patients p", rows=rows)
    result = pm.get_patients_for_doctor(2)
    assert result[0]["age"] == 42
    assert result == rows
    query, params = fake_db.queries[0]
    assert "a.doctor_id = %s" in query and "ORDER BY u.last_name, u.first_name" in query
    assert params == (2,)
    assert fake_db.connections[-1].closed is True


def test_pm_get_patients_for_doctor_search(fake_db, app_ctx):
    fake_db.on("FROM users u JOIN patients p", rows=[])
    assert pm.get_patients_for_doctor(2, "ali") == []
    query, params = fake_db.queries[0]
    assert "CAST(u.user_id AS CHAR) LIKE %s" in query
    assert params == (2, *(["%ali%"] * 6))


def test_pm_get_patients_for_doctor_db_error_returns_empty(fake_db, app_ctx):
    fake_db.error("FROM users u JOIN patients p", mysql.connector.Error("boom"))
    assert pm.get_patients_for_doctor(2) == []


def test_pm_get_patient_full_details_no_id_and_db_down(fake_db, app_ctx):
    assert pm.get_patient_full_details(None) is None
    fake_db.available = False
    assert pm.get_patient_full_details(5) is None


def test_pm_get_patient_full_details_not_found(fake_db, app_ctx):
    fake_db.on("FROM users u", one=None)
    assert pm.get_patient_full_details(5) is None


def test_pm_get_patient_full_details_success(fake_db, app_ctx, monkeypatch):
    monkeypatch.setattr(pm, "calculate_age", lambda dob: 45)
    patient_row = {
        "user_id": 5, "username": "pat", "email": "p@x.com", "first_name": "Pat",
        "last_name": "Ient", "phone": "123", "country": "US", "account_status": "active",
        "profile_picture": None, "date_of_birth": date(1980, 5, 5), "gender": "female",
        "blood_type": "O+", "height_cm": 170, "weight_kg": 65,
        "insurance_provider_id": 3, "insurance_policy_number": "POL", "insurance_group_number": "G",
        "insurance_expiration": date(2030, 1, 1), "marital_status": "single", "occupation": "dev",
        "extra_unused_column": "ignored",
    }
    fake_db.on("FROM users u", one=patient_row)
    fake_db.on("FROM insurance_providers", one={"id": 3, "provider_name": "Acme"})
    fake_db.on("FROM appointments a LEFT JOIN appointment_types", rows=[
        {"appointment_id": 1, "start_time": timedelta(hours=9, minutes=5),
         "end_time": timedelta(hours=10)},
        {"appointment_id": 2, "start_time": time(14, 30), "end_time": None},
        {"appointment_id": 3, "start_time": None, "end_time": "n/a"},
    ])
    fake_db.on("FROM diagnoses dx", rows=[{"diagnosis_id": 1}])
    fake_db.on("FROM patient_symptoms ps", rows=[{"symptom_id": 1}])
    fake_db.on("FROM patient_vaccinations pv", rows=[{"vaccination_id": 1}])
    fake_db.on("FROM patient_allergies pa", rows=[{"allergy_id": 1}])

    details = pm.get_patient_full_details(5)
    assert details["user_info"]["user_id"] == 5
    assert details["user_info"]["username"] == "pat"
    assert "date_of_birth" not in details["user_info"]
    assert details["patient_info"]["blood_type"] == "O+"
    assert details["patient_info"]["age"] == 45
    assert "user_id" not in details["patient_info"]
    assert details["insurance_info"] == {"id": 3, "provider_name": "Acme"}
    assert details["allergies"] == [{"allergy_id": 1}]
    assert details["diagnoses"] == [{"diagnosis_id": 1}]
    assert details["symptoms"] == [{"symptom_id": 1}]
    assert details["vaccinations"] == [{"vaccination_id": 1}]
    appointments = details["appointments"]
    assert appointments[0]["start_time_str"] == "09:05"
    assert appointments[0]["end_time_str"] == "10:00"
    assert appointments[1]["start_time_str"] == "14:30"
    assert appointments[1]["end_time_str"] is None
    assert appointments[2]["start_time_str"] is None
    assert appointments[2]["end_time_str"] is None
    assert fake_db.params_for("FROM users u")[0] == (5,)
    assert fake_db.params_for("FROM insurance_providers")[0] == (3,)
    for substring in ("FROM diagnoses dx", "FROM patient_symptoms ps",
                      "FROM patient_vaccinations pv", "FROM patient_allergies pa"):
        assert fake_db.params_for(substring)[0] == (5,)
    assert fake_db.connections[-1].closed is True


def test_pm_get_patient_full_details_without_insurance(fake_db, app_ctx, monkeypatch):
    monkeypatch.setattr(pm, "calculate_age", lambda dob: 30)
    fake_db.on("FROM users u", one={
        "last_name": "Ient", "phone": "123", "country": "US", "account_status": "active",
        "profile_picture": None, "date_of_birth": None, "gender": None, "blood_type": None,
        "height_cm": None, "weight_kg": None, "insurance_provider_id": None,
        "insurance_policy_number": None, "insurance_group_number": None,
        "insurance_expiration": None, "marital_status": None, "occupation": None,
    })
    details = pm.get_patient_full_details(5)
    assert details["insurance_info"] is None
    assert not fake_db.executed("FROM insurance_providers")
    assert details["appointments"] == []


@pytest.mark.parametrize("error", [
    mysql.connector.Error("boom"),
    RuntimeError("unexpected"),
])
def test_pm_get_patient_full_details_errors_return_none(fake_db, app_ctx, error):
    fake_db.error("FROM users u", error)
    assert pm.get_patient_full_details(5) is None


# ---------------------------------------------------------------------------
# patients_management.py routes
# ---------------------------------------------------------------------------

def test_pm_patients_list_requires_login_and_non_doctor(client, login_as, flashes, render_template_mock):
    assert_login_redirect(client.get("/portal/patients/"))
    login_as("patient")
    resp = client.get("/portal/patients/")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()
    assert not render_template_mock.called


def test_pm_patients_list_without_provider_id(client, login_as, monkeypatch, flashes):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: None)
    resp = client.get("/portal/patients/")
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Could not identify provider ID.") in flashes()


def test_pm_patients_list_success(client, login_as, fake_db, monkeypatch, render_template_mock):
    login_as("doctor")
    monkeypatch.setattr(pm, "calculate_age", lambda dob: 50)
    rows = [{"user_id": 5, "first_name": "Pat", "last_name": "Ient", "date_of_birth": date(1976, 1, 1)}]
    fake_db.on("FROM users u JOIN patients p", rows=rows)
    resp = client.get("/portal/patients/?search=pat")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Patients/patients_list.html")
    assert ctx["patients"] == rows
    assert ctx["patients"][0]["age"] == 50
    assert ctx["search_term"] == "pat"
    assert fake_db.params_for("FROM users u JOIN patients p")[0] == (2, *(["%pat%"] * 6))


PATIENT_TABS = [
    ("/portal/patients/5/details", "Doctor_Portal/Patients/patient_profile_details.html", "details"),
    ("/portal/patients/5/records", "Doctor_Portal/Patients/patient_profile_records.html", "records"),
    ("/portal/patients/5/add-entry", "Doctor_Portal/Patients/patient_profile_add_entry.html", "addentry"),
]


@pytest.mark.parametrize("path,template,section", PATIENT_TABS)
def test_pm_patient_tab_requires_login(client, path, template, section):
    assert_login_redirect(client.get(path))


@pytest.mark.parametrize("path,template,section", PATIENT_TABS)
def test_pm_patient_tab_non_doctor(client, login_as, flashes, path, template, section):
    login_as("patient")
    resp = client.get(path)
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()


@pytest.mark.parametrize("path,template,section", PATIENT_TABS)
def test_pm_patient_tab_missing_provider_id(client, login_as, monkeypatch, flashes, path, template, section):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: None)
    resp = client.get(path)
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Could not identify provider ID.") in flashes()


@pytest.mark.parametrize("path,template,section", PATIENT_TABS)
def test_pm_patient_tab_unauthorized(client, login_as, monkeypatch, flashes, path, template, section):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: 2)
    monkeypatch.setattr(pm, "is_doctor_authorized_for_patient", lambda d, p: False)
    resp = client.get(path)
    assert_redirect(resp, "/portal/patients/")
    assert ("danger", "Not authorized for this patient's record.") in flashes()


@pytest.mark.parametrize("path,template,section", PATIENT_TABS)
def test_pm_patient_tab_missing_record(client, login_as, monkeypatch, flashes, path, template, section, render_template_mock):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: 2)
    monkeypatch.setattr(pm, "is_doctor_authorized_for_patient", lambda d, p: True)
    monkeypatch.setattr(pm, "get_patient_full_details", lambda pid: {"user_info": None})
    resp = client.get(path)
    assert_redirect(resp, "/portal/patients/")
    assert ("warning", "Patient record not found or incomplete.") in flashes()
    assert not render_template_mock.called


def test_pm_patient_tab_success_details_and_records(client, login_as, monkeypatch, render_template_mock):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: 2)
    monkeypatch.setattr(pm, "is_doctor_authorized_for_patient", lambda d, p: True)
    patient = {"user_info": {"user_id": 5}}
    monkeypatch.setattr(pm, "get_patient_full_details", lambda pid: patient)

    resp = client.get("/portal/patients/5/details")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Patients/patient_profile_details.html")
    assert ctx == {"patient": patient, "current_section": "details", "patient_id": 5}

    resp = client.get("/portal/patients/5/records")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Patients/patient_profile_records.html")
    assert ctx == {"patient": patient, "current_section": "records", "patient_id": 5}


def test_pm_patient_add_entry_success(client, login_as, monkeypatch, render_template_mock):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: 2)
    monkeypatch.setattr(pm, "is_doctor_authorized_for_patient", lambda d, p: True)
    patient = {"user_info": {"user_id": 5}}
    monkeypatch.setattr(pm, "get_patient_full_details", lambda pid: patient)
    monkeypatch.setattr(pm, "get_enum_values", lambda table, col: {
        ("diagnoses", "diagnosis_type"): ["final"],
        ("diagnoses", "severity"): ["mild"],
        ("patient_symptoms", "frequency"): ["daily"],
    }[(table, col)])
    monkeypatch.setattr(pm, "get_all_simple", lambda **kwargs: {
        "symptoms": [{"id": 1, "name": "Cough"}],
        "vaccines": [{"id": 2, "name": "Flu (FLU)"}],
    }[kwargs["table_name"]])

    resp = client.get("/portal/patients/5/add-entry")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Patients/patient_profile_add_entry.html")
    assert ctx["patient"] is patient
    assert ctx["current_section"] == "addentry"
    assert ctx["patient_id"] == 5
    assert ctx["diagnosis_types"] == ["final"]
    assert ctx["diagnosis_severities"] == ["mild"]
    assert ctx["symptom_frequencies"] == ["daily"]
    assert ctx["symptoms_catalog"] == [{"id": 1, "name": "Cough"}]
    assert ctx["vaccines_catalog"] == [{"id": 2, "name": "Flu (FLU)"}]
    assert ctx["today_date"] == date.today()


def test_pm_patient_add_entry_form_options_error_still_renders(
    client, login_as, monkeypatch, flashes, render_template_mock
):
    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: 2)
    monkeypatch.setattr(pm, "is_doctor_authorized_for_patient", lambda d, p: True)
    monkeypatch.setattr(pm, "get_patient_full_details", lambda pid: {"user_info": {"user_id": 5}})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(pm, "get_enum_values", boom)
    resp = client.get("/portal/patients/5/add-entry")
    assert resp.status_code == 200
    assert ("warning", "Error loading form options.") in flashes()
    ctx = render_template_mock.call_args.kwargs
    assert ctx["diagnosis_types"] == []
    assert ctx["diagnosis_severities"] == []
    assert ctx["symptom_frequencies"] == []
    assert ctx["symptoms_catalog"] == []
    assert ctx["vaccines_catalog"] == []


def _authorize_patient(monkeypatch, authorized=True):
    monkeypatch.setattr(pm, "get_provider_id", lambda user: 2)
    monkeypatch.setattr(pm, "is_doctor_authorized_for_patient", lambda d, p: authorized)


def _dx_enums(monkeypatch):
    monkeypatch.setattr(pm, "get_enum_values", lambda table, col: {
        ("diagnoses", "diagnosis_type"): ["final", "provisional"],
        ("diagnoses", "severity"): ["mild", "severe"],
        ("patient_symptoms", "frequency"): ["daily", "weekly"],
    }[(table, col)])


def test_pm_add_diagnosis_auth_guards(client, login_as, monkeypatch, flashes, render_template_mock):
    assert_login_redirect(client.post("/portal/patients/5/diagnoses"))

    login_as("patient")
    resp = client.post("/portal/patients/5/diagnoses")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()

    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: None)
    resp = client.post("/portal/patients/5/diagnoses")
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Could not identify provider ID.") in flashes()

    _authorize_patient(monkeypatch, authorized=False)
    resp = client.post("/portal/patients/5/diagnoses")
    assert_redirect(resp, "/portal/patients/")
    assert ("danger", "Not authorized.") in flashes()
    assert not render_template_mock.called


def test_pm_add_diagnosis_validation_errors(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    resp = client.post("/portal/patients/5/diagnoses", data={})
    assert_redirect(resp, "/portal/patients/5/add-entry#form-diagnosis-anchor")
    assert ("danger", "Validation Errors: Diagnosis date required.; Diagnosis name required.; "
                      "Invalid diagnosis type.; Invalid severity.") in flashes()
    assert not fake_db.executed("INSERT INTO diagnoses")


def test_pm_add_diagnosis_follow_up_and_resolved_validation(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    resp = client.post("/portal/patients/5/diagnoses", data={
        "diagnosis_date": "2024-01-02",
        "diagnosis_name": "Flu",
        "diagnosis_type": "final",
        "severity": "mild",
        "follow_up_required": "on",
        "is_resolved": "on",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-diagnosis-anchor")
    assert ("danger", "Validation Errors: Follow-up date required if marked.; "
                      "Follow-up type required if marked.; Resolved date required if marked.") in flashes()
    assert not fake_db.executed("INSERT INTO diagnoses")


def test_pm_add_diagnosis_invalid_date(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    resp = client.post("/portal/patients/5/diagnoses", data={
        "diagnosis_date": "not-a-date",
        "diagnosis_name": "Flu",
        "diagnosis_type": "final",
        "severity": "mild",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-diagnosis-anchor")
    danger = [m for c, m in flashes() if c == "danger"]
    assert danger and danger[-1].startswith("Error adding diagnosis:")
    assert not fake_db.executed("INSERT INTO diagnoses")


def test_pm_add_diagnosis_success(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.on("INSERT INTO diagnoses", rowcount=1)
    resp = client.post("/portal/patients/5/diagnoses", data={
        "diagnosis_date": "2024-01-02",
        "diagnosis_name": " Flu ",
        "diagnosis_code": " J10 ",
        "diagnosis_type": "final",
        "description": " desc ",
        "notes": " note ",
        "treatment_plan": " plan ",
        "follow_up_required": "on",
        "follow_up_date": "2024-02-01",
        "follow_up_type": "clinic",
        "severity": "severe",
        "is_chronic": "on",
        "is_resolved": "on",
        "resolved_date": "2024-03-01",
    })
    assert_redirect(resp, "/portal/patients/5/records#diagnosesAccordionHeader")
    assert ("success", "Diagnosis added.") in flashes()
    params = fake_db.params_for("INSERT INTO diagnoses")[0]
    assert params == (
        5, 2, date(2024, 1, 2), "J10", "Flu", "final", "desc", "note", "plan",
        True, date(2024, 2, 1), "clinic", "severe", True, True, date(2024, 3, 1), 2, 2,
    )
    assert fake_db.connections[-1].commits == 1


def test_pm_add_diagnosis_db_error(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.error("INSERT INTO diagnoses", mysql.connector.Error("boom"))
    resp = client.post("/portal/patients/5/diagnoses", data={
        "diagnosis_date": "2024-01-02",
        "diagnosis_name": "Flu",
        "diagnosis_type": "final",
        "severity": "mild",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-diagnosis-anchor")
    assert ("danger", "Error adding diagnosis: boom") in flashes()


def test_pm_add_symptom_auth_guards(client, login_as, monkeypatch, flashes):
    assert_login_redirect(client.post("/portal/patients/5/symptoms"))

    login_as("patient")
    resp = client.post("/portal/patients/5/symptoms")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()

    login_as("doctor")
    monkeypatch.setattr(pm, "get_provider_id", lambda user: None)
    resp = client.post("/portal/patients/5/symptoms")
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Could not identify provider ID.") in flashes()

    _authorize_patient(monkeypatch, authorized=False)
    resp = client.post("/portal/patients/5/symptoms")
    assert_redirect(resp, "/portal/patients/")
    assert ("danger", "Not authorized.") in flashes()


def test_pm_add_symptom_validation(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    resp = client.post("/portal/patients/5/symptoms", data={})
    assert_redirect(resp, "/portal/patients/5/add-entry#form-symptom-anchor")
    assert ("danger", "Symptom name is required.") in flashes()
    assert ("danger", "Reported date is required.") in flashes()

    resp = client.post("/portal/patients/5/symptoms", data={
        "symptom_name_or_id": "Headache",
        "reported_date": "2024-01-02",
        "frequency": "hourly",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-symptom-anchor")
    assert ("danger", "Invalid frequency selected.") in flashes()
    assert not fake_db.executed("INSERT INTO patient_symptoms")


def test_pm_add_symptom_selected_id_success(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.on("INSERT INTO patient_symptoms", rowcount=1)
    resp = client.post("/portal/patients/5/symptoms", data={
        "symptom_name_or_id": "Headache",
        "symptom_id_selected": "12",
        "reported_date": "2024-01-02",
        "onset_date": "2024-01-01",
        "severity": "severe",
        "duration": "3 days",
        "frequency": "daily",
        "notes": " note ",
    })
    assert_redirect(resp, "/portal/patients/5/records#symptomsAccordionHeader")
    assert ("success", "Symptom 'Headache' recorded successfully.") in flashes()
    assert not fake_db.executed("SELECT symptom_id FROM symptoms")
    assert not fake_db.executed("INSERT INTO symptoms")
    params = fake_db.params_for("INSERT INTO patient_symptoms")[0]
    assert params == (5, 12, date(2024, 1, 2), date(2024, 1, 1), "severe", "3 days",
                      "daily", "note", 2)
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_pm_add_symptom_existing_name_success(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.on("SELECT symptom_id FROM symptoms", one=(7,))
    fake_db.on("INSERT INTO patient_symptoms", rowcount=1)
    resp = client.post("/portal/patients/5/symptoms", data={
        "symptom_name_or_id": "Headache",
        "reported_date": "2024-01-02",
    })
    assert_redirect(resp, "/portal/patients/5/records#symptomsAccordionHeader")
    assert fake_db.params_for("SELECT symptom_id FROM symptoms")[0] == ("Headache",)
    assert not fake_db.executed("INSERT INTO symptoms")
    assert fake_db.params_for("INSERT INTO patient_symptoms")[0][1] == 7


def test_pm_add_symptom_new_catalog_entry_success(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.on("INSERT INTO symptoms", lastrowid=55)
    fake_db.on("INSERT INTO patient_symptoms", rowcount=1)
    resp = client.post("/portal/patients/5/symptoms", data={
        "symptom_name_or_id": "NewSym",
        "reported_date": "2024-01-02",
    })
    assert_redirect(resp, "/portal/patients/5/records#symptomsAccordionHeader")
    assert ("success", "Symptom 'NewSym' recorded successfully.") in flashes()
    assert fake_db.params_for("INSERT INTO symptoms")[0] == ("NewSym", 2)
    assert fake_db.params_for("INSERT INTO patient_symptoms")[0][1] == 55
    conn = fake_db.connections[-1]
    assert conn.commits == 2


def test_pm_add_symptom_new_catalog_insert_error(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.error("INSERT INTO symptoms", mysql.connector.Error("dup"))
    resp = client.post("/portal/patients/5/symptoms", data={
        "symptom_name_or_id": "NewSym",
        "reported_date": "2024-01-02",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-symptom-anchor")
    assert ("danger", "Could not add new symptom 'NewSym' to catalog. It might already exist or there was a DB error.") in flashes()
    assert not fake_db.executed("INSERT INTO patient_symptoms")
    assert fake_db.connections[-1].rollbacks == 1


@pytest.mark.parametrize("error,expected_prefix", [
    (mysql.connector.Error("boom"), "Error recording symptom: "),
    (RuntimeError("boom"), "An unexpected error occurred: "),
])
def test_pm_add_symptom_lookup_errors(client, login_as, monkeypatch, fake_db, flashes, error, expected_prefix):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    _dx_enums(monkeypatch)
    fake_db.error("SELECT symptom_id FROM symptoms", error)
    resp = client.post("/portal/patients/5/symptoms", data={
        "symptom_name_or_id": "Headache",
        "reported_date": "2024-01-02",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-symptom-anchor")
    messages = [m for c, m in flashes() if c == "danger"]
    assert any(m.startswith(expected_prefix) for m in messages)


def test_pm_add_vaccination_auth_guards(client, login_as, monkeypatch, flashes):
    assert_login_redirect(client.post("/portal/patients/5/vaccinations"))

    login_as("patient")
    resp = client.post("/portal/patients/5/vaccinations")
    assert_forbidden(resp)

    login_as("doctor")
    _authorize_patient(monkeypatch, authorized=False)
    resp = client.post("/portal/patients/5/vaccinations")
    assert_redirect(resp, "/portal/patients/")
    assert ("danger", "Not authorized.") in flashes()


def test_pm_add_vaccination_validation(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    resp = client.post("/portal/patients/5/vaccinations", data={})
    assert_redirect(resp, "/portal/patients/5/add-entry#form-vaccination-anchor")
    assert ("danger", "Validation Errors: Select a vaccine.; Administration date required.") in flashes()
    assert not fake_db.executed("INSERT INTO patient_vaccinations")


def test_pm_add_vaccination_success(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    fake_db.on("INSERT INTO patient_vaccinations", rowcount=1)
    resp = client.post("/portal/patients/5/vaccinations", data={
        "vaccine_id": "3",
        "administration_date": "2024-01-02",
        "dose_number": " 1 ",
        "lot_number": " LOT ",
        "vaccination_notes": " note ",
    })
    assert_redirect(resp, "/portal/patients/5/records#vaccinationsAccordionHeader")
    assert ("success", "Vaccination recorded.") in flashes()
    assert fake_db.params_for("INSERT INTO patient_vaccinations")[0] == (
        5, 3, date(2024, 1, 2), "1", "LOT", "note", 2
    )
    assert fake_db.connections[-1].commits == 1


def test_pm_add_vaccination_errors(client, login_as, monkeypatch, fake_db, flashes):
    login_as("doctor")
    _authorize_patient(monkeypatch)
    resp = client.post("/portal/patients/5/vaccinations", data={
        "vaccine_id": "3",
        "administration_date": "bad-date",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-vaccination-anchor")
    danger = [m for c, m in flashes() if c == "danger"]
    assert danger and danger[-1].startswith("Error: ")

    fake_db.error("INSERT INTO patient_vaccinations", mysql.connector.Error("boom"))
    resp = client.post("/portal/patients/5/vaccinations", data={
        "vaccine_id": "3",
        "administration_date": "2024-01-02",
    })
    assert_redirect(resp, "/portal/patients/5/add-entry#form-vaccination-anchor")
    assert ("danger", "Error: boom") in flashes()


def test_pm_search_conditions_requires_login_and_role(client, login_as):
    assert_login_redirect(client.get("/portal/patients/conditions/search?q=flu"))
    login_as("patient")
    resp = client.get("/portal/patients/conditions/search?q=flu")
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Access Denied"}


def test_pm_search_conditions_short_query(client, login_as, fake_db):
    login_as("doctor")
    for query in ("", "?q=a", "?q=%20%20"):
        resp = client.get("/portal/patients/conditions/search" + query)
        assert resp.status_code == 200
        assert resp.get_json() == []
    assert fake_db.queries == []


def test_pm_search_conditions_db_unavailable(client, login_as, fake_db):
    login_as("doctor")
    fake_db.available = False
    resp = client.get("/portal/patients/conditions/search?q=flu")
    assert resp.status_code == 500
    assert resp.get_json() == {"error": "DB error"}


def test_pm_search_conditions_success_and_default_limit(client, login_as, fake_db):
    login_as("doctor")
    rows = [{"condition_id": 1, "condition_name": "Flu"}]
    fake_db.on("FROM conditions WHERE", rows=rows)
    resp = client.get("/portal/patients/conditions/search?q=flu&limit=5")
    assert resp.status_code == 200
    assert resp.get_json() == rows
    assert fake_db.params_for("FROM conditions WHERE")[0] == (
        "%flu%", "%flu%", "%flu%", "flu%", "%flu%", "flu%", 5
    )

    resp = client.get("/portal/patients/conditions/search?q=flu")
    assert resp.status_code == 200
    assert fake_db.params_for("FROM conditions WHERE")[-1][-1] == 10


def test_pm_search_conditions_db_error(client, login_as, fake_db):
    login_as("doctor")
    fake_db.error("FROM conditions WHERE", mysql.connector.Error("boom"))
    resp = client.get("/portal/patients/conditions/search?q=flu")
    assert resp.status_code == 500
    assert resp.get_json() == {"error": "Search error"}


# ---------------------------------------------------------------------------
# messaging.py helpers
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------

def test_msg_allowed_attachment_file(app, app_ctx, monkeypatch):
    monkeypatch.delitem(app.config, "ALLOWED_ATTACHMENT_EXTENSIONS", raising=False)
    assert msg.allowed_attachment_file("a.pdf") is False
    monkeypatch.setitem(app.config, "ALLOWED_ATTACHMENT_EXTENSIONS", {"pdf", "png"})
    assert msg.allowed_attachment_file("a.PDF") is True
    assert msg.allowed_attachment_file("a.txt") is False
    assert msg.allowed_attachment_file("noext") is False
    assert msg.allowed_attachment_file("") is False
    assert msg.allowed_attachment_file("a.") is False


def test_msg_save_chat_attachment_config_missing(app, app_ctx, monkeypatch):
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", None)
    assert msg.save_chat_attachment(make_file("a.pdf"), 2) == (
        None, "Server configuration error (upload path)."
    )


def test_msg_save_chat_attachment_no_file_and_bad_ext(upload_env, app_ctx):
    assert msg.save_chat_attachment(None, 2) == (None, "No file provided.")
    assert msg.save_chat_attachment(make_file("a.exe"), 2) == (None, "File type not allowed.")
    assert list(upload_env.attachments.iterdir()) == []


def test_msg_save_chat_attachment_success_and_save_failure(upload_env, app, app_ctx, monkeypatch):
    filename, err = msg.save_chat_attachment(make_file("my report.pdf", b"PDF"), 7)
    assert err is None
    assert re.match(r"^7_\d{20}_my_report\.pdf$", filename)
    saved = upload_env.attachments / filename
    assert saved.exists() and saved.read_bytes() == b"PDF"

    missing_dir = upload_env.attachments / "does not exist"
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", str(missing_dir))
    assert msg.save_chat_attachment(make_file("b.pdf", b"x"), 7) == (None, "Failed to save file.")


def test_msg_get_attachment_filepath(upload_env, app, app_ctx, monkeypatch):
    assert msg.get_attachment_filepath("f.pdf") == str(upload_env.attachments / "f.pdf")
    assert msg.get_attachment_filepath(None) is None
    assert msg.get_attachment_filepath("") is None
    assert msg.get_attachment_filepath("../f.pdf") is None
    assert msg.get_attachment_filepath("/etc/passwd") is None
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", None)
    assert msg.get_attachment_filepath("f.pdf") is None


def test_msg_check_doctor_patient_relationship(fake_db, app_ctx):
    fake_db.on("SELECT 1 FROM appointments", one=(1,))
    assert msg.check_doctor_patient_relationship(2, 3) is True
    assert fake_db.params_for("SELECT 1 FROM appointments")[0] == (2, 3)


def test_msg_check_doctor_patient_relationship_false_and_errors(fake_db, app_ctx):
    assert msg.check_doctor_patient_relationship(2, 3) is False
    fake_db.error("SELECT 1 FROM appointments", mysql.connector.Error("boom"))
    assert msg.check_doctor_patient_relationship(2, 3) is False
    fake_db.available = False
    assert msg.check_doctor_patient_relationship(2, 3) is False


def test_msg_find_existing_chat(fake_db, app_ctx):
    row = {"chat_id": 9, "status": "active"}
    fake_db.on("FROM chats WHERE doctor_id", one=row)
    assert msg.find_existing_chat(2, 3) == row
    query, params = fake_db.queries[0]
    assert "status IN ('active', 'pending')" in query
    assert params == (2, 3)


def test_msg_find_existing_chat_none_and_error(fake_db, app_ctx):
    assert msg.find_existing_chat(2, 3) is None
    fake_db.error("FROM chats WHERE doctor_id", mysql.connector.Error("boom"))
    assert msg.find_existing_chat(2, 3) is None


def test_msg_create_chat_success(fake_db, app_ctx):
    fake_db.on("INSERT INTO chats", lastrowid=9)
    assert msg.create_chat(2, 3, "Subject") == 9
    assert fake_db.params_for("INSERT INTO chats")[0] == (2, 3, "Subject")
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1 and conn.closed is True


@pytest.mark.parametrize("mode", ["error", "unavailable"])
def test_msg_create_chat_failure(fake_db, app_ctx, mode):
    if mode == "error":
        fake_db.error("INSERT INTO chats", mysql.connector.Error("boom"))
    else:
        fake_db.available = False
    assert msg.create_chat(2, 3, "Subject") is None
    if mode == "error":
        assert fake_db.connections[-1].rollbacks == 1


def test_msg_get_doctor_chats_defaults(fake_db, app_ctx):
    rows = [{"chat_id": 1, "subject": "Hi"}]
    fake_db.on("FROM chats c JOIN patients", rows=rows)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 25})
    result = msg.get_doctor_chats(2, 1, 15)
    assert result == {"items": rows, "total": 25}
    query, params = fake_db.queries[0]
    assert "ORDER BY c.updated_at DESC" in query and "LIMIT %s OFFSET %s" in query
    assert params == (2, 2, 15, 0)


def test_msg_get_doctor_chats_search_status_and_page(fake_db, app_ctx):
    fake_db.on("FROM chats c JOIN patients", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 5})
    result = msg.get_doctor_chats(2, 2, 5, search_term="ali", status_filter="closed")
    assert result["total"] == 5
    query, params = fake_db.queries[0]
    assert "c.subject LIKE %s" in query and "c.status = %s" in query
    assert params == (2, 2, "%ali%", "%ali%", "%ali%", "closed", 5, 5)

    msg.get_doctor_chats(2, 1, 5, search_term="ali", status_filter="bogus")
    query2 = fake_db.executed("FROM chats c JOIN patients")[-1]
    params2 = fake_db.params_for("FROM chats c JOIN patients")[-1]
    assert "c.status = %s" not in query2
    assert params2 == (2, 2, "%ali%", "%ali%", "%ali%", 5, 0)


def test_msg_get_doctor_chats_missing_total_and_error(fake_db, app_ctx):
    fake_db.on("FROM chats c JOIN patients", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one=None)
    assert msg.get_doctor_chats(2, 1, 15)["total"] == 0

    fake_db.error("FROM chats c JOIN patients", mysql.connector.Error("boom"))
    assert msg.get_doctor_chats(2, 1, 15) == {"items": [], "total": 0}


def test_msg_get_chat_messages_db_unavailable(fake_db, app_ctx):
    fake_db.available = False
    assert msg.get_chat_messages(5, 2, "doctor", 1, 20) == {
        "chat_info": None, "messages": [], "total_messages": 0, "authorized": False,
    }


def test_msg_get_chat_messages_chat_not_found_closes_connection(fake_db, app_ctx):
    result = msg.get_chat_messages(5, 2, "doctor", 1, 20)
    assert result == {
        "chat_info": None, "messages": [], "total_messages": 0, "authorized": False,
    }
    assert fake_db.connections[-1].closed is True


def test_msg_get_chat_messages_unauthorized(fake_db, app_ctx):
    chat = {"chat_id": 5, "doctor_id": 99, "patient_id": 3}
    fake_db.on("FROM chats c JOIN users doc_user", one=chat)
    result = msg.get_chat_messages(5, 2, "doctor", 1, 20)
    assert result["chat_info"] == chat
    assert result["authorized"] is False
    assert result["messages"] == []
    assert not fake_db.executed("FROM chat_messages cm LEFT JOIN")
    assert fake_db.connections[-1].closed is True


def test_msg_get_chat_messages_authorized_marks_read(fake_db, app_ctx):
    chat = {
        "chat_id": 5, "doctor_id": 2, "patient_id": 3,
        "doctor_first_name": "D", "doctor_last_name": "U",
        "patient_first_name": "P", "patient_last_name": "T",
    }
    messages = [{"message_id": 1, "message_text": "hi"}]
    fake_db.on("FROM chats c JOIN users doc_user", one=chat)
    fake_db.on("FROM chat_messages cm LEFT JOIN", rows=messages)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 2})
    fake_db.on("UPDATE chat_messages", rowcount=2)
    result = msg.get_chat_messages(5, 2, "doctor", 1, 20)
    assert result["chat_info"] == chat
    assert result["authorized"] is True
    assert result["messages"] == messages
    assert result["total_messages"] == 2
    assert fake_db.params_for("FROM chat_messages cm LEFT JOIN")[0] == (5, 20, 0)
    assert fake_db.params_for("UPDATE chat_messages")[0] == (5, 2)
    assert fake_db.connections[-1].commits == 1
    assert fake_db.connections[-1].closed is True


def test_msg_get_chat_messages_authorized_patient_no_messages(fake_db, app_ctx):
    chat = {"chat_id": 5, "doctor_id": 2, "patient_id": 3}
    fake_db.on("FROM chats c JOIN users doc_user", one=chat)
    fake_db.on("FROM chat_messages cm LEFT JOIN", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})
    result = msg.get_chat_messages(5, 3, "patient", 2, 20)
    assert result["authorized"] is True
    assert result["messages"] == [] and result["total_messages"] == 0
    assert fake_db.params_for("FROM chat_messages cm LEFT JOIN")[0] == (5, 20, 20)
    assert not fake_db.executed("UPDATE chat_messages")


def test_msg_get_chat_messages_query_error(fake_db, app_ctx):
    fake_db.error("FROM chats c JOIN users doc_user", mysql.connector.Error("boom"))
    result = msg.get_chat_messages(5, 2, "doctor", 1, 20)
    assert result["authorized"] is False and result["chat_info"] is None
    assert fake_db.connections[-1].closed is True


def test_msg_mark_messages_as_read_invalid_connection(fake_db, app_ctx):
    assert msg.mark_messages_as_read(5, 2, None) is False
    conn = fake_db.new_connection()
    conn.closed = True
    assert msg.mark_messages_as_read(5, 2, conn) is False


def test_msg_mark_messages_as_read_success_commits(fake_db, app_ctx):
    conn = fake_db.new_connection()
    fake_db.on("UPDATE chat_messages", rowcount=3)
    assert msg.mark_messages_as_read(5, 2, conn) is True
    assert fake_db.params_for("UPDATE chat_messages")[0] == (5, 2)
    assert conn.commits == 1


def test_msg_mark_messages_as_read_zero_rows_no_commit(fake_db, app_ctx):
    conn = fake_db.new_connection()
    fake_db.on("UPDATE chat_messages", rowcount=0)
    assert msg.mark_messages_as_read(5, 2, conn) is True
    assert conn.commits == 0


def test_msg_mark_messages_as_read_autocommit_skips_commit(fake_db, app_ctx):
    conn = fake_db.new_connection()
    conn.autocommit = True
    fake_db.on("UPDATE chat_messages", rowcount=3)
    assert msg.mark_messages_as_read(5, 2, conn) is True
    assert conn.commits == 0


def test_msg_mark_messages_as_read_error(fake_db, app_ctx):
    conn = fake_db.new_connection()
    fake_db.error("UPDATE chat_messages", mysql.connector.Error("boom"))
    assert msg.mark_messages_as_read(5, 2, conn) is False


def test_msg_add_message_success_without_attachment(fake_db, app_ctx):
    fake_db.on("INSERT INTO chat_messages", lastrowid=11)
    fake_db.on("UPDATE chats", rowcount=1)
    assert msg.add_message(5, 2, "doctor", "hi") == 11
    assert fake_db.params_for("INSERT INTO chat_messages")[0] == (5, 2, "doctor", "hi", False)
    assert not fake_db.executed("INSERT INTO message_attachments")
    assert fake_db.params_for("UPDATE chats")[0] == (5,)
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1 and conn.closed is True


def test_msg_add_message_success_with_attachment(fake_db, app_ctx):
    fake_db.on("INSERT INTO chat_messages", lastrowid=11)
    fake_db.on("INSERT INTO message_attachments", lastrowid=22)
    fake_db.on("UPDATE chats", rowcount=1)
    assert msg.add_message(5, 2, "doctor", "", "f.pdf", "application/pdf", 10) == 11
    assert fake_db.params_for("INSERT INTO message_attachments")[0] == (
        11, "f.pdf", "application/pdf", 10, "f.pdf"
    )
    assert fake_db.connections[-1].commits == 1


def test_msg_add_message_message_insert_failure(fake_db, app_ctx):
    fake_db.on("INSERT INTO chat_messages", lastrowid=0)
    assert msg.add_message(5, 2, "doctor", "hi") is None
    assert not fake_db.executed("INSERT INTO message_attachments")
    assert not fake_db.executed("UPDATE chats")
    assert fake_db.connections[-1].rollbacks == 1


def test_msg_add_message_attachment_insert_failure(fake_db, app_ctx):
    fake_db.on("INSERT INTO chat_messages", lastrowid=11)
    fake_db.on("INSERT INTO message_attachments", lastrowid=0)
    assert msg.add_message(5, 2, "doctor", "", "f.pdf", "application/pdf", 10) is None
    assert fake_db.connections[-1].rollbacks == 1


def test_msg_add_message_db_error_and_unavailable(fake_db, app_ctx):
    fake_db.error("INSERT INTO chat_messages", mysql.connector.Error("boom"))
    assert msg.add_message(5, 2, "doctor", "hi") is None
    assert fake_db.connections[-1].rollbacks == 1
    fake_db.available = False
    assert msg.add_message(5, 2, "doctor", "hi") is None


def test_msg_get_attachment_info_for_download(fake_db, app_ctx):
    fake_db.on("FROM message_attachments ma", one={
        "file_name": "f.pdf", "doctor_id": 2, "patient_id": 3,
    })
    assert msg.get_attachment_info_for_download(5, 2, "doctor") == "f.pdf"
    assert msg.get_attachment_info_for_download(5, 3, "patient") == "f.pdf"
    assert msg.get_attachment_info_for_download(5, 99, "doctor") is None
    assert msg.get_attachment_info_for_download(5, 99, "patient") is None
    assert msg.get_attachment_info_for_download(5, 2, "admin") is None
    assert fake_db.params_for("FROM message_attachments ma")[0] == (5,)


def test_msg_get_attachment_info_for_download_missing_and_error(fake_db, app_ctx):
    assert msg.get_attachment_info_for_download(5, 2, "doctor") is None
    fake_db.error("FROM message_attachments ma", mysql.connector.Error("boom"))
    assert msg.get_attachment_info_for_download(5, 2, "doctor") is None


def test_msg_update_chat_status_invalid_status(fake_db, app_ctx):
    assert msg.update_chat_status(5, 2, "pending") == (False, "Invalid status.")
    assert fake_db.queries == []


def test_msg_update_chat_status_success(fake_db, app_ctx):
    fake_db.on("UPDATE chats", rowcount=1)
    assert msg.update_chat_status(5, 2, "closed") == (True, "Status updated.")
    assert fake_db.params_for("UPDATE chats")[0] == ("closed", 5, 2)
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_msg_update_chat_status_not_found_still_commits(fake_db, app_ctx):
    fake_db.on("UPDATE chats", rowcount=0)
    assert msg.update_chat_status(5, 2, "closed") == (False, "Chat not found or unauthorized.")
    assert fake_db.connections[-1].commits == 1


def test_msg_update_chat_status_error_and_unavailable(fake_db, app_ctx):
    fake_db.error("UPDATE chats", mysql.connector.Error("boom"))
    assert msg.update_chat_status(5, 2, "closed") == (False, "Database error.")
    assert fake_db.connections[-1].rollbacks == 1
    fake_db.available = False
    assert msg.update_chat_status(5, 2, "closed") == (False, "Database error.")


# ---------------------------------------------------------------------------
# messaging.py routes
# ---------------------------------------------------------------------------

def test_msg_message_list_auth_and_render(client, login_as, fake_db, render_template_mock):
    assert_login_redirect(client.get("/doctor/messaging/"))
    login_as("patient")
    assert_forbidden(client.get("/doctor/messaging/"))

    login_as("doctor")
    rows = [{"chat_id": 1, "subject": "Hi"}]
    fake_db.on("FROM chats c JOIN patients", rows=rows)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 30})
    resp = client.get("/doctor/messaging/?page=2&search=ali&status=active")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Messaging/message_list.html")
    assert ctx == {
        "chats": rows, "current_page": 2, "total_pages": 2,
        "search_term": "ali", "status_filter": "active",
    }
    assert fake_db.params_for("FROM chats c JOIN patients")[0] == (
        2, 2, "%ali%", "%ali%", "%ali%", "active", 15, 15
    )


@pytest.mark.parametrize("url,selected", [
    ("/doctor/messaging/start", None),
    ("/doctor/messaging/start/5", 5),
])
def test_msg_start_chat_get(client, login_as, fake_db, render_template_mock, url, selected):
    login_as("doctor")
    patients = [{"user_id": 5, "first_name": "A", "last_name": "B"}]
    fake_db.on("SELECT DISTINCT u.user_id", rows=patients)
    resp = client.get(url)
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Messaging/start_chat_form.html")
    assert ctx == {"patients": patients, "selected_patient_id": selected}
    assert fake_db.params_for("SELECT DISTINCT u.user_id")[0] == (2,)


def test_msg_start_chat_auth_and_patient_load_error(client, login_as, fake_db, flashes, render_template_mock):
    assert_login_redirect(client.get("/doctor/messaging/start"))
    login_as("patient")
    assert_forbidden(client.get("/doctor/messaging/start"))

    login_as("doctor")
    fake_db.error("SELECT DISTINCT u.user_id", mysql.connector.Error("boom"))
    resp = client.get("/doctor/messaging/start")
    assert resp.status_code == 200
    assert ("warning", "Error loading available patients.") in flashes()
    ctx = render_template_mock.call_args.kwargs
    assert ctx["patients"] == [] and ctx["selected_patient_id"] is None


def test_msg_start_chat_post_no_patient(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    fake_db.on("SELECT DISTINCT u.user_id", rows=[])
    resp = client.post("/doctor/messaging/start", data={"subject": "Hi"})
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Messaging/start_chat_form.html")
    assert ctx == {"patients": [], "selected_patient_id": None}
    assert ("danger", "Please select a patient.") in flashes()
    assert not fake_db.executed("INSERT INTO chats")


def test_msg_start_chat_post_existing_chat(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT DISTINCT u.user_id", rows=[])
    fake_db.on("FROM chats WHERE doctor_id", one={"chat_id": 8, "status": "active"})
    resp = client.post("/doctor/messaging/start", data={"patient_user_id": "5", "subject": "Hi"})
    assert_redirect(resp, "/doctor/messaging/chat/8")
    assert ("info", "An active or pending chat already exists with this patient.") in flashes()
    assert fake_db.params_for("FROM chats WHERE doctor_id")[0] == (2, 5)
    assert not fake_db.executed("INSERT INTO chats")


def test_msg_start_chat_post_create_failure(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    fake_db.on("SELECT DISTINCT u.user_id", rows=[])
    fake_db.error("INSERT INTO chats", mysql.connector.Error("boom"))
    resp = client.post("/doctor/messaging/start", data={"patient_user_id": "5", "subject": "Hi"})
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Messaging/start_chat_form.html")
    assert ctx == {"patients": [], "selected_patient_id": 5}
    assert ("danger", "Failed to start new chat. Please try again.") in flashes()
    assert not fake_db.executed("INSERT INTO chat_messages")


def test_msg_start_chat_post_success_no_initial_message(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT DISTINCT u.user_id", rows=[])
    fake_db.on("INSERT INTO chats", lastrowid=13)
    resp = client.post("/doctor/messaging/start", data={
        "patient_user_id": "5", "subject": " Hi ", "initial_message": "   ",
    })
    assert_redirect(resp, "/doctor/messaging/chat/13")
    assert ("success", "New chat started successfully.") in flashes()
    assert fake_db.params_for("INSERT INTO chats")[0] == (2, 5, "Hi")
    assert not fake_db.executed("INSERT INTO chat_messages")


def test_msg_start_chat_post_success_with_initial_message(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT DISTINCT u.user_id", rows=[])
    fake_db.on("INSERT INTO chats", lastrowid=13)
    fake_db.on("INSERT INTO chat_messages", lastrowid=21)
    fake_db.on("UPDATE chats", rowcount=1)
    resp = client.post("/doctor/messaging/start", data={
        "patient_user_id": "5", "subject": "Hi", "initial_message": " Hello ",
    })
    assert_redirect(resp, "/doctor/messaging/chat/13")
    assert ("success", "New chat started successfully.") in flashes()
    assert fake_db.params_for("INSERT INTO chat_messages")[0] == (13, 2, "doctor", "Hello", False)
    assert fake_db.params_for("UPDATE chats")[0] == (13,)


def test_msg_view_chat_not_found_unauthorized_and_success(client, login_as, fake_db, flashes, render_template_mock):
    login_as("patient")
    assert_forbidden(client.get("/doctor/messaging/chat/5"))

    login_as("doctor")
    resp = client.get("/doctor/messaging/chat/5")
    assert_redirect(resp, "/doctor/messaging/")
    assert ("warning", "Chat not found.") in flashes()

    fake_db.on("FROM chats c JOIN users doc_user", one={"chat_id": 5, "doctor_id": 99, "patient_id": 3})
    resp = client.get("/doctor/messaging/chat/5")
    assert_redirect(resp, "/doctor/messaging/")
    assert ("danger", "You are not authorized to view this chat.") in flashes()
    assert not render_template_mock.called


def test_msg_view_chat_success(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    chat = {
        "chat_id": 5, "doctor_id": 2, "patient_id": 3,
        "doctor_first_name": "D", "doctor_last_name": "U",
        "patient_first_name": "P", "patient_last_name": "T",
    }
    messages = [{"message_id": 1, "message_text": "hi"}]
    fake_db.on("FROM chats c JOIN users doc_user", one=chat)
    fake_db.on("FROM chat_messages cm LEFT JOIN", rows=messages)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 25})
    fake_db.on("UPDATE chat_messages", rowcount=1)
    resp = client.get("/doctor/messaging/chat/5?page=2")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "Doctor_Portal/Messaging/chat_view.html")
    assert ctx == {
        "chat": chat, "messages": messages, "current_page": 2,
        "total_pages": 2, "chat_id": 5,
    }
    assert fake_db.params_for("FROM chat_messages cm LEFT JOIN")[0] == (5, 20, 20)


def test_msg_send_message_auth_and_empty_message(client, login_as, fake_db, flashes):
    assert_login_redirect(client.post("/doctor/messaging/chat/5/send"))
    login_as("patient")
    assert_forbidden(client.post("/doctor/messaging/chat/5/send"))

    login_as("doctor")
    resp = client.post("/doctor/messaging/chat/5/send", data={"message_text": "   "})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("warning", "Message cannot be empty unless attaching a file.") in flashes()
    assert fake_db.queries == []

    resp = client.post("/doctor/messaging/chat/5/send", data={"message_text": "hi"})
    assert_redirect(resp, "/doctor/messaging/")
    assert ("danger", "Cannot send message. Chat not found, not yours, or closed.") in flashes()
    assert fake_db.params_for("SELECT 1 FROM chats")[0] == (5, 2)


def test_msg_send_message_auth_check_error(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.error("SELECT 1 FROM chats", mysql.connector.Error("boom"))
    resp = client.post("/doctor/messaging/chat/5/send", data={"message_text": "hi"})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("danger", "Error verifying chat authorization.") in flashes()


def test_msg_send_message_attachment_too_large(
    client, login_as, fake_db, upload_env, app, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 3)
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_request = SimpleNamespace(
        method="POST",
        form=MultiDict({"message_text": ""}),
        files=MultiDict({"attachment": make_file("doc.pdf", b"12345", "application/pdf")}),
    )
    monkeypatch.setattr(msg, "request", fake_request)
    resp = client.post("/doctor/messaging/chat/5/send")
    assert_redirect(resp, "/doctor/messaging/chat/5")
    danger = [m for c, m in flashes() if c == "danger"]
    assert danger and "exceeds maximum size limit" in danger[0]
    assert list(upload_env.attachments.iterdir()) == []
    assert not fake_db.executed("INSERT INTO chat_messages")


def test_msg_send_message_flask_413_returns_413(client, login_as, fake_db, app, monkeypatch):
    login_as("doctor")
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 3)
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    resp = client.post("/doctor/messaging/chat/5/send", data={
        "message_text": "",
        "attachment": make_file("doc.pdf", b"12345", "application/pdf"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 413
    assert resp.get_json() == {"error": "Request Entity Too Large"}


def test_msg_send_message_attachment_errors(client, login_as, fake_db, upload_env, app, monkeypatch, flashes):
    login_as("doctor")
    fake_db.on("SELECT 1 FROM chats", one=(1,))

    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", None)
    resp = client.post("/doctor/messaging/chat/5/send", data={
        "message_text": "", "attachment": make_file("doc.pdf", b"123", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("danger", "Attachment error: Server configuration error (upload path).") in flashes()
    assert not fake_db.executed("INSERT INTO chat_messages")

    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", str(upload_env.attachments))
    resp = client.post("/doctor/messaging/chat/5/send", data={
        "message_text": "", "attachment": make_file("bad.exe", b"123"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("danger", "Attachment error: File type not allowed.") in flashes()
    assert list(upload_env.attachments.iterdir()) == []


def test_msg_send_message_text_success(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=31)
    fake_db.on("UPDATE chats", rowcount=1)
    resp = client.post("/doctor/messaging/chat/5/send", data={"message_text": " Hello "})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert not any(c == "danger" for c, m in flashes())
    assert fake_db.params_for("INSERT INTO chat_messages")[0] == (5, 2, "doctor", "Hello", False)
    assert fake_db.params_for("UPDATE chats")[0] == (5,)
    assert not fake_db.executed("INSERT INTO message_attachments")


def test_msg_send_message_attachment_success(client, login_as, fake_db, upload_env, app, monkeypatch, flashes):
    login_as("doctor")
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 1024 * 1024)
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=31)
    fake_db.on("INSERT INTO message_attachments", lastrowid=32)
    fake_db.on("UPDATE chats", rowcount=1)
    resp = client.post("/doctor/messaging/chat/5/send", data={
        "message_text": "",
        "attachment": make_file("report.pdf", b"PDF!", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert not any(c == "danger" for c, m in flashes())
    assert fake_db.params_for("INSERT INTO chat_messages")[0] == (5, 2, "doctor", "", True)
    att_params = fake_db.params_for("INSERT INTO message_attachments")[0]
    assert att_params[0] == 31
    assert re.match(r"^2_\d{20}_report\.pdf$", att_params[1])
    assert att_params[2] == "application/pdf"
    assert att_params[3] == 4
    assert att_params[4] == att_params[1]
    assert (upload_env.attachments / att_params[1]).exists()


def test_msg_send_message_attachment_success_without_max_size(client, login_as, fake_db, upload_env, app, monkeypatch, flashes):
    login_as("doctor")
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", None)
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=31)
    fake_db.on("INSERT INTO message_attachments", lastrowid=32)
    fake_db.on("UPDATE chats", rowcount=1)
    resp = client.post("/doctor/messaging/chat/5/send", data={
        "message_text": "see attached",
        "attachment": make_file("report.pdf", b"PDF!", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/doctor/messaging/chat/5")
    att_params = fake_db.params_for("INSERT INTO message_attachments")[0]
    assert att_params[3] == 4
    assert any(c != "danger" for c, m in flashes()) is False


def test_msg_send_message_add_message_failure(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.error("INSERT INTO chat_messages", mysql.connector.Error("boom"))
    resp = client.post("/doctor/messaging/chat/5/send", data={"message_text": "hi"})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("danger", "Failed to send message.") in flashes()


def test_msg_update_chat_status_route_invalid_and_auth(client, login_as, fake_db, flashes):
    assert_login_redirect(client.post("/doctor/messaging/chat/5/status"))
    login_as("patient")
    assert_forbidden(client.post("/doctor/messaging/chat/5/status", data={"status": "closed"}))

    login_as("doctor")
    resp = client.post("/doctor/messaging/chat/5/status", data={"status": "bogus"})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("warning", "Invalid status provided.") in flashes()
    assert not fake_db.executed("UPDATE chats")

    resp = client.post(
        "/doctor/messaging/chat/5/status", data={"status": ""},
        headers={"Referer": "http://localhost/doctor/messaging/"},
    )
    assert_redirect(resp, "http://localhost/doctor/messaging/")
    assert ("warning", "Invalid status provided.") in flashes()


def test_msg_update_chat_status_route_success_and_failure(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("UPDATE chats", rowcount=1)
    resp = client.post("/doctor/messaging/chat/5/status", data={"status": "closed"})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("success", "Chat marked as closed.") in flashes()
    assert fake_db.params_for("UPDATE chats")[0] == ("closed", 5, 2)
    assert fake_db.connections[-1].commits == 1

    fake_db.on("UPDATE chats", rowcount=0)
    resp = client.post("/doctor/messaging/chat/5/status", data={"status": "closed"})
    assert_redirect(resp, "/doctor/messaging/chat/5")
    assert ("danger", "Failed to update chat status: Chat not found or unauthorized.") in flashes()


def test_msg_update_chat_status_route_referrer_behaviour(client, login_as, fake_db):
    login_as("doctor")
    fake_db.on("UPDATE chats", rowcount=1)
    # Normal chat-list referrer does not contain the literal endpoint name.
    resp = client.post(
        "/doctor/messaging/chat/5/status", data={"status": "closed"},
        headers={"Referer": "http://localhost/doctor/messaging/"},
    )
    assert_redirect(resp, "/doctor/messaging/chat/5")

    # A referrer containing the literal text "message_list" triggers the list redirect.
    resp = client.post(
        "/doctor/messaging/chat/5/status", data={"status": "active"},
        headers={"Referer": "http://localhost/doctor/messaging/?origin=message_list"},
    )
    assert_redirect(resp, "/doctor/messaging/")


def test_msg_download_attachment_auth_and_not_found(client, login_as, fake_db, flashes):
    assert_login_redirect(client.get("/doctor/messaging/attachment/5"))
    login_as("doctor")
    resp = client.get("/doctor/messaging/attachment/5")
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Attachment not found or unauthorized.") in flashes()


def test_msg_download_attachment_success(client, login_as, fake_db, upload_env):
    login_as("doctor")
    fake_db.on("FROM message_attachments ma", one={
        "file_name": "f.pdf", "doctor_id": 2, "patient_id": 3,
    })
    (upload_env.attachments / "f.pdf").write_bytes(b"PDFDATA")
    resp = client.get("/doctor/messaging/attachment/5")
    assert resp.status_code == 200
    assert resp.data == b"PDFDATA"
    assert "attachment" in resp.headers["Content-Disposition"]
    assert "f.pdf" in resp.headers["Content-Disposition"]


def test_msg_download_attachment_config_missing_and_file_errors(
    client, login_as, fake_db, upload_env, app, monkeypatch
):
    login_as("doctor")
    fake_db.on("FROM message_attachments ma", one={
        "file_name": "f.pdf", "doctor_id": 2, "patient_id": 3,
    })
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", None)
    resp = client.get("/doctor/messaging/attachment/5")
    assert resp.status_code == 500

    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_ATTACHMENTS", str(upload_env.attachments))
    resp = client.get("/doctor/messaging/attachment/5")
    assert resp.status_code == 404

    def raise_fnf(*args, **kwargs):
        raise FileNotFoundError("missing")

    monkeypatch.setattr(msg, "send_from_directory", raise_fnf)
    resp = client.get("/doctor/messaging/attachment/5")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# settings_management.py helpers
# ---------------------------------------------------------------------------

def test_sm_get_all_specializations_with_departments(fake_db, app_ctx):
    rows = [{"specialization_id": 1, "name": "Cardio", "department_id": 2}]
    fake_db.on("FROM specializations ORDER BY name ASC", rows=rows)
    assert sm.get_all_specializations_with_departments() == rows
    assert fake_db.connections[-1].closed is True


def test_sm_get_all_specializations_with_departments_errors(fake_db, app_ctx):
    fake_db.error("FROM specializations ORDER BY name ASC", mysql.connector.Error("boom"))
    assert sm.get_all_specializations_with_departments() == []
    fake_db.available = False
    assert sm.get_all_specializations_with_departments() == []


def _profile_doctor_row(**overrides):
    row = {
        "user_id": 2, "username": "docuser", "email": "doc@example.com",
        "first_name": "Doc", "last_name": "User", "phone": "123", "country": "US",
        "account_status": "active", "doctor_user_id": 2, "specialization_id": 5,
        "specialization_name": "Cardiology", "license_number": "LIC1",
        "license_state": "NY", "license_expiration": date(2030, 1, 1),
        "npi_number": "NPI1", "medical_school": "Med School", "graduation_year": 2010,
        "certifications": None, "accepting_new_patients": 1, "biography": None,
        "profile_photo_url": None, "clinic_address": None,
        "verification_status": "approved", "department_id": 3,
        "department_name": "Cardio Dept",
    }
    row.update(overrides)
    return row


def test_sm_get_doctor_details_success_formats_date(fake_db, app_ctx):
    row = _profile_doctor_row()
    fake_db.on("FROM users u", one=row)
    result = sm.get_doctor_details(2)
    assert result["license_expiration_str"] == "2030-01-01"
    assert result["user_id"] == 2
    assert fake_db.params_for("FROM users u")[0] == (2,)
    assert fake_db.connections[-1].closed is True


def test_sm_get_doctor_details_without_expiration_and_not_found(fake_db, app_ctx):
    fake_db.on("FROM users u", one=_profile_doctor_row(license_expiration=None))
    result = sm.get_doctor_details(2)
    assert "license_expiration_str" not in result

    # New rule is registered later so it wins.
    fake_db.on("FROM users u", one=None)
    assert sm.get_doctor_details(2) is None


@pytest.mark.parametrize("error,raises", [
    (mysql.connector.Error("boom"), mysql.connector.Error),
    (RuntimeError("boom"), RuntimeError),
])
def test_sm_get_doctor_details_errors_are_raised(fake_db, app_ctx, error, raises):
    fake_db.error("FROM users u", error)
    with pytest.raises(raises):
        sm.get_doctor_details(2)


def test_sm_get_doctor_details_connection_failure_raises(fake_db, app_ctx):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        sm.get_doctor_details(2)


def test_sm_get_doctor_documents_success_formats_dates(fake_db, app_ctx):
    rows = [
        {"document_id": 1, "document_type": "license", "file_name": "a.pdf",
         "upload_date": datetime(2024, 5, 6, 7, 8, 9), "file_path": "uploads/doctor_docs/a.pdf",
         "file_size": 10},
        {"document_id": 2, "document_type": "other", "file_name": "b.pdf",
         "upload_date": None, "file_path": "uploads/doctor_docs/b.pdf", "file_size": 20},
    ]
    fake_db.on("FROM doctor_documents", rows=rows)
    result = sm.get_doctor_documents(2)
    assert result[0]["upload_date_str"] == "2024-05-06 07:08"
    assert "upload_date_str" not in result[1]
    assert fake_db.params_for("FROM doctor_documents")[0] == (2,)


@pytest.mark.parametrize("error,raises", [
    (mysql.connector.Error("boom"), mysql.connector.Error),
    (RuntimeError("boom"), RuntimeError),
])
def test_sm_get_doctor_documents_errors_are_raised(fake_db, app_ctx, error, raises):
    fake_db.error("FROM doctor_documents", error)
    with pytest.raises(raises):
        sm.get_doctor_documents(2)


def test_sm_get_doctor_documents_connection_failure_raises(fake_db, app_ctx):
    fake_db.available = False
    with pytest.raises(ConnectionError):
        sm.get_doctor_documents(2)


# ---------------------------------------------------------------------------
# settings_management.py profile routes
# ---------------------------------------------------------------------------

def _profile_form(**overrides):
    data = {
        "first_name": "Doc",
        "last_name": "User",
        "email": "doc@example.com",
        "phone": "123",
        "certifications": "cert",
        "biography": "bio",
        "accepting_new_patients": "on",
        "clinic_address": "addr",
        "license_expiration": "2031-01-01",
        "npi_number": "NPI1",
        "department_id": "3",
        "specialization_id": "5",
        "license_number": "LIC1",
        "license_state": "NY",
        "medical_school": "Med School",
        "graduation_year": "2010",
    }
    data.update(overrides)
    return data


def test_sm_profile_requires_login_and_doctor(client, login_as, flashes, render_template_mock):
    assert_login_redirect(client.get("/portal/settings/profile"))
    login_as("patient")
    resp = client.get("/portal/settings/profile")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()
    assert not render_template_mock.called


def test_sm_profile_doctor_id_none(client, login_as, monkeypatch, flashes):
    login_as("doctor")
    monkeypatch.setattr(sm, "current_user", SimpleNamespace(
        id=None, user_type="doctor", is_authenticated=True,
    ))
    resp = client.get("/portal/settings/profile")
    assert_redirect(resp, "/login")
    assert ("danger", "Session error or provider ID not found. Please log in again.") in flashes()


def test_sm_profile_get_not_found(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    resp = client.get("/portal/settings/profile")
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Could not load your profile details. Please contact support if this persists.") in flashes()
    assert not render_template_mock.called


def test_sm_profile_get_success(client, login_as, fake_db, render_template_mock):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    depts = [{"department_id": 3, "name": "Cardio Dept"}]
    specs = [{"specialization_id": 5, "name": "Cardiology", "department_id": 3}]
    fake_db.on("FROM departments", rows=depts)
    fake_db.on("FROM specializations ORDER BY name ASC", rows=specs)
    resp = client.get("/portal/settings/profile")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "settings_profile.html")
    assert ctx["active_tab"] == "profile"
    assert ctx["doctor_info"]["license_expiration_str"] == "2030-01-01"
    assert ctx["all_departments"] == depts
    assert ctx["all_specializations"] == specs
    assert json.loads(ctx["all_specializations_json"]) == specs
    assert ctx["current_year"] == datetime.now().year
    assert ctx["locked_db_cols"] == [
        "npi_number", "department_id", "specialization_id", "license_number",
        "license_state", "medical_school", "graduation_year",
    ]


def test_sm_profile_get_load_error_renders_empty(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    fake_db.error("FROM users u", RuntimeError("boom"))
    resp = client.get("/portal/settings/profile")
    assert resp.status_code == 200
    assert ("danger", "Could not load profile settings data. Please try again later.") in flashes()
    ctx = render_template_mock.call_args.kwargs
    assert ctx["doctor_info"] == {}
    assert ctx["all_departments"] == []
    assert ctx["all_specializations"] == []


def test_sm_profile_post_no_current_profile(client, login_as, fake_db, flashes, render_template_mock):
    login_as("doctor")
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("danger", "Could not retrieve current profile data. Update aborted.") in flashes()
    assert not fake_db.executed("UPDATE users")
    assert not fake_db.executed("UPDATE doctors")
    assert not render_template_mock.called


def test_sm_profile_post_success(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    fake_db.on("UPDATE users", rowcount=1)
    fake_db.on("UPDATE doctors", rowcount=1)
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("success", "Profile updated successfully.") in flashes()
    assert fake_db.params_for("UPDATE users")[0] == (
        "Doc", "User", "doc@example.com", "123", 2
    )
    doctor_sql = fake_db.executed("UPDATE doctors")[0]
    assert "npi_number = %s" in doctor_sql
    assert "updated_at = NOW()" in doctor_sql
    assert fake_db.params_for("UPDATE doctors")[0] == (
        "cert", "bio", True, "addr", date(2031, 1, 1),
        "NPI1", 3, 5, "LIC1", "NY", "Med School", 2010, 2,
    )
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_sm_profile_post_locked_fields_cannot_change(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    fake_db.on("UPDATE users", rowcount=1)
    fake_db.on("UPDATE doctors", rowcount=1)
    form = _profile_form(
        npi_number="NEW", department_id="99", specialization_id="6",
        license_number="X", license_state="CA", medical_school="Other",
        graduation_year="1999",
    )
    resp = client.post("/portal/settings/profile", data=form)
    assert_redirect(resp, "/portal/settings/profile")
    info_msgs = [m for c, m in flashes() if c == "info"]
    assert len(info_msgs) == 7
    for name in ("NPI Number", "Department", "Specialization", "License Number",
                 "License State", "Medical School", "Graduation Year"):
        assert any(name in m and "cannot be changed after being set" in m for m in info_msgs)
    params = fake_db.params_for("UPDATE doctors")[0]
    assert params[5:12] == ("NPI1", 3, 5, "LIC1", "NY", "Med School", 2010)
    assert ("success", "Profile updated successfully.") in flashes()


def test_sm_profile_post_invalid_int_locked_field_flashes_warning(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    fake_db.on("UPDATE users", rowcount=1)
    fake_db.on("UPDATE doctors", rowcount=1)
    resp = client.post("/portal/settings/profile", data=_profile_form(specialization_id="abc"))
    assert_redirect(resp, "/portal/settings/profile")
    assert ("warning", "Invalid format for Specialization.") in flashes()
    assert ("success", "Profile updated successfully.") in flashes()
    doctor_sql = fake_db.executed("UPDATE doctors")[0]
    assert "specialization_id = %s" not in doctor_sql


def test_sm_profile_post_validation_errors(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row(
        specialization_id=None, license_number=None, license_state=None,
        license_expiration=None,
    ))
    resp = client.post("/portal/settings/profile", data={})
    assert_redirect(resp, "/portal/settings/profile")
    for message in (
        "First name is required.",
        "Last name is required.",
        "Email is required.",
        "Specialization is required.",
        "License number is required.",
        "License state is required.",
        "License expiration date is required.",
    ):
        assert ("danger", message) in flashes()
    assert not fake_db.executed("UPDATE users")
    assert not fake_db.executed("UPDATE doctors")


def test_sm_profile_post_invalid_expiration_warns_but_succeeds(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    fake_db.on("UPDATE users", rowcount=1)
    fake_db.on("UPDATE doctors", rowcount=1)
    resp = client.post("/portal/settings/profile", data=_profile_form(license_expiration="not-a-date"))
    assert_redirect(resp, "/portal/settings/profile")
    assert ("warning", "Invalid license expiration date format (YYYY-MM-DD). Update date only.") in flashes()
    assert ("success", "Profile updated successfully.") in flashes()
    doctor_sql = fake_db.executed("UPDATE doctors")[0]
    assert "license_expiration = %s" not in doctor_sql


def test_sm_profile_post_db_error_flashes_message_and_rolls_back(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    fake_db.error("UPDATE users", mysql.connector.Error("boom"))
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("danger", "Database error: boom") in flashes()
    conn = fake_db.connections[-1]
    assert conn.rollbacks == 1 and conn.commits == 0


@pytest.mark.parametrize("errno,expected", [
    (1062, "Database error: A unique value (e.g., Email or NPI) already exists."),
    (1452, "Database error: Invalid Specialization or Department ID."),
])
def test_sm_profile_post_db_error_errno_messages(client, login_as, fake_db, flashes, errno, expected):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    fake_db.error("UPDATE users", mysql.connector.Error("dup", errno=errno))
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("danger", expected) in flashes()


def test_sm_profile_post_connection_failure(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.available = False
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("danger", "Database error.") in flashes()


def test_sm_profile_post_unexpected_and_value_errors(client, login_as, fake_db, monkeypatch, flashes):
    login_as("doctor")
    fake_db.error("FROM users u", RuntimeError("boom"))
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("danger", "An unexpected error occurred while updating your profile.") in flashes()

    def bad(*args, **kwargs):
        raise ValueError("bad value")

    monkeypatch.setattr(sm, "get_doctor_details", bad)
    resp = client.post("/portal/settings/profile", data=_profile_form())
    assert_redirect(resp, "/portal/settings/profile")
    assert ("danger", "bad value") in flashes()


# ---------------------------------------------------------------------------
# settings_management.py security routes
# ---------------------------------------------------------------------------

def test_sm_security_requires_login_and_doctor(client, login_as, flashes, render_template_mock):
    assert_login_redirect(client.get("/portal/settings/security"))
    login_as("patient")
    resp = client.get("/portal/settings/security")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()
    assert not render_template_mock.called


def test_sm_security_get_success(client, login_as, render_template_mock):
    login_as("doctor")
    resp = client.get("/portal/settings/security")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "settings_security.html")
    assert ctx == {"active_tab": "security"}


@pytest.mark.parametrize("data,expected", [
    ({"current_password": "old"}, "All password fields are required."),
    ({"current_password": "old", "new_password": "newpassword", "confirm_password": "other"},
     "New password and confirmation do not match."),
    ({"current_password": "old", "new_password": "short", "confirm_password": "short"},
     "New password must be at least 8 characters long."),
])
def test_sm_security_post_validation(client, login_as, fake_db, flashes, data, expected):
    login_as("doctor")
    resp = client.post("/portal/settings/security", data=data)
    assert_redirect(resp, "/portal/settings/security")
    assert ("danger", expected) in flashes()
    assert fake_db.queries == []


def test_sm_security_post_wrong_current_password(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT password FROM users", one={"password": generate_password_hash("correct")})
    resp = client.post("/portal/settings/security", data={
        "current_password": "wrong", "new_password": "newpassword123",
        "confirm_password": "newpassword123",
    })
    assert_redirect(resp, "/portal/settings/security")
    assert ("danger", "Incorrect current password.") in flashes()
    assert not fake_db.executed("UPDATE users")


def test_sm_security_post_user_not_found(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT password FROM users", one=None)
    resp = client.post("/portal/settings/security", data={
        "current_password": "old", "new_password": "newpassword123",
        "confirm_password": "newpassword123",
    })
    assert_redirect(resp, "/portal/settings/security")
    assert ("danger", "Incorrect current password.") in flashes()
    assert not fake_db.executed("UPDATE users")


def test_sm_security_post_success(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT password FROM users", one={"password": generate_password_hash("oldpass")})
    fake_db.on("UPDATE users", rowcount=1)
    resp = client.post("/portal/settings/security", data={
        "current_password": "oldpass", "new_password": "newpassword123",
        "confirm_password": "newpassword123",
    })
    assert_redirect(resp, "/portal/settings/security")
    assert ("success", "Password updated successfully.") in flashes()
    query, params = fake_db.queries[-1]
    assert query.startswith("UPDATE users SET password = %s")
    assert params[1] == 2
    assert check_password_hash(params[0], "newpassword123")
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_sm_security_post_db_error(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT password FROM users", one={"password": generate_password_hash("oldpass")})
    fake_db.error("UPDATE users", mysql.connector.Error("boom"))
    resp = client.post("/portal/settings/security", data={
        "current_password": "oldpass", "new_password": "newpassword123",
        "confirm_password": "newpassword123",
    })
    assert_redirect(resp, "/portal/settings/security")
    assert ("danger", "Database error updating password.") in flashes()
    assert fake_db.connections[-1].rollbacks == 1


def test_sm_security_post_connection_and_unexpected_error(
    client, login_as, fake_db, monkeypatch, flashes
):
    login_as("doctor")
    fake_db.available = False
    resp = client.post("/portal/settings/security", data={
        "current_password": "old", "new_password": "newpassword123",
        "confirm_password": "newpassword123",
    })
    assert_redirect(resp, "/portal/settings/security")
    assert ("danger", "Database error updating password.") in flashes()

    fake_db.available = True
    fake_db.on("SELECT password FROM users", one={"password": "hash"})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(sm, "check_password_hash", boom)
    resp = client.post("/portal/settings/security", data={
        "current_password": "old", "new_password": "newpassword123",
        "confirm_password": "newpassword123",
    })
    assert_redirect(resp, "/portal/settings/security")
    assert ("danger", "An unexpected error occurred while updating password.") in flashes()


# ---------------------------------------------------------------------------
# settings_management.py photo routes
# ---------------------------------------------------------------------------

def test_sm_photo_requires_login_and_doctor(client, login_as, flashes, render_template_mock):
    assert_login_redirect(client.get("/portal/settings/photo"))
    login_as("patient")
    resp = client.get("/portal/settings/photo")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()
    assert not render_template_mock.called


def test_sm_photo_get_success(client, login_as, fake_db, app, monkeypatch, render_template_mock):
    login_as("doctor")
    fake_db.on("FROM users u", one=_profile_doctor_row())
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 5 * 1024 * 1024)
    resp = client.get("/portal/settings/photo")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "settings_photo.html")
    assert ctx["active_tab"] == "photo"
    assert ctx["doctor_info"]["license_expiration_str"] == "2030-01-01"
    assert ctx["max_upload_mb"] == 5


def test_sm_photo_get_not_found_and_load_error(
    client, login_as, fake_db, flashes, render_template_mock
):
    login_as("doctor")
    resp = client.get("/portal/settings/photo")
    assert_redirect(resp, "/doctor/dashboard")
    assert ("danger", "Could not load profile details.") in flashes()
    assert not render_template_mock.called

    fake_db.error("FROM users u", RuntimeError("boom"))
    resp = client.get("/portal/settings/photo")
    assert resp.status_code == 200
    assert ("danger", "Error loading page data.") in flashes()
    assert render_template_mock.call_args.kwargs["doctor_info"] == {}


def test_sm_photo_post_no_file(client, login_as, fake_db, flashes):
    login_as("doctor")
    resp = client.post("/portal/settings/photo")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("warning", "No file selected.") in flashes()
    assert fake_db.queries == []


def test_sm_photo_post_missing_upload_config(
    client, login_as, fake_db, upload_env, app, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_PROFILE", None)
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("photo.png", b"IMG", "image/png"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("danger", "Server configuration error: Cannot upload photo.") in flashes()
    messages = [m for c, m in flashes() if c == "danger"]
    assert any(m.startswith("An error occurred uploading photo:") for m in messages)
    assert not fake_db.executed("SELECT profile_photo_url FROM doctors")


def test_sm_photo_post_invalid_type(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("bad.txt", b"x", "text/plain"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    danger = [m for c, m in flashes() if c == "danger"]
    assert danger and danger[0].startswith("Invalid file type. Allowed:")
    assert list(upload_env.profile.iterdir()) == []
    assert fake_db.queries == []


def test_sm_photo_post_success_deletes_old_photo(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.png")
    resize = MagicMock()
    monkeypatch.setattr(sm, "resize_avatar_image", resize)
    old_file = upload_env.profile / "old.png"
    old_file.write_bytes(b"old")
    fake_db.on("SELECT profile_photo_url FROM doctors", one={
        "profile_photo_url": "uploads/profile_pics/old.png",
    })
    fake_db.on("UPDATE doctors", rowcount=1)
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("photo.png", b"IMG", "image/png"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("success", "Profile photo updated successfully.") in flashes()
    saved = upload_env.profile / "stored.png"
    assert saved.exists() and saved.read_bytes() == b"IMG"
    assert not old_file.exists()
    resize.assert_called_once_with(str(saved))
    assert fake_db.params_for("UPDATE doctors")[0] == ("uploads/profile_pics/stored.png", 2)
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_sm_photo_post_db_error_cleans_up(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.png")
    monkeypatch.setattr(sm, "resize_avatar_image", MagicMock())
    fake_db.on("SELECT profile_photo_url FROM doctors", one={"profile_photo_url": None})
    fake_db.error("UPDATE doctors", mysql.connector.Error("boom"))
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("photo.png", b"IMG", "image/png"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    messages = [m for c, m in flashes() if c == "danger"]
    assert any(m.startswith("An error occurred uploading photo:") and "boom" in m for m in messages)
    assert list(upload_env.profile.iterdir()) == []
    assert fake_db.connections[-1].rollbacks == 1


def test_sm_photo_post_path_resolution_failure_cleans_up(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.png")
    monkeypatch.setattr(sm, "resize_avatar_image", MagicMock())
    monkeypatch.setattr(sm, "get_relative_path_for_db", lambda path: None)
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("photo.png", b"IMG", "image/png"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    messages = [m for c, m in flashes() if c == "danger"]
    assert any("Failed to determine database storage path" in m for m in messages)
    assert list(upload_env.profile.iterdir()) == []
    assert not fake_db.executed("UPDATE doctors")


def test_sm_photo_post_unexpected_error_cleans_up(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.png")

    def resize_boom(path):
        raise RuntimeError("boom")

    monkeypatch.setattr(sm, "resize_avatar_image", resize_boom)
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("photo.png", b"IMG", "image/png"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("danger", "An unexpected error occurred during photo upload.") in flashes()
    assert list(upload_env.profile.iterdir()) == []


def test_sm_photo_post_connection_failure_cleans_up(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.png")
    monkeypatch.setattr(sm, "resize_avatar_image", MagicMock())
    fake_db.available = False
    resp = client.post("/portal/settings/photo", data={
        "profile_photo": make_file("photo.png", b"IMG", "image/png"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/photo")
    messages = [m for c, m in flashes() if c == "danger"]
    assert any("DB Connection failed for photo upload" in m for m in messages)
    assert list(upload_env.profile.iterdir()) == []


def test_sm_delete_photo_requires_doctor(client, login_as):
    assert_login_redirect(client.post("/portal/settings/photo/delete"))
    login_as("patient")
    assert_forbidden(client.post("/portal/settings/photo/delete"))


def test_sm_delete_photo_no_photo(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.on("SELECT profile_photo_url FROM doctors", one={"profile_photo_url": None})
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("info", "No profile photo to delete.") in flashes()
    assert not fake_db.executed("UPDATE doctors")


def test_sm_delete_photo_success_removes_file(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    old_file = upload_env.profile / "old.png"
    old_file.write_bytes(b"old")
    fake_db.on("SELECT profile_photo_url FROM doctors", one={
        "profile_photo_url": "uploads/profile_pics/old.png",
    })
    fake_db.on("UPDATE doctors", rowcount=1)
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("success", "Profile photo removed successfully from record.") in flashes()
    assert not old_file.exists()
    assert fake_db.params_for("UPDATE doctors")[0] == (2,)
    assert "profile_photo_url = NULL" in fake_db.executed("UPDATE doctors")[0]
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_sm_delete_photo_file_missing_and_os_error(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    fake_db.on("SELECT profile_photo_url FROM doctors", one={
        "profile_photo_url": "uploads/profile_pics/missing.png",
    })
    fake_db.on("UPDATE doctors", rowcount=1)
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("warning", "Profile photo removed successfully from record. (File not found on server for deletion.)") in flashes()

    dir_path = upload_env.profile / "old_dir"
    dir_path.mkdir()
    fake_db.on("SELECT profile_photo_url FROM doctors", one={
        "profile_photo_url": "uploads/profile_pics/old_dir",
    })
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("warning", "Photo record updated, but failed to delete the image file.") in flashes()


def test_sm_delete_photo_db_and_unexpected_errors(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.error("SELECT profile_photo_url FROM doctors", mysql.connector.Error("boom"))
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("danger", "Database error removing photo.") in flashes()

    fake_db.error("SELECT profile_photo_url FROM doctors", RuntimeError("boom"))
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("danger", "An unexpected error occurred while removing photo.") in flashes()

    fake_db.available = False
    resp = client.post("/portal/settings/photo/delete")
    assert_redirect(resp, "/portal/settings/photo")
    assert ("danger", "Database error removing photo.") in flashes()


# ---------------------------------------------------------------------------
# settings_management.py document routes
# ---------------------------------------------------------------------------

def test_sm_documents_requires_login_and_doctor(client, login_as, flashes, render_template_mock):
    assert_login_redirect(client.get("/portal/settings/documents"))
    login_as("patient")
    resp = client.get("/portal/settings/documents")
    assert_redirect(resp, "/login")
    assert ("warning", "Access denied.") in flashes()
    assert not render_template_mock.called


def test_sm_documents_get_success(client, login_as, fake_db, app, monkeypatch, render_template_mock):
    login_as("doctor")
    rows = [{
        "document_id": 1, "document_type": "license", "file_name": "a.pdf",
        "upload_date": datetime(2024, 5, 6, 7, 8), "file_path": "uploads/doctor_docs/a.pdf",
        "file_size": 10,
    }]
    fake_db.on("FROM doctor_documents", rows=rows)
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 5 * 1024 * 1024)
    resp = client.get("/portal/settings/documents")
    assert resp.status_code == 200
    ctx = assert_rendered(render_template_mock, "settings_documents.html")
    assert ctx["active_tab"] == "documents"
    assert ctx["doctor_documents"] == rows
    assert ctx["doctor_documents"][0]["upload_date_str"] == "2024-05-06 07:08"
    assert ctx["max_upload_mb"] == 5


def test_sm_documents_get_load_error_still_renders(
    client, login_as, fake_db, flashes, render_template_mock
):
    login_as("doctor")
    fake_db.error("FROM doctor_documents", mysql.connector.Error("boom"))
    resp = client.get("/portal/settings/documents")
    assert resp.status_code == 200
    assert ("danger", "Error loading documents.") in flashes()
    assert render_template_mock.call_args.kwargs["doctor_documents"] == []


@pytest.mark.parametrize("doc_type", [None, "bogus"])
def test_sm_documents_post_invalid_type(client, login_as, fake_db, upload_env, flashes, doc_type):
    login_as("doctor")
    data = {} if doc_type is None else {"document_type": doc_type}
    resp = client.post("/portal/settings/documents", data=data)
    assert_redirect(resp, "/portal/settings/documents")
    assert ("danger", "Invalid or missing document type.") in flashes()
    assert not fake_db.executed("INSERT INTO doctor_documents")


def test_sm_documents_post_no_file(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    resp = client.post("/portal/settings/documents", data={"document_type": "license"})
    assert_redirect(resp, "/portal/settings/documents")
    assert ("warning", "No file selected for document upload.") in flashes()
    assert not fake_db.executed("INSERT INTO doctor_documents")


def test_sm_documents_post_missing_upload_config(
    client, login_as, fake_db, upload_env, app, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DOCS", None)
    resp = client.post("/portal/settings/documents", data={
        "document_type": "license",
        "document_file": make_file("doc.pdf", b"PDF", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("danger", "Server configuration error: Cannot upload document.") in flashes()
    messages = [m for c, m in flashes() if c == "danger"]
    assert any(m.startswith("An error occurred uploading the document:") for m in messages)
    assert not fake_db.executed("INSERT INTO doctor_documents")


def test_sm_documents_post_invalid_extension(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    resp = client.post("/portal/settings/documents", data={
        "document_type": "license",
        "document_file": make_file("bad.exe", b"x"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/documents")
    danger = [m for c, m in flashes() if c == "danger"]
    assert danger and danger[0].startswith("Invalid file type for document. Allowed:")
    assert list(upload_env.docs.iterdir()) == []
    assert not fake_db.executed("INSERT INTO doctor_documents")


def test_sm_documents_post_success(client, login_as, fake_db, upload_env, monkeypatch, flashes):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.pdf")
    fake_db.on("INSERT INTO doctor_documents", lastrowid=9)
    resp = client.post("/portal/settings/documents", data={
        "document_type": "license",
        "document_file": make_file("my license.pdf", b"PDFDATA", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("success", "License document uploaded successfully.") in flashes()
    saved = upload_env.docs / "stored.pdf"
    assert saved.exists() and saved.read_bytes() == b"PDFDATA"
    assert fake_db.params_for("INSERT INTO doctor_documents")[0] == (
        2, "license", "my_license.pdf", "uploads/doctor_docs/stored.pdf", 7
    )
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_sm_documents_post_db_error_cleans_up(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.pdf")
    fake_db.error("INSERT INTO doctor_documents", mysql.connector.Error("boom"))
    resp = client.post("/portal/settings/documents", data={
        "document_type": "license",
        "document_file": make_file("doc.pdf", b"PDF", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/documents")
    messages = [m for c, m in flashes() if c == "danger"]
    assert any(m.startswith("An error occurred uploading the document:") and "boom" in m for m in messages)
    assert list(upload_env.docs.iterdir()) == []
    assert fake_db.connections[-1].rollbacks == 1


def test_sm_documents_post_path_failure_and_unexpected_error_clean_up(
    client, login_as, fake_db, upload_env, monkeypatch, flashes
):
    login_as("doctor")
    monkeypatch.setattr(sm, "generate_secure_filename", lambda name: "stored.pdf")
    monkeypatch.setattr(sm, "get_relative_path_for_db", lambda path: None)
    resp = client.post("/portal/settings/documents", data={
        "document_type": "license",
        "document_file": make_file("doc.pdf", b"PDF", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/documents")
    messages = [m for c, m in flashes() if c == "danger"]
    assert any("Failed to determine database storage path" in m for m in messages)
    assert list(upload_env.docs.iterdir()) == []
    assert not fake_db.executed("INSERT INTO doctor_documents")

    def getsize_boom(path):
        raise RuntimeError("boom")

    monkeypatch.setattr(sm.os.path, "getsize", getsize_boom)
    resp = client.post("/portal/settings/documents", data={
        "document_type": "license",
        "document_file": make_file("doc.pdf", b"PDF", "application/pdf"),
    }, content_type="multipart/form-data")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("danger", "An unexpected error occurred during document upload.") in flashes()
    assert list(upload_env.docs.iterdir()) == []


def test_sm_delete_document_requires_doctor(client, login_as):
    assert_login_redirect(client.post("/portal/settings/documents/9/delete"))
    login_as("patient")
    assert_forbidden(client.post("/portal/settings/documents/9/delete"))


def test_sm_delete_document_not_found(client, login_as, fake_db, flashes):
    login_as("doctor")
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("warning", "Document not found or access denied.") in flashes()
    assert not fake_db.executed("DELETE FROM doctor_documents")


def test_sm_delete_document_success_removes_file(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    old_file = upload_env.docs / "doc.pdf"
    old_file.write_bytes(b"PDF")
    fake_db.on("SELECT file_path FROM doctor_documents", one={
        "file_path": "uploads/doctor_docs/doc.pdf",
    })
    fake_db.on("DELETE FROM doctor_documents", rowcount=1)
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("success", "Document record deleted successfully.") in flashes()
    assert not old_file.exists()
    assert fake_db.params_for("SELECT file_path FROM doctor_documents")[0] == (9, 2)
    assert fake_db.params_for("DELETE FROM doctor_documents")[0] == (9, 2)
    conn = fake_db.connections[-1]
    assert conn.transactions == 1 and conn.commits == 1


def test_sm_delete_document_file_missing_and_os_error(client, login_as, fake_db, upload_env, flashes):
    login_as("doctor")
    fake_db.on("SELECT file_path FROM doctor_documents", one={
        "file_path": "uploads/doctor_docs/missing.pdf",
    })
    fake_db.on("DELETE FROM doctor_documents", rowcount=1)
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("warning", "Document record deleted successfully. (File not found on server for deletion.)") in flashes()

    dir_path = upload_env.docs / "doc_dir"
    dir_path.mkdir()
    fake_db.on("SELECT file_path FROM doctor_documents", one={
        "file_path": "uploads/doctor_docs/doc_dir",
    })
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("warning", "Document record updated, but failed to delete the file.") in flashes()

    fake_db.on("SELECT file_path FROM doctor_documents", one={"file_path": None})
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("success", "Document record deleted successfully.") in flashes()


def test_sm_delete_document_db_and_unexpected_errors(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.error("SELECT file_path FROM doctor_documents", mysql.connector.Error("boom"))
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("danger", "Database error deleting document.") in flashes()

    fake_db.error("SELECT file_path FROM doctor_documents", RuntimeError("boom"))
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("danger", "An unexpected error occurred while deleting document.") in flashes()

    fake_db.available = False
    resp = client.post("/portal/settings/documents/9/delete")
    assert_redirect(resp, "/portal/settings/documents")
    assert ("danger", "Database error deleting document.") in flashes()


def test_sm_view_document_requires_login_and_doctor(client, login_as):
    assert_login_redirect(client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf"))
    login_as("patient")
    assert_forbidden(client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf"))


def test_sm_view_document_db_and_unexpected_query_errors(client, login_as, fake_db, flashes):
    login_as("doctor")
    fake_db.available = False
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 500
    assert ("danger", "Error accessing document due to a database issue.") in flashes()

    fake_db.available = True
    fake_db.error("SELECT document_id, file_path FROM doctor_documents", mysql.connector.Error("boom"))
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 500
    assert ("danger", "Error accessing document due to a database issue.") in flashes()

    fake_db.error("SELECT document_id, file_path FROM doctor_documents", RuntimeError("boom"))
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 500
    assert ("danger", "Could not serve document due to an unexpected error.") in flashes()


def test_sm_view_document_not_found_and_missing_on_disk(
    client, login_as, fake_db, upload_env, flashes
):
    login_as("doctor")
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 404
    assert ("danger", "Document not found or you do not have permission.") in flashes()
    assert ("danger", "Could not serve document due to an unexpected error.") not in flashes()

    fake_db.on("SELECT document_id, file_path FROM doctor_documents", one={
        "document_id": 1, "file_path": "uploads/doctor_docs/missing.pdf",
    })
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/missing.pdf")
    assert resp.status_code == 404
    assert ("danger", "File not found on server.") in flashes()
    assert ("danger", "Could not serve document due to an unexpected error.") not in flashes()


def test_sm_view_document_success(client, login_as, fake_db, upload_env):
    login_as("doctor")
    (upload_env.docs / "f.pdf").write_bytes(b"DOCDATA")
    fake_db.on("SELECT document_id, file_path FROM doctor_documents", one={
        "document_id": 1, "file_path": "uploads/doctor_docs/f.pdf",
    })
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 200
    assert resp.data == b"DOCDATA"
    assert fake_db.params_for("SELECT document_id, file_path FROM doctor_documents")[0] == (
        2, "uploads/doctor_docs/f.pdf"
    )


def test_sm_view_document_file_dispatch_errors(client, login_as, fake_db, upload_env, monkeypatch, flashes):
    login_as("doctor")
    (upload_env.docs / "f.pdf").write_bytes(b"DOCDATA")
    fake_db.on("SELECT document_id, file_path FROM doctor_documents", one={
        "document_id": 1, "file_path": "uploads/doctor_docs/f.pdf",
    })

    def raise_fnf(*args, **kwargs):
        raise FileNotFoundError("missing")

    monkeypatch.setattr(sm, "send_from_directory", raise_fnf)
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 404
    assert ("danger", "The requested document file could not be found on the server.") in flashes()

    def raise_boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(sm, "send_from_directory", raise_boom)
    resp = client.get("/portal/settings/documents/view/uploads/doctor_docs/f.pdf")
    assert resp.status_code == 500
    assert ("danger", "Could not serve document due to an unexpected error.") in flashes()


# === END ===
