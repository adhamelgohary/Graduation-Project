import datetime
import re
from io import BytesIO
from types import SimpleNamespace

import mysql.connector
import pytest
from flask import get_flashed_messages
from werkzeug.security import check_password_hash

from routes.Admin_Portal import Admins_Management as admins_mod
from routes.Admin_Portal import Patient_Management as patients_mod
from routes.Admin_Portal import structure_management as structure_mod


# ---------------------------------------------------------------------------
# Fixtures and shared helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def db(fake_db, monkeypatch):
    """FakeDB whose connections expose the mysql 'in_transaction' attribute."""
    previous = fake_db.new_connection

    def new_connection():
        connection = previous()
        if connection is not None:
            connection.in_transaction = True
        return connection

    monkeypatch.setattr(fake_db, "new_connection", new_connection)
    return fake_db


def fail_connection_on_call(db, monkeypatch, call_number, *, return_none=False,
                            error_message="boom"):
    """Make the N-th get_db_connection() call return None or raise RuntimeError."""
    previous = db.new_connection
    calls = {"count": 0}

    def new_connection():
        calls["count"] += 1
        if calls["count"] == call_number:
            if return_none:
                return None
            raise RuntimeError(error_message)
        return previous()

    monkeypatch.setattr(db, "new_connection", new_connection)
    return calls


def set_connection_database(db, monkeypatch, value):
    previous = db.new_connection

    def new_connection():
        connection = previous()
        if connection is not None:
            connection.database = value
        return connection

    monkeypatch.setattr(db, "new_connection", new_connection)


def rendered(mock):
    assert mock.call_count == 1
    call = mock.call_args
    return call.args[0], call.kwargs


def upload_file(filename="logo.png", content=b"image-bytes"):
    return (BytesIO(content), filename)


def admin_row(**overrides):
    data = {
        "user_id": 5,
        "username": "other",
        "first_name": "Old",
        "last_name": "Admin",
        "email": "old@example.com",
        "phone": "123",
        "account_status": "active",
        "created_at": None,
        "updated_at": None,
        "admin_level": "regular",
    }
    data.update(overrides)
    return data


def admin_basic_info(**overrides):
    data = {
        "user_id": 7,
        "username": "newadmin",
        "first_name": "New",
        "last_name": "Admin",
    }
    data.update(overrides)
    return data


def admin_step1_data(**overrides):
    data = {
        "username": "alice",
        "email": "alice@example.com",
        "password": "password123",
        "confirm_password": "password123",
        "first_name": "Alice",
        "last_name": "Admin",
        "phone": "555",
    }
    data.update(overrides)
    return data


def admin_edit_data(**overrides):
    data = {
        "first_name": "Old",
        "last_name": "Admin",
        "email": "old@example.com",
        "phone": "123",
        "admin_level": "regular",
        "account_status": "active",
        "new_password": "",
        "confirm_password": "",
    }
    data.update(overrides)
    return data


def register_admin_enums(
    db,
    admin_levels="enum('regular','super')",
    account_statuses="enum('active','inactive','suspended','pending')",
):
    def is_enum_query(sql, params):
        return (
            "INFORMATION_SCHEMA.COLUMNS" in sql.upper()
            and params is not None
            and len(params) >= 3
        )

    db.on(
        lambda sql, params: is_enum_query(sql, params)
        and params[1] == "admins" and params[2] == "admin_level",
        rows=[(admin_levels,)],
    )
    db.on(
        lambda sql, params: is_enum_query(sql, params)
        and params[1] == "users" and params[2] == "account_status",
        rows=[(account_statuses,)],
    )


def patient_add_data(**overrides):
    data = {
        "username": "jdoe",
        "email": "jdoe@example.com",
        "password": "password123",
        "first_name": "John",
        "last_name": "Doe",
        "phone": "555",
        "date_of_birth": "2000-01-02",
        "gender": "Male",
        "blood_type": "A+",
        "height_cm": "180.5",
        "weight_kg": "75.2",
        "insurance_provider_id": "3",
        "insurance_policy_number": "P1",
        "insurance_group_number": "G1",
        "insurance_expiration": "2030-01-01",
        "marital_status": "Single",
        "occupation": "Dev",
    }
    data.update(overrides)
    return data


def patient_edit_data(**overrides):
    data = {
        "first_name": "John",
        "last_name": "Doe",
        "email": "jdoe@example.com",
        "phone": "555",
        "date_of_birth": "2000-01-02",
        "gender": "Male",
        "blood_type": "A+",
        "height_cm": "180.5",
        "weight_kg": "75.2",
        "insurance_provider_id": "3",
        "insurance_policy_number": "P1",
        "insurance_group_number": "G1",
        "insurance_expiration": "2030-01-01",
        "marital_status": "Single",
        "occupation": "Dev",
        "new_password": "",
        "confirm_password": "",
    }
    data.update(overrides)
    return data


def register_patient_enums(
    db,
    gender="enum('Male','Female')",
    blood_type="enum('A+','O-')",
    marital_status="enum('Single','Married')",
):
    db.on("SELECT DATABASE()", one={"DATABASE()": "Health_Guide"})
    definitions = {
        "gender": gender,
        "blood_type": blood_type,
        "marital_status": marital_status,
    }
    for column, definition in definitions.items():
        def matches(sql, params, _column=column):
            return (
                "INFORMATION_SCHEMA.COLUMNS" in sql.upper()
                and params is not None
                and len(params) >= 3
                and params[1] == "patients"
                and params[2] == _column
            )

        db.on(matches, one={"COLUMN_TYPE": definition})


@pytest.fixture
def upload_env(app, monkeypatch, tmp_path):
    static_root = tmp_path / "static"
    upload_dir = static_root / "uploads" / "department_images"
    monkeypatch.setattr(app, "static_folder", str(static_root))
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", str(upload_dir))
    monkeypatch.setitem(
        app.config, "ALLOWED_IMAGE_EXTENSIONS",
        {"png", "jpg", "jpeg", "gif", "webp"},
    )
    return static_root, upload_dir


def department_row(**overrides):
    data = {
        "department_id": 1,
        "name": "Cardio",
        "description": "Heart",
        "image_filename": None,
    }
    data.update(overrides)
    return data


def specialization_row(**overrides):
    data = {
        "specialization_id": 3,
        "name": "Cardio",
        "description": "Heart",
        "department_id": 1,
    }
    data.update(overrides)
    return data


ADMIN_ENDPOINTS = [
    ("get", "/admin/admins"),
    ("get", "/admin/admins/add/step1"),
    ("post", "/admin/admins/add/step1"),
    ("get", "/admin/admins/add/step2/5"),
    ("post", "/admin/admins/add/step2/5"),
    ("get", "/admin/admins/edit/5"),
    ("post", "/admin/admins/edit/5"),
    ("get", "/admin/admins/delete/5"),
    ("post", "/admin/admins/delete/5"),
]

PATIENT_ENDPOINTS = [
    ("get", "/admin/patients"),
    ("get", "/admin/patients/add"),
    ("post", "/admin/patients/add"),
    ("get", "/admin/patients/view/3"),
    ("get", "/admin/patients/edit/3"),
    ("post", "/admin/patients/edit/3"),
    ("get", "/admin/patients/delete/3"),
    ("post", "/admin/patients/delete/3"),
]

STRUCTURE_ENDPOINTS = [
    ("get", "/admin/structure/"),
    ("post", "/admin/structure/departments/add"),
    ("get", "/admin/structure/departments/1/edit"),
    ("post", "/admin/structure/departments/1/edit"),
    ("post", "/admin/structure/departments/1/delete"),
    ("post", "/admin/structure/specializations/add"),
    ("get", "/admin/structure/specializations/1/edit"),
    ("post", "/admin/structure/specializations/1/edit"),
    ("post", "/admin/structure/specializations/1/delete"),
]


@pytest.mark.parametrize(
    "method,path", ADMIN_ENDPOINTS + PATIENT_ENDPOINTS + STRUCTURE_ENDPOINTS
)
def test_assigned_routes_require_login(client, method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


# ---------------------------------------------------------------------------
# Admins_Management helpers
# ---------------------------------------------------------------------------

def test_admins_get_enum_values_parses_enum(app, db):
    db.on("COLUMN_TYPE", rows=[("enum('regular','super admin')",)])

    with app.test_request_context():
        values = admins_mod.get_enum_values("admins", "admin_level")

    assert values == ["regular", "super admin"]
    sql, params = db.queries[-1]
    assert "INFORMATION_SCHEMA.COLUMNS" in sql
    assert params == ("Health_Guide", "admins", "admin_level")
    assert db.connections[-1].closed is True


def test_admins_get_enum_values_non_enum_and_unknown_fallbacks(app, db):
    db.on("COLUMN_TYPE", rows=[("varchar(20)",)])

    with app.test_request_context():
        assert (
            admins_mod.get_enum_values("admins", "admin_level")
            == admins_mod.DEFAULT_ADMIN_LEVELS
        )
        assert (
            admins_mod.get_enum_values("users", "account_status")
            == admins_mod.DEFAULT_ACCOUNT_STATUSES
        )
        assert admins_mod.get_enum_values("other", "column") == []


def test_admins_get_enum_values_missing_definition_falls_back(app, db):
    # Unmatched query returns no rows.
    with app.test_request_context():
        assert (
            admins_mod.get_enum_values("admins", "admin_level")
            == admins_mod.DEFAULT_ADMIN_LEVELS
        )
        assert admins_mod.get_enum_values("patients", "gender") == []


def test_admins_get_enum_values_db_error_falls_back(app, db):
    db.error("COLUMN_TYPE", mysql.connector.Error("boom"))

    with app.test_request_context():
        assert (
            admins_mod.get_enum_values("admins", "admin_level")
            == admins_mod.DEFAULT_ADMIN_LEVELS
        )
        assert admins_mod.get_enum_values("patients", "gender") == []

    assert db.connections[-1].closed is True


def test_admins_get_enum_values_connection_unavailable_falls_back(app, db):
    db.available = False

    with app.test_request_context():
        assert (
            admins_mod.get_enum_values("admins", "admin_level")
            == admins_mod.DEFAULT_ADMIN_LEVELS
        )
        assert admins_mod.get_enum_values("patients", "gender") == []


def test_admins_get_enum_values_missing_database_uses_defaults(
    app, db, monkeypatch
):
    set_connection_database(db, monkeypatch, None)
    monkeypatch.setitem(app.config, "MYSQL_DB", None)

    with app.test_request_context():
        assert (
            admins_mod.get_enum_values("admins", "admin_level")
            == admins_mod.DEFAULT_ADMIN_LEVELS
        )
        assert admins_mod.get_enum_values("unknown", "column") == []

    assert db.queries == []


def test_admins_get_enum_values_uses_config_database_when_missing_on_connection(
    app, db, monkeypatch
):
    set_connection_database(db, monkeypatch, "")
    monkeypatch.setitem(app.config, "MYSQL_DB", "ConfigDB")
    db.on("COLUMN_TYPE", rows=[("enum('regular','super')",)])

    with app.test_request_context():
        values = admins_mod.get_enum_values("admins", "admin_level")

    assert values == ["regular", "super"]
    assert db.params_for("INFORMATION_SCHEMA")[0][0] == "ConfigDB"


def test_get_admin_or_404_success(app, db):
    row = admin_row()
    db.on("JOIN admins a", one=row)

    with app.app_context():
        result = admins_mod.get_admin_or_404(5)

    assert result == row
    assert db.params_for("JOIN admins a") == [(5,)]
    assert db.connections[-1].closed is True


def test_get_admin_or_404_not_found(app, db):
    db.on("JOIN admins a", rows=[])

    with app.app_context():
        assert admins_mod.get_admin_or_404(5) is None


def test_get_admin_or_404_mysql_error(app, db):
    db.error("JOIN admins a", mysql.connector.Error("boom"))

    with app.app_context():
        assert admins_mod.get_admin_or_404(5) is None

    assert db.connections[-1].closed is True


def test_get_admin_or_404_connection_problems(app, db):
    with app.app_context():
        db.available = False
        assert admins_mod.get_admin_or_404(5) is None

        db.available = True
        db.connect_error = RuntimeError("boom")
        assert admins_mod.get_admin_or_404(5) is None


def test_get_user_basic_info_success(app, db):
    row = admin_basic_info()
    db.on("SELECT user_id, username", one=row)

    with app.app_context():
        result = admins_mod.get_user_basic_info(7)

    assert result == row
    assert db.params_for("SELECT user_id, username") == [(7,)]
    assert db.connections[-1].closed is True


def test_get_user_basic_info_not_found(app, db):
    db.on("SELECT user_id, username", rows=[])

    with app.app_context():
        assert admins_mod.get_user_basic_info(7) is None


def test_get_user_basic_info_errors(app, db):
    with app.app_context():
        db.error("SELECT user_id, username", mysql.connector.Error("boom"))
        assert admins_mod.get_user_basic_info(7) is None

        db.available = False
        assert admins_mod.get_user_basic_info(7) is None

        db.available = True
        db.connect_error = RuntimeError("boom")
        assert admins_mod.get_user_basic_info(7) is None


# ---------------------------------------------------------------------------
# Admins_Management routes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("method,path", ADMIN_ENDPOINTS)
def test_admins_routes_non_admin_redirect_to_login(
    client, login_as, flashes, method, path
):
    login_as("patient")
    response = getattr(client, method)(path)

    assert response.status_code == 302
    assert response.headers["Location"] == "/login"
    assert any(
        category == "danger" and "Access denied" in message
        for category, message in flashes()
    )


def test_admins_index_success_with_search_sort_and_pagination(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    rows = [admin_row(user_id=9, email="ali@example.com")]
    db.on("SELECT COUNT", one={"total": 12})
    db.on("LIMIT %s OFFSET", rows=rows)

    response = client.get(
        "/admin/admins?page=2&q=ali&sort_by=admin_level&sort_order=desc"
    )

    assert response.status_code == 200
    assert response.data == b"RENDERED"
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/manage_admins.html"
    assert context["admins"] == rows
    assert context["page"] == 2
    assert context["total_pages"] == 2
    assert context["per_page"] == admins_mod.PER_PAGE
    assert context["total_items"] == 12
    assert context["search_term"] == "ali"
    assert context["sort_by"] == "admin_level"
    assert context["sort_order"] == "desc"
    assert context["allowed_sort_columns"] == admins_mod.ALLOWED_SORT_COLUMNS

    like = "%ali%"
    assert db.params_for("SELECT COUNT") == [(like,) * 5]
    assert db.params_for("LIMIT %s OFFSET")[0] == (like,) * 5 + (10, 10)
    assert "ORDER BY a.admin_level desc" in db.executed("LIMIT %s OFFSET")[0]


def test_admins_index_invalid_sort_and_empty_result_defaults(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    db.on("SELECT COUNT", rows=[])
    db.on("LIMIT %s OFFSET", rows=[])

    response = client.get(
        "/admin/admins?sort_by=password&sort_order=sideways"
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/manage_admins.html"
    assert context["admins"] == []
    assert context["total_pages"] == 0
    assert context["total_items"] == 0
    assert context["search_term"] == ""
    assert context["sort_by"] == "last_name"
    assert context["sort_order"] == "asc"
    assert db.params_for("LIMIT %s OFFSET")[0] == (10, 0)
    assert "ORDER BY u.last_name asc" in db.executed("LIMIT %s OFFSET")[0]
    assert "LIKE" not in db.executed("SELECT COUNT")[0].upper()


def test_admins_index_connection_failure_renders_empty_with_flash(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.get("/admin/admins?q=bob")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/manage_admins.html"
    assert context["admins"] == []
    assert context["total_pages"] == 0
    assert context["total_items"] == 0
    assert context["search_term"] == "bob"
    assert (
        "danger",
        "Error connecting to the database to fetch admins.",
    ) in flashes()


def test_admins_index_mysql_error_flashes_and_renders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.error("SELECT COUNT", mysql.connector.Error(errno=1205, msg="lock"))

    response = client.get("/admin/admins")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/manage_admins.html"
    assert context["admins"] == []
    assert (
        "danger",
        "Database error fetching admins: 1205: lock",
    ) in flashes()


def test_admins_index_general_error_flashes_and_renders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.get("/admin/admins")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/manage_admins.html"
    assert context["admins"] == []
    assert ("danger", "Error fetching admins: boom") in flashes()


def test_add_admin_step1_form_get(client, login_as, render_template_mock):
    login_as("admin")

    response = client.get("/admin/admins/add/step1")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert context["form_data"] == {}


def test_add_admin_step1_missing_fields_renders_form_without_db(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    data = admin_step1_data(last_name="")

    response = client.post("/admin/admins/add/step1", data=data)

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert context["form_data"]["username"] == "alice"
    assert context["form_data"]["password"] == ""
    assert context["form_data"]["confirm_password"] == ""
    assert db.queries == []
    assert (
        "danger",
        "Missing required fields (Username, Email, Password, Confirm Password, First Name, Last Name).",
    ) in flashes()


def test_add_admin_step1_password_mismatch_renders_form_without_db(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    data = admin_step1_data(confirm_password="different")

    response = client.post("/admin/admins/add/step1", data=data)

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert context["form_data"]["password"] == ""
    assert context["form_data"]["confirm_password"] == ""
    assert db.queries == []
    assert ("danger", "Passwords do not match.") in flashes()


def test_add_admin_step1_success_hashes_password_and_redirects(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.on("INSERT INTO users", lastrowid=42)

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data(phone="")
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/admins/add/step2/42"
    )
    assert (
        "info",
        "Step 1 complete: User account created with default admin settings and 'pending' status. Now confirm admin level.",
    ) in flashes()
    assert db.params_for("SELECT user_id FROM users WHERE email") == [
        ("alice@example.com", "alice")
    ]
    insert_params = db.params_for("INSERT INTO users")[0]
    assert insert_params[:2] == ("alice", "alice@example.com")
    assert check_password_hash(insert_params[2], "password123")
    assert insert_params[2] != "password123"
    assert insert_params[3:6] == ("Alice", "Admin", None)
    assert insert_params[6] == "pending"
    sql = db.executed("INSERT INTO users")[0]
    assert "'admin'" in sql and "account_status" in sql
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.closed is True


def test_add_admin_step1_existing_user_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s",
          one={"user_id": 9})

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert ("danger", "Email or Username already exists.") in flashes()
    assert not db.executed("INSERT INTO users")
    assert db.connections[-1].commits == 0


def test_add_admin_step1_missing_lastrowid_rolls_back(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.on("INSERT INTO users", lastrowid=0)

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert (
        "danger",
        "Error: Could not retrieve user ID after creation.",
    ) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0
    assert connection.closed is True


@pytest.mark.parametrize(
    "error,expected_message",
    [
        (
            mysql.connector.Error(errno=1062, msg="dup"),
            "Database error: Username or Email likely already exists.",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "Database error creating user: 1205: lock",
        ),
    ],
)
def test_add_admin_step1_mysql_error_rolls_back_and_rerenders(
    client, login_as, db, render_template_mock, flashes, error, expected_message
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.error("INSERT INTO users", error)

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert ("danger", expected_message) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_add_admin_step1_select_error_is_handled(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.error(
        "SELECT user_id FROM users WHERE email = %s OR username = %s",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert (
        "danger",
        "Database error creating user: 1205: lock",
    ) in flashes()
    assert db.connections[-1].rollbacks == 1


def test_add_admin_step1_connection_failure_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert (
        "danger",
        "Error connecting to the database. Could not create user.",
    ) in flashes()
    assert db.queries == []


def test_add_admin_step1_general_error_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.post(
        "/admin/admins/add/step1", data=admin_step1_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step1.html"
    assert ("danger", "Error creating user: boom") in flashes()


def test_add_admin_step2_form_get_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    user_info = admin_basic_info()
    db.on("SELECT user_id, username", one=user_info)
    register_admin_enums(db)
    db.on("SELECT admin_level FROM admins WHERE user_id = %s",
          one={"admin_level": "regular"})

    response = client.get("/admin/admins/add/step2/7")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step2.html"
    assert context["user"] == user_info
    assert context["admin_levels"] == ["regular", "super"]
    assert context["current_level"] == "regular"
    assert db.params_for("SELECT admin_level FROM admins") == [(7,)]


def test_add_admin_step2_form_get_user_not_found(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", rows=[])

    response = client.get("/admin/admins/add/step2/7")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Admin user not found or invalid ID. Ensure user was created as an admin type.",
    ) in flashes()
    assert not db.executed("INFORMATION_SCHEMA")
    assert not db.executed("SELECT admin_level FROM admins")


def test_add_admin_step2_form_get_missing_admin_record(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    user_info = admin_basic_info()
    db.on("SELECT user_id, username", one=user_info)
    register_admin_enums(db)
    db.on("SELECT admin_level FROM admins WHERE user_id = %s", rows=[])

    response = client.get("/admin/admins/add/step2/7")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step2.html"
    assert context["user"] == user_info
    assert context["current_level"] is None


def test_add_admin_step2_form_get_mysql_error_still_renders(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.error(
        "SELECT admin_level FROM admins WHERE user_id = %s",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.get("/admin/admins/add/step2/7")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step2.html"
    assert context["current_level"] is None


@pytest.mark.parametrize("return_none", [True, False])
def test_add_admin_step2_form_get_current_level_connection_failure(
    client, login_as, db, render_template_mock, monkeypatch, return_none
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    fail_connection_on_call(db, monkeypatch, 3, return_none=return_none)

    response = client.get("/admin/admins/add/step2/7")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step2.html"
    assert context["current_level"] is None


@pytest.mark.parametrize("data,selected", [({}, None), ({"admin_level": "hacker"}, "hacker")])
def test_add_admin_step2_post_invalid_level_rerenders(
    client, login_as, db, render_template_mock, flashes, data, selected
):
    login_as("admin")
    user_info = admin_basic_info()
    db.on("SELECT user_id, username", one=user_info)
    register_admin_enums(db)
    payload = dict(data)
    payload["current_level_hidden"] = "regular"

    response = client.post("/admin/admins/add/step2/7", data=payload)

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/add_admin_step2.html"
    assert context["user"] == user_info
    assert context["admin_levels"] == ["regular", "super"]
    assert context["selected_level"] == selected
    assert context["current_level"] == "regular"
    assert (
        "danger",
        "Invalid or missing admin level selected.",
    ) in flashes()
    assert not db.executed("SELECT user_id FROM admins")


def test_add_admin_step2_post_user_not_found(client, login_as, db, flashes):
    login_as("admin")
    register_admin_enums(db)
    db.on("SELECT user_id, username", rows=[])

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Admin user not found. Cannot set admin level.",
    ) in flashes()
    assert not db.executed("SELECT user_id FROM admins")


def test_add_admin_step2_post_updates_existing_admin(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.on("SELECT user_id FROM admins WHERE user_id = %s", one={"user_id": 7})

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "success",
        "Admin created/updated successfully with the specified level.",
    ) in flashes()
    assert db.params_for("UPDATE admins SET admin_level") == [("super", 7)]
    assert not db.executed("INSERT INTO admins")
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.closed is True


def test_add_admin_step2_post_creates_missing_admin_record(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.on("SELECT user_id FROM admins WHERE user_id = %s", rows=[])
    db.on("INSERT INTO admins", lastrowid=1)

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "success",
        "Admin created/updated successfully with the specified level.",
    ) in flashes()
    assert db.params_for("INSERT INTO admins") == [(7, "super")]
    assert not db.executed("UPDATE admins SET")
    assert db.connections[-1].commits == 1


def test_add_admin_step2_post_same_level_unchanged_reports_info(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.on("SELECT user_id FROM admins WHERE user_id = %s", one={"user_id": 7})
    db.on("UPDATE admins SET admin_level", rowcount=0)
    db.on("SELECT admin_level FROM admins WHERE user_id = %s",
          rows=[("super",)])

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "info",
        "Admin level was already 'super'. No changes applied.",
    ) in flashes()
    assert db.connections[-1].commits == 1


def test_add_admin_step2_post_zero_rows_different_level_reports_error(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.on("SELECT user_id FROM admins WHERE user_id = %s", one={"user_id": 7})
    db.on("UPDATE admins SET admin_level", rowcount=0)
    db.on("SELECT admin_level FROM admins WHERE user_id = %s",
          rows=[("regular",)])

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "ERROR: Admin setup failed. Could not update admin-specific record. Please check logs.",
    ) in flashes()


def test_add_admin_step2_post_failed_create_reports_error(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.on("SELECT user_id FROM admins WHERE user_id = %s", rows=[])
    db.on("INSERT INTO admins", rowcount=0, lastrowid=0)

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "ERROR: Admin setup failed. Could not create/update admin-specific record. Trigger may have failed and manual insert also failed.",
    ) in flashes()


def test_add_admin_step2_post_mysql_error_rolls_back(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    db.on("SELECT user_id FROM admins WHERE user_id = %s", one={"user_id": 7})
    db.error(
        "UPDATE admins SET admin_level",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/admins/add/step2/7"
    )
    assert (
        "danger",
        "Database error setting admin level: 1205: lock",
    ) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


@pytest.mark.parametrize("return_none", [True, False])
def test_add_admin_step2_post_connection_failure(
    client, login_as, db, flashes, monkeypatch, return_none
):
    login_as("admin")
    db.on("SELECT user_id, username", one=admin_basic_info())
    register_admin_enums(db)
    fail_connection_on_call(db, monkeypatch, 3, return_none=return_none)

    response = client.post(
        "/admin/admins/add/step2/7", data={"admin_level": "super"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/admins/add/step2/7"
    )
    expected = (
        "Error connecting to the database. Could not set admin level."
        if return_none
        else "Error setting admin level: boom"
    )
    assert ("danger", expected) in flashes()


def test_edit_admin_form_get_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    admin = admin_row()
    db.on("JOIN admins a", one=admin)
    register_admin_enums(db)

    response = client.get("/admin/admins/edit/5")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/edit_admin.html"
    assert context["admin"] == admin
    assert context["admin_levels"] == ["regular", "super"]
    assert context["account_statuses"] == [
        "active", "inactive", "suspended", "pending"
    ]


def test_edit_admin_form_get_not_found(client, login_as, db, flashes):
    login_as("admin")
    db.on("JOIN admins a", rows=[])

    response = client.get("/admin/admins/edit/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Admin not found or user is not an admin type.",
    ) in flashes()
    assert not db.executed("INFORMATION_SCHEMA")


def test_edit_admin_form_get_db_error_treated_as_not_found(
    client, login_as, db, flashes
):
    login_as("admin")
    db.error("JOIN admins a", mysql.connector.Error("boom"))

    response = client.get("/admin/admins/edit/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Admin not found or user is not an admin type.",
    ) in flashes()


def test_edit_admin_form_get_uses_default_enums_when_fetch_fails(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())

    response = client.get("/admin/admins/edit/5")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/edit_admin.html"
    assert context["admin_levels"] == admins_mod.DEFAULT_ADMIN_LEVELS
    assert context["account_statuses"] == admins_mod.DEFAULT_ACCOUNT_STATUSES


def test_edit_admin_post_not_found(client, login_as, db, flashes):
    login_as("admin")
    db.on("JOIN admins a", rows=[])

    response = client.post(
        "/admin/admins/edit/5", data=admin_edit_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Cannot edit admin: Admin not found or user is not an admin type.",
    ) in flashes()


@pytest.mark.parametrize(
    "overrides,category,expected_message",
    [
        (
            {"last_name": ""},
            "danger",
            "Missing required fields (First Name, Last Name, Email, Admin Level, Account Status).",
        ),
        (
            {"admin_level": "hacker"},
            "danger",
            "Invalid admin level selected: hacker",
        ),
        (
            {"account_status": "zombie"},
            "danger",
            "Invalid account status selected: zombie",
        ),
        (
            {"new_password": "newpass123", "confirm_password": ""},
            "warning",
            "Both New Password and Confirm Password are required to change/reset the password.",
        ),
        (
            {"new_password": "newpass123", "confirm_password": "newpass124"},
            "danger",
            "New passwords do not match.",
        ),
    ],
)
def test_edit_admin_post_validation_errors_rerender(
    client, login_as, db, render_template_mock, flashes,
    overrides, category, expected_message
):
    login_as("admin")
    setup = admin_row()
    db.on("JOIN admins a", one=setup)
    register_admin_enums(db)
    data = admin_edit_data(**overrides)

    response = client.post("/admin/admins/edit/5", data=data)

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/edit_admin.html"
    assert context["admin"]["last_name"] == data["last_name"]
    assert context["admin"]["admin_level"] == data["admin_level"]
    assert context["admin_levels"] == ["regular", "super"]
    assert context["account_statuses"] == [
        "active", "inactive", "suspended", "pending"
    ]
    assert (category, expected_message) in flashes()
    assert len(db.connections) == 3
    assert not db.executed("UPDATE users SET")
    assert not db.executed("UPDATE admins SET")


def test_edit_admin_post_email_conflict_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)
    db.on(
        "SELECT user_id FROM users WHERE email = %s AND user_id != %s",
        one={"user_id": 9},
    )

    response = client.post(
        "/admin/admins/edit/5",
        data=admin_edit_data(email="taken@example.com"),
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/edit_admin.html"
    assert context["admin"]["email"] == "taken@example.com"
    assert (
        "danger",
        "Email address already in use by another user.",
    ) in flashes()
    assert not db.executed("UPDATE users SET")
    assert db.connections[-1].commits == 0


def test_edit_admin_post_updates_all_fields_and_password(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)
    db.on("UPDATE users SET", rowcount=1)
    db.on("UPDATE admins SET", rowcount=1)

    response = client.post(
        "/admin/admins/edit/5",
        data=admin_edit_data(
            first_name="New",
            last_name="Name",
            email="new@example.com",
            phone="",
            admin_level="super",
            account_status="suspended",
            new_password="newpass123",
            confirm_password="newpass123",
        ),
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "success",
        "Admin updated successfully (Password Changed) (Status set to suspended)",
    ) in flashes()
    user_params = db.params_for("UPDATE users SET")[0]
    assert user_params[:5] == (
        "New", "Name", "new@example.com", None, "suspended"
    )
    assert check_password_hash(user_params[5], "newpass123")
    assert user_params[6] == 5
    user_sql = db.executed("UPDATE users SET")[0]
    assert "updated_at = NOW()" in user_sql
    assert "user_type = 'admin'" in user_sql
    assert db.params_for("UPDATE admins SET") == [("super", 5)]
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.closed is True


def test_edit_admin_post_no_changes_reports_info(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)

    response = client.post(
        "/admin/admins/edit/5", data=admin_edit_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert ("info", "No changes detected for the admin.") in flashes()
    assert not db.executed("UPDATE users SET")
    assert not db.executed("UPDATE admins SET")
    assert db.params_for("SELECT user_id FROM users WHERE email") == [
        ("old@example.com", 5)
    ]
    assert db.connections[-1].commits == 0


def test_edit_admin_post_only_admin_level_change(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)
    db.on("UPDATE admins SET", rowcount=1)

    response = client.post(
        "/admin/admins/edit/5", data=admin_edit_data(admin_level="super")
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert ("success", "Admin updated successfully") in flashes()
    assert not db.executed("UPDATE users SET")
    assert db.params_for("UPDATE admins SET") == [("super", 5)]
    assert db.connections[-1].commits == 1


@pytest.mark.parametrize(
    "error,expected_message",
    [
        (
            mysql.connector.Error(errno=1062, msg="dup"),
            "Database error: Could not update admin, possibly due to duplicate email. 1062: dup",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "Database error updating admin: 1205: lock",
        ),
    ],
)
def test_edit_admin_post_mysql_error_rerenders_and_rolls_back(
    client, login_as, db, render_template_mock, flashes,
    error, expected_message
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)
    db.error("UPDATE users SET", error)

    response = client.post(
        "/admin/admins/edit/5",
        data=admin_edit_data(first_name="Changed"),
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/edit_admin.html"
    assert context["admin"]["first_name"] == "Changed"
    assert ("danger", expected_message) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_edit_admin_post_connection_failure_redirects_to_form(
    client, login_as, db, flashes, monkeypatch
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)
    fail_connection_on_call(db, monkeypatch, 4, return_none=True)

    response = client.post(
        "/admin/admins/edit/5",
        data=admin_edit_data(first_name="Changed"),
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins/edit/5")
    assert (
        "danger",
        "Error connecting to the database. Could not update admin.",
    ) in flashes()


@pytest.mark.parametrize(
    "error_message,renders_template",
    [("boom", True), ("connection lost", True)],
)
def test_edit_admin_post_general_error_behavior(
    client, login_as, db, render_template_mock, flashes, monkeypatch,
    error_message, renders_template
):
    login_as("admin")
    db.on("JOIN admins a", one=admin_row())
    register_admin_enums(db)
    fail_connection_on_call(
        db, monkeypatch, 4, error_message=error_message
    )
    render_template_mock.reset_mock()

    response = client.post(
        "/admin/admins/edit/5",
        data=admin_edit_data(first_name="Changed"),
    )

    expected_flash = f"An unexpected error occurred updating admin: {error_message}"
    if renders_template:
        assert response.status_code == 200
        template, context = rendered(render_template_mock)
        assert template == "Admin_Portal/Admins/edit_admin.html"
        assert context["admin"]["first_name"] == "Changed"
    else:
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/admin/admins")
        assert render_template_mock.call_count == 0
    assert ("danger", expected_flash) in flashes()


def test_delete_admin_form_invalid_current_user_id(
    client, login_as, db, flashes
):
    login_as("admin", user_id="abc")

    response = client.get("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Error identifying current user. Cannot proceed with deletion check.",
    ) in flashes()
    assert db.queries == []


def test_delete_admin_form_self_deletion_blocked(
    client, login_as, db, flashes
):
    login_as("admin")

    response = client.get("/admin/admins/delete/1")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "You cannot delete your own admin account.",
    ) in flashes()
    assert not db.executed("JOIN admins a")


def test_delete_admin_form_admin_not_found(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("JOIN admins a", rows=[])

    response = client.get("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Admin not found or user is not an admin type.",
    ) in flashes()


def test_delete_admin_form_success(client, login_as, db, render_template_mock):
    login_as("admin")
    admin = admin_row()
    db.on("JOIN admins a", one=admin)

    response = client.get("/admin/admins/delete/5")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Admins/delete_confirmation.html"
    assert context["admin"] == admin


def test_delete_admin_post_invalid_current_user_id(
    client, login_as, db, flashes
):
    login_as("admin", user_id="abc")

    response = client.post("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Error identifying current user for delete confirmation.",
    ) in flashes()
    assert db.queries == []


def test_delete_admin_post_self_deletion_blocked(
    client, login_as, db, flashes
):
    login_as("admin")

    response = client.post("/admin/admins/delete/1")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "You cannot delete your own admin account. This action is prohibited.",
    ) in flashes()
    assert not db.executed("DELETE FROM users")


def test_delete_admin_post_success(client, login_as, db, flashes):
    login_as("admin")
    db.on(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'admin'",
        rowcount=1,
    )

    response = client.post("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert ("success", "Admin deleted successfully.") in flashes()
    assert db.params_for("DELETE FROM users") == [(5,)]
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.closed is True


def test_delete_admin_post_zero_rows_warns_but_commits(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'admin'",
        rowcount=0,
    )

    response = client.post("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "warning",
        "Admin user record not found, was not an admin type, or already deleted.",
    ) in flashes()
    assert db.connections[-1].commits == 1


@pytest.mark.parametrize(
    "error,expected_message",
    [
        (
            mysql.connector.Error(errno=1451, msg="fk"),
            "Database error: Could not delete admin. There might be related data (e.g., audit logs, assigned tasks) that needs to be removed or reassigned first. (Error: fk)",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "Database error deleting admin: lock",
        ),
    ],
)
def test_delete_admin_post_mysql_error_rolls_back(
    client, login_as, db, flashes, error, expected_message
):
    login_as("admin")
    db.error("DELETE FROM users WHERE user_id", error)

    response = client.post("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert ("danger", expected_message) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_delete_admin_post_connection_unavailable(
    client, login_as, db, flashes
):
    login_as("admin")
    db.available = False

    response = client.post("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert (
        "danger",
        "Error connecting to the database. Could not delete admin.",
    ) in flashes()
    assert db.queries == []


def test_delete_admin_post_general_error(client, login_as, db, flashes):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.post("/admin/admins/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/admins")
    assert ("danger", "Error deleting admin: boom") in flashes()


# ---------------------------------------------------------------------------
# Patient_Management helpers
# ---------------------------------------------------------------------------

def test_get_patient_base_info_success(app, db):
    row = {"user_id": 5, "username": "jdoe", "first_name": "John"}
    db.on("FROM users u", one=row)

    with app.test_request_context():
        result = patients_mod.get_patient_base_info(5)

    assert result == row
    assert db.params_for("FROM users u") == [(5,)]
    assert db.connections[-1].closed is True


def test_get_patient_base_info_not_found_and_mysql_error(app, db):
    with app.test_request_context():
        db.on("FROM users u", rows=[])
        assert patients_mod.get_patient_base_info(5) is None

    with app.test_request_context():
        db.error("FROM users u", mysql.connector.Error("boom"))
        assert patients_mod.get_patient_base_info(5) is None
        messages = get_flashed_messages(with_categories=True)
        assert ("danger", "Database error fetching patient info.") in messages


def test_get_patient_base_info_connection_and_general_errors(app, db):
    with app.test_request_context():
        db.available = False
        assert patients_mod.get_patient_base_info(5) is None
        messages = get_flashed_messages(with_categories=True)
        assert ("danger", "Database connection error.") in messages

    with app.test_request_context():
        db.available = True
        db.connect_error = RuntimeError("boom")
        assert patients_mod.get_patient_base_info(5) is None
        messages = get_flashed_messages(with_categories=True)
        assert (
            "danger",
            "An error occurred fetching patient info.",
        ) in messages


def test_patient_get_enum_values_parses_enum(app, db):
    register_patient_enums(db, gender="ENUM('Male','Female','Other')")
    connection = db.new_connection()
    cursor = connection.cursor(dictionary=True)

    with app.test_request_context():
        values = patients_mod.get_enum_values(cursor, "patients", "gender")

    assert values == ["Male", "Female", "Other"]
    assert db.params_for("INFORMATION_SCHEMA")[0] == (
        "Health_Guide", "patients", "gender"
    )


def test_patient_get_enum_values_edges(app, db):
    register_patient_enums(db, gender="varchar(10)")
    connection = db.new_connection()
    cursor = connection.cursor(dictionary=True)
    with app.test_request_context():
        assert patients_mod.get_enum_values(cursor, "patients", "gender") == []

    db.on("SELECT DATABASE()", one={"OTHER": "x"})
    connection = db.new_connection()
    cursor = connection.cursor(dictionary=True)
    with app.test_request_context():
        assert patients_mod.get_enum_values(cursor, "patients", "gender") == []

    db.on("SELECT DATABASE()", one={"DATABASE()": "Health_Guide"})
    db.on("INFORMATION_SCHEMA", one={"OTHER": 1})
    connection = db.new_connection()
    cursor = connection.cursor(dictionary=True)
    with app.test_request_context():
        assert patients_mod.get_enum_values(cursor, "patients", "gender") == []


def test_patient_get_enum_values_errors(app, db):
    cursor_stub = SimpleNamespace(
        execute=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    with app.test_request_context():
        assert patients_mod.get_enum_values(
            cursor_stub, "patients", "gender"
        ) == []

        db.error("SELECT DATABASE()", mysql.connector.Error("boom"))
        connection = db.new_connection()
        cursor = connection.cursor(dictionary=True)
        assert patients_mod.get_enum_values(
            cursor, "patients", "gender"
        ) == []

        db.on("SELECT DATABASE()", one={"DATABASE()": "Health_Guide"})
        db.error("INFORMATION_SCHEMA", mysql.connector.Error("boom"))
        connection = db.new_connection()
        cursor = connection.cursor(dictionary=True)
        assert patients_mod.get_enum_values(
            cursor, "patients", "gender"
        ) == []


def test_get_current_user_id_variants(app, monkeypatch):
    with app.test_request_context():
        monkeypatch.setattr(
            patients_mod, "current_user", SimpleNamespace(id=7)
        )
        assert patients_mod.get_current_user_id() == 7

        monkeypatch.setattr(
            patients_mod, "current_user", SimpleNamespace(id="8")
        )
        assert patients_mod.get_current_user_id() == 8

        monkeypatch.setattr(
            patients_mod, "current_user", SimpleNamespace(user_id="9")
        )
        assert patients_mod.get_current_user_id() == 9

        monkeypatch.setattr(
            patients_mod, "current_user",
            SimpleNamespace(id=None, user_id=10),
        )
        assert patients_mod.get_current_user_id() is None

        monkeypatch.setattr(patients_mod, "current_user", SimpleNamespace())
        assert patients_mod.get_current_user_id() is None

        monkeypatch.setattr(
            patients_mod, "current_user", SimpleNamespace(id="not-int")
        )
        assert patients_mod.get_current_user_id() is None


# ---------------------------------------------------------------------------
# Patient_Management routes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("method,path", PATIENT_ENDPOINTS)
def test_patient_routes_non_admin_denied(
    client, login_as, flashes, method, path
):
    login_as("doctor")

    response = getattr(client, method)(path)

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert ("danger", "Access denied") in flashes()


def test_patient_index_success_with_search_sort_and_pagination(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    rows = [
        {
            "user_id": 3,
            "first_name": "Ali",
            "last_name": "Doe",
            "insurance_provider_name": "Aetna",
        }
    ]
    db.on("SELECT COUNT", one={"total": 16})
    db.on("LIMIT %s OFFSET", rows=rows)

    response = client.get(
        "/admin/patients?page=2&q=ali"
        "&sort_by=insurance_provider_name&sort_order=desc"
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/manage_patients.html"
    assert context["patients"] == rows
    assert context["page"] == 2
    assert context["total_pages"] == 2
    assert context["per_page"] == patients_mod.PER_PAGE_PATIENTS
    assert context["total_items"] == 16
    assert context["search_term"] == "ali"
    assert context["sort_by"] == "insurance_provider_name"
    assert context["sort_order"] == "desc"
    like = "%ali%"
    assert db.params_for("SELECT COUNT") == [(like,) * 6]
    assert db.params_for("LIMIT %s OFFSET")[0] == (like,) * 6 + (15, 15)
    sql = db.executed("LIMIT %s OFFSET")[0]
    assert "ORDER BY ip.provider_name desc, u.last_name ASC, u.first_name ASC" in sql


def test_patient_index_invalid_sort_and_empty_result_defaults(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    db.on("SELECT COUNT", rows=[])
    db.on("LIMIT %s OFFSET", rows=[])

    response = client.get(
        "/admin/patients?sort_by=not-a-column&sort_order=sideways"
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/manage_patients.html"
    assert context["patients"] == []
    assert context["total_pages"] == 0
    assert context["total_items"] == 0
    assert context["sort_by"] == "last_name"
    assert context["sort_order"] == "asc"
    assert db.params_for("LIMIT %s OFFSET")[0] == (15, 0)
    assert "ORDER BY u.last_name asc" in db.executed("LIMIT %s OFFSET")[0]


def test_patient_index_connection_failure_early_render(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.get(
        "/admin/patients?page=2&q=bob&sort_by=email&sort_order=desc"
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/manage_patients.html"
    assert context["patients"] == []
    assert context["page"] == 2
    assert context["total_pages"] == 0
    assert context["total_items"] == 0
    assert context["search_term"] == "bob"
    assert context["sort_by"] == "email"
    assert context["sort_order"] == "desc"
    assert context["per_page"] == patients_mod.PER_PAGE_PATIENTS
    assert ("danger", "Database connection error.") in flashes()


def test_patient_index_mysql_error_flashes_and_renders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.error("SELECT COUNT", mysql.connector.Error(errno=1205, msg="lock"))

    response = client.get("/admin/patients?page=2")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/manage_patients.html"
    assert context["patients"] == []
    assert context["page"] == 2
    assert context["total_pages"] == 0
    assert context["total_items"] == 0
    assert (
        "danger",
        "Database error fetching patients: lock",
    ) in flashes()


def test_patient_index_general_error_flashes_and_renders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.get("/admin/patients")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/manage_patients.html"
    assert context["patients"] == []
    assert (
        "danger",
        "An unexpected error occurred: boom",
    ) in flashes()


def test_add_patient_form_get_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    providers = [{"id": 1, "provider_name": "Aetna"}]
    db.on("FROM insurance_providers", rows=providers)
    register_patient_enums(db)

    response = client.get("/admin/patients/add")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == providers
    assert context["gender_options"] == ["Male", "Female"]
    assert context["blood_types"] == ["A+", "O-"]
    assert context["marital_statuses"] == ["Single", "Married"]
    assert context["form_data"] == {}


def test_add_patient_form_get_connection_failure(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.get("/admin/patients/add")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == []
    assert context["gender_options"] == []
    assert context["blood_types"] == []
    assert context["marital_statuses"] == []
    assert "form_data" not in context
    assert ("danger", "Database connection error.") in flashes()


def test_add_patient_form_get_mysql_error(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.error(
        "FROM insurance_providers",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.get("/admin/patients/add")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == []
    assert context["form_data"] == {}
    assert (
        "danger",
        "Database error loading form data: lock",
    ) in flashes()


def test_add_patient_form_get_general_error(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.get("/admin/patients/add")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == []
    assert (
        "danger",
        "An unexpected error occurred: boom",
    ) in flashes()


@pytest.mark.parametrize(
    "overrides,expected_messages",
    [
        (
            {"username": "", "gender": ""},
            [
                "Missing required fields (Username, Email, Password, Name, DOB, Gender).",
                "Gender is required.",
            ],
        ),
        ({"password": "short"}, ["Password must be at least 8 characters."]),
        (
            {"height_cm": "tall"},
            ["Invalid number format for height, weight, or insurance ID."],
        ),
    ],
)
def test_add_patient_validation_errors_rerender_form(
    client, login_as, db, render_template_mock, flashes,
    overrides, expected_messages
):
    login_as("admin")
    providers = [{"id": 1, "provider_name": "Aetna"}]
    db.on("FROM insurance_providers", rows=providers)
    register_patient_enums(db)
    data = patient_add_data(**overrides)

    response = client.post("/admin/patients/add", data=data)

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == providers
    assert context["gender_options"] == ["Male", "Female"]
    assert context["form_data"]["username"] == data["username"]
    for message in expected_messages:
        assert ("danger", message) in flashes()
    assert not db.executed("INSERT INTO users")


def test_add_patient_validation_error_form_reload_failure_still_renders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.post(
        "/admin/patients/add", data=patient_add_data(username="")
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == []
    assert context["form_data"]["username"] == ""
    assert (
        "danger",
        "Missing required fields (Username, Email, Password, Name, DOB, Gender).",
    ) in flashes()
    assert db.queries == []


def test_add_patient_missing_current_admin_id_aborts(
    client, login_as, db, flashes
):
    login_as("admin", user_id="abc")

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/add")
    assert (
        "danger",
        "Could not identify performing admin. Action aborted.",
    ) in flashes()
    assert db.queries == []


def test_add_patient_duplicate_email_or_username_rolls_back(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on(
        "SELECT user_id FROM users WHERE email = %s OR username = %s",
        one={"user_id": 9},
    )

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/add")
    assert ("danger", "Email or Username already exists.") in flashes()
    assert not db.executed("INSERT INTO users")
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0
    assert connection.autocommit is True
    assert connection.closed is True


def test_add_patient_success_creates_user_patient_and_audit(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.on("INSERT INTO users", lastrowid=77)
    db.on("UPDATE patients", rowcount=1)

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/patients/view/77"
    )
    assert (
        "success",
        "Patient 'John Doe' added successfully with User ID: 77",
    ) in flashes()
    assert db.params_for("SELECT user_id FROM users WHERE email") == [
        ("jdoe@example.com", "jdoe")
    ]
    insert_params = db.params_for("INSERT INTO users")[0]
    assert insert_params[0] == "jdoe"
    assert insert_params[1] == "jdoe@example.com"
    assert check_password_hash(insert_params[2], "password123")
    assert insert_params[3:6] == ("John", "Doe", "555")
    assert isinstance(insert_params[6], datetime.datetime)
    assert insert_params[6] == insert_params[7]
    insert_sql = db.executed("INSERT INTO users")[0]
    assert "'patient'" in insert_sql and "'active'" in insert_sql

    patient_params = db.params_for("UPDATE patients")[0]
    assert patient_params[:11] == (
        "2000-01-02", "Male", "A+", 180.5, 75.2, 3, "P1", "G1",
        "2030-01-01", "Single", "Dev",
    )
    assert isinstance(patient_params[11], datetime.datetime)
    assert patient_params[12] == 77
    assert not db.executed("INSERT INTO patients")
    assert db.params_for("INSERT INTO audit_log") == [(77, 1, 77)]
    assert "patient_created" in db.executed("INSERT INTO audit_log")[0]
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.autocommit is True
    assert connection.closed is True


def test_add_patient_falls_back_to_inserting_patient_row(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.on("INSERT INTO users", lastrowid=88)
    db.on("UPDATE patients", rowcount=0)
    db.on("INSERT INTO patients", rowcount=1)

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/patients/view/88"
    )
    assert (
        "success",
        "Patient 'John Doe' added successfully with User ID: 88",
    ) in flashes()
    assert db.executed("UPDATE patients")
    assert db.executed("INSERT INTO patients")
    insert_params = db.params_for("INSERT INTO patients")[0]
    assert insert_params[0] == 88
    assert insert_params[1:12] == (
        "2000-01-02", "Male", "A+", 180.5, 75.2, 3, "P1", "G1",
        "2030-01-01", "Single", "Dev",
    )
    assert isinstance(insert_params[12], datetime.datetime)
    assert insert_params[12] == insert_params[13]
    assert db.connections[-1].commits == 1


def test_add_patient_missing_lastrowid_rolls_back_and_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.on("INSERT INTO users", lastrowid=0)

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["form_data"]["username"] == "jdoe"
    assert (
        "danger",
        "An unexpected error occurred: Failed to create user record (user_id not returned).",
    ) in flashes()
    assert not db.executed("UPDATE patients")
    assert not db.executed("INSERT INTO audit_log")
    main_connection = db.connections[0]
    assert main_connection.rollbacks == 1
    assert main_connection.commits == 0
    assert main_connection.autocommit is True


def test_add_patient_failed_patient_fallback_rolls_back(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.on("INSERT INTO users", lastrowid=88)
    db.on("UPDATE patients", rowcount=0)
    db.on("INSERT INTO patients", rowcount=0)

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert (
        "danger",
        "An unexpected error occurred: Failed to create or update patient record for user_id 88 after user creation.",
    ) in flashes()
    assert not db.executed("INSERT INTO audit_log")
    main_connection = db.connections[0]
    assert main_connection.rollbacks == 1
    assert main_connection.commits == 0


def test_add_patient_mysql_error_rolls_back_and_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.on("SELECT user_id FROM users WHERE email = %s OR username = %s", rows=[])
    db.error("INSERT INTO users", mysql.connector.Error(errno=1062, msg="dup"))

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert (
        "danger",
        "Database error adding patient: dup",
    ) in flashes()
    assert not db.executed("UPDATE patients")
    main_connection = db.connections[0]
    assert main_connection.rollbacks == 1
    assert main_connection.commits == 0


def test_add_patient_connection_unavailable_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == []
    assert (
        "danger",
        "Database error adding patient: Database connection failed.",
    ) in flashes()
    assert db.queries == []


def test_add_patient_general_error_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.post(
        "/admin/patients/add", data=patient_add_data()
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/add_patient.html"
    assert context["insurance_providers"] == []
    assert (
        "danger",
        "An unexpected error occurred: boom",
    ) in flashes()
    assert db.queries == []


def test_view_patient_success_converts_appointment_times(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    patient = {"user_id": 5, "first_name": "John"}
    allergies = [{"allergy_name": "Peanut"}]
    diagnoses = [{"diagnosis_id": 1}]
    raw_appointments = [
        {
            "appointment_id": 1,
            "start_time": datetime.timedelta(hours=9, minutes=30),
            "end_time": datetime.timedelta(hours=10, minutes=15),
        },
        {
            "appointment_id": 2,
            "start_time": "11:00",
            "end_time": None,
        },
    ]
    db.on("ip.provider_name AS insurance_provider_name", one=patient)
    db.on("FROM patient_allergies pa", rows=allergies)
    db.on("FROM diagnoses d", rows=diagnoses)
    db.on("FROM appointments app", rows=raw_appointments)

    response = client.get("/admin/patients/view/5")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/view_patient.html"
    assert context["patient"] == patient
    assert context["allergies"] == allergies
    assert context["diagnoses"] == diagnoses
    upcoming = context["upcoming_appointments"]
    assert upcoming[0]["start_time"] == datetime.time(9, 30)
    assert upcoming[0]["end_time"] == datetime.time(10, 15)
    assert upcoming[1]["start_time"] == "11:00"
    assert upcoming[1]["end_time"] is None
    for query_name in (
        "ip.provider_name AS insurance_provider_name",
        "FROM patient_allergies pa",
        "FROM diagnoses d",
        "FROM appointments app",
    ):
        assert db.params_for(query_name)[0] == (5,)


def test_view_patient_not_found(client, login_as, db, flashes):
    login_as("admin")
    db.on("ip.provider_name AS insurance_provider_name", rows=[])

    response = client.get("/admin/patients/view/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert ("danger", "Patient not found") in flashes()
    assert not db.executed("FROM patient_allergies")


def test_view_patient_connection_failure(client, login_as, db, flashes):
    login_as("admin")
    db.available = False

    response = client.get("/admin/patients/view/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert ("danger", "Database connection error.") in flashes()


def test_view_patient_mysql_error(client, login_as, db, flashes):
    login_as("admin")
    db.on("ip.provider_name AS insurance_provider_name", one={"user_id": 5})
    db.error(
        "FROM patient_allergies pa",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.get("/admin/patients/view/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "danger",
        "Database error fetching patient details: lock",
    ) in flashes()


def test_view_patient_general_error(client, login_as, db, flashes):
    login_as("admin")
    db.connect_error = RuntimeError("boom")

    response = client.get("/admin/patients/view/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "danger",
        "An unexpected error occurred: boom",
    ) in flashes()


def test_edit_patient_form_get_success_formats_dates(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    patient = {
        "user_id": 5,
        "first_name": "John",
        "date_of_birth": datetime.date(2000, 1, 2),
        "insurance_expiration": datetime.date(2030, 5, 6),
    }
    providers = [{"id": 1, "provider_name": "Aetna"}]
    db.on("SELECT u.*, p.* FROM users u JOIN patients p", one=patient)
    db.on("FROM insurance_providers", rows=providers)
    register_patient_enums(db)

    response = client.get("/admin/patients/edit/5")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/edit_patient.html"
    assert context["patient"]["dob_formatted"] == "2000-01-02"
    assert context["patient"]["insurance_exp_formatted"] == "2030-05-06"
    assert context["insurance_providers"] == providers
    assert context["gender_options"] == ["Male", "Female"]
    assert context["blood_types"] == ["A+", "O-"]
    assert context["marital_statuses"] == ["Single", "Married"]


def test_edit_patient_form_get_non_date_values_format_as_blank(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    patient = {
        "user_id": 5,
        "date_of_birth": "2000-01-02",
        "insurance_expiration": None,
    }
    db.on("SELECT u.*, p.* FROM users u JOIN patients p", one=patient)
    db.on("FROM insurance_providers", rows=[])
    register_patient_enums(db)

    response = client.get("/admin/patients/edit/5")

    assert response.status_code == 200
    _, context = rendered(render_template_mock)
    assert context["patient"]["dob_formatted"] == ""
    assert context["patient"]["insurance_exp_formatted"] == ""


def test_edit_patient_form_get_not_found(client, login_as, db, flashes):
    login_as("admin")
    db.on("SELECT u.*, p.* FROM users u JOIN patients p", rows=[])

    response = client.get("/admin/patients/edit/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert ("danger", "Patient not found") in flashes()
    assert not db.executed("FROM insurance_providers")


def test_edit_patient_form_get_failures(client, login_as, db, flashes):
    login_as("admin")
    db.available = False
    response = client.get("/admin/patients/edit/5")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert ("danger", "Database connection error.") in flashes()

    db.available = True
    db.error(
        "SELECT u.*, p.* FROM users u JOIN patients p",
        mysql.connector.Error(errno=1205, msg="lock"),
    )
    response = client.get("/admin/patients/edit/5")
    assert response.status_code == 302
    assert (
        "danger",
        "Database error loading edit form: lock",
    ) in flashes()

    db.connect_error = RuntimeError("boom")
    response = client.get("/admin/patients/edit/5")
    assert response.status_code == 302
    assert (
        "danger",
        "An unexpected error occurred: boom",
    ) in flashes()


@pytest.mark.parametrize(
    "overrides,expected_messages",
    [
        (
            {"first_name": "", "gender": "", "date_of_birth": ""},
            [
                "Missing required fields (First Name, Last Name, Email, DOB, Gender).",
                "Gender is required.",
            ],
        ),
        (
            {"height_cm": "tall"},
            ["Invalid number format for height, weight, or insurance ID."],
        ),
        (
            {"new_password": "newpass123", "confirm_password": ""},
            ["Confirm Password is required if New Password is provided."],
        ),
        (
            {"new_password": "", "confirm_password": "newpass123"},
            ["New Password is required if Confirm Password is provided."],
        ),
        (
            {"new_password": "newpass123", "confirm_password": "otherpass123"},
            ["New passwords do not match."],
        ),
        (
            {"new_password": "short", "confirm_password": "short"},
            ["New password must be at least 8 characters long."],
        ),
    ],
)
def test_edit_patient_validation_errors_redirect_back(
    client, login_as, db, flashes, overrides, expected_messages
):
    login_as("admin")

    response = client.post(
        "/admin/patients/edit/5", data=patient_edit_data(**overrides)
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/edit/5")
    for message in expected_messages:
        assert ("danger", message) in flashes()
    assert db.queries == []


def test_edit_patient_missing_current_admin_id_aborts(
    client, login_as, db, flashes
):
    login_as("admin", user_id="abc")

    response = client.post(
        "/admin/patients/edit/5", data=patient_edit_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/edit/5")
    assert (
        "danger",
        "Could not identify performing admin. Action aborted.",
    ) in flashes()
    assert db.queries == []


def test_edit_patient_email_conflict_rolls_back(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on(
        "SELECT user_id FROM users WHERE email = %s AND user_id != %s",
        one={"user_id": 9},
    )

    response = client.post(
        "/admin/patients/edit/5",
        data=patient_edit_data(email="taken@example.com"),
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/edit/5")
    assert (
        "danger",
        "Email address already in use by another user.",
    ) in flashes()
    assert not db.executed("UPDATE users SET")
    connection = db.connections[0]
    assert connection.rollbacks == 1
    assert connection.commits == 0
    assert connection.autocommit is True


def test_edit_patient_success_without_password(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("UPDATE users SET", rowcount=1)
    db.on("UPDATE patients SET", rowcount=1)

    response = client.post(
        "/admin/patients/edit/5",
        data=patient_edit_data(phone=""),
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/view/5")
    assert ("success", "Patient updated successfully") in flashes()
    assert db.params_for("SELECT user_id FROM users WHERE email") == [
        ("jdoe@example.com", 5)
    ]
    user_params = db.params_for("UPDATE users SET")[0]
    assert user_params[:3] == ("John", "Doe", "jdoe@example.com")
    assert user_params[3] is None
    assert isinstance(user_params[4], datetime.datetime)
    assert user_params[5] == 5
    assert "password = %s" not in db.executed("UPDATE users SET")[0]
    patient_params = db.params_for("UPDATE patients SET")[0]
    assert patient_params[:11] == (
        "2000-01-02", "Male", "A+", 180.5, 75.2, 3, "P1", "G1",
        "2030-01-01", "Single", "Dev",
    )
    assert isinstance(patient_params[11], datetime.datetime)
    assert patient_params[12] == 5
    assert db.params_for("INSERT INTO audit_log") == [(5, 1, 5)]
    assert "patient_updated" in db.executed("INSERT INTO audit_log")[0]
    connection = db.connections[0]
    assert connection.commits == 1
    assert connection.autocommit is True
    assert connection.closed is True


def test_edit_patient_success_with_password_and_zero_patient_rowcount(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("UPDATE users SET", rowcount=1)
    db.on("UPDATE patients SET", rowcount=0)

    response = client.post(
        "/admin/patients/edit/5",
        data=patient_edit_data(
            new_password="newpass123", confirm_password="newpass123"
        ),
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/view/5")
    assert (
        "success",
        "Patient updated successfully (Password Changed)",
    ) in flashes()
    user_sql = db.executed("UPDATE users SET")[0]
    assert "password = %s" in user_sql
    user_params = db.params_for("UPDATE users SET")[0]
    assert check_password_hash(user_params[5], "newpass123")
    assert user_params[6] == 5
    assert db.params_for("INSERT INTO audit_log") == [(5, 1, 5)]
    assert db.connections[0].commits == 1


def test_edit_patient_mysql_error_rolls_back(
    client, login_as, db, flashes
):
    login_as("admin")
    db.error("UPDATE users SET", mysql.connector.Error(errno=1062, msg="dup"))

    response = client.post(
        "/admin/patients/edit/5", data=patient_edit_data()
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/edit/5")
    assert (
        "danger",
        "Database error updating patient: dup",
    ) in flashes()
    connection = db.connections[0]
    assert connection.rollbacks == 1
    assert connection.commits == 0
    assert not db.executed("INSERT INTO audit_log")


def test_edit_patient_connection_and_general_errors(
    client, login_as, db, flashes
):
    login_as("admin")
    db.available = False
    response = client.post(
        "/admin/patients/edit/5", data=patient_edit_data()
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/edit/5")
    assert (
        "danger",
        "Database error updating patient: Database connection failed.",
    ) in flashes()

    db.available = True
    db.connect_error = RuntimeError("boom")
    response = client.post(
        "/admin/patients/edit/5", data=patient_edit_data()
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients/edit/5")
    assert (
        "danger",
        "An unexpected error occurred: boom",
    ) in flashes()


def test_delete_patient_form_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    patient = {"user_id": 5, "username": "jdoe"}
    db.on("FROM users u", one=patient)

    response = client.get("/admin/patients/delete/5")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/Patients/delete_confirmation.html"
    assert context["patient"] == patient
    assert db.params_for("FROM users u") == [(5,)]


def test_delete_patient_form_not_found(client, login_as, db, flashes):
    login_as("admin")
    db.on("FROM users u", rows=[])

    response = client.get("/admin/patients/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert ("danger", "Patient not found") in flashes()


def test_delete_patient_form_connection_failure_double_flashes(
    client, login_as, db, flashes
):
    login_as("admin")
    db.available = False

    response = client.get("/admin/patients/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    messages = flashes()
    assert messages == [("danger", "Database connection error.")]


def test_delete_patient_missing_current_admin_id_aborts(
    client, login_as, db, flashes
):
    login_as("admin", user_id="abc")

    response = client.post("/admin/patients/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "danger",
        "Could not identify performing admin. Action aborted.",
    ) in flashes()
    assert db.queries == []


def test_delete_patient_success_logs_audit_and_commits(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("FROM users u", one={"username": "jdoe"})
    db.on(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'patient'",
        rowcount=1,
    )

    response = client.post("/admin/patients/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "success",
        "Patient and associated records deleted successfully.",
    ) in flashes()
    assert db.params_for("DELETE FROM users") == [(5,)]
    detail = (
        "Admin deleted patient account 'jdoe' (ID: 5) and associated data."
    )
    assert db.params_for("INSERT INTO audit_log") == [(5, detail, 1, 5)]
    assert "patient_deleted" in db.executed("INSERT INTO audit_log")[0]
    main_connection = db.connections[0]
    assert main_connection.commits == 1
    assert main_connection.autocommit is True
    assert main_connection.closed is True


def test_delete_patient_missing_prefetch_logs_unknown(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("FROM users u", rows=[])
    db.on(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'patient'",
        rowcount=1,
    )

    response = client.post("/admin/patients/delete/5")

    assert response.status_code == 302
    detail = (
        "Admin deleted patient account 'Unknown' (ID: 5) and associated data."
    )
    assert db.params_for("INSERT INTO audit_log") == [(5, detail, 1, 5)]


def test_delete_patient_zero_rows_rolls_back_and_warns(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("FROM users u", one={"username": "jdoe"})
    db.on(
        "DELETE FROM users WHERE user_id = %s AND user_type = 'patient'",
        rowcount=0,
    )

    response = client.post("/admin/patients/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "warning",
        "Patient not found or already deleted.",
    ) in flashes()
    assert not db.executed("INSERT INTO audit_log")
    main_connection = db.connections[0]
    assert main_connection.rollbacks == 1
    assert main_connection.commits == 0


def test_delete_patient_mysql_error_rolls_back(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("FROM users u", one={"username": "jdoe"})
    db.error(
        "DELETE FROM users WHERE user_id",
        mysql.connector.Error(errno=1451, msg="fk"),
    )

    response = client.post("/admin/patients/delete/5")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "danger",
        "Database error deleting patient: fk",
    ) in flashes()
    main_connection = db.connections[0]
    assert main_connection.rollbacks == 1
    assert main_connection.commits == 0
    assert not db.executed("INSERT INTO audit_log")


def test_delete_patient_connection_and_general_errors(
    client, login_as, db, flashes
):
    login_as("admin")
    db.available = False
    response = client.post("/admin/patients/delete/5")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "danger",
        "Database error deleting patient: Database connection failed.",
    ) in flashes()
    assert db.queries == []

    db.available = True
    db.connect_error = RuntimeError("boom")
    response = client.post("/admin/patients/delete/5")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/patients")
    assert (
        "danger",
        "An error occurred deleting patient: boom",
    ) in flashes()


# ---------------------------------------------------------------------------
# structure_management helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "filename,extensions,expected",
    [
        ("photo.png", {"png", "jpg"}, True),
        ("PHOTO.PNG", {"png"}, True),
        ("archive.tar.gz", {"gz"}, True),
        ("photo.txt", {"png", "jpg"}, False),
        ("noext", {"png"}, False),
        ("", {"png"}, False),
        (".hidden", {"png"}, False),
        ("photo", {""}, False),
    ],
)
def test_allowed_file(filename, extensions, expected):
    assert structure_mod.allowed_file(filename, extensions) is expected


def test_generate_unique_filesystem_name_sanitizes_and_keeps_extension():
    first = structure_mod.generate_unique_filesystem_name("My Photo.JPG")
    second = structure_mod.generate_unique_filesystem_name("My Photo.JPG")

    assert re.fullmatch(r"[0-9a-f]{32}_My_Photo\.JPG", first)
    assert re.fullmatch(r"[0-9a-f]{32}_My_Photo\.JPG", second)
    assert first != second


def test_generate_unique_filesystem_name_truncates_and_handles_empty_base():
    long_name = structure_mod.generate_unique_filesystem_name(
        "a" * 150 + ".png"
    )
    assert re.fullmatch(
        r"[0-9a-f]{32}_" + "a" * 100 + r"\.png", long_name
    )

    empty_name = structure_mod.generate_unique_filesystem_name("...")
    assert re.fullmatch(r"[0-9a-f]{32}_image", empty_name)


def test_delete_existing_image_file_falsy_paths(app, tmp_path, monkeypatch):
    with app.test_request_context():
        assert structure_mod.delete_existing_image_file("") is False
        assert structure_mod.delete_existing_image_file(None) is False

    monkeypatch.setattr(app, "static_folder", None)
    with app.test_request_context():
        assert structure_mod.delete_existing_image_file("uploads/a.png") is False


def test_delete_existing_image_file_existing_and_missing(
    app, tmp_path, monkeypatch
):
    static_root = tmp_path / "static"
    target = static_root / "uploads" / "dept" / "a.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"data")
    monkeypatch.setattr(app, "static_folder", str(static_root))

    with app.test_request_context():
        assert (
            structure_mod.delete_existing_image_file("uploads/dept/missing.png")
            is False
        )
        assert (
            structure_mod.delete_existing_image_file("uploads/dept/a.png")
            is True
        )
    assert target.exists() is False


def test_delete_existing_image_file_directory_and_os_error(
    app, tmp_path, monkeypatch
):
    static_root = tmp_path / "static"
    directory = static_root / "uploads" / "dept"
    directory.mkdir(parents=True)
    target = directory / "a.png"
    target.write_bytes(b"data")
    monkeypatch.setattr(app, "static_folder", str(static_root))

    with app.test_request_context():
        assert structure_mod.delete_existing_image_file("uploads/dept") is False

        def boom(path):
            raise OSError("denied")

        monkeypatch.setattr(structure_mod.os, "remove", boom)
        assert (
            structure_mod.delete_existing_image_file("uploads/dept/a.png")
            is False
        )

    assert directory.is_dir()
    assert target.exists() is True


def test_get_all_departments_success(app, db):
    rows = [
        {
            "department_id": 1,
            "name": "Cardio",
            "description": "Heart",
            "image_filename": "uploads/dept/a.png",
        },
        {
            "department_id": 2,
            "name": "Neuro",
            "description": None,
            "image_filename": None,
        },
    ]
    db.on("FROM departments ORDER BY name ASC", rows=rows)

    with app.test_request_context():
        result = structure_mod.get_all_departments()

    assert result[0]["image_url"] == "/static/uploads/dept/a.png"
    assert (
        result[1]["image_url"]
        == "/static/Admin_Portal/images/dept_placeholder.png"
    )
    assert db.connections[-1].closed is True


def test_get_all_departments_mysql_error(app, db):
    db.error(
        "FROM departments ORDER BY name ASC",
        mysql.connector.Error("boom"),
    )

    with app.test_request_context():
        result = structure_mod.get_all_departments()
        messages = get_flashed_messages(with_categories=True)

    assert result == []
    assert (
        "danger",
        "Error retrieving departments from database.",
    ) in messages
    assert db.connections[-1].closed is True


def test_get_all_specializations_with_dept_name_success(app, db):
    rows = [{"specialization_id": 1, "name": "Cardio", "department_name": "Heart"}]
    db.on("FROM specializations s", rows=rows)

    with app.test_request_context():
        result = structure_mod.get_all_specializations_with_dept_name()

    assert result == rows
    query = db.executed("FROM specializations s")[0]
    assert "LEFT JOIN departments d" in query
    assert "ORDER BY d.name ASC, s.name ASC" in query
    assert db.connections[-1].closed is True


def test_get_all_specializations_with_dept_name_mysql_error(app, db):
    db.error("FROM specializations s", mysql.connector.Error("boom"))

    with app.test_request_context():
        result = structure_mod.get_all_specializations_with_dept_name()
        messages = get_flashed_messages(with_categories=True)

    assert result == []
    assert (
        "danger",
        "Error retrieving specializations from database.",
    ) in messages


def test_get_department_success_and_not_found(app, db):
    row = department_row(image_filename="uploads/dept/a.png")
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)

    with app.test_request_context():
        result = structure_mod.get_department(1)
        assert result["image_url"] == "/static/uploads/dept/a.png"
        assert db.params_for("SELECT * FROM departments") == [(1,)]

        placeholder_row = department_row(image_filename=None)
        db.on(
            "SELECT * FROM departments WHERE department_id = %s",
            one=placeholder_row,
        )
        result = structure_mod.get_department(2)
        assert (
            result["image_url"]
            == "/static/Admin_Portal/images/dept_placeholder.png"
        )

        db.on("SELECT * FROM departments WHERE department_id = %s", rows=[])
        assert structure_mod.get_department(99) is None


def test_get_department_mysql_error(app, db):
    db.error(
        "SELECT * FROM departments WHERE department_id = %s",
        mysql.connector.Error("boom"),
    )

    with app.test_request_context():
        result = structure_mod.get_department(4)
        messages = get_flashed_messages(with_categories=True)

    assert result is None
    assert ("danger", "Error retrieving department 4.") in messages


def test_get_specialization_success_not_found_and_error(app, db):
    row = specialization_row()
    db.on("SELECT * FROM specializations WHERE specialization_id = %s", one=row)

    with app.test_request_context():
        assert structure_mod.get_specialization(3) == row
        assert db.params_for("SELECT * FROM specializations") == [(3,)]

        db.on("SELECT * FROM specializations WHERE specialization_id = %s", rows=[])
        assert structure_mod.get_specialization(99) is None

        db.error(
            "SELECT * FROM specializations WHERE specialization_id = %s",
            mysql.connector.Error("boom"),
        )
        assert structure_mod.get_specialization(4) is None
        messages = get_flashed_messages(with_categories=True)
        assert ("danger", "Error retrieving specialization 4.") in messages


# ---------------------------------------------------------------------------
# structure_management routes
# ---------------------------------------------------------------------------

def test_structure_denies_non_admin_view(
    client, login_as, db, render_template_mock, flashes
):
    login_as("doctor")
    db.on("FROM departments ORDER BY name ASC", rows=[])
    db.on("FROM specializations s", rows=[])

    response = client.get("/admin/structure/")

    assert response.status_code == 302
    assert response.headers["Location"] == "/login"
    assert ("danger", "Access denied.") in flashes()
    assert db.queries == []
    assert not render_template_mock.called


@pytest.mark.parametrize("method,path", STRUCTURE_ENDPOINTS)
def test_structure_denies_non_admin_on_all_routes(
    client, login_as, db, flashes, method, path
):
    login_as("doctor")

    response = getattr(client, method)(path)

    assert response.status_code == 302
    assert response.headers["Location"] == "/login"
    assert ("danger", "Access denied.") in flashes()
    assert db.queries == []


def test_manage_structure_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    departments = [
        {
            "department_id": 1,
            "name": "Cardio",
            "description": "Heart",
            "image_filename": "uploads/dept/a.png",
        }
    ]
    specializations = [specialization_row()]
    db.on("FROM departments ORDER BY name ASC", rows=departments)
    db.on("FROM specializations s", rows=specializations)

    response = client.get("/admin/structure/")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/manage_structure.html"
    assert context["departments"][0]["image_url"] == "/static/uploads/dept/a.png"
    assert context["specializations"] == specializations


def test_manage_structure_department_fetch_error_renders_flash(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.error(
        "FROM departments ORDER BY name ASC",
        mysql.connector.Error("boom"),
    )
    specializations = [specialization_row()]
    db.on("FROM specializations s", rows=specializations)

    response = client.get("/admin/structure/")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/manage_structure.html"
    assert context["departments"] == []
    assert context["specializations"] == specializations
    assert (
        "danger",
        "Error retrieving departments from database.",
    ) in flashes()


def test_manage_structure_connection_unavailable_renders_with_flashes(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    db.available = False

    response = client.get("/admin/structure/")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/manage_structure.html"
    assert context["departments"] == []
    assert context["specializations"] == []
    assert ("danger", "Error retrieving departments from database.") in flashes()
    assert ("danger", "Error retrieving specializations from database.") in flashes()


def test_add_department_missing_name_redirects_without_db(
    client, login_as, db, flashes
):
    login_as("admin")

    response = client.post(
        "/admin/structure/departments/add",
        data={"department_name": "   ", "department_description": "desc"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert ("danger", "Department name is required.") in flashes()
    assert db.queries == []


def test_add_department_success_without_image(
    client, login_as, db, flashes
):
    login_as("admin")

    response = client.post(
        "/admin/structure/departments/add",
        data={"department_name": "Cardio", "department_description": "   "},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert ("success", "Department 'Cardio' added successfully.") in flashes()
    assert db.params_for("INSERT INTO departments") == [("Cardio", None, None)]
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.autocommit is True
    assert connection.closed is True


def test_add_department_success_with_upload(
    client, login_as, db, upload_env, flashes
):
    login_as("admin")
    static_root, upload_dir = upload_env
    db.on("INSERT INTO departments", lastrowid=5)

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_description": "Heart",
            "department_image": upload_file("Logo.PNG", b"pngdata"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert ("success", "Department 'Cardio' added successfully.") in flashes()
    params = db.params_for("INSERT INTO departments")[0]
    assert params[:2] == ("Cardio", "Heart")
    db_path = params[2]
    assert db_path.startswith("uploads/department_images/")
    assert db_path.endswith("_Logo.PNG")
    saved_file = static_root / db_path
    assert saved_file.exists()
    assert saved_file.read_bytes() == b"pngdata"
    assert upload_dir.is_dir()
    assert db.connections[-1].commits == 1


def test_add_department_upload_folder_not_configured(
    client, login_as, db, upload_env, flashes, monkeypatch, app
):
    login_as("admin")
    _, upload_dir = upload_env
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", None)

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert (
        "danger",
        "Server configuration error: Department upload folder not set.",
    ) in flashes()
    assert db.queries == []
    assert upload_dir.exists() is False


def test_add_department_invalid_image_extension(
    client, login_as, db, upload_env, flashes, monkeypatch, app
):
    login_as("admin")
    _, upload_dir = upload_env
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", {"png"})

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("evil.txt"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert (
        "danger",
        "Invalid image file type. Allowed types: png",
    ) in flashes()
    assert db.queries == []
    assert upload_dir.exists() is False


def test_add_department_upload_save_error(
    client, login_as, db, upload_env, flashes, monkeypatch
):
    login_as("admin")
    _, upload_dir = upload_env

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(structure_mod.os, "makedirs", boom)

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert (
        "danger",
        "Error saving uploaded image: disk full",
    ) in flashes()
    assert db.queries == []
    assert upload_dir.exists() is False


def test_add_department_relative_path_failure(
    client, login_as, db, upload_env, flashes, monkeypatch, app, tmp_path
):
    login_as("admin")
    outside = tmp_path / "outside_uploads"
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", str(outside))

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png", b"data"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert (
        "danger",
        "Error saving uploaded image: Could not determine relative path for database storage.",
    ) in flashes()
    assert db.queries == []
    assert list(outside.glob("*"))  # saved file remains in upload folder


def test_add_department_db_duplicate_cleans_up_uploaded_file(
    client, login_as, db, upload_env, flashes
):
    login_as("admin")
    _, upload_dir = upload_env
    db.error(
        "INSERT INTO departments",
        mysql.connector.Error(errno=1062, msg="dupe"),
    )

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png", b"data"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert (
        "danger",
        "Error: Department name 'Cardio' already exists.",
    ) in flashes()
    assert list(upload_dir.glob("*")) == []
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_add_department_other_mysql_error(
    client, login_as, db, flashes
):
    login_as("admin")
    db.error(
        "INSERT INTO departments",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.post(
        "/admin/structure/departments/add",
        data={"department_name": "Cardio"},
    )

    assert response.status_code == 302
    assert (
        "danger",
        "Database error adding department: lock",
    ) in flashes()
    assert db.connections[-1].rollbacks == 1


def test_add_department_unexpected_error_cleans_up_uploaded_file(
    client, login_as, db, upload_env, flashes
):
    login_as("admin")
    _, upload_dir = upload_env
    db.connect_error = RuntimeError("boom")

    response = client.post(
        "/admin/structure/departments/add",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png", b"data"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert (
        "danger",
        "An unexpected error occurred while adding the department.",
    ) in flashes()
    assert list(upload_dir.glob("*")) == []
    assert db.queries == []


def test_edit_department_get_not_found(client, login_as, db, flashes):
    login_as("admin")
    db.on("SELECT * FROM departments WHERE department_id = %s", rows=[])

    response = client.get("/admin/structure/departments/1/edit")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert ("warning", "Department not found.") in flashes()


def test_edit_department_get_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    row = department_row(image_filename="uploads/dept/a.png")
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)

    response = client.get("/admin/structure/departments/1/edit")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert context["department"]["image_url"] == "/static/uploads/dept/a.png"
    assert db.params_for("SELECT * FROM departments") == [(1,)]


def test_edit_department_post_empty_name_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    row = department_row()
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={"department_name": "   ", "department_description": "Desc"},
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert context["department"]["name"] == "Cardio"
    assert (
        "danger",
        "Department name cannot be empty.",
    ) in flashes()
    assert not db.executed("UPDATE departments")


def test_edit_department_post_success_without_image_changes(
    client, login_as, db, flashes
):
    login_as("admin")
    row = department_row(image_filename="uploads/dept/existing.png")
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.on("UPDATE departments", rowcount=1)

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": " New ",
            "department_description": "   ",
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert ("success", "Department 'New' updated successfully.") in flashes()
    assert db.params_for("UPDATE departments")[0] == (
        "New", None, "uploads/dept/existing.png", 1
    )
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.autocommit is True


def test_edit_department_post_delete_image_flag_removes_old_file(
    client, login_as, db, upload_env, flashes
):
    login_as("admin")
    static_root, _ = upload_env
    old_file = static_root / "uploads" / "dept" / "existing.png"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"old")
    row = department_row(image_filename="uploads/dept/existing.png")
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.on("UPDATE departments", rowcount=1)

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_description": "Heart",
            "delete_image": "1",
        },
    )

    assert response.status_code == 302
    assert ("success", "Department 'Cardio' updated successfully.") in flashes()
    assert db.params_for("UPDATE departments")[0] == (
        "Cardio", "Heart", None, 1
    )
    assert old_file.exists() is False
    assert db.connections[-1].commits == 1


def test_edit_department_post_new_image_replaces_old_file(
    client, login_as, db, upload_env, flashes
):
    login_as("admin")
    static_root, _ = upload_env
    old_file = static_root / "uploads" / "dept" / "old.png"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"old")
    row = department_row(image_filename="uploads/dept/old.png")
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.on("UPDATE departments", rowcount=1)

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_description": "Heart",
            "department_image": upload_file("new.png", b"new"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert ("success", "Department 'Cardio' updated successfully.") in flashes()
    params = db.params_for("UPDATE departments")[0]
    assert params[0:2] == ("Cardio", "Heart")
    new_db_path = params[2]
    assert new_db_path.startswith("uploads/department_images/")
    assert new_db_path.endswith("_new.png")
    assert new_db_path != "uploads/dept/old.png"
    new_file = static_root / new_db_path
    assert new_file.exists() and new_file.read_bytes() == b"new"
    assert old_file.exists() is False
    assert params[3] == 1
    assert db.connections[-1].commits == 1


def test_edit_department_post_upload_folder_not_configured(
    client, login_as, db, upload_env, render_template_mock, flashes,
    monkeypatch, app
):
    login_as("admin")
    row = department_row()
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", None)

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert context["department"]["name"] == "Cardio"
    assert (
        "danger",
        "Server configuration error: Department upload folder not set.",
    ) in flashes()
    assert not db.executed("UPDATE departments")


def test_edit_department_post_invalid_image_type(
    client, login_as, db, upload_env, render_template_mock, flashes,
    monkeypatch, app
):
    login_as("admin")
    row = department_row()
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", {"png"})

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("bad.txt"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert (
        "danger",
        "Invalid new image file type. Allowed types: png",
    ) in flashes()
    assert not db.executed("UPDATE departments")


def test_edit_department_post_image_save_error(
    client, login_as, db, upload_env, render_template_mock, flashes, monkeypatch
):
    login_as("admin")
    row = department_row()
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(structure_mod.os, "makedirs", boom)

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert (
        "danger",
        "Error saving uploaded image: disk full",
    ) in flashes()
    assert not db.executed("UPDATE departments")


def test_edit_department_post_new_image_relative_path_failure(
    client, login_as, db, upload_env, render_template_mock, flashes,
    monkeypatch, app, tmp_path
):
    login_as("admin")
    row = department_row()
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    monkeypatch.setitem(
        app.config, "UPLOAD_FOLDER_DEPARTMENTS", str(tmp_path / "outside")
    )

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_image": upload_file("logo.png", b"data"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert (
        "danger",
        "Error saving uploaded image: Could not determine relative path for new image.",
    ) in flashes()
    assert not db.executed("UPDATE departments")


def test_edit_department_post_db_duplicate_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    row = department_row()
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.error(
        "UPDATE departments",
        mysql.connector.Error(errno=1062, msg="dupe"),
    )

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={"department_name": "Dup", "department_description": "d"},
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert context["department"]["name"] == "Cardio"
    assert (
        "danger",
        "Error: Department name 'Dup' already exists.",
    ) in flashes()
    update_connection = db.connections[1]
    assert update_connection.rollbacks == 1
    assert update_connection.commits == 0


def test_edit_department_post_db_error_cleans_up_new_upload(
    client, login_as, db, upload_env, render_template_mock, flashes
):
    login_as("admin")
    _, upload_dir = upload_env
    row = department_row(image_filename=None)
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.error(
        "UPDATE departments",
        mysql.connector.Error(errno=1205, msg="lock"),
    )

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_description": "Heart",
            "department_image": upload_file("logo.png", b"data"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert (
        "danger",
        "Database error updating department: lock",
    ) in flashes()
    assert list(upload_dir.glob("*")) == []
    update_connection = db.connections[1]
    assert update_connection.rollbacks == 1
    assert update_connection.commits == 0


def test_edit_department_post_unexpected_error_cleans_up_new_upload(
    client, login_as, db, upload_env, render_template_mock, flashes
):
    login_as("admin")
    _, upload_dir = upload_env
    row = department_row(image_filename=None)
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.error("UPDATE departments", RuntimeError("boom"))

    response = client.post(
        "/admin/structure/departments/1/edit",
        data={
            "department_name": "Cardio",
            "department_description": "Heart",
            "department_image": upload_file("logo.png", b"data"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    template, _ = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_department.html"
    assert (
        "danger",
        "An unexpected error occurred while updating.",
    ) in flashes()
    assert list(upload_dir.glob("*")) == []
    update_connection = db.connections[1]
    assert update_connection.rollbacks == 1
    assert update_connection.commits == 0


def test_delete_department_success_removes_image_file(
    client, login_as, db, upload_env, flashes
):
    login_as("admin")
    static_root, _ = upload_env
    old_file = static_root / "uploads" / "dept" / "a.png"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    row = department_row(image_filename="uploads/dept/a.png")
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.on("DELETE FROM departments", rowcount=1)

    response = client.post("/admin/structure/departments/1/delete")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert (
        "success",
        "Department deleted successfully. Associated specializations' department links are set to NULL.",
    ) in flashes()
    assert db.params_for("DELETE FROM departments") == [(1,)]
    assert old_file.exists() is False
    delete_connection = db.connections[1]
    assert delete_connection.commits == 1
    assert delete_connection.autocommit is True


def test_delete_department_zero_rows_rolls_back(
    client, login_as, db, flashes
):
    login_as("admin")
    row = department_row(image_filename=None)
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.on("DELETE FROM departments", rowcount=0)

    response = client.post("/admin/structure/departments/1/delete")

    assert response.status_code == 302
    assert (
        "warning",
        "Department not found or already deleted.",
    ) in flashes()
    delete_connection = db.connections[1]
    assert delete_connection.rollbacks == 1
    assert delete_connection.commits == 0


@pytest.mark.parametrize(
    "error,expected_message",
    [
        (
            mysql.connector.Error(errno=1451, msg="fk"),
            "Cannot delete department. It might be referenced by other records (e.g., specializations if FK was restrictive, or doctors if directly linked).",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "Database error deleting department: lock",
        ),
        (
            RuntimeError("boom"),
            "An unexpected error occurred during deletion.",
        ),
    ],
)
def test_delete_department_errors_roll_back(
    client, login_as, db, flashes, error, expected_message
):
    login_as("admin")
    row = department_row(image_filename=None)
    db.on("SELECT * FROM departments WHERE department_id = %s", one=row)
    db.error("DELETE FROM departments", error)

    response = client.post("/admin/structure/departments/1/delete")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert ("danger", expected_message) in flashes()
    delete_connection = db.connections[1]
    assert delete_connection.rollbacks == 1
    assert delete_connection.commits == 0


def test_add_specialization_missing_name(client, login_as, db, flashes):
    login_as("admin")

    response = client.post(
        "/admin/structure/specializations/add",
        data={"specialization_name": "  "},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert ("danger", "Specialization name is required.") in flashes()
    assert db.queries == []


def test_add_specialization_invalid_department_id(
    client, login_as, db, flashes
):
    login_as("admin")

    response = client.post(
        "/admin/structure/specializations/add",
        data={"specialization_name": "Cardio", "department_id": "abc"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert (
        "danger",
        "Invalid Department selected for specialization.",
    ) in flashes()
    assert db.queries == []


@pytest.mark.parametrize("department_id,expected_department", [("2", 2), ("", None)])
def test_add_specialization_success(
    client, login_as, db, flashes, department_id, expected_department
):
    login_as("admin")
    data = {
        "specialization_name": "Cardio",
        "specialization_description": "  Heart  ",
    }
    if department_id:
        data["department_id"] = department_id

    response = client.post("/admin/structure/specializations/add", data=data)

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert (
        "success",
        "Specialization 'Cardio' added successfully.",
    ) in flashes()
    assert db.params_for("INSERT INTO specializations") == [
        ("Cardio", "Heart", expected_department)
    ]
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.autocommit is True
    assert connection.closed is True


@pytest.mark.parametrize(
    "error,department_id,expected_message",
    [
        (
            mysql.connector.Error(errno=1062, msg="dupe"),
            "2",
            "Error: Specialization name 'Cardio' already exists.",
        ),
        (
            mysql.connector.Error(errno=1452, msg="fk"),
            "2",
            "Error: Invalid Department selected for specialization.",
        ),
        (
            mysql.connector.Error(errno=1452, msg="fk"),
            "",
            "Database error adding specialization: fk",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "2",
            "Database error adding specialization: lock",
        ),
    ],
)
def test_add_specialization_mysql_errors(
    client, login_as, db, flashes, error, department_id, expected_message
):
    login_as("admin")
    db.error("INSERT INTO specializations", error)
    data = {"specialization_name": "Cardio"}
    if department_id:
        data["department_id"] = department_id

    response = client.post("/admin/structure/specializations/add", data=data)

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert ("danger", expected_message) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0


def test_edit_specialization_get_not_found(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on(
        "SELECT * FROM specializations WHERE specialization_id = %s",
        rows=[],
    )

    response = client.get("/admin/structure/specializations/3/edit")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert ("warning", "Specialization not found.") in flashes()


def test_edit_specialization_get_success(
    client, login_as, db, render_template_mock
):
    login_as("admin")
    spec = specialization_row()
    db.on(
        "SELECT * FROM specializations WHERE specialization_id = %s",
        one=spec,
    )
    db.on(
        "FROM departments ORDER BY name ASC",
        rows=[department_row()],
    )

    response = client.get("/admin/structure/specializations/3/edit")

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_specialization.html"
    assert context["specialization"] == spec
    assert (
        context["departments"][0]["image_url"]
        == "/static/Admin_Portal/images/dept_placeholder.png"
    )
    assert db.params_for("SELECT * FROM specializations") == [(3,)]


def test_edit_specialization_post_empty_name_rerenders(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    spec = specialization_row()
    db.on(
        "SELECT * FROM specializations WHERE specialization_id = %s",
        one=spec,
    )
    db.on(
        "FROM departments ORDER BY name ASC",
        rows=[department_row()],
    )

    response = client.post(
        "/admin/structure/specializations/3/edit",
        data={"specialization_name": "   "},
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_specialization.html"
    assert context["specialization"] == spec
    assert (
        "danger",
        "Specialization name cannot be empty.",
    ) in flashes()
    assert not db.executed("UPDATE specializations")


def test_edit_specialization_post_empty_name_missing_spec_redirects(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on(
        "SELECT * FROM specializations WHERE specialization_id = %s",
        rows=[],
    )
    db.on("FROM departments ORDER BY name ASC", rows=[])

    response = client.post(
        "/admin/structure/specializations/3/edit",
        data={"specialization_name": "   "},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/structure/")
    assert (
        "danger",
        "Specialization name cannot be empty.",
    ) in flashes()


def test_edit_specialization_post_invalid_department_id(
    client, login_as, db, render_template_mock, flashes
):
    login_as("admin")
    spec = specialization_row()
    db.on(
        "SELECT * FROM specializations WHERE specialization_id = %s",
        one=spec,
    )
    db.on(
        "FROM departments ORDER BY name ASC",
        rows=[department_row()],
    )

    response = client.post(
        "/admin/structure/specializations/3/edit",
        data={"specialization_name": "Cardio", "department_id": "abc"},
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_specialization.html"
    assert context["specialization"] == spec
    assert ("danger", "Invalid Department selected.") in flashes()
    assert not db.executed("UPDATE specializations")


@pytest.mark.parametrize("department_id,expected_department", [("3", 3), ("", None)])
def test_edit_specialization_success(
    client, login_as, db, flashes, department_id, expected_department
):
    login_as("admin")
    db.on("UPDATE specializations", rowcount=1)
    data = {
        "specialization_name": "Cardio",
        "specialization_description": "  Heart  ",
    }
    if department_id:
        data["department_id"] = department_id

    response = client.post(
        "/admin/structure/specializations/3/edit", data=data
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert (
        "success",
        "Specialization 'Cardio' updated successfully.",
    ) in flashes()
    assert db.params_for("UPDATE specializations")[0] == (
        "Cardio", "Heart", expected_department, 3
    )
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.autocommit is True
    assert connection.closed is True


def test_edit_specialization_zero_rows_still_reports_success(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("UPDATE specializations", rowcount=0)

    response = client.post(
        "/admin/structure/specializations/3/edit",
        data={"specialization_name": "Cardio", "department_id": "3"},
    )

    assert response.status_code == 302
    assert (
        "warning",
        "Specialization not found or no changes were made.",
    ) in flashes()
    assert db.connections[-1].commits == 0


@pytest.mark.parametrize(
    "error,department_id,expected_message",
    [
        (
            mysql.connector.Error(errno=1062, msg="dupe"),
            "3",
            "Error: Specialization name 'Cardio' already exists.",
        ),
        (
            mysql.connector.Error(errno=1452, msg="fk"),
            "3",
            "Error: Invalid Department selected.",
        ),
        (
            mysql.connector.Error(errno=1452, msg="fk"),
            "",
            "Database error updating specialization: fk",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "3",
            "Database error updating specialization: lock",
        ),
    ],
)
def test_edit_specialization_post_mysql_errors_rerender(
    client, login_as, db, render_template_mock, flashes,
    error, department_id, expected_message
):
    login_as("admin")
    spec = specialization_row()
    db.error("UPDATE specializations", error)
    db.on(
        "SELECT * FROM specializations WHERE specialization_id = %s",
        one=spec,
    )
    db.on(
        "FROM departments ORDER BY name ASC",
        rows=[department_row()],
    )
    data = {"specialization_name": "Cardio", "specialization_description": "Heart"}
    if department_id:
        data["department_id"] = department_id

    response = client.post(
        "/admin/structure/specializations/3/edit", data=data
    )

    assert response.status_code == 200
    template, context = rendered(render_template_mock)
    assert template == "Admin_Portal/structure/edit_specialization.html"
    assert context["specialization"] == spec
    assert ("danger", expected_message) in flashes()
    update_connection = db.connections[0]
    assert update_connection.rollbacks == 1
    assert update_connection.commits == 0


def test_delete_specialization_success(client, login_as, db, flashes):
    login_as("admin")
    db.on("DELETE FROM specializations", rowcount=1)

    response = client.post("/admin/structure/specializations/3/delete")

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert ("success", "Specialization deleted successfully.") in flashes()
    assert db.params_for("DELETE FROM specializations") == [(3,)]
    connection = db.connections[-1]
    assert connection.commits == 1
    assert connection.autocommit is True
    assert connection.closed is True


def test_delete_specialization_zero_rows_warns_but_commits(
    client, login_as, db, flashes
):
    login_as("admin")
    db.on("DELETE FROM specializations", rowcount=0)

    response = client.post("/admin/structure/specializations/3/delete")

    assert response.status_code == 302
    assert (
        "warning",
        "Specialization not found or already deleted.",
    ) in flashes()
    assert db.connections[-1].commits == 0


@pytest.mark.parametrize(
    "error,expected_message",
    [
        (
            mysql.connector.Error(errno=1451, msg="fk"),
            "Cannot delete specialization: It is currently assigned to one or more doctors. Reassign doctors first or update their specialization to 'Unassigned'.",
        ),
        (
            mysql.connector.Error(errno=1205, msg="lock"),
            "Database error deleting specialization: lock",
        ),
    ],
)
def test_delete_specialization_mysql_errors(
    client, login_as, db, flashes, error, expected_message
):
    login_as("admin")
    db.error("DELETE FROM specializations", error)

    response = client.post("/admin/structure/specializations/3/delete")

    assert response.status_code == 302
    assert response.headers["Location"].endswith(
        "/admin/structure/#specializations-section"
    )
    assert ("danger", expected_message) in flashes()
    connection = db.connections[-1]
    assert connection.rollbacks == 1
    assert connection.commits == 0
