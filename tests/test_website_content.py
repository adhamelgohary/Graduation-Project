"""Tests for public Website content routes and helpers.

Covers:
    routes/Website/home.py
    routes/Website/department.py
    routes/Website/disease_info.py
    routes/Website/doctor.py
    routes/Website/vaccines.py
"""

import os

import mysql.connector
import pytest

from routes.Website import department as department_module
from routes.Website import disease_info as disease_module
from routes.Website import doctor as doctor_module
from routes.Website import home as home_module
from routes.Website import vaccines as vaccines_module


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _single_render(mock):
    """Return (template_name, context_kwargs) for a single render_template call."""
    assert mock.call_count == 1
    args, kwargs = mock.call_args
    assert len(args) == 1
    return args[0], kwargs


@pytest.fixture(autouse=True)
def _app_context(app):
    """Push a request context so helpers can use current_app and url_for."""
    with app.test_request_context("/"):
        yield


def _condition_row(**overrides):
    """Minimal condition row used by disease_info / department helpers."""
    row = {
        "condition_id": 1,
        "condition_name": "Influenza",
        "name": "Influenza",
        "department_id": 10,
        "department_name": "Cardiology",
        "specialization_id": 20,
        "specialization_name": "Electrophysiology",
        "condition_image_filename": None,
        "condition_video_filename": None,
        "self_treatable": None,
        "description": "Short description.",
        "regular_symptoms_text": None,
        "emergency_symptoms_text": None,
        "causes_text": None,
        "complications_text": None,
        "risk_factors_text": None,
        "treatment_protocols_text": None,
        "diagnosis_details": None,
        "testing_details": None,
        "overview": "Short overview.",
        "educational_content": "Learn more.",
    }
    row.update(overrides)
    return row


def _doctor_profile_row(**overrides):
    row = {
        "user_id": 7,
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane@example.com",
        "phone": "123456",
        "profile_photo_url": "doctor_photos/jane.jpg",
        "biography": "A doctor biography.",
        "accepting_new_patients": 1,
        "clinic_address": "1 Main St",
        "clinic_city": "Cairo",
        "clinic_state": "CA",
        "clinic_zip_code": "12345",
        "clinic_phone": "555-0100",
        "certifications": "MD",
        "medical_school": "Medical School",
        "graduation_year": 2010,
        "specialization_name": "Cardiology",
        "specialization_description": "Heart care",
        "department_name": "Cardiology",
        "department_description": "Heart department",
    }
    row.update(overrides)
    return row


# ===========================================================================
# home.py
# ===========================================================================

class TestGetAllDepartmentsFromDb:
    def test_builds_image_urls_using_basename_and_placeholder(self, fake_db):
        fake_db.on(
            "FROM departments",
            rows=[
                {
                    "department_id": 1,
                    "name": "Cardiology",
                    "description": "Heart",
                    "image_filename": "/old/path/heart.jpg",
                },
                {
                    "department_id": 2,
                    "name": "Neurology",
                    "description": "Brain",
                    "image_filename": None,
                },
                {
                    "department_id": 3,
                    "name": "Dental",
                    "description": "Teeth",
                    "image_filename": "",
                },
            ],
        )

        result = home_module.get_all_departments_from_db()

        assert result[0]["image_url"] == "uploads/department_images/heart.jpg"
        assert result[1]["image_url"] == "images/placeholder.jpg"
        assert result[2]["image_url"] == "images/placeholder.jpg"
        sql = fake_db.executed("FROM departments")[0]
        assert "ORDER BY name ASC" in sql
        assert fake_db.params_for("FROM departments") == [None]
        assert fake_db.connections[-1].closed is True

    def test_returns_empty_list_when_no_rows(self, fake_db):
        fake_db.on("FROM departments", rows=[])
        assert home_module.get_all_departments_from_db() == []
        assert fake_db.connections[-1].closed is True

    def test_returns_empty_list_when_database_unavailable(self, fake_db):
        fake_db.available = False
        assert home_module.get_all_departments_from_db() == []

    def test_returns_empty_list_when_connection_not_connected(self, monkeypatch):
        from unittest.mock import MagicMock

        conn = MagicMock()
        conn.is_connected.return_value = False
        monkeypatch.setattr(home_module, "get_db_connection", lambda: conn)

        assert home_module.get_all_departments_from_db() == []
        conn.cursor.assert_not_called()
        conn.close.assert_not_called()

    def test_swallows_mysql_error_on_column_1054(self, fake_db):
        fake_db.error(
            "FROM departments",
            mysql.connector.Error(errno=1054, msg="Unknown column 'image_filename'"),
        )
        assert home_module.get_all_departments_from_db() == []
        assert fake_db.connections[-1].closed is True

    def test_swallows_other_mysql_error(self, fake_db):
        fake_db.error("FROM departments", mysql.connector.Error("boom"))
        assert home_module.get_all_departments_from_db() == []
        assert fake_db.connections[-1].closed is True

    def test_swallows_connection_error_from_get_db_connection(self, fake_db):
        fake_db.connect_error = mysql.connector.Error("cannot connect")
        assert home_module.get_all_departments_from_db() == []

    def test_swallows_unexpected_error_while_processing_rows(self, fake_db):
        fake_db.on("FROM departments", rows=[42])  # non-dict row -> .get raises
        assert home_module.get_all_departments_from_db() == []
        assert fake_db.connections[-1].closed is True


class TestHomeIndex:
    def test_index_renders_home_template(self, client, render_template_mock):
        response = client.get("/")

        assert response.status_code == 200
        assert response.data == b"RENDERED"
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/home.html"
        assert kwargs == {}


# ===========================================================================
# department.py
# ===========================================================================

class TestDepartmentCreateSnippet:
    @pytest.mark.parametrize(
        "text,max_length,indicator,expected",
        [
            (None, 10, "...", (None, False)),
            ("", 10, "...", ("", False)),
            ("short", 10, "...", ("short", False)),
            ("exactly10x", 10, "...", ("exactly10x", False)),
            # sentence boundary: '.' at index 8 > 0.7 * 10
            ("abcdefgh. ijklmnop", 10, "...", ("abcdefgh.", True)),
            # '.' at index 7 IS > 6 -> sentence boundary
            ("abcdefg.hijklmnop", 10, "...", ("abcdefg.", True)),
            # space boundary at index 8 > 7.0
            ("abcdefgh ijklmnop", 10, "...", ("abcdefgh...", True)),
            # no boundary -> hard cut at max_length + indicator
            ("abcdefghijklmnop", 10, "...", ("abcdefghij...", True)),
            # custom indicator
            ("abcdefghijkl", 8, " [more]", ("abcdefgh [more]", True)),
        ],
    )
    def test_create_snippet(self, text, max_length, indicator, expected):
        assert department_module.create_snippet(text, max_length, indicator) == expected


class TestGetDepartmentById:
    def test_success_with_image_url_and_cardiology_branch(
        self, app, fake_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", str(tmp_path))
        received = []
        monkeypatch.setattr(
            department_module,
            "get_relative_path_for_db",
            lambda path: received.append(path) or "uploads/department_images/heart.jpg",
        )
        fake_db.on(
            "SELECT * FROM departments WHERE department_id",
            one={
                "department_id": 5,
                "name": "Cardiology",
                "description": "Heart",
                "image_filename": "/old/heart.jpg",
            },
        )

        result = department_module.get_department_by_id(5)

        assert result["image_url"] == "/static/uploads/department_images/heart.jpg"
        assert result["specific_css"] == "Website/Departments/cardio.css"
        assert result["hero_icon"] == "fa-heart-pulse"
        assert result["hero_highlight"] == "Cardiology"
        assert result["hero_main"] == "Rhythm"
        assert received == [os.path.join(str(tmp_path), "heart.jpg")]
        assert fake_db.params_for("FROM departments WHERE department_id") == [(5,)]
        assert fake_db.connections[-1].closed is True

    def test_image_relative_path_none_uses_placeholder(
        self, app, fake_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", str(tmp_path))
        monkeypatch.setattr(department_module, "get_relative_path_for_db", lambda path: None)
        fake_db.on(
            "SELECT * FROM departments WHERE department_id",
            one={"department_id": 5, "name": "Neurology", "image_filename": "brain.png"},
        )

        result = department_module.get_department_by_id(5)

        assert result["image_url"] == "/static/images/departments/placeholder.jpg"

    def test_missing_image_filename_uses_placeholder(self, app, fake_db):
        fake_db.on(
            "SELECT * FROM departments WHERE department_id",
            one={"department_id": 5, "name": "Neurology", "image_filename": None},
        )

        result = department_module.get_department_by_id(5)

        assert result["image_url"] == "/static/images/departments/placeholder.jpg"

    def test_missing_upload_config_uses_placeholder(
        self, app, fake_db, monkeypatch
    ):
        monkeypatch.delitem(app.config, "UPLOAD_FOLDER_DEPARTMENTS", raising=False)
        fake_db.on(
            "SELECT * FROM departments WHERE department_id",
            one={"department_id": 5, "name": "Neurology", "image_filename": "brain.png"},
        )

        result = department_module.get_department_by_id(5)

        assert result["image_url"] == "/static/images/departments/placeholder.jpg"

    @pytest.mark.parametrize(
        "name,expected_css,expected_icon,expected_highlight,expected_main",
        [
            ("Cardiology", "Website/Departments/cardio.css", "fa-heart-pulse", "Cardiology", "Rhythm"),
            ("Neurology", "Website/Departments/neuro.css", "fa-brain", "Neurology", "Insight"),
            ("Orthopedics", "Website/Departments/ortho.css", "fa-bone", "Orthopedics", "Mobility"),
            ("Dermatology", "Website/Departments/derma.css", "fa-skin", "Dermatology", "Radiance"),
        ],
    )
    def test_known_department_theme_branches(
        self,
        fake_db,
        name,
        expected_css,
        expected_icon,
        expected_highlight,
        expected_main,
    ):
        fake_db.on(
            "SELECT * FROM departments WHERE department_id",
            one={"department_id": 5, "name": name, "image_filename": None},
        )

        result = department_module.get_department_by_id(5)

        assert result["specific_css"] == expected_css
        assert result["hero_icon"] == expected_icon
        assert result["hero_highlight"] == expected_highlight
        assert result["hero_main"] == expected_main
        assert "hero_images" not in result

    def test_generic_department_branch(self, fake_db):
        fake_db.on(
            "SELECT * FROM departments WHERE department_id",
            one={"department_id": 5, "name": "General Medicine", "image_filename": None},
        )

        result = department_module.get_department_by_id(5)

        assert result["specific_css"] == "Website/generic_department.css"
        assert result["hero_icon"] == "fa-stethoscope"
        assert result["hero_highlight"] == "General Medicine"
        assert result["hero_main"] == "Care"
        assert result["hero_images"] == []

    def test_not_found_returns_none(self, fake_db):
        fake_db.on("SELECT * FROM departments WHERE department_id", one=None)

        assert department_module.get_department_by_id(999) is None

    def test_no_connection_returns_none(self, fake_db):
        fake_db.available = False
        assert department_module.get_department_by_id(5) is None

    def test_database_error_returns_none(self, fake_db):
        fake_db.error(
            "SELECT * FROM departments WHERE department_id",
            mysql.connector.Error("boom"),
        )
        assert department_module.get_department_by_id(5) is None
        assert fake_db.connections[-1].closed is True


class TestGetConditionsByDepartment:
    def test_success_processes_images_video_and_snippet(
        self, app, fake_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_CONDITIONS", str(tmp_path))
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_CONDITION_VIDEOS", str(tmp_path))
        received = []

        def fake_relative(path):
            received.append(path)
            if path.endswith(".mp4"):
                return "uploads/condition_videos/arrhythmia.mp4"
            return "uploads/condition_images/arrhythmia.png"

        monkeypatch.setattr(department_module, "get_relative_path_for_db", fake_relative)
        long_description = "D" * 150
        fake_db.on(
            "FROM conditions c",
            rows=[
                {
                    "condition_id": 1,
                    "condition_name": "Arrhythmia",
                    "description": long_description,
                    "condition_image_filename": "/old/arrhythmia.png",
                    "condition_video_filename": "uploads/condition_videos/arrhythmia.mp4",
                    "specialization_name": "Electrophysiology",
                },
                {
                    "condition_id": 2,
                    "condition_name": "Short Condition",
                    "description": "Short text.",
                    "condition_image_filename": None,
                    "condition_video_filename": None,
                    "specialization_name": None,
                },
            ],
        )

        result = department_module.get_conditions_by_department(7)

        first, second = result
        assert first["name"] == "Arrhythmia"
        assert first["image_url"] == "/static/uploads/condition_images/arrhythmia.png"
        assert first["video_url"] == "/static/uploads/condition_videos/arrhythmia.mp4"
        assert first["short_description"] == department_module.create_snippet(long_description, 100)[0]
        assert first["short_description"].endswith("...")
        assert received == [
            os.path.join(str(tmp_path), "arrhythmia.png"),
            os.path.join(str(tmp_path), "arrhythmia.mp4"),
        ]

        assert second["name"] == "Short Condition"
        assert second["image_url"] == "/static/images/conditions/disease_placeholder.png"
        assert second["video_url"] is None
        assert second["short_description"] == "Short text."

        assert fake_db.params_for("FROM conditions c") == [(7,)]
        sql = fake_db.executed("FROM conditions c")[0]
        assert "ORDER BY c.condition_name ASC" in sql
        assert "LIKE %s" not in sql
        assert fake_db.connections[-1].closed is True

    def test_search_term_adds_three_lower_parameters(self, fake_db):
        fake_db.on("FROM conditions c", rows=[])

        result = department_module.get_conditions_by_department(7, search_term="HeArt")

        assert result == []
        assert fake_db.params_for("FROM conditions c") == [
            (7, "%heart%", "%heart%", "%heart%")
        ]
        sql = fake_db.executed("FROM conditions c")[0]
        assert "LOWER(c.condition_name) LIKE %s" in sql
        assert "LOWER(c.description) LIKE %s" in sql
        assert "LOWER(s.name) LIKE %s" in sql

    def test_empty_search_term_is_ignored(self, fake_db):
        fake_db.on("FROM conditions c", rows=[])

        department_module.get_conditions_by_department(7, search_term="")

        assert fake_db.params_for("FROM conditions c") == [(7,)]
        assert "LIKE %s" not in fake_db.executed("FROM conditions c")[0]

    def test_relative_path_none_uses_placeholders_for_image_and_video(
        self, app, fake_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_CONDITIONS", str(tmp_path))
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_CONDITION_VIDEOS", str(tmp_path))
        monkeypatch.setattr(department_module, "get_relative_path_for_db", lambda path: None)
        fake_db.on(
            "FROM conditions c",
            rows=[
                {
                    "condition_id": 1,
                    "condition_name": "X",
                    "description": "Short.",
                    "condition_image_filename": "x.png",
                    "condition_video_filename": "uploads/condition_videos/x.mp4",
                }
            ],
        )

        result = department_module.get_conditions_by_department(7)[0]

        assert result["image_url"] == "/static/images/conditions/disease_placeholder.png"
        assert result["video_url"] is None

    def test_missing_video_config_leaves_video_url_none(
        self, app, fake_db, monkeypatch
    ):
        monkeypatch.delitem(app.config, "UPLOAD_FOLDER_CONDITION_VIDEOS", raising=False)
        fake_db.on(
            "FROM conditions c",
            rows=[
                {
                    "condition_id": 1,
                    "condition_name": "X",
                    "description": "Short.",
                    "condition_image_filename": None,
                    "condition_video_filename": "uploads/condition_videos/x.mp4",
                }
            ],
        )

        result = department_module.get_conditions_by_department(7)[0]

        assert result["image_url"] == "/static/images/conditions/disease_placeholder.png"
        assert result["video_url"] is None

    def test_missing_upload_config_uses_placeholder(self, app, fake_db, monkeypatch):
        monkeypatch.delitem(app.config, "UPLOAD_FOLDER_CONDITIONS", raising=False)
        fake_db.on(
            "FROM conditions c",
            rows=[
                {
                    "condition_id": 1,
                    "condition_name": "X",
                    "description": "Short.",
                    "condition_image_filename": "x.png",
                    "condition_video_filename": None,
                }
            ],
        )

        result = department_module.get_conditions_by_department(7)[0]

        assert result["image_url"] == "/static/images/conditions/disease_placeholder.png"
        assert result["video_url"] is None

    def test_no_connection_returns_empty_list(self, fake_db):
        fake_db.available = False
        assert department_module.get_conditions_by_department(7) == []

    def test_database_error_returns_empty_list(self, fake_db):
        fake_db.error("FROM conditions c", mysql.connector.Error("boom"))
        assert department_module.get_conditions_by_department(7) == []
        assert fake_db.connections[-1].closed is True

    def test_unexpected_row_error_returns_empty_list(self, fake_db):
        fake_db.on("FROM conditions c", rows=[42])
        assert department_module.get_conditions_by_department(7) == []
        assert fake_db.connections[-1].closed is True


class TestGetConditionDetailsById:
    ALL_SNIPPET_FIELDS = [
        "description",
        "overview",
        "symptoms_text",
        "causes_text",
        "diagnosis_details",
        "testing_details",
        "treatment_options",
        "prevention_tips",
        "prognosis",
        "management_lifestyle",
        "when_to_see_doctor",
        "emergency_info",
        "educational_content",
    ]

    def test_success_populates_all_snippets_and_cardiology_theme(
        self, app, fake_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_CONDITIONS", str(tmp_path))
        received = []
        monkeypatch.setattr(
            department_module,
            "get_relative_path_for_db",
            lambda path: received.append(path) or "uploads/condition_images/arrhythmia.png",
        )
        long_text = "A" * 300
        fake_db.on(
            "FROM conditions c",
            one={
                "condition_id": 3,
                "name": "Arrhythmia",
                "department_id": 10,
                "department_name": "Cardiology",
                "specialization_name": "Electrophysiology",
                "condition_image_filename": "/old/arrhythmia.png",
                "description": long_text,
                "overview": "Overview short.",
                "self_treatable": True,
            },
        )

        result = department_module.get_condition_details_by_id(3)

        assert result["name"] == "Arrhythmia"
        assert result["department_name"] == "Cardiology"
        assert result["image_url"] == "/static/uploads/condition_images/arrhythmia.png"
        assert result["specific_css"] == "Website/Conditions/cardiodisease.css"
        assert result["self_treatable_display"] == "Yes"
        assert received == [os.path.join(str(tmp_path), "arrhythmia.png")]

        assert result["description_snippet"] == department_module.create_snippet(long_text, 250)[0]
        assert result["description_has_more"] is True
        assert result["overview_snippet"] == "Overview short."
        assert result["overview_has_more"] is False
        for field in self.ALL_SNIPPET_FIELDS:
            assert f"{field}_snippet" in result
            assert f"{field}_has_more" in result
            if field not in {"description", "overview"}:
                assert result[f"{field}_snippet"] is None
                assert result[f"{field}_has_more"] is False

        assert fake_db.params_for("FROM conditions c") == [(3,)]
        assert fake_db.connections[-1].closed is True

    @pytest.mark.parametrize(
        "dept_name,expected_css",
        [
            ("Cardiology", "Website/Conditions/cardiodisease.css"),
            ("Neurology", "Website/Conditions/neurodisease.css"),
            ("Orthopedics", "Website/Conditions/orthodisease.css"),
            ("Dermatology", "Website/Conditions/dermadisease.css"),
            ("General", "Website/Conditions/generic_disease.css"),
            (None, "Website/Conditions/generic_disease.css"),
        ],
    )
    def test_department_specific_css_branches(self, fake_db, dept_name, expected_css):
        fake_db.on(
            "FROM conditions c",
            one={"condition_id": 3, "name": "X", "department_name": dept_name},
        )

        result = department_module.get_condition_details_by_id(3)

        assert result["specific_css"] == expected_css

    @pytest.mark.parametrize(
        "self_treatable,expected",
        [
            (True, "Yes"),
            (1, "Yes"),
            (False, "No"),
            (0, "No"),
            (None, "N/A"),
        ],
    )
    def test_self_treatable_display_branches(
        self, fake_db, self_treatable, expected
    ):
        fake_db.on(
            "FROM conditions c",
            one={
                "condition_id": 3,
                "name": "X",
                "department_name": "Cardiology",
                "self_treatable": self_treatable,
            },
        )

        result = department_module.get_condition_details_by_id(3)

        assert result["self_treatable_display"] == expected

    def test_relative_path_none_uses_condition_placeholder(self, app, fake_db, monkeypatch):
        monkeypatch.setattr(department_module, "get_relative_path_for_db", lambda path: None)
        fake_db.on(
            "FROM conditions c",
            one={
                "condition_id": 3,
                "name": "X",
                "department_name": "Cardiology",
                "condition_image_filename": "x.png",
            },
        )

        result = department_module.get_condition_details_by_id(3)

        assert result["image_url"] == "/static/images/conditions/disease_placeholder.png"

    def test_missing_image_uses_placeholder(self, fake_db):
        fake_db.on(
            "FROM conditions c",
            one={
                "condition_id": 3,
                "name": "X",
                "department_name": "Cardiology",
                "condition_image_filename": None,
            },
        )

        result = department_module.get_condition_details_by_id(3)

        assert result["image_url"] == "/static/images/conditions/disease_placeholder.png"

    def test_missing_upload_config_uses_placeholder(self, app, fake_db, monkeypatch):
        monkeypatch.delitem(app.config, "UPLOAD_FOLDER_CONDITIONS", raising=False)
        fake_db.on(
            "FROM conditions c",
            one={
                "condition_id": 3,
                "name": "X",
                "department_name": "Cardiology",
                "condition_image_filename": "x.png",
            },
        )

        result = department_module.get_condition_details_by_id(3)

        assert result["image_url"] == "/static/images/conditions/disease_placeholder.png"

    def test_not_found_returns_none(self, fake_db):
        fake_db.on("FROM conditions c", one=None)
        assert department_module.get_condition_details_by_id(3) is None

    def test_no_connection_returns_none(self, fake_db):
        fake_db.available = False
        assert department_module.get_condition_details_by_id(3) is None

    def test_database_error_returns_none(self, fake_db):
        fake_db.error("FROM conditions c", mysql.connector.Error("boom"))
        assert department_module.get_condition_details_by_id(3) is None
        assert fake_db.connections[-1].closed is True


class TestDepartmentRoutes:
    def test_list_departments_excludes_nutrition_services(
        self, client, monkeypatch, render_template_mock
    ):
        monkeypatch.setattr(
            department_module,
            "get_all_departments_from_db",
            lambda: [
                {"name": "Cardiology"},
                {"name": " nutrition services "},
                {"name": "Neurology"},
            ],
        )

        response = client.get("/departments/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/department_list.html"
        assert kwargs["departments"] == [{"name": "Cardiology"}, {"name": "Neurology"}]

    def test_list_departments_empty_result(
        self, client, monkeypatch, render_template_mock
    ):
        monkeypatch.setattr(
            department_module,
            "get_all_departments_from_db",
            lambda: [{"name": "Nutrition Services"}],
        )

        response = client.get("/departments/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/department_list.html"
        assert kwargs["departments"] == []

    def test_department_landing_not_found_aborts_404(
        self, client, monkeypatch
    ):
        monkeypatch.setattr(department_module, "get_department_by_id", lambda dept_id: None)

        response = client.get("/departments/999/")

        assert response.status_code == 404

    def test_department_landing_excludes_nutrition_services(
        self, client, monkeypatch
    ):
        monkeypatch.setattr(
            department_module,
            "get_department_by_id",
            lambda dept_id: {"department_id": dept_id, "name": " nutrition services "},
        )

        response = client.get("/departments/5/")

        assert response.status_code == 404

    def test_department_landing_passes_stripped_search_term(
        self, client, monkeypatch, render_template_mock
    ):
        department = {"department_id": 5, "name": "Cardiology"}
        conditions = [{"condition_id": 1, "name": "Arrhythmia"}]
        calls = []
        monkeypatch.setattr(
            department_module, "get_department_by_id", lambda dept_id: department
        )
        monkeypatch.setattr(
            department_module,
            "get_conditions_by_department",
            lambda dept_id, search_term=None: calls.append((dept_id, search_term))
            or conditions,
        )

        response = client.get("/departments/5/?search=%20heart%20")

        assert response.status_code == 200
        assert calls == [(5, "heart")]
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/department_landing.html"
        assert kwargs["department"] == department
        assert kwargs["conditions"] == conditions
        assert kwargs["search_term"] == "heart"

    def test_department_landing_without_search(
        self, client, monkeypatch, render_template_mock
    ):
        department = {"department_id": 5, "name": "Cardiology"}
        calls = []
        monkeypatch.setattr(
            department_module, "get_department_by_id", lambda dept_id: department
        )
        monkeypatch.setattr(
            department_module,
            "get_conditions_by_department",
            lambda dept_id, search_term=None: calls.append((dept_id, search_term)) or [],
        )

        response = client.get("/departments/5/")

        assert response.status_code == 200
        assert calls == [(5, "")]
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/department_landing.html"
        assert kwargs["conditions"] == []
        assert kwargs["search_term"] == ""

    def test_condition_detail_not_found_aborts_404(self, client, monkeypatch):
        monkeypatch.setattr(
            department_module, "get_condition_details_by_id", lambda condition_id: None
        )

        response = client.get("/departments/condition/77/")

        assert response.status_code == 404

    def test_condition_detail_without_department_skips_doctors(
        self, client, fake_db, monkeypatch, render_template_mock
    ):
        condition = {
            "condition_id": 7,
            "name": "Flu",
            "department_id": None,
        }
        monkeypatch.setattr(
            department_module,
            "get_condition_details_by_id",
            lambda condition_id: condition,
        )

        response = client.get("/departments/condition/7/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["condition"] is condition
        assert kwargs["doctors"] == []
        assert kwargs["page_title"] == "Flu"
        assert fake_db.queries == []

    def test_condition_detail_page_title_defaults_when_name_missing(
        self, client, fake_db, monkeypatch, render_template_mock
    ):
        condition = {"condition_id": 7, "department_id": None}
        monkeypatch.setattr(
            department_module,
            "get_condition_details_by_id",
            lambda condition_id: condition,
        )

        response = client.get("/departments/condition/7/")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["page_title"] == "Condition Details"

    def test_condition_detail_processes_related_doctors(
        self, app, client, fake_db, monkeypatch, render_template_mock, tmp_path
    ):
        monkeypatch.setattr(app, "static_folder", str(tmp_path))
        existing = tmp_path / "images" / "profile_pics" / "existing.png"
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_bytes(b"x")
        condition = {"condition_id": 7, "name": "Arrhythmia", "department_id": 2}
        monkeypatch.setattr(
            department_module,
            "get_condition_details_by_id",
            lambda condition_id: condition,
        )
        fake_db.on(
            "JOIN doctors d",
            rows=[
                {
                    "user_id": 10,
                    "first_name": "Ada",
                    "last_name": "Lovelace",
                    "profile_photo_url": "images/profile_pics/existing.png",
                    "specialization_name": "Cardiology",
                    "biography": "B" * 120,
                },
                {
                    "user_id": 11,
                    "first_name": "Alan",
                    "last_name": "Turing",
                    "profile_photo_url": "images/profile_pics/missing.png",
                    "specialization_name": "Neurology",
                    "biography": "Short bio",
                },
                {
                    "user_id": 12,
                    "first_name": "Grace",
                    "last_name": "Hopper",
                    "profile_photo_url": None,
                    "specialization_name": None,
                    "biography": None,
                },
            ],
        )

        response = client.get("/departments/condition/7/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["condition"] is condition
        assert kwargs["page_title"] == "Arrhythmia"
        doctors = kwargs["doctors"]
        assert len(doctors) == 3
        assert doctors[0]["profile_picture_url"] == "/static/images/profile_pics/existing.png"
        assert doctors[0]["short_bio"] == "B" * 100 + "..."
        assert doctors[1]["profile_picture_url"] == "/static/images/profile_pics/default_avatar.png"
        assert doctors[1]["short_bio"] == "Short bio"
        assert doctors[2]["profile_picture_url"] == "/static/images/profile_pics/default_avatar.png"
        assert doctors[2]["short_bio"] is None
        assert fake_db.params_for("JOIN doctors d") == [(2,)]
        assert all(conn.closed for conn in fake_db.connections)

    def test_condition_detail_doctor_db_error_is_swallowed(
        self, client, fake_db, monkeypatch, render_template_mock
    ):
        condition = {"condition_id": 7, "name": "Flu", "department_id": 2}
        monkeypatch.setattr(
            department_module,
            "get_condition_details_by_id",
            lambda condition_id: condition,
        )
        fake_db.error("JOIN doctors d", mysql.connector.Error("boom"))

        response = client.get("/departments/condition/7/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["doctors"] == []

    def test_condition_detail_no_doctor_connection_skips_query(
        self, client, fake_db, monkeypatch, render_template_mock
    ):
        condition = {"condition_id": 7, "name": "Flu", "department_id": 2}
        monkeypatch.setattr(
            department_module,
            "get_condition_details_by_id",
            lambda condition_id: condition,
        )
        monkeypatch.setattr(department_module, "get_db_connection", lambda: None)

        response = client.get("/departments/condition/7/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["doctors"] == []
        assert fake_db.queries == []


# ===========================================================================
# disease_info.py
# ===========================================================================

class TestDiseaseInfoPureHelpers:
    @pytest.mark.parametrize(
        "text,expected",
        [
            (None, []),
            ("", []),
            ("single", ["single"]),
            ("a, b, c", ["a", "b", "c"]),
            ("a, b\nc,d, ,\n\n e ", ["a", "b", "c", "d", "e"]),
            ("   ", []),
        ],
    )
    def test_split_text_to_list(self, text, expected):
        assert disease_module.split_text_to_list(text) == expected

    @pytest.mark.parametrize(
        "text,max_length,indicator,expected",
        [
            (None, 10, "...", (None, False)),
            ("", 10, "...", ("", False)),
            ("short", 10, "...", ("short", False)),
            # sentence boundary at index 8 > 0.6 * 10
            ("abcdefgh. ijklmnop", 10, "...", ("abcdefgh.", True)),
            # '.' at index 7 IS > 6 (unlike department's 0.7 threshold)
            ("abcdefg.hijklmnop", 10, "...", ("abcdefg.", True)),
            # '.' at index 6 is NOT > 6 -> hard cut
            ("abcdef.ghijklmnop", 10, "...", ("abcdef.ghi...", True)),
            # space boundary at index 8 > 6
            ("abcdefgh ijklmnop", 10, "...", ("abcdefgh...", True)),
            # hard cut
            ("abcdefghijklmnop", 10, "...", ("abcdefghij...", True)),
            ("abcdefghijkl", 8, " [more]", ("abcdefgh [more]", True)),
        ],
    )
    def test_create_snippet(self, text, max_length, indicator, expected):
        assert disease_module.create_snippet(text, max_length, indicator) == expected


class TestGetConditionDetailsForWebsite:
    def test_success_builds_lists_snippets_and_urls(
        self, app, fake_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_CONDITIONS", str(tmp_path))
        received = []
        monkeypatch.setattr(
            disease_module,
            "get_relative_path_for_db",
            lambda path: received.append(path) or "uploads/condition_images/flu.jpg",
        )
        long_overview = "O" * 300
        row = _condition_row(
            condition_image_filename="/old/path/flu.jpg",
            regular_symptoms_text="Fever, Cough\nSore throat, , Fatigue",
            emergency_symptoms_text="Chest pain, Shortness of breath",
            causes_text="Virus, Exposure",
            complications_text="Pneumonia",
            risk_factors_text="Age, Pregnancy",
            treatment_protocols_text="Rest, Fluids",
            diagnosis_details="PCR, Rapid test",
            testing_details="Swab",
            overview=long_overview,
            educational_content="Education",
            self_treatable=True,
        )
        fake_db.on("FROM conditions c", one=row)

        result = disease_module.get_condition_details_for_website(42)

        assert set(result.keys()) == {"condition"}
        cond = result["condition"]
        assert cond["regular_symptoms_list"] == ["Fever", "Cough", "Sore throat", "Fatigue"]
        assert cond["emergency_symptoms_list"] == ["Chest pain", "Shortness of breath"]
        assert cond["causes_list"] == ["Virus", "Exposure"]
        assert cond["complications_list"] == ["Pneumonia"]
        assert cond["risk_factors_list"] == ["Age", "Pregnancy"]
        assert cond["treatment_protocols_list"] == ["Rest", "Fluids"]
        assert cond["diagnosis_list"] == ["PCR", "Rapid test"]
        assert cond["testing_list"] == ["Swab"]

        for key in [
            "overview",
            "causes",
            "risk_factors",
            "complications",
            "diagnosis",
            "testing",
            "treatment_protocols",
            "education",
        ]:
            assert f"{key}_snippet" in cond
            assert f"{key}_has_more" in cond
            assert f"{key}_full" in cond

        assert cond["overview_full"] == long_overview
        assert cond["overview_has_more"] is True
        assert cond["overview_snippet"] == disease_module.create_snippet(long_overview, 250)[0]
        assert cond["overview_snippet"].endswith("...")
        assert cond["education_full"] == "Education"
        assert cond["education_snippet"] == "Education"
        assert cond["education_has_more"] is False
        assert cond["causes_snippet"] == "Virus, Exposure"
        assert cond["causes_has_more"] is False
        assert cond["causes_full"] == "Virus, Exposure"

        assert cond["image_url"] == "/static/uploads/condition_images/flu.jpg"
        assert received == [os.path.join(str(tmp_path), "flu.jpg")]
        assert cond["specific_css"] == "Website/Conditions/cardiodisease.css"
        assert cond["self_treatable_display"] == "Yes"
        assert cond["associated_tracker"] is None
        assert cond["specialization_id"] == 20
        assert cond["specialization_name"] == "Electrophysiology"
        assert fake_db.params_for("FROM conditions c") == [(42,)]
        assert fake_db.connections[-1].closed is True

    def test_minimal_row_populates_safe_defaults(self, fake_db):
        fake_db.on(
            "FROM conditions c",
            one={"condition_id": 1},
        )

        result = disease_module.get_condition_details_for_website(1)

        cond = result["condition"]
        assert cond["regular_symptoms_list"] == []
        assert cond["emergency_symptoms_list"] == []
        assert cond["causes_list"] == []
        assert cond["complications_list"] == []
        assert cond["risk_factors_list"] == []
        assert cond["treatment_protocols_list"] == []
        assert cond["diagnosis_list"] == []
        assert cond["testing_list"] == []
        for key in [
            "overview",
            "causes",
            "risk_factors",
            "complications",
            "diagnosis",
            "testing",
            "treatment_protocols",
            "education",
        ]:
            assert cond[f"{key}_snippet"] is None
            assert cond[f"{key}_has_more"] is False
            assert cond[f"{key}_full"] is None
        assert cond["image_url"] == "/static/images/conditions/disease_placeholder.png"
        assert cond["specific_css"] == "Website/Conditions/generic_disease.css"
        assert cond["self_treatable_display"] == "N/A"
        assert cond["associated_tracker"] is None

    @pytest.mark.parametrize(
        "dept_name,expected_css",
        [
            ("Cardiology", "Website/Conditions/cardiodisease.css"),
            ("Neurology", "Website/Conditions/neurodisease.css"),
            ("Orthopedics", "Website/Conditions/orthodisease.css"),
            ("Dermatology", "Website/Conditions/dermadisease.css"),
            ("Other", "Website/Conditions/generic_disease.css"),
            (None, "Website/Conditions/generic_disease.css"),
        ],
    )
    def test_department_css_branches(self, fake_db, dept_name, expected_css):
        fake_db.on(
            "FROM conditions c",
            one={"condition_id": 1, "department_name": dept_name},
        )

        result = disease_module.get_condition_details_for_website(1)

        assert result["condition"]["specific_css"] == expected_css

    @pytest.mark.parametrize(
        "self_treatable,expected",
        [
            (True, "Yes"),
            (1, "Yes"),
            (False, "No"),
            (0, "No"),
            (None, "N/A"),
        ],
    )
    def test_self_treatable_display_branches(
        self, fake_db, self_treatable, expected
    ):
        fake_db.on(
            "FROM conditions c",
            one={"condition_id": 1, "self_treatable": self_treatable},
        )

        result = disease_module.get_condition_details_for_website(1)

        assert result["condition"]["self_treatable_display"] == expected

    def test_image_with_relative_none_uses_placeholder(
        self, fake_db, monkeypatch
    ):
        monkeypatch.setattr(disease_module, "get_relative_path_for_db", lambda path: None)
        fake_db.on(
            "FROM conditions c",
            one=_condition_row(condition_image_filename="flu.jpg"),
        )

        result = disease_module.get_condition_details_for_website(1)

        assert (
            result["condition"]["image_url"]
            == "/static/images/conditions/disease_placeholder.png"
        )

    def test_no_image_filename_uses_placeholder(self, fake_db):
        fake_db.on(
            "FROM conditions c",
            one=_condition_row(condition_image_filename=None),
        )

        result = disease_module.get_condition_details_for_website(1)

        assert (
            result["condition"]["image_url"]
            == "/static/images/conditions/disease_placeholder.png"
        )

    def test_missing_upload_config_uses_placeholder(
        self, app, fake_db, monkeypatch
    ):
        monkeypatch.delitem(app.config, "UPLOAD_FOLDER_CONDITIONS", raising=False)
        fake_db.on(
            "FROM conditions c",
            one=_condition_row(condition_image_filename="flu.jpg"),
        )

        result = disease_module.get_condition_details_for_website(1)

        assert (
            result["condition"]["image_url"]
            == "/static/images/conditions/disease_placeholder.png"
        )

    def test_no_connection_returns_none(self, fake_db):
        fake_db.available = False
        assert disease_module.get_condition_details_for_website(1) is None

    def test_condition_not_found_returns_none(self, fake_db):
        fake_db.on("FROM conditions c", one=None)
        assert disease_module.get_condition_details_for_website(1) is None

    def test_database_error_returns_none(self, fake_db):
        fake_db.error("FROM conditions c", mysql.connector.Error("boom"))
        assert disease_module.get_condition_details_for_website(1) is None
        assert fake_db.connections[-1].closed is True

    def test_processing_error_returns_none(self, fake_db):
        fake_db.on(
            "FROM conditions c",
            one=_condition_row(regular_symptoms_text=123),
        )
        assert disease_module.get_condition_details_for_website(1) is None
        assert fake_db.connections[-1].closed is True


class TestDiseaseInfoRoutes:
    def test_view_condition_not_found_aborts_404(self, client, fake_db):
        fake_db.on("FROM conditions c", one=None)

        response = client.get("/conditions/99")

        assert response.status_code == 404

    def test_view_condition_db_error_aborts_404(self, client, fake_db):
        fake_db.error("FROM conditions c", mysql.connector.Error("boom"))

        response = client.get("/conditions/99")

        assert response.status_code == 404

    def test_view_condition_wrapper_without_condition_aborts_404(
        self, client, monkeypatch
    ):
        monkeypatch.setattr(
            disease_module,
            "get_condition_details_for_website",
            lambda condition_id: {"condition": None},
        )

        response = client.get("/conditions/1")

        assert response.status_code == 404

    def test_view_condition_without_dept_or_spec_skips_doctors(
        self, client, fake_db, render_template_mock
    ):
        row = _condition_row(department_id=None, specialization_id=None, name="Flu")
        fake_db.on("FROM conditions c", one=row)

        response = client.get("/conditions/1")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["condition"]["name"] == "Flu"
        assert kwargs["doctors"] == []
        assert fake_db.executed("FROM users u") == []
        assert fake_db.connections[-1].closed is True

    def test_view_condition_prefers_specialization_and_processes_doctors(
        self, app, client, fake_db, monkeypatch, render_template_mock, tmp_path
    ):
        monkeypatch.setattr(app, "static_folder", str(tmp_path))
        existing = tmp_path / "images" / "profile_pics" / "existing.png"
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_bytes(b"x")
        row = _condition_row(department_id=10, specialization_id=20, name="Arrhythmia")
        fake_db.on("FROM conditions c", one=row)
        fake_db.on(
            "FROM users u",
            rows=[
                {
                    "user_id": 10,
                    "first_name": "Ada",
                    "last_name": "Lovelace",
                    "profile_photo_url": "images/profile_pics/existing.png",
                    "specialization_name": "Cardiology",
                    "biography": "B" * 120,
                },
                {
                    "user_id": 11,
                    "first_name": "Alan",
                    "last_name": "Turing",
                    "profile_photo_url": "images/profile_pics/missing.png",
                    "biography": "Short bio",
                },
                {
                    "user_id": 12,
                    "first_name": "Grace",
                    "last_name": "Hopper",
                    "profile_photo_url": None,
                    "biography": None,
                },
            ],
        )

        response = client.get("/conditions/1")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["condition"]["name"] == "Arrhythmia"
        doctors = kwargs["doctors"]
        assert len(doctors) == 3
        assert doctors[0]["profile_picture_url"] == "/static/images/profile_pics/existing.png"
        assert doctors[0]["short_bio"] == "B" * 100 + "..."
        assert doctors[1]["profile_picture_url"] == "/static/images/profile_pics/default_avatar.png"
        assert doctors[1]["short_bio"] == "Short bio"
        assert doctors[2]["profile_picture_url"] == "/static/images/profile_pics/default_avatar.png"
        assert doctors[2]["short_bio"] is None

        doctor_sql = fake_db.executed("FROM users u")[0]
        assert "d.specialization_id = %s" in doctor_sql
        assert "d.department_id = %s" not in doctor_sql
        assert fake_db.params_for("FROM users u") == [(20,)]
        assert all(conn.closed for conn in fake_db.connections)

    def test_view_condition_falls_back_to_department_filter(
        self, client, fake_db, render_template_mock
    ):
        row = _condition_row(department_id=10, specialization_id=None)
        fake_db.on("FROM conditions c", one=row)
        fake_db.on("FROM users u", rows=[])

        response = client.get("/conditions/1")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["doctors"] == []
        doctor_sql = fake_db.executed("FROM users u")[0]
        assert "d.department_id = %s" in doctor_sql
        assert "d.specialization_id = %s" not in doctor_sql
        assert fake_db.params_for("FROM users u") == [(10,)]

    def test_view_condition_doctor_db_error_is_swallowed(
        self, client, fake_db, render_template_mock
    ):
        row = _condition_row(department_id=10, specialization_id=None)
        fake_db.on("FROM conditions c", one=row)
        fake_db.error("FROM users u", mysql.connector.Error("boom"))

        response = client.get("/conditions/1")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["doctors"] == []

    def test_view_condition_no_doctor_connection_still_renders(
        self, client, fake_db, monkeypatch, render_template_mock
    ):
        row = _condition_row(department_id=10, specialization_id=None)
        monkeypatch.setattr(
            disease_module,
            "get_condition_details_for_website",
            lambda condition_id: {"condition": row},
        )
        monkeypatch.setattr(disease_module, "get_db_connection", lambda: None)

        response = client.get("/conditions/1")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "Website/Departments/disease_detail.html"
        assert kwargs["condition"] is row
        assert kwargs["doctors"] == []
        assert fake_db.queries == []

    def test_view_condition_without_static_folder_uses_db_path(
        self, app, client, fake_db, monkeypatch, render_template_mock
    ):
        monkeypatch.setattr(app, "static_folder", None)
        row = _condition_row(department_id=10, specialization_id=None)
        fake_db.on("FROM conditions c", one=row)
        fake_db.on(
            "FROM users u",
            rows=[
                {
                    "user_id": 10,
                    "first_name": "Ada",
                    "last_name": "Lovelace",
                    "profile_photo_url": "images/profile_pics/existing.png",
                    "biography": "Short",
                }
            ],
        )

        response = client.get("/conditions/1")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert (
            kwargs["doctors"][0]["profile_picture_url"]
            == "/static/images/profile_pics/existing.png"
        )


# ===========================================================================
# doctor.py
# ===========================================================================

class TestDoctorFilterHelpers:
    def test_get_all_departments_for_filter_success(self, fake_db):
        rows = [
            {"department_id": 1, "name": "Cardiology"},
            {"department_id": 2, "name": "Neurology"},
        ]
        fake_db.on("FROM departments", rows=rows)

        result = doctor_module.get_all_departments_for_filter()

        assert result == rows
        sql = fake_db.executed("FROM departments")[0]
        assert "PENDING_VERIFICATION_DEPT" in sql
        assert "Other/Unspecified" in sql
        assert "ORDER BY name ASC" in sql
        assert fake_db.params_for("FROM departments") == [None]
        assert fake_db.connections[-1].closed is True

    def test_get_all_departments_for_filter_handles_db_error(self, fake_db):
        fake_db.error("FROM departments", mysql.connector.Error("boom"))
        assert doctor_module.get_all_departments_for_filter() == []
        assert fake_db.connections[-1].closed is True

    def test_get_all_departments_for_filter_without_connection(self, fake_db):
        fake_db.available = False
        assert doctor_module.get_all_departments_for_filter() == []

    @pytest.mark.parametrize(
        "department_id,expected_params,has_filter",
        [
            (None, (), False),
            (0, (), False),
            (5, (5,), True),
        ],
    )
    def test_get_specializations_by_department_for_filter(
        self, fake_db, department_id, expected_params, has_filter
    ):
        rows = [{"specialization_id": 1, "name": "Cardiology"}]
        fake_db.on("FROM specializations", rows=rows)

        result = doctor_module.get_specializations_by_department_for_filter(
            department_id
        )

        assert result == rows
        sql = fake_db.executed("FROM specializations")[0]
        assert ("AND department_id = %s" in sql) is has_filter
        assert "PENDING_VERIFICATION" in sql
        assert "ORDER BY name ASC" in sql
        assert fake_db.params_for("FROM specializations") == [expected_params]
        assert fake_db.connections[-1].closed is True

    def test_get_specializations_handles_db_error(self, fake_db):
        fake_db.error("FROM specializations", mysql.connector.Error("boom"))
        assert doctor_module.get_specializations_by_department_for_filter(1) == []
        assert fake_db.connections[-1].closed is True

    def test_get_specializations_without_connection(self, fake_db):
        fake_db.available = False
        assert doctor_module.get_specializations_by_department_for_filter(1) == []

    @pytest.mark.parametrize(
        "kwargs,expected_params,expected_sql_fragments",
        [
            ({}, (), []),
            (
                {"search_name": "Alice"},
                ("%Alice%", "%Alice%", "%Alice%"),
                ["LOWER(u.first_name) LIKE LOWER(%s)"],
            ),
            (
                {"department_id": 2},
                (2,),
                ["AND d.department_id = %s"],
            ),
            (
                {"department_id": 2, "specialization_id": 5},
                (2, 5),
                ["AND d.department_id = %s", "AND d.specialization_id = %s"],
            ),
            (
                {"specialization_id": 5},
                (5,),
                ["AND d.specialization_id = %s"],
            ),
            (
                {"department_id": 0},
                (),
                [],
            ),
            (
                {"accepting_new": True},
                (True,),
                ["AND d.accepting_new_patients = %s"],
            ),
            (
                {"accepting_new": "0"},
                (False,),
                ["AND d.accepting_new_patients = %s"],
            ),
            (
                {
                    "search_name": "Bob",
                    "department_id": 2,
                    "specialization_id": 5,
                    "accepting_new": True,
                },
                ("%Bob%", "%Bob%", "%Bob%", 2, 5, True),
                [
                    "LOWER(u.first_name) LIKE LOWER(%s)",
                    "AND d.department_id = %s",
                    "AND d.specialization_id = %s",
                    "AND d.accepting_new_patients = %s",
                ],
            ),
        ],
    )
    def test_get_filtered_doctors_filters(
        self, fake_db, kwargs, expected_params, expected_sql_fragments
    ):
        fake_db.on("FROM users u", rows=[])

        result = doctor_module.get_filtered_doctors(**kwargs)

        assert result == []
        sql = fake_db.executed("FROM users u")[0]
        assert "u.user_type = 'doctor'" in sql
        assert "u.account_status = 'active'" in sql
        assert "d.verification_status = 'approved'" in sql
        assert "ORDER BY u.last_name ASC, u.first_name ASC" in sql
        for fragment in expected_sql_fragments:
            assert fragment in sql
        assert fake_db.params_for("FROM users u") == [expected_params]
        assert fake_db.connections[-1].closed is True

    @pytest.mark.parametrize(
        "raw_path,expected",
        [
            ("doctor_photos/a.jpg", "doctor_photos/a.jpg"),
            ("/absolute/path/a.jpg", "images/default_doctor.png"),
            ("http://example.com/a.jpg", "images/default_doctor.png"),
            ("https://example.com/a.jpg", "images/default_doctor.png"),
            (None, "images/default_doctor.png"),
            ("", "images/default_doctor.png"),
        ],
    )
    def test_get_filtered_doctors_profile_picture_processing(
        self, fake_db, raw_path, expected
    ):
        fake_db.on(
            "FROM users u",
            rows=[{"user_id": 1, "profile_photo_url": raw_path}],
        )

        result = doctor_module.get_filtered_doctors()

        assert result[0]["profile_picture_processed_url"] == expected

    def test_get_filtered_doctors_db_error_returns_empty(self, fake_db):
        fake_db.error("FROM users u", mysql.connector.Error("boom"))
        assert doctor_module.get_filtered_doctors() == []
        assert fake_db.connections[-1].closed is True

    def test_get_filtered_doctors_unexpected_error_returns_empty(self, fake_db):
        fake_db.error("FROM users u", ValueError("boom"))
        assert doctor_module.get_filtered_doctors() == []
        assert fake_db.connections[-1].closed is True

    def test_get_filtered_doctors_without_connection(self, fake_db):
        fake_db.available = False
        assert doctor_module.get_filtered_doctors() == []

    def test_get_full_doctor_profile_success_with_documents(self, fake_db):
        profile = _doctor_profile_row()
        docs = [
            {
                "document_id": 1,
                "document_type": "License",
                "file_name": "lic.pdf",
                "file_path": "7/lic.pdf",
                "upload_date": "2024-01-01",
            }
        ]
        fake_db.on("FROM users u", one=profile)
        fake_db.on("FROM doctor_documents", rows=docs)

        result = doctor_module.get_full_doctor_profile(7)

        assert result["user_id"] == 7
        assert result["profile_picture_processed_url"] == "doctor_photos/jane.jpg"
        assert len(result["documents"]) == 1
        assert result["documents"][0]["document_id"] == 1
        assert result["documents"][0]["downloadable_url"] == "#"
        assert fake_db.params_for("FROM users u") == [(7,)]
        assert fake_db.params_for("FROM doctor_documents") == [(7,)]
        docs_sql = fake_db.executed("FROM doctor_documents")[0]
        assert "ORDER BY document_type ASC, upload_date DESC" in docs_sql
        assert fake_db.connections[-1].closed is True

    def test_get_full_doctor_profile_not_found_returns_none(self, fake_db):
        fake_db.on("FROM users u", one=None)

        result = doctor_module.get_full_doctor_profile(999)

        assert result is None
        assert fake_db.executed("FROM doctor_documents") == []
        assert fake_db.connections[-1].closed is True

    @pytest.mark.parametrize(
        "raw_path,expected",
        [
            ("doctor_photos/a.jpg", "doctor_photos/a.jpg"),
            ("/absolute/path/a.jpg", "images/default_doctor.png"),
            ("http://example.com/a.jpg", "images/default_doctor.png"),
            ("https://example.com/a.jpg", "images/default_doctor.png"),
            (None, "images/default_doctor.png"),
            ("", "images/default_doctor.png"),
        ],
    )
    def test_get_full_doctor_profile_picture_processing(
        self, fake_db, raw_path, expected
    ):
        fake_db.on(
            "FROM users u",
            one=_doctor_profile_row(profile_photo_url=raw_path),
        )
        fake_db.on("FROM doctor_documents", rows=[])

        result = doctor_module.get_full_doctor_profile(7)

        assert result["profile_picture_processed_url"] == expected

    def test_get_full_doctor_profile_documents_error_returns_none(self, fake_db):
        fake_db.on("FROM users u", one=_doctor_profile_row())
        fake_db.error("FROM doctor_documents", mysql.connector.Error("boom"))

        result = doctor_module.get_full_doctor_profile(7)

        assert result is None
        assert fake_db.connections[-1].closed is True

    def test_get_full_doctor_profile_user_query_error_returns_none(self, fake_db):
        fake_db.error("FROM users u", mysql.connector.Error("boom"))

        result = doctor_module.get_full_doctor_profile(7)

        assert result is None
        assert fake_db.connections[-1].closed is True

    def test_get_full_doctor_profile_unexpected_error_returns_none(self, fake_db):
        fake_db.error("FROM users u", ValueError("boom"))

        result = doctor_module.get_full_doctor_profile(7)

        assert result is None
        assert fake_db.connections[-1].closed is True

    def test_get_full_doctor_profile_without_connection_returns_none(self, fake_db):
        fake_db.available = False
        assert doctor_module.get_full_doctor_profile(7) is None


class TestDoctorRoutes:
    def _configure_list_db(self, fake_db):
        fake_db.on(
            "FROM departments",
            rows=[{"department_id": 1, "name": "Cardiology"}],
        )
        fake_db.on(
            "FROM specializations",
            rows=[{"specialization_id": 2, "name": "Electrophysiology"}],
        )
        fake_db.on("FROM users u", rows=[])

    def test_list_doctors_with_all_filters(
        self, client, fake_db, render_template_mock
    ):
        self._configure_list_db(fake_db)

        response = client.get(
            "/doctors/?search_name=%20%20Dr.%20Smith%20%20"
            "&department_id=1&specialization_id=2&accepting_new=1"
        )

        assert response.status_code == 200
        assert response.data == b"RENDERED"
        template, kwargs = _single_render(render_template_mock)
        assert template == "doctor_list.html"
        assert kwargs["departments"] == [{"department_id": 1, "name": "Cardiology"}]
        assert kwargs["specializations_dropdown_data"] == [
            {"specialization_id": 2, "name": "Electrophysiology"}
        ]
        assert kwargs["doctors"] == []
        assert kwargs["selected_name"] == "Dr. Smith"
        assert kwargs["selected_dept_id"] == 1
        assert kwargs["selected_spec_id"] == 2
        assert kwargs["selected_accepting_new"] == "1"
        assert kwargs["is_logged_in"] is False
        assert fake_db.params_for("FROM specializations") == [(1,)]
        assert fake_db.params_for("FROM users u") == [
            ("%Dr. Smith%", "%Dr. Smith%", "%Dr. Smith%", 1, 2, True)
        ]

    @pytest.mark.parametrize("path", ["/doctors/", "/doctors/list"])
    def test_list_doctors_no_filters_logged_in(
        self, path, client, login_as, fake_db, render_template_mock
    ):
        login_as("patient")
        self._configure_list_db(fake_db)

        response = client.get(path)

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "doctor_list.html"
        assert kwargs["selected_name"] == ""
        assert kwargs["selected_dept_id"] is None
        assert kwargs["selected_spec_id"] is None
        assert kwargs["selected_accepting_new"] == ""
        assert kwargs["is_logged_in"] is True
        assert fake_db.executed("FROM specializations") == []
        assert fake_db.params_for("FROM users u") == [()]

    def test_list_doctors_invalid_filters_become_none(
        self, client, fake_db, render_template_mock
    ):
        self._configure_list_db(fake_db)

        response = client.get(
            "/doctors/?department_id=abc&specialization_id=-5&accepting_new=maybe"
        )

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["selected_dept_id"] is None
        assert kwargs["selected_spec_id"] is None
        assert kwargs["selected_accepting_new"] == "maybe"
        assert fake_db.executed("FROM specializations") == []
        assert fake_db.params_for("FROM users u") == [()]

    def test_list_doctors_department_zero_treated_as_no_filter(
        self, client, fake_db, render_template_mock
    ):
        self._configure_list_db(fake_db)

        response = client.get("/doctors/?department_id=0")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["selected_dept_id"] == 0
        assert kwargs["specializations_dropdown_data"] == []
        assert fake_db.executed("FROM specializations") == []
        assert fake_db.params_for("FROM users u") == [()]

    def test_list_doctors_accepting_new_zero(self, client, fake_db, render_template_mock):
        self._configure_list_db(fake_db)

        response = client.get("/doctors/?accepting_new=0")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["selected_accepting_new"] == "0"
        assert fake_db.params_for("FROM users u") == [(False,)]

    def test_list_doctors_db_unavailable_renders_empty(
        self, client, fake_db, render_template_mock
    ):
        fake_db.available = False

        response = client.get("/doctors/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "doctor_list.html"
        assert kwargs["doctors"] == []
        assert kwargs["departments"] == []
        assert kwargs["specializations_dropdown_data"] == []

    def test_get_specializations_ajax(self, client, fake_db):
        fake_db.on(
            "FROM specializations",
            rows=[
                {"specialization_id": 1, "name": "Cardiology"},
                {"specialization_id": 2, "name": "Neurology"},
            ],
        )

        response = client.get("/doctors/get-specializations/3")

        assert response.status_code == 200
        assert response.get_json() == [
            {"id": 1, "name": "Cardiology"},
            {"id": 2, "name": "Neurology"},
        ]
        assert fake_db.params_for("FROM specializations") == [(3,)]

    def test_get_specializations_ajax_department_zero_means_all(
        self, client, fake_db
    ):
        fake_db.on(
            "FROM specializations",
            rows=[{"specialization_id": 1, "name": "Cardiology"}],
        )

        response = client.get("/doctors/get-specializations/0")

        assert response.status_code == 200
        assert response.get_json() == [{"id": 1, "name": "Cardiology"}]
        assert fake_db.params_for("FROM specializations") == [()]
        assert "AND department_id = %s" not in fake_db.executed("FROM specializations")[0]

    def test_get_specializations_ajax_empty(self, client, fake_db):
        fake_db.on("FROM specializations", rows=[])

        response = client.get("/doctors/get-specializations/9")

        assert response.status_code == 200
        assert response.get_json() == []

    def test_doctor_profile_not_found_flashes_and_redirects(
        self, client, fake_db, flashes
    ):
        fake_db.on("FROM users u", one=None)

        response = client.get("/doctors/profile/999")

        assert response.status_code == 302
        assert response.headers["Location"].endswith("/doctors/list")
        assert flashes() == [
            ("warning", "Doctor profile not found or unavailable.")
        ]

    def test_doctor_profile_db_error_flashes_and_redirects(
        self, client, fake_db, flashes
    ):
        fake_db.error("FROM users u", mysql.connector.Error("boom"))

        response = client.get("/doctors/profile/999")

        assert response.status_code == 302
        assert response.headers["Location"].endswith("/doctors/list")
        assert flashes() == [
            ("warning", "Doctor profile not found or unavailable.")
        ]

    def test_doctor_profile_found_renders_profile(
        self, client, fake_db, render_template_mock
    ):
        fake_db.on(
            "FROM users u",
            one=_doctor_profile_row(profile_photo_url="doctor_photos/jane.jpg"),
        )
        fake_db.on("FROM doctor_documents", rows=[])

        response = client.get("/doctors/profile/7")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "doctor_profile.html"
        assert kwargs["doctor"]["user_id"] == 7
        assert kwargs["doctor"]["profile_picture_processed_url"] == "doctor_photos/jane.jpg"
        assert kwargs["doctor"]["documents"] == []
        assert kwargs["is_logged_in"] is False

    def test_doctor_profile_found_logged_in(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("patient")
        fake_db.on("FROM users u", one=_doctor_profile_row())
        fake_db.on("FROM doctor_documents", rows=[])

        response = client.get("/doctors/profile/7")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["is_logged_in"] is True


# ===========================================================================
# vaccines.py
# ===========================================================================

class TestVaccinesHelpers:
    def test_get_vaccine_categories_success(self, fake_db):
        rows = [
            {
                "category_id": 1,
                "category_name": "Childhood",
                "description": "Kids",
                "target_group": "Children",
                "image_filename": "child.jpg",
            }
        ]
        fake_db.on("FROM vaccine_categories", rows=rows)

        result = vaccines_module.get_vaccine_categories_from_db()

        assert result == rows
        sql = fake_db.executed("FROM vaccine_categories")[0]
        assert "WHERE is_active = 1" in sql
        assert "ORDER BY category_name" in sql
        assert fake_db.params_for("FROM vaccine_categories") == [None]
        assert fake_db.connections[-1].closed is True

    def test_get_vaccine_categories_empty(self, fake_db):
        fake_db.on("FROM vaccine_categories", rows=[])
        assert vaccines_module.get_vaccine_categories_from_db() == []

    def test_get_vaccine_categories_db_error_returns_empty(self, fake_db):
        fake_db.error("FROM vaccine_categories", mysql.connector.Error("boom"))
        assert vaccines_module.get_vaccine_categories_from_db() == []
        assert fake_db.connections[-1].closed is True

    def test_get_vaccine_categories_without_connection_returns_empty(self, fake_db):
        fake_db.available = False
        assert vaccines_module.get_vaccine_categories_from_db() == []

    def test_get_common_vaccines_default_limit(self, fake_db):
        rows = [{"vaccine_id": 1, "vaccine_name": "Flu", "abbreviation": "FLU"}]
        fake_db.on("FROM vaccines", rows=rows)

        result = vaccines_module.get_common_vaccines_from_db()

        assert result == rows
        assert fake_db.params_for("FROM vaccines") == [(4,)]
        sql = fake_db.executed("FROM vaccines")[0]
        assert "LIMIT %s" in sql
        assert "WHERE is_active = 1" in sql
        assert fake_db.connections[-1].closed is True

    def test_get_common_vaccines_custom_limit(self, fake_db):
        fake_db.on("FROM vaccines", rows=[])

        result = vaccines_module.get_common_vaccines_from_db(limit=2)

        assert result == []
        assert fake_db.params_for("FROM vaccines") == [(2,)]

    def test_get_common_vaccines_db_error_returns_empty(self, fake_db):
        fake_db.error("FROM vaccines", mysql.connector.Error("boom"))
        assert vaccines_module.get_common_vaccines_from_db() == []
        assert fake_db.connections[-1].closed is True

    def test_get_common_vaccines_without_connection_returns_empty(self, fake_db):
        fake_db.available = False
        assert vaccines_module.get_common_vaccines_from_db() == []

    def test_get_vaccine_details_success(self, fake_db):
        vaccine = {"vaccine_id": 5, "vaccine_name": "Influenza", "category_name": "Seasonal"}
        fake_db.on("FROM vaccines", one=vaccine)

        result = vaccines_module.get_vaccine_details_by_id_from_db(5)

        assert result == vaccine
        sql = fake_db.executed("FROM vaccines")[0]
        assert "v.vaccine_id = %s AND v.is_active = 1" in sql
        assert "LIMIT 1" in sql
        assert fake_db.params_for("FROM vaccines") == [(5,)]
        assert fake_db.connections[-1].closed is True

    def test_get_vaccine_details_not_found_returns_none(self, fake_db):
        fake_db.on("FROM vaccines", one=None)
        assert vaccines_module.get_vaccine_details_by_id_from_db(5) is None

    def test_get_vaccine_details_db_error_returns_none(self, fake_db):
        fake_db.error("FROM vaccines", mysql.connector.Error("boom"))
        assert vaccines_module.get_vaccine_details_by_id_from_db(5) is None
        assert fake_db.connections[-1].closed is True

    def test_get_vaccine_details_without_connection_returns_none(self, fake_db):
        fake_db.available = False
        assert vaccines_module.get_vaccine_details_by_id_from_db(5) is None

    def test_get_category_details_with_vaccines_success(self, fake_db):
        category = {
            "category_id": 3,
            "category_name": "Travel",
            "description": "Travel vaccines",
            "image_filename": "travel.jpg",
        }
        vaccines = [
            {"vaccine_id": 1, "vaccine_name": "Typhoid"},
            {"vaccine_id": 2, "vaccine_name": "Yellow Fever"},
        ]
        fake_db.on("FROM vaccine_categories", one=category)
        fake_db.on("FROM vaccines", rows=vaccines)

        result = vaccines_module.get_category_details_and_vaccines_by_id_from_db(3)

        assert result["category_name"] == "Travel"
        assert result["vaccines_in_category_list"] == vaccines
        assert fake_db.params_for("FROM vaccine_categories") == [(3,)]
        assert fake_db.params_for("FROM vaccines") == [(3,)]
        assert "WHERE category_id = %s AND is_active = 1" in fake_db.executed("FROM vaccines")[0]
        assert "ORDER BY vaccine_name" in fake_db.executed("FROM vaccines")[0]
        assert fake_db.connections[-1].closed is True

    def test_get_category_details_empty_vaccine_list(self, fake_db):
        fake_db.on(
            "FROM vaccine_categories",
            one={"category_id": 3, "category_name": "Travel"},
        )
        fake_db.on("FROM vaccines", rows=[])

        result = vaccines_module.get_category_details_and_vaccines_by_id_from_db(3)

        assert result["vaccines_in_category_list"] == []

    def test_get_category_details_not_found_skips_vaccines_query(self, fake_db):
        fake_db.on("FROM vaccine_categories", one=None)

        result = vaccines_module.get_category_details_and_vaccines_by_id_from_db(3)

        assert result is None
        assert fake_db.executed("FROM vaccines") == []
        assert fake_db.connections[-1].closed is True

    def test_get_category_details_category_query_error_returns_none(self, fake_db):
        fake_db.error("FROM vaccine_categories", mysql.connector.Error("boom"))
        assert vaccines_module.get_category_details_and_vaccines_by_id_from_db(3) is None
        assert fake_db.connections[-1].closed is True

    def test_get_category_details_vaccines_query_error_returns_none(self, fake_db):
        fake_db.on(
            "FROM vaccine_categories",
            one={"category_id": 3, "category_name": "Travel"},
        )
        fake_db.error("FROM vaccines", mysql.connector.Error("boom"))

        assert vaccines_module.get_category_details_and_vaccines_by_id_from_db(3) is None
        assert fake_db.connections[-1].closed is True

    def test_get_category_details_without_connection_returns_none(self, fake_db):
        fake_db.available = False
        assert vaccines_module.get_category_details_and_vaccines_by_id_from_db(3) is None


class TestVaccinesRoutes:
    def test_vaccine_landing_renders_categories_vaccines_and_svg_spikes(
        self, client, fake_db, render_template_mock
    ):
        categories = [{"category_id": 1, "category_name": "Childhood"}]
        common = [{"vaccine_id": 1, "vaccine_name": "MMR", "abbreviation": "MMR"}]
        fake_db.on("FROM vaccine_categories", rows=categories)
        fake_db.on("FROM vaccines", rows=common)

        response = client.get("/vaccination-center/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "vaccine_landing.html"
        assert kwargs["categories"] == categories
        assert kwargs["common_vaccines"] == common
        spikes = kwargs["virus_spikes"]
        assert len(spikes) == 12
        assert spikes[0]["line_x1"] == 50
        assert spikes[0]["line_y1"] == 50
        assert spikes[0]["line_x2"] == pytest.approx(90)
        assert spikes[0]["line_y2"] == pytest.approx(50)
        assert spikes[0]["circle_x"] == pytest.approx(92)
        assert spikes[0]["circle_y"] == pytest.approx(50)
        assert spikes[3]["line_x2"] == pytest.approx(50)
        assert spikes[3]["line_y2"] == pytest.approx(90)
        assert spikes[6]["line_x2"] == pytest.approx(10)
        assert spikes[6]["line_y2"] == pytest.approx(50)
        assert spikes[9]["line_x2"] == pytest.approx(50)
        assert spikes[9]["line_y2"] == pytest.approx(10)
        for spike in spikes:
            assert spike["circle_r"] == 4
            assert set(spike.keys()) == {
                "line_x1",
                "line_y1",
                "line_x2",
                "line_y2",
                "circle_x",
                "circle_y",
                "circle_r",
            }
        assert fake_db.params_for("FROM vaccine_categories") == [None]
        assert fake_db.params_for("FROM vaccines") == [(4,)]

    def test_vaccine_landing_db_errors_render_empty_lists(
        self, client, fake_db, render_template_mock
    ):
        fake_db.error("FROM vaccine_categories", mysql.connector.Error("boom"))
        fake_db.error("FROM vaccines", mysql.connector.Error("boom"))

        response = client.get("/vaccination-center/")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "vaccine_landing.html"
        assert kwargs["categories"] == []
        assert kwargs["common_vaccines"] == []
        assert len(kwargs["virus_spikes"]) == 12

    def test_vaccine_detail_found(self, client, fake_db, render_template_mock):
        vaccine = {
            "vaccine_id": 5,
            "vaccine_name": "Influenza",
            "category_name": "Seasonal",
        }
        fake_db.on("FROM vaccines", one=vaccine)

        response = client.get("/vaccination-center/vaccine/5")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "vaccine_condition_details.html"
        assert kwargs["page_title"] == "Influenza"
        assert kwargs["data"] == vaccine
        assert kwargs["data_type"] == "vaccine"
        assert fake_db.params_for("FROM vaccines") == [(5,)]

    def test_vaccine_detail_default_title_when_name_missing(
        self, client, fake_db, render_template_mock
    ):
        fake_db.on("FROM vaccines", one={"vaccine_id": 5})

        response = client.get("/vaccination-center/vaccine/5")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["page_title"] == "Vaccine Information"
        assert kwargs["data_type"] == "vaccine"

    def test_vaccine_detail_not_found_aborts_404(self, client, fake_db):
        fake_db.on("FROM vaccines", one=None)

        response = client.get("/vaccination-center/vaccine/999")

        assert response.status_code == 404

    def test_vaccine_detail_db_error_aborts_404(self, client, fake_db):
        fake_db.error("FROM vaccines", mysql.connector.Error("boom"))

        response = client.get("/vaccination-center/vaccine/5")

        assert response.status_code == 404

    def test_category_detail_found(self, client, fake_db, render_template_mock):
        category = {
            "category_id": 2,
            "category_name": "Childhood",
            "description": "Child vaccines",
        }
        vaccines = [{"vaccine_id": 1, "vaccine_name": "MMR"}]
        fake_db.on("FROM vaccine_categories", one=category)
        fake_db.on("FROM vaccines", rows=vaccines)

        response = client.get("/vaccination-center/category/2")

        assert response.status_code == 200
        template, kwargs = _single_render(render_template_mock)
        assert template == "vaccine_condition_details.html"
        assert kwargs["page_title"] == "Childhood"
        assert kwargs["data"]["category_name"] == "Childhood"
        assert kwargs["data"]["vaccines_in_category_list"] == vaccines
        assert kwargs["data_type"] == "category"
        assert fake_db.params_for("FROM vaccine_categories") == [(2,)]
        assert fake_db.params_for("FROM vaccines") == [(2,)]

    def test_category_detail_default_title_when_name_missing(
        self, client, fake_db, render_template_mock
    ):
        fake_db.on(
            "FROM vaccine_categories",
            one={"category_id": 2},
        )
        fake_db.on("FROM vaccines", rows=[])

        response = client.get("/vaccination-center/category/2")

        assert response.status_code == 200
        _, kwargs = _single_render(render_template_mock)
        assert kwargs["page_title"] == "Category Information"
        assert kwargs["data"]["vaccines_in_category_list"] == []
        assert kwargs["data_type"] == "category"

    def test_category_detail_not_found_aborts_404(self, client, fake_db):
        fake_db.on("FROM vaccine_categories", one=None)

        response = client.get("/vaccination-center/category/999")

        assert response.status_code == 404
        assert fake_db.executed("FROM vaccines") == []

    def test_category_detail_db_error_aborts_404(self, client, fake_db):
        fake_db.error("FROM vaccine_categories", mysql.connector.Error("boom"))

        response = client.get("/vaccination-center/category/2")

        assert response.status_code == 404
