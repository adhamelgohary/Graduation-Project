"""Tests for patient portal profile, medical info, messaging, and user alerts routes."""

import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import mysql.connector
import pytest
from werkzeug.datastructures import FileStorage

from routes.Patient_Portal import medical_info as medical_info_module
from routes.Patient_Portal import patient_messaging as messaging_module
from routes.Patient_Portal import profile as profile_module
from routes.api import user_alerts as alerts_module


@pytest.fixture(autouse=True)
def _fake_connection_transaction_state(monkeypatch):
    """Give FakeConnection an in_transaction attribute used by some routes/helpers."""
    from conftest import FakeConnection
    if not hasattr(FakeConnection, "in_transaction"):
        monkeypatch.setattr(
            FakeConnection,
            "in_transaction",
            property(lambda self: self.transactions > 0),
            raising=False,
        )


@pytest.fixture
def upload_env(app, tmp_path, monkeypatch):
    static_dir = tmp_path / "static"
    upload_dir = static_dir / "uploads" / "profile_pics"
    monkeypatch.setattr(app, "static_folder", str(static_dir))
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_PROFILE", str(upload_dir))
    resize = MagicMock()
    monkeypatch.setattr(profile_module, "resize_avatar_image", resize)
    return SimpleNamespace(static=static_dir, upload=upload_dir, resize=resize)


def _render_call(mock):
    assert mock.call_count == 1
    return mock.call_args.args[0], mock.call_args.kwargs


def _assert_login_redirect(resp):
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def _patient_only_get_routes():
    return [
        "/patient/profile/dashboard",
        "/patient/profile/",
        "/patient/medical-info/",
        "/patient/medical-info/allergies",
        "/patient/medical-info/symptoms",
        "/patient/medical-info/vitals",
        "/patient/medical-info/history",
        "/patient/medical-info/my-diet-plans",
        "/patient/medical-info/lifestyle",
        "/patient/messages/",
        "/patient/messages/chat/1",
    ]


def _patient_only_post_routes():
    return [
        "/patient/profile/",
        "/patient/profile/photo",
        "/patient/medical-info/allergies",
        "/patient/medical-info/allergies/1/delete",
        "/patient/medical-info/symptoms",
        "/patient/medical-info/vitals",
        "/patient/messages/chat/1/send",
    ]


# ---------------------------------------------------------------------------
# Profile helpers
# ---------------------------------------------------------------------------

def test_allowed_profile_pic_default_and_custom_extensions(app, monkeypatch):
    monkeypatch.delitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", raising=False)
    with app.app_context():
        assert profile_module.allowed_profile_pic("avatar.PNG") is True
        assert profile_module.allowed_profile_pic("avatar.jpeg") is True
        assert profile_module.allowed_profile_pic("avatar.webp") is True
        assert profile_module.allowed_profile_pic("avatar.bmp") is False
        assert profile_module.allowed_profile_pic("avatar") is False
        assert profile_module.allowed_profile_pic("") is False
        assert profile_module.allowed_profile_pic(".gif") is False

    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", ["png"])
    with app.app_context():
        assert profile_module.allowed_profile_pic("a.png") is True
        assert profile_module.allowed_profile_pic("a.jpg") is False


def test_save_profile_picture_requires_configured_folder(app, monkeypatch):
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_PROFILE", None)
    with app.app_context():
        rel, err = profile_module.save_profile_picture(None, 3)
    assert rel is None
    assert err == "Server configuration error: Profile upload path not set."


def test_save_profile_picture_creates_directory_and_saves_under_static(app, upload_env, monkeypatch):
    fixed_now = datetime(2025, 1, 2, 3, 4, 5)
    monkeypatch.setattr(profile_module, "datetime", SimpleNamespace(now=lambda: fixed_now))
    file = FileStorage(stream=io.BytesIO(b"image-bytes"), filename="my avatar.PNG")

    with app.app_context():
        rel, err = profile_module.save_profile_picture(file, 3)

    expected_name = f"user_3_profile_{int(fixed_now.timestamp())}.png"
    assert err is None
    assert rel == f"uploads/profile_pics/{expected_name}"
    saved_path = upload_env.upload / expected_name
    assert saved_path.exists()
    assert saved_path.read_bytes() == b"image-bytes"
    upload_env.resize.assert_called_once_with(str(saved_path))


def test_save_profile_picture_non_static_folder_fallback_path(app, upload_env, tmp_path, monkeypatch):
    fixed_now = datetime(2025, 1, 2, 3, 4, 5)
    monkeypatch.setattr(profile_module, "datetime", SimpleNamespace(now=lambda: fixed_now))
    external_upload = tmp_path / "external" / "profile_pics"
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_PROFILE", str(external_upload))
    file = FileStorage(stream=io.BytesIO(b"data"), filename="pic.jpg")

    with app.app_context():
        rel, err = profile_module.save_profile_picture(file, 9)

    expected_name = f"user_9_profile_{int(fixed_now.timestamp())}.jpg"
    assert err is None
    assert rel == f"external/profile_pics/{expected_name}"
    assert (external_upload / expected_name).exists()


def test_save_profile_picture_path_with_static_marker_outside_static_folder(app, tmp_path, monkeypatch):
    static_dir = tmp_path / "actual_static"
    monkeypatch.setattr(app, "static_folder", str(static_dir))
    upload_dir = tmp_path / "bundle" / "static" / "profiles"
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_PROFILE", str(upload_dir))
    monkeypatch.setattr(profile_module, "resize_avatar_image", MagicMock())
    fixed_now = datetime(2025, 1, 2, 3, 4, 5)
    monkeypatch.setattr(profile_module, "datetime", SimpleNamespace(now=lambda: fixed_now))
    file = FileStorage(stream=io.BytesIO(b"data"), filename="pic.jpg")

    with app.app_context():
        rel, err = profile_module.save_profile_picture(file, 9)

    expected_name = f"user_9_profile_{int(fixed_now.timestamp())}.jpg"
    assert err is None
    assert rel == f"profiles/{expected_name}"


def test_save_profile_picture_cannot_create_directory(app, tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    upload_dir = blocker / "nested"
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_PROFILE", str(upload_dir))
    file = FileStorage(stream=io.BytesIO(b"data"), filename="pic.png")

    with app.app_context():
        rel, err = profile_module.save_profile_picture(file, 3)

    assert rel is None
    assert err == "Server error: Cannot create upload directory."


def test_save_profile_picture_invalid_extension_message(app, upload_env, monkeypatch):
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", ["png", "jpg"])
    file = FileStorage(stream=io.BytesIO(b"data"), filename="bad.bmp")

    with app.app_context():
        rel, err = profile_module.save_profile_picture(file, 3)

    assert rel is None
    assert err == "Invalid file type. Allowed types: png, jpg."


def test_save_profile_picture_no_file(app, upload_env):
    upload_env.upload.mkdir(parents=True)
    with app.app_context():
        rel, err = profile_module.save_profile_picture(None, 3)
    assert rel is None
    assert err == "No file was provided for upload."


def test_save_profile_picture_resize_failure_cleans_orphaned_file(app, upload_env, monkeypatch):
    upload_env.resize.side_effect = RuntimeError("cannot resize")
    file = FileStorage(stream=io.BytesIO(b"data"), filename="pic.png")

    with app.app_context():
        rel, err = profile_module.save_profile_picture(file, 3)

    assert rel is None
    assert err == "Failed to save uploaded file."
    assert list(upload_env.upload.iterdir()) == []


def test_delete_profile_picture_success_and_rejections(app, upload_env, monkeypatch):
    upload_env.static.mkdir(parents=True)
    existing = upload_env.static / "uploads" / "existing.png"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"x")

    with app.app_context():
        assert profile_module.delete_profile_picture(None) is False
        assert profile_module.delete_profile_picture("") is False
        assert profile_module.delete_profile_picture("/uploads/existing.png") is False
        assert profile_module.delete_profile_picture("uploads/../existing.png") is False
        assert profile_module.delete_profile_picture("uploads/missing.png") is False
        assert profile_module.delete_profile_picture("uploads") is False
        assert profile_module.delete_profile_picture("uploads/existing.png") is True
    assert not existing.exists()


def test_delete_profile_picture_removal_error_returns_false(app, upload_env, monkeypatch):
    upload_env.static.mkdir(parents=True)
    existing = upload_env.static / "uploads" / "existing.png"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"x")

    def boom(_path):
        raise PermissionError("denied")

    monkeypatch.setattr(profile_module.os, "remove", boom)
    with app.app_context():
        assert profile_module.delete_profile_picture("uploads/existing.png") is False


# ---------------------------------------------------------------------------
# Profile routes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", _patient_only_get_routes())
def test_patient_get_routes_require_login(client, render_template_mock, path):
    resp = client.get(path)
    _assert_login_redirect(resp)
    assert render_template_mock.call_count == 0


@pytest.mark.parametrize("path", _patient_only_get_routes())
def test_patient_get_routes_forbid_non_patient(client, login_as, render_template_mock, path):
    login_as("admin")
    resp = client.get(path)
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Forbidden"}
    assert render_template_mock.call_count == 0


@pytest.mark.parametrize("path", _patient_only_post_routes())
def test_patient_post_routes_require_login(client, render_template_mock, path):
    resp = client.post(path, data={})
    _assert_login_redirect(resp)
    assert render_template_mock.call_count == 0


@pytest.mark.parametrize("path", _patient_only_post_routes())
def test_patient_post_routes_forbid_non_patient(client, login_as, render_template_mock, path):
    login_as("admin")
    resp = client.post(path, data={})
    if path.endswith("/send"):
        assert resp.status_code == 403
        assert resp.get_json() == {"success": False, "message": "Unauthorized"}
    else:
        assert resp.status_code == 403
        assert resp.get_json() == {"error": "Forbidden"}
    assert render_template_mock.call_count == 0


def test_my_account_dashboard_patient(client, login_as, render_template_mock):
    login_as("patient")
    resp = client.get("/patient/profile/dashboard")
    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/my_account.html"
    assert kwargs == {}


def test_manage_profile_get_success(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[{"id": 1, "provider_name": "Acme"}])
    profile_row = {"user_id": 3, "first_name": "Pat", "date_of_birth": date(1990, 1, 2), "gender": "female"}
    fake_db.on("FROM users u", one=profile_row)

    resp = client.get("/patient/profile/")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Profile/manage_profile.html"
    assert kwargs["profile_data"] == profile_row
    assert kwargs["insurance_providers"] == [{"id": 1, "provider_name": "Acme"}]
    assert "form_had_errors" not in kwargs
    assert fake_db.params_for("FROM users u") == [(3,)]
    assert fake_db.params_for("FROM insurance_providers") == [None]
    assert fake_db.connections[0].closed


def test_manage_profile_get_incomplete_profile_flashes_info(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])
    fake_db.on("FROM users u", one={"user_id": 3, "date_of_birth": None, "gender": None})

    resp = client.get("/patient/profile/")

    assert resp.status_code == 200
    assert flashes() == [("info", "Please complete your profile information by filling out and saving the form.")]


def test_manage_profile_get_missing_profile_flashes_danger(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])
    fake_db.on("FROM users u", one=None)

    resp = client.get("/patient/profile/")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Profile/manage_profile.html"
    assert kwargs["profile_data"] is None
    assert flashes() == [("danger", "Could not load your profile data. Please contact support.")]


def test_manage_profile_get_db_unavailable_flashes_and_renders(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.available = False

    resp = client.get("/patient/profile/")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Profile/manage_profile.html"
    assert kwargs["profile_data"] is None
    assert kwargs["insurance_providers"] == []
    assert flashes() == [
        ("warning", "Error loading insurance provider options. Please try again later."),
        ("danger", "Error loading your profile data. Please try refreshing."),
    ]


def test_manage_profile_get_unexpected_error_flashes(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("FROM users u", RuntimeError("unexpected"))

    resp = client.get("/patient/profile/")

    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred while loading your profile.")]
    assert render_template_mock.call_args.kwargs["insurance_providers"] == []


def test_manage_profile_post_required_field_validation(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[{"id": 1, "provider_name": "Acme"}])
    fake_db.on("SELECT u.*, p.* FROM users", one={"user_id": 3, "first_name": "Old"})

    resp = client.post("/patient/profile/", data={"first_name": " ", "last_name": "", "date_of_birth": ""})

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Profile/manage_profile.html"
    assert kwargs["form_had_errors"] is True
    assert kwargs["insurance_providers"] == [{"id": 1, "provider_name": "Acme"}]
    assert kwargs["profile_data"]["user_id"] == 3
    assert kwargs["profile_data"]["first_name"] == " "
    assert flashes() == [
        ("danger", "First Name is required."),
        ("danger", "Last Name is required."),
        ("danger", "Date of Birth is required."),
    ]
    assert fake_db.executed("UPDATE users") == []
    assert fake_db.executed("INSERT INTO patients") == []


def test_manage_profile_post_invalid_formats_and_provider(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])

    resp = client.post("/patient/profile/", data={
        "first_name": "Jane",
        "last_name": "Doe",
        "date_of_birth": "01-02-1990",
        "height_cm": "tall",
        "weight_kg": "heavy",
        "insurance_provider_id": "not-a-number",
        "insurance_expiration": "31-12-2030",
    })

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Invalid Date of Birth format. Use YYYY-MM-DD."),
        ("danger", "Height must be a valid number (e.g., 175.5)."),
        ("danger", "Weight must be a valid number (e.g., 70.2)."),
        ("danger", "Invalid Insurance Provider selected."),
        ("danger", "Invalid Insurance Expiration Date format. Use YYYY-MM-DD."),
    ]
    assert fake_db.executed("UPDATE users") == []
    assert render_template_mock.call_args.kwargs["form_had_errors"] is True


def test_manage_profile_post_success_full_form(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])
    fake_db.on("INSERT INTO patients", rowcount=2)

    resp = client.post("/patient/profile/", data={
        "first_name": " Jane ",
        "last_name": " Doe ",
        "phone": " 123456 ",
        "country": "",
        "date_of_birth": "1990-01-02",
        "gender": "female",
        "blood_type": "O+",
        "height_cm": "170.5",
        "weight_kg": "60",
        "marital_status": "single",
        "occupation": " Engineer ",
        "insurance_provider_id": "5",
        "insurance_policy_number": " P1 ",
        "insurance_group_number": " G1 ",
        "insurance_expiration": "2030-12-31",
    })

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/profile/")
    assert flashes() == [("success", "Profile updated successfully!")]
    assert fake_db.params_for("UPDATE users") == [("Jane", "Doe", "123456", None, 3)]
    assert fake_db.params_for("INSERT INTO patients") == [{
        "user_id": 3,
        "dob": date(1990, 1, 2),
        "gender": "female",
        "blood_type": "O+",
        "height_cm": 170.5,
        "weight_kg": 60.0,
        "insurance_provider_id": 5,
        "insurance_policy_number": "P1",
        "insurance_group_number": "G1",
        "insurance_expiration": date(2030, 12, 31),
        "marital_status": "single",
        "occupation": "Engineer",
    }]
    conn = fake_db.connections[1]  # connection 0 fetched insurance providers
    assert conn.transactions == 1
    assert conn.commits == 1
    assert conn.closed


def test_manage_profile_post_success_minimal_form_defaults(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])

    resp = client.post("/patient/profile/", data={
        "first_name": "Jane",
        "last_name": "Doe",
        "date_of_birth": "1990-01-02",
    })

    assert resp.status_code == 302
    assert fake_db.params_for("UPDATE users") == [("Jane", "Doe", None, None, 3)]
    params = fake_db.params_for("INSERT INTO patients")[0]
    assert params["gender"] == "unknown"
    assert params["blood_type"] == "Unknown"
    assert params["height_cm"] is None
    assert params["weight_kg"] is None
    assert params["insurance_provider_id"] is None
    assert params["insurance_policy_number"] is None
    assert params["insurance_group_number"] is None
    assert params["insurance_expiration"] is None
    assert params["marital_status"] is None
    assert params["occupation"] is None


def test_manage_profile_post_duplicate_db_error_flashes_specific_message(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])
    dup = mysql.connector.Error("Duplicate entry")
    dup.errno = 1062
    fake_db.error("INSERT INTO patients", dup)

    resp = client.post("/patient/profile/", data={
        "first_name": "Jane",
        "last_name": "Doe",
        "date_of_birth": "1990-01-02",
    })

    assert resp.status_code == 200
    assert flashes() == [(
        "danger",
        "Database error: A record with some of this information already exists and could not be updated. (Duplicate entry)",
    )]
    assert fake_db.connections[1].rollbacks == 1
    assert fake_db.connections[1].commits == 0
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Profile/manage_profile.html"
    assert kwargs["form_had_errors"] is True


def test_manage_profile_post_generic_db_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])
    fake_db.error("UPDATE users", mysql.connector.Error("boom"))

    resp = client.post("/patient/profile/", data={
        "first_name": "Jane",
        "last_name": "Doe",
        "date_of_birth": "1990-01-02",
    })

    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error updating profile. Please check your input or try again later.")]
    assert fake_db.connections[1].rollbacks == 1
    assert fake_db.executed("INSERT INTO patients") == []


def test_manage_profile_post_unexpected_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM insurance_providers", rows=[])
    fake_db.error("INSERT INTO patients", RuntimeError("kaboom"))

    resp = client.post("/patient/profile/", data={
        "first_name": "Jane",
        "last_name": "Doe",
        "date_of_birth": "1990-01-02",
    })

    assert resp.status_code == 200
    assert flashes() == [("danger", "An error occurred: kaboom")]
    assert fake_db.connections[1].rollbacks == 1
    assert render_template_mock.call_args.kwargs["form_had_errors"] is True


def test_upload_photo_missing_file_part(client, login_as, flashes):
    login_as("patient")
    resp = client.post("/patient/profile/photo", data={})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/profile/")
    assert flashes() == [("warning", "No file part selected for upload.")]


def test_upload_photo_empty_filename(client, login_as, flashes):
    login_as("patient")
    resp = client.post("/patient/profile/photo", data={"profile_picture": (io.BytesIO(b"x"), "")})
    assert resp.status_code == 302
    assert flashes() == [("warning", "No file selected for upload.")]


def test_upload_photo_invalid_file_type(client, login_as, app, upload_env, monkeypatch, flashes):
    login_as("patient")
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", ["png"])
    resp = client.post("/patient/profile/photo", data={"profile_picture": (io.BytesIO(b"x"), "bad.txt")})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/profile/")
    assert flashes() == [("danger", "Photo upload failed: Invalid file type. Allowed types: png.")]


def test_upload_photo_success_replaces_old_picture(client, login_as, fake_db, upload_env, monkeypatch, flashes):
    login_as("patient", user_id=3)
    old_path = upload_env.static / "uploads" / "profile_pics" / "old.png"
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.write_bytes(b"old")
    fixed_now = datetime(2025, 1, 2, 3, 4, 5)
    monkeypatch.setattr(profile_module, "datetime", SimpleNamespace(now=lambda: fixed_now))
    fake_db.on("SELECT profile_picture", one={"profile_picture": "uploads/profile_pics/old.png"})

    resp = client.post("/patient/profile/photo", data={"profile_picture": (io.BytesIO(b"new"), "new.png")})

    assert resp.status_code == 302
    assert flashes() == [("success", "Profile picture updated successfully.")]
    new_name = f"user_3_profile_{int(fixed_now.timestamp())}.png"
    new_path = upload_env.upload / new_name
    assert new_path.exists()
    assert not old_path.exists()
    rel_path = f"uploads/profile_pics/{new_name}"
    assert fake_db.params_for("UPDATE users") == [(rel_path, 3)]
    assert fake_db.connections[0].commits == 1
    upload_env.resize.assert_called_once_with(str(new_path))


def test_upload_photo_db_failure_deletes_new_file(client, login_as, fake_db, upload_env, flashes):
    login_as("patient", user_id=3)
    fake_db.error("SELECT profile_picture", mysql.connector.Error("boom"))

    resp = client.post("/patient/profile/photo", data={"profile_picture": (io.BytesIO(b"new"), "new.png")})

    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error updating profile picture.")]
    assert list(upload_env.upload.iterdir()) == []
    assert fake_db.connections[0].rollbacks == 0


def test_upload_photo_unexpected_error_deletes_new_file(client, login_as, fake_db, upload_env, flashes):
    login_as("patient", user_id=3)
    fake_db.error("UPDATE users", RuntimeError("boom"))

    resp = client.post("/patient/profile/photo", data={"profile_picture": (io.BytesIO(b"new"), "new.png")})

    assert resp.status_code == 302
    assert flashes() == [("danger", "An unexpected error occurred while saving profile picture information.")]
    assert list(upload_env.upload.iterdir()) == []


def test_upload_photo_db_unavailable_deletes_new_file(client, login_as, fake_db, upload_env, flashes):
    login_as("patient", user_id=3)
    fake_db.available = False

    resp = client.post("/patient/profile/photo", data={"profile_picture": (io.BytesIO(b"new"), "new.png")})

    assert resp.status_code == 302
    assert flashes() == [("danger", "Database error updating profile picture.")]
    assert list(upload_env.upload.iterdir()) == []


# ---------------------------------------------------------------------------
# Medical info helpers
# ---------------------------------------------------------------------------

def test_get_enum_values_success_bytes_and_cache(app, fake_db, monkeypatch):
    fake_db.on("COLUMN_TYPE", one=["enum('mild','moderate','severe')"])
    with app.app_context():
        assert medical_info_module.get_enum_values("patient_allergies", "severity") == ["mild", "moderate", "severe"]
        assert medical_info_module.get_enum_values("patient_allergies", "severity") == ["mild", "moderate", "severe"]
    assert fake_db.params_for("COLUMN_TYPE") == [("Health_Guide", "patient_allergies", "severity")]

    fake_db.on("COLUMN_TYPE", one=[b"enum('a','b')"])
    with app.app_context():
        assert medical_info_module.get_enum_values("some_table", "some_col") == ["a", "b"]


def test_get_enum_values_non_enum_and_missing_result(app, fake_db):
    fake_db.on("COLUMN_TYPE", one=["varchar(50)"])
    with app.app_context():
        assert medical_info_module.get_enum_values("t1", "c1") == []
        assert medical_info_module.get_enum_values("t1", "c1") == []
    assert len(fake_db.executed("COLUMN_TYPE")) == 1

    fake_db.on("COLUMN_TYPE", one=None)
    with app.app_context():
        assert medical_info_module.get_enum_values("t2", "c2") == []


def test_get_enum_values_connection_unavailable(app, fake_db):
    fake_db.available = False
    with app.app_context():
        assert medical_info_module.get_enum_values("t", "c") == []
    assert fake_db.queries == []


def test_get_enum_values_db_error_and_unexpected_error(app, fake_db):
    fake_db.error("COLUMN_TYPE", mysql.connector.Error("boom"))
    with app.app_context():
        assert medical_info_module.get_enum_values("t_err", "c_err") == []

    fake_db.error("COLUMN_TYPE", RuntimeError("kaboom"))
    with app.app_context():
        assert medical_info_module.get_enum_values("t_err2", "c_err2") == []


def test_get_enum_values_uses_select_database_and_mysql_db_fallback(app, fake_db, monkeypatch):
    conn = fake_db.new_connection()
    conn.database = None
    monkeypatch.setattr(fake_db, "new_connection", lambda: conn)
    fake_db.on("SELECT DATABASE()", one=None)
    fake_db.on("COLUMN_TYPE", one=["enum('x','y')"])
    monkeypatch.setitem(app.config, "MYSQL_DB", "configured_db")
    with app.app_context():
        assert medical_info_module.get_enum_values("t3", "c3") == ["x", "y"]
    assert fake_db.params_for("COLUMN_TYPE") == [("configured_db", "t3", "c3")]


def test_get_enum_values_missing_db_name_returns_empty(app, fake_db, monkeypatch):
    conn = fake_db.new_connection()
    conn.database = None
    monkeypatch.setattr(fake_db, "new_connection", lambda: conn)
    fake_db.on("SELECT DATABASE()", one=None)
    monkeypatch.delitem(app.config, "MYSQL_DB", raising=False)
    with app.app_context():
        assert medical_info_module.get_enum_values("t4", "c4") == []
    assert fake_db.executed("COLUMN_TYPE") == []


@pytest.mark.parametrize("value,expected", [
    (timedelta(hours=9, minutes=5), "09:05 AM"),
    (timedelta(hours=13, minutes=30), "01:30 PM"),
    (timedelta(0), "12:00 AM"),
    (time(0, 0), "12:00 AM"),
    (time(13, 45), "01:45 PM"),
    (None, "N/A"),
    ("09:00", "N/A"),
    (45, "N/A"),
])
def test_format_timedelta_as_time(value, expected):
    assert medical_info_module.format_timedelta_as_time(value) == expected


def test_format_timedelta_filter_registered_on_app(app):
    func = app.jinja_env.filters["format_timedelta_as_time"]
    assert func(timedelta(hours=9, minutes=5)) == "09:05 AM"


def test_get_full_diet_plan_details_success_with_meals_and_items(fake_db):
    plan = {"plan_id": 1, "plan_name": "Plan A", "description": "desc"}
    meals = [
        {"meal_id": 10, "meal_name": "Breakfast", "time_of_day": timedelta(hours=8, minutes=15)},
        {"meal_id": 11, "meal_name": "Lunch", "time_of_day": time(13, 30)},
        {"meal_id": 12, "meal_name": "Snack", "time_of_day": None},
    ]
    items = [
        {"item_id": 1, "food_name": "Oats", "meal_id": 10, "calories": Decimal("123.4"), "protein_grams": Decimal("5.5")},
        {"item_id": 2, "food_name": "Egg", "meal_id": 11, "calories": Decimal("70"), "protein_grams": Decimal("6")},
    ]
    fake_db.on("FROM diet_plans dp", one=plan)
    fake_db.on("FROM diet_plan_meals", rows=meals)
    fake_db.on("FROM diet_plan_food_items", rows=items)

    details = medical_info_module.get_full_diet_plan_details_for_patient(1)

    assert details["plan"] == plan
    assert len(details["meals"]) == 3
    assert details["meals"][0]["meal_info"]["time_of_day_obj"] == time(8, 15)
    assert details["meals"][1]["meal_info"]["time_of_day_obj"] == time(13, 30)
    assert details["meals"][2]["meal_info"]["time_of_day_obj"] is None
    assert [i["food_name"] for i in details["meals"][0]["food_items_list"]] == ["Oats"]
    assert [i["food_name"] for i in details["meals"][1]["food_items_list"]] == ["Egg"]
    assert details["meals"][2]["food_items_list"] == []
    assert details["meals"][0]["food_items_list"][0]["calories"] == 123.4
    assert details["meals"][0]["food_items_list"][0]["protein_grams"] == 5.5
    assert fake_db.params_for("FROM diet_plans dp") == [(1,)]
    assert fake_db.params_for("FROM diet_plan_meals") == [(1,)]
    assert fake_db.params_for("FROM diet_plan_food_items") == [(10, 11, 12)]
    assert fake_db.connections[0].closed


def test_get_full_diet_plan_details_no_meals(fake_db):
    plan = {"plan_id": 2, "plan_name": "Plan B"}
    fake_db.on("FROM diet_plans dp", one=plan)
    fake_db.on("FROM diet_plan_meals", rows=[])

    details = medical_info_module.get_full_diet_plan_details_for_patient(2)

    assert details == {"plan": plan, "meals": []}
    assert fake_db.executed("FROM diet_plan_food_items") == []


def test_get_full_diet_plan_details_not_found(fake_db):
    fake_db.on("FROM diet_plans dp", rows=[])
    assert medical_info_module.get_full_diet_plan_details_for_patient(99) is None
    assert fake_db.executed("FROM diet_plan_meals") == []


def test_get_full_diet_plan_details_connection_unavailable(fake_db):
    fake_db.available = False
    assert medical_info_module.get_full_diet_plan_details_for_patient(1) is None
    assert fake_db.queries == []


@pytest.mark.parametrize("error", [mysql.connector.Error("boom"), RuntimeError("boom")])
def test_get_full_diet_plan_details_errors_return_none(fake_db, error):
    fake_db.error("FROM diet_plans dp", error)
    assert medical_info_module.get_full_diet_plan_details_for_patient(1) is None
    assert fake_db.connections[0].closed


# ---------------------------------------------------------------------------
# Medical info routes
# ---------------------------------------------------------------------------

def test_view_medical_dashboard_redirects_patient(client, login_as):
    login_as("patient")
    resp = client.get("/patient/medical-info/")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/profile/dashboard")


def test_view_lifestyle_flashes_and_redirects(client, login_as, flashes):
    login_as("patient")
    resp = client.get("/patient/medical-info/lifestyle")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/profile/")
    assert flashes() == [(
        "info",
        "Lifestyle information (occupation, marital status) is managed on your main profile page.",
    )]


def _enum_rule(fake_db, table, column, enum_sql):
    def matcher(sql, params, table=table, column=column):
        return (
            "COLUMN_TYPE" in sql
            and params is not None
            and len(params) >= 3
            and params[1] == table
            and params[2] == column
        )
    fake_db.on(matcher, one=[enum_sql])


def test_manage_allergies_get_success(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    current = [{"allergy_id": 1, "allergy_name": "Peanuts", "severity": "mild"}]
    all_items = [{"allergy_id": 1, "allergy_name": "Peanuts", "allergy_type": "food"}]
    fake_db.on("SELECT pa.allergy_id", rows=current)
    fake_db.on("SELECT allergy_id, allergy_name, allergy_type FROM allergies", rows=all_items)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate','severe')")

    resp = client.get("/patient/medical-info/allergies")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_allergies.html"
    assert kwargs["current_allergies"] == current
    assert kwargs["all_allergies_list"] == all_items
    assert kwargs["allergy_severities"] == ["mild", "moderate", "severe"]
    assert kwargs["form_data"] == {}
    assert fake_db.params_for("SELECT pa.allergy_id") == [(3,)]


def test_manage_allergies_get_fetch_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("SELECT pa.allergy_id", mysql.connector.Error("boom"))
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild')")

    resp = client.get("/patient/medical-info/allergies")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Error loading allergy info.")]
    template, kwargs = _render_call(render_template_mock)
    assert kwargs["current_allergies"] == []
    assert kwargs["all_allergies_list"] == []


def test_manage_allergies_post_validation_errors(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate')")
    fake_db.on("SELECT pa.allergy_id", rows=[])
    fake_db.on("SELECT allergy_id, allergy_name, allergy_type FROM allergies", rows=[])

    resp = client.post("/patient/medical-info/allergies", data={
        "allergy_id": "abc",
        "severity": "severe",
        "diagnosed_date": "bad-date",
    })

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Please select a valid allergy."),
        ("danger", "Please select a valid severity level."),
        ("danger", "Invalid diagnosed date format. Use YYYY-MM-DD."),
    ]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_allergies.html"
    assert dict(kwargs["form_data"]) == {"allergy_id": "abc", "severity": "severe", "diagnosed_date": "bad-date"}
    assert fake_db.executed("INSERT INTO patient_allergies") == []


def test_manage_allergies_post_success(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate')")

    resp = client.post("/patient/medical-info/allergies", data={
        "allergy_id": "2",
        "severity": "moderate",
        "reaction_description": " rash ",
        "diagnosed_date": "2024-01-02",
        "notes": " note ",
    })

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/medical-info/allergies")
    assert flashes() == [("success", "Allergy information saved successfully.")]
    assert fake_db.params_for("INSERT INTO patient_allergies") == [
        (3, 2, "moderate", "rash", date(2024, 1, 2), "note")
    ]
    assert fake_db.connections[1].commits == 1  # connection 0 fetched severity enum


def test_manage_allergies_post_optional_fields_become_none(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate')")

    resp = client.post("/patient/medical-info/allergies", data={"allergy_id": "2", "severity": "mild"})

    assert resp.status_code == 302
    assert fake_db.params_for("INSERT INTO patient_allergies") == [
        (3, 2, "mild", None, None, None)
    ]


def test_manage_allergies_post_duplicate_db_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate')")
    dup = mysql.connector.Error("duplicate")
    dup.errno = 1062
    fake_db.error("INSERT INTO patient_allergies", dup)
    fake_db.on("SELECT pa.allergy_id", rows=[])
    fake_db.on("SELECT allergy_id, allergy_name, allergy_type FROM allergies", rows=[])

    resp = client.post("/patient/medical-info/allergies", data={"allergy_id": "2", "severity": "mild"})

    assert resp.status_code == 200
    assert flashes() == [("warning", "This allergy is already recorded.")]
    assert fake_db.connections[1].rollbacks == 1
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_allergies.html"
    assert kwargs["form_data"] == {}


def test_manage_allergies_post_generic_db_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate')")
    fake_db.error("INSERT INTO patient_allergies", mysql.connector.Error("boom"))
    fake_db.on("SELECT pa.allergy_id", rows=[])
    fake_db.on("SELECT allergy_id, allergy_name, allergy_type FROM allergies", rows=[])

    resp = client.post("/patient/medical-info/allergies", data={"allergy_id": "2", "severity": "mild"})

    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error saving allergy.")]
    assert fake_db.connections[1].rollbacks == 1


def test_manage_allergies_post_unexpected_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_allergies", "severity", "enum('mild','moderate')")
    fake_db.error("INSERT INTO patient_allergies", RuntimeError("boom"))
    fake_db.on("SELECT pa.allergy_id", rows=[])
    fake_db.on("SELECT allergy_id, allergy_name, allergy_type FROM allergies", rows=[])

    resp = client.post("/patient/medical-info/allergies", data={"allergy_id": "2", "severity": "mild"})

    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred.")]
    assert fake_db.connections[1].rollbacks == 1


def test_delete_allergy_success_and_missing(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    fake_db.on("DELETE FROM patient_allergies", rowcount=1)

    resp = client.post("/patient/medical-info/allergies/5/delete")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/medical-info/allergies")
    assert flashes() == [("success", "Allergy removed successfully.")]
    assert fake_db.params_for("DELETE FROM patient_allergies") == [(3, 5)]
    assert fake_db.connections[0].commits == 1


def test_delete_allergy_not_found(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    fake_db.on("DELETE FROM patient_allergies", rowcount=0)

    resp = client.post("/patient/medical-info/allergies/5/delete")

    assert resp.status_code == 302
    assert flashes() == [("warning", "Allergy not found or already removed.")]


def test_delete_allergy_db_error(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    fake_db.error("DELETE FROM patient_allergies", mysql.connector.Error("boom"))

    resp = client.post("/patient/medical-info/allergies/5/delete")

    assert resp.status_code == 302
    assert flashes() == [("danger", "Error removing allergy.")]
    assert fake_db.connections[0].rollbacks == 1


def test_manage_symptoms_get_paginated(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    history = [{"patient_symptom_id": 1, "symptom_name": "Cough"}]
    symptoms = [{"symptom_id": 1, "symptom_name": "Cough"}]
    fake_db.on("FROM patient_symptoms ps", rows=history)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 12})
    fake_db.on("SELECT symptom_id, symptom_name FROM symptoms", rows=symptoms)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")

    resp = client.get("/patient/medical-info/symptoms?page=2")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_symptoms.html"
    assert kwargs["symptom_history"] == history
    assert kwargs["all_symptoms_list"] == symptoms
    assert kwargs["symptom_frequencies"] == ["rare", "often"]
    assert kwargs["current_page"] == 2
    assert kwargs["total_pages"] == 2
    assert kwargs["today_date_str"] == date.today().strftime("%Y-%m-%d")
    assert kwargs["form_data"] == {}
    assert fake_db.params_for("FROM patient_symptoms ps") == [(3, 10, 10)]


def test_manage_symptoms_get_fetch_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("FROM patient_symptoms ps", mysql.connector.Error("boom"))
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare')")

    resp = client.get("/patient/medical-info/symptoms")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Error loading symptom information.")]
    kwargs = render_template_mock.call_args.kwargs
    assert kwargs["symptom_history"] == []
    assert kwargs["all_symptoms_list"] == []
    assert kwargs["total_pages"] == 0


def test_manage_symptoms_post_validation_errors(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")
    fake_db.on("FROM patient_symptoms ps", rows=[])
    fake_db.on("SELECT symptom_id, symptom_name FROM symptoms", rows=[])

    resp = client.post("/patient/medical-info/symptoms", data={
        "symptom_id": "abc",
        "reported_date": "bad-date",
        "onset_date": "bad-onset",
        "frequency": "hourly",
    })

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Please select a valid symptom."),
        ("danger", "Invalid Reported Date format. Use YYYY-MM-DD."),
        ("danger", "Invalid Onset Date format. Use YYYY-MM-DD."),
        ("danger", "Invalid frequency selected."),
    ]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_symptoms.html"
    assert dict(kwargs["form_data"])["symptom_id"] == "abc"
    assert fake_db.executed("INSERT INTO patient_symptoms") == []


def test_manage_symptoms_post_missing_reported_date(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")
    fake_db.on("FROM patient_symptoms ps", rows=[])
    fake_db.on("SELECT symptom_id, symptom_name FROM symptoms", rows=[])

    resp = client.post("/patient/medical-info/symptoms", data={"symptom_id": "4"})

    assert resp.status_code == 200
    assert flashes() == [("danger", "Reported Date is required.")]
    assert fake_db.executed("INSERT INTO patient_symptoms") == []


def test_manage_symptoms_post_success_full(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")

    resp = client.post("/patient/medical-info/symptoms", data={
        "symptom_id": "4",
        "reported_date": "2024-05-01",
        "onset_date": "2024-04-20",
        "severity": "moderate",
        "duration": "2 days",
        "frequency": "often",
        "triggers": " stress ",
        "alleviating_factors": " rest ",
        "worsening_factors": " noise ",
        "notes": " note ",
    })

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/medical-info/symptoms")
    assert flashes() == [("success", "Symptom logged successfully.")]
    assert fake_db.params_for("INSERT INTO patient_symptoms") == [(
        3, 4, date(2024, 5, 1), date(2024, 4, 20), "moderate", "2 days", "often",
        "stress", "rest", "noise", "note", 3,
    )]
    assert fake_db.connections[1].commits == 1  # connection 0 fetched frequency enum


def test_manage_symptoms_post_success_minimal_defaults(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")

    resp = client.post("/patient/medical-info/symptoms", data={
        "symptom_id": "4",
        "reported_date": "2024-05-01",
    })

    assert resp.status_code == 302
    assert fake_db.params_for("INSERT INTO patient_symptoms") == [(
        3, 4, date(2024, 5, 1), None, None, None, None, None, None, None, None, 3,
    )]


def test_manage_symptoms_post_db_errors(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")
    fake_db.error("INSERT INTO patient_symptoms", mysql.connector.Error("boom"))
    fake_db.on("FROM patient_symptoms ps", rows=[])
    fake_db.on("SELECT symptom_id, symptom_name FROM symptoms", rows=[])

    resp = client.post("/patient/medical-info/symptoms", data={
        "symptom_id": "4",
        "reported_date": "2024-05-01",
    })

    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error logging symptom.")]
    assert fake_db.connections[1].rollbacks == 1
    assert render_template_mock.call_args.kwargs["form_data"] == {}


def test_manage_symptoms_post_unexpected_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "patient_symptoms", "frequency", "enum('rare','often')")
    fake_db.error("INSERT INTO patient_symptoms", RuntimeError("boom"))
    fake_db.on("FROM patient_symptoms ps", rows=[])
    fake_db.on("SELECT symptom_id, symptom_name FROM symptoms", rows=[])

    resp = client.post("/patient/medical-info/symptoms", data={
        "symptom_id": "4",
        "reported_date": "2024-05-01",
    })

    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred.")]
    assert fake_db.connections[1].rollbacks == 1


def test_manage_vitals_get_success(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    logs = [{"log_id": 1, "weight_kg": 65.5, "mood": "happy"}]
    fake_db.on("SELECT height_cm, weight_kg FROM patients", one={"height_cm": 170, "weight_kg": 60})
    fake_db.on("FROM user_nutrition_logs", rows=logs)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 15})
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy','sad')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low','high')")

    resp = client.get("/patient/medical-info/vitals?page=1")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_vitals.html"
    assert kwargs["vitals_history"] == logs
    assert kwargs["current_patient_data"] == {"height_cm": 170, "weight_kg": 60}
    assert kwargs["mood_options"] == ["happy", "sad"]
    assert kwargs["energy_options"] == ["low", "high"]
    assert kwargs["current_page"] == 1
    assert kwargs["total_pages"] == 2
    assert kwargs["today_date_str"] == date.today().strftime("%Y-%m-%d")
    assert kwargs["form_data"] == {}
    assert fake_db.params_for("FROM user_nutrition_logs") == [(3, 10, 0)]


def test_manage_vitals_get_fetch_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("SELECT height_cm, weight_kg FROM patients", mysql.connector.Error("boom"))
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low')")

    resp = client.get("/patient/medical-info/vitals")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Error loading log history.")]
    kwargs = render_template_mock.call_args.kwargs
    assert kwargs["vitals_history"] == []
    assert kwargs["current_patient_data"] == {}
    assert kwargs["total_pages"] == 0


def test_manage_vitals_post_validation_all_formats(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy','sad')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low','high')")
    fake_db.on("SELECT height_cm, weight_kg FROM patients", one=None)
    fake_db.on("FROM user_nutrition_logs", rows=[])

    resp = client.post("/patient/medical-info/vitals", data={
        "log_date": "",
        "weight_kg": "heavy",
        "calories_consumed": "abc",
        "water_consumed_ml": "x",
        "mood": "angry",
        "energy_level": "extreme",
    })

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Log Date is required."),
        ("danger", "Invalid Weight format. Must be a number."),
        ("danger", "Invalid Calories format. Must be a whole number."),
        ("danger", "Invalid Water Consumed format. Must be a whole number."),
        ("danger", "Invalid Mood selected."),
        ("danger", "Invalid Energy Level selected."),
    ]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/manage_vitals.html"
    assert dict(kwargs["form_data"])["weight_kg"] == "heavy"
    assert fake_db.executed("INSERT INTO user_nutrition_logs") == []


def test_manage_vitals_post_invalid_date_and_empty_data(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy','sad')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low','high')")
    fake_db.on("SELECT height_cm, weight_kg FROM patients", one=None)
    fake_db.on("FROM user_nutrition_logs", rows=[])

    resp = client.post("/patient/medical-info/vitals", data={"log_date": "bad-date", "notes": "   "})

    assert resp.status_code == 200
    assert flashes() == [
        ("danger", "Invalid Log Date format. Use YYYY-MM-DD."),
        ("danger", "Please provide at least one piece of information to log."),
    ]
    assert fake_db.executed("INSERT INTO user_nutrition_logs") == []


def test_manage_vitals_post_success_full(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy','sad')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low','high')")

    resp = client.post("/patient/medical-info/vitals", data={
        "log_date": "2024-06-01",
        "weight_kg": "65.5",
        "calories_consumed": "2000",
        "water_consumed_ml": "1500",
        "mood": "happy",
        "energy_level": "high",
        "notes": " note ",
    })

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/medical-info/vitals")
    assert flashes() == [("success", "Daily log updated successfully.")]
    assert fake_db.params_for("INSERT INTO user_nutrition_logs") == [
        (3, date(2024, 6, 1), 65.5, 2000, 1500, "note", "happy", "high")
    ]
    assert fake_db.connections[2].commits == 1  # connections 0/1 fetched mood/energy enums


def test_manage_vitals_post_db_errors(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low')")
    fake_db.error("INSERT INTO user_nutrition_logs", mysql.connector.Error("boom"))
    fake_db.on("SELECT height_cm, weight_kg FROM patients", one=None)
    fake_db.on("FROM user_nutrition_logs", rows=[])

    resp = client.post("/patient/medical-info/vitals", data={"log_date": "2024-06-01", "weight_kg": "65"})

    assert resp.status_code == 200
    assert flashes() == [("danger", "Database error logging information.")]
    assert fake_db.connections[2].rollbacks == 1
    assert render_template_mock.call_args.kwargs["form_data"] == {}


def test_manage_vitals_post_unexpected_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    _enum_rule(fake_db, "user_nutrition_logs", "mood", "enum('happy')")
    _enum_rule(fake_db, "user_nutrition_logs", "energy_level", "enum('low')")
    fake_db.error("INSERT INTO user_nutrition_logs", RuntimeError("boom"))
    fake_db.on("SELECT height_cm, weight_kg FROM patients", one=None)
    fake_db.on("FROM user_nutrition_logs", rows=[])

    resp = client.post("/patient/medical-info/vitals", data={"log_date": "2024-06-01", "weight_kg": "65"})

    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred.")]
    assert fake_db.connections[2].rollbacks == 1


def test_view_history_sorts_and_paginates(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    fake_db.on("FROM diagnoses", rows=[
        {"entry_type": "diagnosis", "id": 1, "title": "Diag Old", "event_date": date(2023, 1, 1)},
        {"entry_type": "diagnosis", "id": 2, "title": "Diag New", "event_date": date(2024, 1, 1)},
    ])
    fake_db.on("FROM patient_symptoms ps JOIN symptoms", rows=[
        {"entry_type": "symptom", "id": 3, "title": "Sym No Date", "event_date": None},
        {"entry_type": "symptom", "id": 4, "title": "Sym Mid", "event_date": date(2023, 6, 1)},
    ])
    fake_db.on("FROM patient_vaccinations", rows=[
        {"entry_type": "vaccination", "id": 5, "title": "Vax Newest", "event_date": date(2024, 6, 1)},
    ])

    resp = client.get("/patient/medical-info/history?page=1")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/view_history.html"
    assert [h["title"] for h in kwargs["history"]] == ["Vax Newest", "Diag New", "Sym Mid", "Diag Old", "Sym No Date"]
    assert kwargs["current_page"] == 1
    assert kwargs["total_pages"] == 1
    assert kwargs["patient_name"] == "Patient User"
    assert fake_db.params_for("FROM diagnoses") == [(3,)]
    assert fake_db.params_for("FROM patient_symptoms ps JOIN symptoms") == [(3,)]
    assert fake_db.params_for("FROM patient_vaccinations") == [(3,)]


def test_view_history_second_page(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    diagnoses = [
        {"entry_type": "diagnosis", "id": i, "title": f"Diag {i}", "event_date": date(2024, 1, i)}
        for i in range(1, 12)
    ]
    fake_db.on("FROM diagnoses", rows=diagnoses)
    fake_db.on("FROM patient_symptoms ps JOIN symptoms", rows=[])
    fake_db.on("FROM patient_vaccinations", rows=[])

    resp = client.get("/patient/medical-info/history?page=2")

    assert resp.status_code == 200
    kwargs = render_template_mock.call_args.kwargs
    assert [h["id"] for h in kwargs["history"]] == [1]
    assert kwargs["current_page"] == 2
    assert kwargs["total_pages"] == 2


def test_view_history_empty_flashes_info(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM diagnoses", rows=[])
    fake_db.on("FROM patient_symptoms ps JOIN symptoms", rows=[])
    fake_db.on("FROM patient_vaccinations", rows=[])

    resp = client.get("/patient/medical-info/history")

    assert resp.status_code == 200
    assert flashes() == [("info", "No medical history items found for Patient.")]
    kwargs = render_template_mock.call_args.kwargs
    assert kwargs["history"] == []
    assert kwargs["total_pages"] == 0


def test_view_history_db_unavailable_early_return(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.available = False

    resp = client.get("/patient/medical-info/history")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Database connection error.")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/view_history.html"
    assert kwargs["history"] == []
    assert kwargs["current_page"] == 1
    assert kwargs["total_pages"] == 0
    assert kwargs["patient_name"] == "Patient User"


def test_view_history_db_error_flash_is_preserved(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("FROM diagnoses", mysql.connector.Error("boom"))

    resp = client.get("/patient/medical-info/history")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Error loading comprehensive medical history.")]
    kwargs = render_template_mock.call_args.kwargs
    assert kwargs["history"] == []
    assert kwargs["total_pages"] == 0


def test_view_history_unexpected_error_is_handled(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    fake_db.error("FROM diagnoses", RuntimeError("boom"))

    resp = client.get("/patient/medical-info/history")

    assert resp.status_code == 200
    assert render_template_mock.call_args.kwargs["history"] == []


def test_my_assigned_plans_db_unavailable(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.available = False

    resp = client.get("/patient/medical-info/my-diet-plans")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Database connection error.")]
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/my_assigned_plans.html"
    assert kwargs["assigned_plans_data"] == []


def test_my_assigned_plans_no_plans(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM user_diet_plans", rows=[])

    resp = client.get("/patient/medical-info/my-diet-plans")

    assert resp.status_code == 200
    assert flashes() == [("info", "You currently have no active diet plans assigned.")]
    assert render_template_mock.call_args.kwargs["assigned_plans_data"] == []


def test_my_assigned_plans_success_with_details(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    assignment = {"user_diet_plan_id": 7, "plan_id": 10, "plan_name": "Plan A"}
    plan = {"plan_id": 10, "plan_name": "Plan A", "description": "desc"}
    fake_db.on("FROM user_diet_plans", rows=[assignment])
    fake_db.on("FROM diet_plans dp", one=plan)
    fake_db.on("FROM diet_plan_meals", rows=[])
    fake_db.on("FROM diet_plan_food_items", rows=[])

    resp = client.get("/patient/medical-info/my-diet-plans")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/MedicalInfo/my_assigned_plans.html"
    assert kwargs["assigned_plans_data"] == [{
        "assignment_info": assignment,
        "plan_details": {"plan": plan, "meals": []},
    }]
    assert fake_db.params_for("FROM user_diet_plans") == [(3,)]


def test_my_assigned_plans_missing_details_uses_fallback(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    assignment = {"user_diet_plan_id": 7, "plan_id": 10, "plan_name": "Plan A"}
    fake_db.on("FROM user_diet_plans", rows=[assignment])
    fake_db.on("FROM diet_plans dp", rows=[])

    resp = client.get("/patient/medical-info/my-diet-plans")

    assert resp.status_code == 200
    details = render_template_mock.call_args.kwargs["assigned_plans_data"][0]["plan_details"]
    assert details == {
        "plan": {
            "plan_name": "Plan A",
            "description": "Details currently unavailable or plan is incomplete.",
        },
        "meals": [],
    }


def test_my_assigned_plans_db_error_and_unexpected_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("FROM user_diet_plans", mysql.connector.Error("boom"))

    resp = client.get("/patient/medical-info/my-diet-plans")

    assert resp.status_code == 200
    assert flashes() == [("danger", "Error loading your assigned diet plans.")]
    assert render_template_mock.call_args.kwargs["assigned_plans_data"] == []


def test_my_assigned_plans_unexpected_error(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.error("FROM user_diet_plans", RuntimeError("boom"))

    resp = client.get("/patient/medical-info/my-diet-plans")

    assert resp.status_code == 200
    assert flashes() == [("danger", "An unexpected error occurred while loading your diet plans.")]


# ---------------------------------------------------------------------------
# Patient messaging helpers
# ---------------------------------------------------------------------------

def test_get_patient_chats_success_without_filters(app, fake_db):
    chats = [{"chat_id": 1, "subject": "Hello"}]
    fake_db.on("FROM chats c JOIN doctors", rows=chats)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 25})
    with app.app_context():
        result = messaging_module.get_patient_chats(3, 1, 15)
    assert result == {"items": chats, "total": 25}
    assert fake_db.params_for("FROM chats c JOIN doctors") == [(3, 3, 15, 0)]
    assert "ORDER BY c.status = 'active' DESC" in fake_db.executed("FROM chats c JOIN doctors")[0]


def test_get_patient_chats_search_status_and_pagination(app, fake_db):
    fake_db.on("FROM chats c JOIN doctors", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})
    with app.app_context():
        result = messaging_module.get_patient_chats(3, 2, 10, "smith", "active")
    assert result == {"items": [], "total": 0}
    assert fake_db.params_for("FROM chats c JOIN doctors") == [
        (3, 3, "%smith%", "%smith%", "%smith%", "%smith%", "active", 10, 10)
    ]
    query = fake_db.executed("FROM chats c JOIN doctors")[0]
    assert "c.subject LIKE %s" in query
    assert "AND c.status = %s" in query


def test_get_patient_chats_ignores_unknown_status_filter(app, fake_db):
    fake_db.on("FROM chats c JOIN doctors", rows=[])
    with app.app_context():
        messaging_module.get_patient_chats(3, 1, 15, status_filter="archived")
    query = fake_db.executed("FROM chats c JOIN doctors")[0]
    assert "AND c.status = %s" not in query
    assert fake_db.params_for("FROM chats c JOIN doctors") == [(3, 3, 15, 0)]


def test_get_patient_chats_handles_db_error_and_no_total_row(app, fake_db):
    fake_db.error("FROM chats c JOIN doctors", mysql.connector.Error("boom"))
    with app.app_context():
        assert messaging_module.get_patient_chats(3, 1, 15) == {"items": [], "total": 0}

    fake_db.available = False
    with app.app_context():
        assert messaging_module.get_patient_chats(3, 1, 15) == {"items": [], "total": 0}


def test_get_chat_messages_for_patient_not_found(app, fake_db):
    fake_db.on("FROM chats c", one=None)
    with app.app_context():
        result = messaging_module.get_chat_messages_for_patient(9, 3, 1, 20)
    assert result == {
        "chat_info": None,
        "messages": [],
        "total_messages": 0,
        "authorized": False,
    }
    assert fake_db.executed("FROM chat_messages cm") == []


def test_get_chat_messages_for_patient_success_marks_read(app, fake_db):
    chat = {"chat_id": 9, "patient_id": 3, "subject": "Chat"}
    messages = [{"message_id": 1, "message_text": "Hi"}]
    fake_db.on("FROM chats c", one=chat)
    fake_db.on("FROM chat_messages cm", rows=messages)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 25})
    fake_db.on("UPDATE chat_messages", rowcount=1)

    with app.app_context():
        result = messaging_module.get_chat_messages_for_patient(9, 3, 2, 20)

    assert result == {
        "chat_info": chat,
        "messages": messages,
        "total_messages": 25,
        "authorized": True,
    }
    assert fake_db.params_for("FROM chats c") == [(9, 3)]
    assert fake_db.params_for("FROM chat_messages cm") == [(9, 20, 20)]
    assert fake_db.params_for("UPDATE chat_messages") == [(9, 3)]
    assert len(fake_db.connections) == 2
    assert all(c.closed for c in fake_db.connections)
    assert all(c.autocommit is False for c in fake_db.connections)


def test_get_chat_messages_for_patient_no_messages_does_not_mark_read(app, fake_db):
    chat = {"chat_id": 9, "patient_id": 3}
    fake_db.on("FROM chats c", one=chat)
    fake_db.on("FROM chat_messages cm", rows=[])
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 0})

    with app.app_context():
        result = messaging_module.get_chat_messages_for_patient(9, 3, 1, 20)

    assert result == {
        "chat_info": chat,
        "messages": [],
        "total_messages": 0,
        "authorized": True,
    }
    assert fake_db.executed("UPDATE chat_messages") == []
    assert len(fake_db.connections) == 1


def test_get_chat_messages_for_patient_error_invalidates_authorization(app, fake_db):
    chat = {"chat_id": 9, "patient_id": 3}
    fake_db.on("FROM chats c", one=chat)
    fake_db.error("FROM chat_messages cm", mysql.connector.Error("boom"))

    with app.app_context():
        result = messaging_module.get_chat_messages_for_patient(9, 3, 1, 20)

    assert result["chat_info"] == chat
    assert result["messages"] == []
    assert result["total_messages"] == 0
    assert result["authorized"] is False
    assert fake_db.connections[0].closed


def test_mark_messages_as_read_pm_success_and_restores_autocommit(fake_db):
    conn = fake_db.new_connection()
    fake_db.on("UPDATE chat_messages", rowcount=2)

    assert messaging_module.mark_messages_as_read_pm(9, 3, conn) is True
    assert fake_db.params_for("UPDATE chat_messages") == [(9, 3)]
    assert conn.autocommit is False
    assert conn.commits == 0


def test_mark_messages_as_read_pm_invalid_connections(fake_db):
    assert messaging_module.mark_messages_as_read_pm(9, 3, None) is False
    conn = fake_db.new_connection()
    conn.close()
    assert messaging_module.mark_messages_as_read_pm(9, 3, conn) is False
    assert fake_db.queries == []


def test_mark_messages_as_read_pm_error_restores_autocommit(fake_db):
    conn = fake_db.new_connection()
    conn.autocommit = False
    fake_db.error("UPDATE chat_messages", mysql.connector.Error("boom"))

    assert messaging_module.mark_messages_as_read_pm(9, 3, conn) is False
    assert conn.autocommit is False


def test_add_message_from_patient_success(fake_db):
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=42)
    fake_db.on("UPDATE chats", rowcount=1)

    message_id, error = messaging_module.add_message_from_patient(9, 3, "Hello")

    assert message_id == 42
    assert error is None
    assert fake_db.params_for("SELECT 1 FROM chats") == [(9, 3)]
    assert fake_db.params_for("INSERT INTO chat_messages") == [(9, 3, "Hello")]
    assert fake_db.params_for("UPDATE chats") == [(9,)]
    conn = fake_db.connections[0]
    assert conn.transactions == 1
    assert conn.commits == 1
    assert conn.closed


def test_add_message_from_patient_rejects_inactive_or_unauthorized_chat(fake_db):
    fake_db.on("SELECT 1 FROM chats", rows=[])

    message_id, error = messaging_module.add_message_from_patient(9, 3, "Hello")

    assert message_id is None
    assert error == "Cannot send message to this chat. It may be closed or you are not a participant."
    assert fake_db.executed("INSERT INTO chat_messages") == []
    assert fake_db.connections[0].commits == 0


def test_add_message_from_patient_missing_message_id_rolls_back(fake_db):
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=0)

    message_id, error = messaging_module.add_message_from_patient(9, 3, "Hello")

    assert message_id is None
    assert error == "Database error: Failed to insert patient message, no message_id returned."
    assert fake_db.executed("UPDATE chats") == []
    assert fake_db.connections[0].rollbacks == 1


def test_add_message_from_patient_db_error_rolls_back(fake_db):
    fake_db.error("SELECT 1 FROM chats", mysql.connector.Error("boom"))

    message_id, error = messaging_module.add_message_from_patient(9, 3, "Hello")

    assert message_id is None
    assert error == "Database error: boom"
    assert fake_db.connections[0].rollbacks == 1


def test_add_message_from_patient_unexpected_error_rolls_back(fake_db):
    fake_db.error("SELECT 1 FROM chats", RuntimeError("boom"))

    message_id, error = messaging_module.add_message_from_patient(9, 3, "Hello")

    assert message_id is None
    assert error == "An unexpected error occurred."
    assert fake_db.connections[0].rollbacks == 1


# ---------------------------------------------------------------------------
# Patient messaging routes
# ---------------------------------------------------------------------------

def test_list_my_chats_success(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    chats = [{"chat_id": 1, "subject": "Hello"}]
    fake_db.on("FROM chats c JOIN doctors", rows=chats)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 40})

    resp = client.get("/patient/messages/?page=2&search=smith&status=active")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Messaging/patient_chat_list.html"
    assert kwargs["chats"] == chats
    assert kwargs["current_page"] == 2
    assert kwargs["total_pages"] == 3
    assert kwargs["search_term"] == "smith"
    assert kwargs["status_filter"] == "active"
    assert kwargs["chat_statuses"] == ["active", "pending", "closed"]
    assert fake_db.params_for("FROM chats c JOIN doctors") == [
        (3, 3, "%smith%", "%smith%", "%smith%", "%smith%", "active", 15, 15)
    ]


def test_list_my_chats_defaults_and_db_failure(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    fake_db.available = False

    resp = client.get("/patient/messages/")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Messaging/patient_chat_list.html"
    assert kwargs["chats"] == []
    assert kwargs["current_page"] == 1
    assert kwargs["total_pages"] == 0
    assert kwargs["search_term"] == ""
    assert kwargs["status_filter"] == ""


def test_view_patient_chat_not_found_redirects_with_flash(client, login_as, fake_db, render_template_mock, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM chats c", one=None)

    resp = client.get("/patient/messages/chat/9")

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/messages/")
    assert flashes() == [("warning", "Chat not found or you are not authorized to view it.")]
    assert render_template_mock.call_count == 0


def test_view_patient_chat_messages_error_redirects(client, login_as, fake_db, flashes):
    login_as("patient", user_id=3)
    fake_db.on("FROM chats c", one={"chat_id": 9, "patient_id": 3})
    fake_db.error("FROM chat_messages cm", mysql.connector.Error("boom"))

    resp = client.get("/patient/messages/chat/9")

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/patient/messages/")
    assert flashes() == [("warning", "Chat not found or you are not authorized to view it.")]


def test_view_patient_chat_success(client, login_as, fake_db, render_template_mock):
    login_as("patient", user_id=3)
    chat = {"chat_id": 9, "subject": "Chat", "doctor_first_name": "Doc"}
    messages = [{"message_id": 1, "message_text": "Hi"}]
    fake_db.on("FROM chats c", one=chat)
    fake_db.on("FROM chat_messages cm", rows=messages)
    fake_db.on("SELECT FOUND_ROWS()", one={"total": 25})
    fake_db.on("UPDATE chat_messages", rowcount=1)

    resp = client.get("/patient/messages/chat/9?page=2")

    assert resp.status_code == 200
    template, kwargs = _render_call(render_template_mock)
    assert template == "Patient_Portal/Messaging/patient_chat_view.html"
    assert kwargs["chat"] == chat
    assert kwargs["messages"] == messages
    assert kwargs["current_message_page"] == 2
    assert kwargs["total_message_pages"] == 2
    assert kwargs["chat_id"] == 9
    assert fake_db.params_for("FROM chat_messages cm") == [(9, 20, 20)]
    assert fake_db.params_for("UPDATE chat_messages") == [(9, 3)]


def test_send_patient_message_empty_text(client, login_as, fake_db):
    login_as("patient", user_id=3)
    resp = client.post("/patient/messages/chat/9/send", data={"message_text": "   "})
    assert resp.status_code == 400
    assert resp.get_json() == {"success": False, "message": "Message text cannot be empty."}
    assert fake_db.queries == []


def test_send_patient_message_success(client, login_as, fake_db):
    login_as("patient", user_id=3)
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=42)
    fake_db.on("UPDATE chats", rowcount=1)
    sent_at = datetime(2024, 1, 2, 10, 30, 0)
    fake_db.on("SELECT * FROM chat_messages", one={
        "message_id": 42,
        "chat_id": 9,
        "sender_id": 3,
        "message_text": " Hello ",
        "sent_at": sent_at,
    })

    resp = client.post("/patient/messages/chat/9/send", data={"message_text": " Hello "})

    assert resp.status_code == 200
    assert resp.get_json() == {
        "success": True,
        "message": "Message sent successfully.",
        "message_id": 42,
        "new_message_data": {
            "message_id": 42,
            "chat_id": 9,
            "sender_id": 3,
            "message_text": " Hello ",
            "sent_at": sent_at.isoformat(),
        },
    }
    assert fake_db.params_for("INSERT INTO chat_messages") == [(9, 3, "Hello")]
    assert fake_db.params_for("SELECT * FROM chat_messages") == [(42,)]


def test_send_patient_message_unauthorized_chat_returns_500(client, login_as, fake_db):
    login_as("patient", user_id=3)
    fake_db.on("SELECT 1 FROM chats", rows=[])

    resp = client.post("/patient/messages/chat/9/send", data={"message_text": "Hello"})

    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "Failed to send message: Cannot send message to this chat. It may be closed or you are not a participant.",
    }


def test_send_patient_message_db_error_returns_500(client, login_as, fake_db):
    login_as("patient", user_id=3)
    fake_db.error("SELECT 1 FROM chats", mysql.connector.Error("boom"))

    resp = client.post("/patient/messages/chat/9/send", data={"message_text": "Hello"})

    assert resp.status_code == 500
    assert resp.get_json() == {
        "success": False,
        "message": "Failed to send message: Database error: boom",
    }


def test_send_patient_message_fetch_new_message_failure_still_succeeds(client, login_as, fake_db):
    login_as("patient", user_id=3)
    fake_db.on("SELECT 1 FROM chats", one=(1,))
    fake_db.on("INSERT INTO chat_messages", lastrowid=42)
    fake_db.on("UPDATE chats", rowcount=1)
    fake_db.error("SELECT * FROM chat_messages", mysql.connector.Error("fetch boom"))

    resp = client.post("/patient/messages/chat/9/send", data={"message_text": "Hello"})

    assert resp.status_code == 200
    assert resp.get_json() == {
        "success": True,
        "message": "Message sent successfully.",
        "message_id": 42,
        "new_message_data": None,
    }


# ---------------------------------------------------------------------------
# User alerts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    (None, "Now or Past"),
    ("soon", "Now or Past"),
    (60, "Now or Past"),
    (timedelta(seconds=-1), "Now or Past"),
    (timedelta(seconds=0), "Soon"),
    (timedelta(seconds=30), "Soon"),
    (timedelta(minutes=1), "1 min left"),
    (timedelta(minutes=5), "5 mins left"),
    (timedelta(hours=1), "1 hour left"),
    (timedelta(hours=2), "2 hours left"),
    (timedelta(hours=2, minutes=3), "2 hours, 3 mins left"),
    (timedelta(days=1), "1 day left"),
    (timedelta(days=1, minutes=1), "1 day, 1 min left"),
    (timedelta(days=2, hours=3, minutes=4), "2 days, 3 hours, 4 mins left"),
    (timedelta(hours=25), "1 day, 1 hour left"),
])
def test_format_time_left(value, expected):
    assert alerts_module.format_time_left(value) == expected


class _FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2030, 1, 1, 10, 0, 0)


def test_upcoming_appointments_alert_requires_login(client):
    resp = client.get("/api/user-alerts/upcoming-appointments-alert")
    _assert_login_redirect(resp)


@pytest.mark.parametrize("role", ["admin", "nutritionist"])
def test_upcoming_appointments_alert_other_roles_return_empty(client, login_as, fake_db, role):
    login_as(role, user_id=9)
    resp = client.get("/api/user-alerts/upcoming-appointments-alert")
    assert resp.status_code == 200
    assert resp.get_json() == {"upcoming_alerts": []}
    assert fake_db.queries == []
    assert fake_db.connections == []


def test_upcoming_appointments_alert_date_row_success(client, login_as, fake_db, monkeypatch):
    login_as("patient", user_id=3)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fake_db.on("FROM appointments a", rows=[{
        "appointment_id": 101,
        "appointment_date": date(2030, 1, 1),
        "start_time": time(11, 30, 0),
        "appointment_type": "Consultation",
        "location_name": "Room 1",
    }])

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 200
    alerts = resp.get_json()["upcoming_alerts"]
    assert [a["appointment_id"] for a in alerts] == [101]
    assert alerts[0]["datetime_iso"] == "2030-01-01T11:30:00"
    assert fake_db.params_for("FROM appointments a") == [
        ("2030-01-01 10:00:00", "2030-01-02 10:00:00", 3)
    ]
    assert fake_db.connections[0].closed


def test_upcoming_appointments_alert_timedelta_start_time_success(client, login_as, fake_db, monkeypatch):
    login_as("patient", user_id=3)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fixed_now_datetime = _FixedDateTime(2030, 1, 1, 0, 0, 0)
    fake_db.on("FROM appointments a", rows=[{
        "appointment_id": 102,
        "appointment_date": fixed_now_datetime,
        "start_time": timedelta(hours=11, minutes=30),
    }])

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 200
    alerts = resp.get_json()["upcoming_alerts"]
    assert [a["appointment_id"] for a in alerts] == [102]
    assert alerts[0]["datetime_iso"] == "2030-01-01T11:30:00"
    assert fake_db.connections[0].closed


def test_upcoming_appointments_alert_datetime_branch_success(client, login_as, fake_db, monkeypatch):
    """Exercise the success path using datetime appointment dates and time start times."""
    login_as("patient", user_id=3)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fixed_now_datetime = _FixedDateTime(2030, 1, 1, 0, 0, 0)
    fake_db.on("FROM appointments a", rows=[
        {
            "appointment_id": 101,
            "appointment_date": fixed_now_datetime,
            "start_time": time(11, 30, 0),
            "appointment_type": "Consultation",
            "location_name": "Room 1",
        },
        {
            "appointment_id": 102,
            "appointment_date": fixed_now_datetime,
            "start_time": time(12, 0, 0),
        },
        {
            "appointment_id": 103,
            "appointment_date": fixed_now_datetime,
            "start_time": time(9, 0, 0),
        },
    ])

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 200
    data = resp.get_json()
    assert [a["appointment_id"] for a in data["upcoming_alerts"]] == [101, 102]
    assert data["upcoming_alerts"][0] == {
        "appointment_id": 101,
        "type": "Consultation",
        "location": "Room 1",
        "datetime_iso": "2030-01-01T11:30:00",
        "time_left_str": "1 hour, 30 mins left",
        "time_left_seconds": 5400.0,
    }
    assert data["upcoming_alerts"][1] == {
        "appointment_id": 102,
        "type": "Appointment",
        "location": "N/A",
        "datetime_iso": "2030-01-01T12:00:00",
        "time_left_str": "2 hours left",
        "time_left_seconds": 7200.0,
    }
    query = fake_db.executed("FROM appointments a")[0]
    assert "AND a.patient_id = %s" in query
    assert fake_db.params_for("FROM appointments a") == [
        ("2030-01-01 10:00:00", "2030-01-02 10:00:00", 3)
    ]


def test_upcoming_appointments_alert_doctor_query(client, login_as, fake_db, monkeypatch):
    login_as("doctor", user_id=2)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fake_db.on("FROM appointments a", rows=[{
        "appointment_id": 201,
        "appointment_date": _FixedDateTime(2030, 1, 1, 0, 0, 0),
        "start_time": time(11, 0, 0),
        "appointment_type": "Checkup",
        "location_name": "Clinic",
    }])

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 200
    alerts = resp.get_json()["upcoming_alerts"]
    assert [a["appointment_id"] for a in alerts] == [201]
    assert alerts[0]["time_left_str"] == "1 hour left"
    query = fake_db.executed("FROM appointments a")[0]
    assert "AND a.doctor_id = %s" in query
    assert fake_db.params_for("FROM appointments a") == [
        ("2030-01-01 10:00:00", "2030-01-02 10:00:00", 2)
    ]


def test_upcoming_appointments_alert_no_appointments(client, login_as, fake_db, monkeypatch):
    login_as("patient", user_id=3)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fake_db.on("FROM appointments a", rows=[])

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 200
    assert resp.get_json() == {"upcoming_alerts": []}


@pytest.mark.parametrize("error,expected", [
    (mysql.connector.Error("boom"), {"error": "Database error"}),
    (RuntimeError("boom"), {"error": "An unexpected error occurred"}),
])
def test_upcoming_appointments_alert_errors(client, login_as, fake_db, monkeypatch, error, expected):
    login_as("patient", user_id=3)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fake_db.error("FROM appointments a", error)

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 500
    assert resp.get_json() == expected
    assert fake_db.connections[0].closed


def test_upcoming_appointments_alert_db_unavailable(client, login_as, fake_db, monkeypatch):
    login_as("patient", user_id=3)
    monkeypatch.setattr(alerts_module, "datetime", _FixedDateTime)
    fake_db.available = False

    resp = client.get("/api/user-alerts/upcoming-appointments-alert")

    assert resp.status_code == 500
    assert resp.get_json() == {"error": "Database error"}
    assert fake_db.connections == []
