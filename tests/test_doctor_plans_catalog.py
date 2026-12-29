import io
import mysql.connector
import pytest
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

from werkzeug.datastructures import MultiDict

import routes.Doctor_Portal.diet_plan_management as diet_mod
import routes.Doctor_Portal.food_item_management as food_mod
import routes.Doctor_Portal.vaccine_management as vaccine_mod


DIET_BASE = "/doctor/diet-plans"
FOOD_BASE = "/doctor/food-items"
VACCINE_BASE = "/doctor/vaccines"
DASHBOARD = "/doctor/dashboard"


# --- Shared test helpers -----------------------------------------------------

def allow_dietitian(fake_db, user_id=2):
    fake_db.on("FROM doctors doc", one={"specialization_name": "Registered Dietitian"})


def deny_dietitian(fake_db, specialization="Cardiology"):
    fake_db.on("FROM doctors doc", one={"specialization_name": specialization})


def on_enum(fake_db, table, column, values):
    enum_type = "enum(" + ",".join("'" + value + "'" for value in values) + ")"
    fake_db.on(
        f"SHOW COLUMNS FROM `{table}` LIKE '{column}'",
        one={"Type": enum_type},
    )


def rendered(mock):
    assert mock.call_args is not None, "render_template was not called"
    return mock.call_args.args[0], mock.call_args.kwargs


def patch_in_transaction(monkeypatch, module):
    """Give FakeConnection the in_transaction flag real mysql connections expose."""
    original = module.get_db_connection

    def wrapper():
        conn = original()
        if conn is not None:
            conn.in_transaction = True
        return conn

    monkeypatch.setattr(module, "get_db_connection", wrapper)


def set_upload_config(monkeypatch, app, folder, allowed=("png", "jpg", "jpeg", "gif", "webp")):
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER_VACCINE_CATEGORY_IMAGES", str(folder))
    monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", list(allowed))


def setup_diet_plan_form_rules(fake_db):
    on_enum(fake_db, "diet_plans", "plan_type", ["weight_loss", "diabetes"])
    on_enum(fake_db, "diet_plan_meals", "meal_type", ["breakfast", "lunch", "dinner", "snack"])
    fake_db.on(
        "FROM `conditions`",
        rows=[{"condition_name": "Diabetes", "condition_display_name": "Diabetes"}],
    )


def setup_vaccine_dropdowns(fake_db, categories=None, types=None):
    fake_db.on(
        "FROM vaccine_categories vc",
        rows=categories if categories is not None else [{"category_id": 1, "category_name": "Flu"}],
    )
    on_enum(fake_db, "vaccines", "vaccine_type", types if types is not None else ["live", "inactivated"])


def setup_vaccine_list_rules(fake_db, vaccine_rows=None, total=16, categories=None, types=None):
    fake_db.on("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id", rows=vaccine_rows or [])
    fake_db.on("FOUND_ROWS()", one={"total": total})
    fake_db.on(
        "FROM vaccine_categories vc",
        rows=categories if categories is not None else [],
    )
    on_enum(fake_db, "vaccines", "vaccine_type", types if types is not None else ["live", "inactivated"])


# =============================================================================
# Diet plan helpers
# =============================================================================

class TestDietPlanHelpers:
    def test_timedelta_to_time_filter(self):
        assert diet_mod.timedelta_to_time_filter(timedelta(hours=8, minutes=30, seconds=45)) == time(8, 30)
        assert diet_mod.timedelta_to_time_filter(timedelta(days=1, hours=2)) == time(2, 0)
        assert diet_mod.timedelta_to_time_filter(time(14, 5)) == time(14, 5)
        assert diet_mod.timedelta_to_time_filter(None) is None
        assert diet_mod.timedelta_to_time_filter("08:30") is None

    def test_format_timedelta_as_time(self):
        assert diet_mod.format_timedelta_as_time(timedelta(hours=8, minutes=5)) == "08:05 AM"
        assert diet_mod.format_timedelta_as_time(time(0, 0)) == "12:00 AM"
        assert diet_mod.format_timedelta_as_time(time(23, 59)) == "11:59 PM"
        assert diet_mod.format_timedelta_as_time(None) == "N/A"
        assert diet_mod.format_timedelta_as_time("bad") == "N/A"

    def test_get_provider_id(self):
        user = SimpleNamespace(is_authenticated=True, id=12)
        assert diet_mod.get_provider_id(user) == 12
        assert diet_mod.get_provider_id(SimpleNamespace(is_authenticated=False, id=12)) is None
        assert diet_mod.get_provider_id(SimpleNamespace(is_authenticated=True)) is None
        assert diet_mod.get_provider_id(None) is None

    def test_is_doctor_authorized_for_patient(self):
        doctor = SimpleNamespace(is_authenticated=True, user_type="doctor", id=2)
        patient = SimpleNamespace(is_authenticated=True, user_type="patient", id=3)
        assert diet_mod.is_doctor_authorized_for_patient(doctor, 999) is True
        assert diet_mod.is_doctor_authorized_for_patient(patient, 3) is False
        assert diet_mod.is_doctor_authorized_for_patient(None, 3) is False

    @pytest.mark.parametrize(
        "value,kwargs,expected,expected_errors",
        [
            (None, {}, None, []),
            (None, {"required": True}, None, ["Calories is required."]),
            ("", {"required": True}, None, ["Calories is required."]),
            ("  ", {}, None, []),
            ("42", {}, 42, []),
            ("-5", {}, None, ["Calories cannot be negative."]),
            ("-5", {"allow_negative": True}, -5, []),
            ("3.5", {"is_float": True}, 3.5, []),
            ("3.5", {}, None, ["Calories must be a valid number."]),
            ("abc", {}, None, ["Calories must be a valid number."]),
            (7, {}, 7, []),
            (1.5, {"is_float": True}, 1.5, []),
        ],
    )
    def test_validate_numeric(self, value, kwargs, expected, expected_errors):
        errors = []
        result = diet_mod.validate_numeric(value, "Calories", errors, **kwargs)
        assert result == expected
        assert errors == expected_errors

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("08:30", time(8, 30)),
            ("8:30", time(8, 30)),
            ("08:30:45", time(8, 30, 45)),
            ("", None),
            (None, None),
            ("25:00", None),
            ("not-a-time", None),
        ],
    )
    def test_parse_time_string(self, raw, expected):
        assert diet_mod.parse_time_string(raw) == expected

    def test_calculate_nutrient_totals_empty(self, app):
        with app.app_context():
            totals = diet_mod.calculate_nutrient_totals([])
        assert totals == {
            "calories": None,
            "protein_grams": None,
            "carbs_grams": None,
            "fat_grams": None,
            "fiber_grams": None,
            "sodium_mg": None,
        }

    def test_calculate_nutrient_totals_aggregates_and_skips_bad_values(self, app):
        items = [
            {
                "calories": "100",
                "protein_grams": "10.555",
                "carbs_grams": 5,
                "fat_grams": None,
                "fiber_grams": "bad",
                "sodium_mg": "200",
            },
            {
                "calories": 50,
                "protein_grams": 4.445,
                "carbs_grams": "2.5",
                "fat_grams": "1.111",
                "fiber_grams": None,
                "sodium_mg": 100,
            },
        ]
        with app.app_context():
            totals = diet_mod.calculate_nutrient_totals(items)
        assert totals == {
            "calories": 150,
            "protein_grams": 15.0,
            "carbs_grams": 7.5,
            "fat_grams": 1.11,
            "fiber_grams": None,
            "sodium_mg": 300,
        }

    def test_get_enum_values_parses_enum(self, app, fake_db):
        fake_db.on(
            "SHOW COLUMNS FROM `diet_plans` LIKE 'plan_type'",
            one={"Type": "enum('weight_loss','diabetes','heart health')"},
        )
        with app.app_context():
            values = diet_mod.get_enum_values("diet_plans", "plan_type")
        assert values == ["weight_loss", "diabetes", "heart health"]
        query = fake_db.queries[0][0]
        assert query == "SHOW COLUMNS FROM `diet_plans` LIKE 'plan_type'"

    def test_get_enum_values_sanitizes_identifiers(self, app, fake_db):
        with app.app_context():
            values = diet_mod.get_enum_values("diet-plans;DROP", "plan`type")
        assert values == []
        query = fake_db.queries[0][0]
        assert query == "SHOW COLUMNS FROM `dietplansDROP` LIKE 'plantype'"

    def test_get_enum_values_returns_empty_for_non_enum_or_missing_row(self, app, fake_db):
        fake_db.on("SHOW COLUMNS FROM `t` LIKE 'c1'", one={"Type": "varchar(50)"})
        fake_db.on("SHOW COLUMNS FROM `t` LIKE 'c2'", one=None)
        with app.app_context():
            assert diet_mod.get_enum_values("t", "c1") == []
            assert diet_mod.get_enum_values("t", "c2") == []

    def test_get_enum_values_returns_empty_on_db_error(self, app, fake_db):
        fake_db.error("SHOW COLUMNS", mysql.connector.Error("schema boom"))
        with app.app_context():
            assert diet_mod.get_enum_values("diet_plans", "plan_type") == []

    def test_get_all_simple_builds_query_and_returns_rows(self, app, fake_db):
        rows = [{"user_id": 3, "display_name": "Pat One"}]
        fake_db.on("FROM `users`", rows=rows)
        with app.app_context():
            result = diet_mod.get_all_simple(
                "users",
                "user_id",
                "CONCAT(first_name, ' ', last_name)",
                display_name_alias="display_name",
                order_by="last_name ASC",
                where_clause="is_active = TRUE",
            )
        assert result == rows
        query, params = fake_db.queries[0]
        assert query == (
            "SELECT `user_id`, CONCAT(first_name, ' ', last_name) AS display_name "
            "FROM `users` WHERE is_active = TRUE ORDER BY last_name ASC"
        )
        assert params is None

    def test_get_all_simple_default_order(self, app, fake_db):
        fake_db.on("FROM `conditions`", rows=[])
        with app.app_context():
            diet_mod.get_all_simple("conditions", "condition_name", "condition_name")
        query = fake_db.queries[0][0]
        assert query.endswith("WHERE 1=1 ORDER BY `display_name` ASC")

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"table_name": "bad-table", "id_column": "id", "name_column_expression": "name"},
            {"table_name": "users", "id_column": "bad id", "name_column_expression": "name"},
            {"table_name": "users", "id_column": "id", "name_column_expression": "name", "display_name_alias": "bad alias"},
        ],
    )
    def test_get_all_simple_rejects_invalid_identifiers(self, app, fake_db, kwargs):
        with app.app_context():
            assert diet_mod.get_all_simple(**kwargs) == []
        assert fake_db.queries == []

    def test_get_all_simple_sanitizes_order_by_and_where_clause(self, app, fake_db):
        with app.app_context():
            result = diet_mod.get_all_simple(
                "conditions",
                "condition_name",
                "condition_name",
                order_by="name; DROP TABLE users",
                where_clause="1=1; DROP TABLE users",
            )
        assert result == []
        query = fake_db.queries[0][0]
        assert "ORDER BY `display_name` ASC" in query
        assert "WHERE 1=1 ORDER BY" in query
        assert "DROP" not in query

    def test_get_all_simple_returns_empty_when_db_unavailable(self, app, fake_db):
        fake_db.available = False
        with app.app_context():
            assert diet_mod.get_all_simple("conditions", "condition_name", "condition_name") == []

    def test_get_all_simple_returns_empty_on_db_error(self, app, fake_db):
        fake_db.error("FROM `conditions`", mysql.connector.Error("query boom"))
        with app.app_context():
            assert diet_mod.get_all_simple("conditions", "condition_name", "condition_name") == []

    def test_get_all_simple_returns_empty_on_unexpected_error(self, app, fake_db):
        fake_db.error("FROM `conditions`", RuntimeError("unexpected"))
        with app.app_context():
            assert diet_mod.get_all_simple("conditions", "condition_name", "condition_name") == []

    def test_get_all_conditions(self, app, fake_db):
        rows = [{"condition_name": "Diabetes", "condition_display_name": "Diabetes"}]
        fake_db.on("FROM `conditions`", rows=rows)
        with app.app_context():
            assert diet_mod.get_all_conditions() == rows
        query = fake_db.queries[0][0]
        assert "WHERE is_active = TRUE ORDER BY condition_name ASC" in query
        assert "condition_display_name" in query

    def test_get_all_active_patients(self, app, fake_db):
        rows = [{"user_id": 3, "patient_display_name": "Pat One"}]
        fake_db.on("FROM `users`", rows=rows)
        with app.app_context():
            assert diet_mod.get_all_active_patients() == rows
        query = fake_db.queries[0][0]
        assert "WHERE user_type = 'patient' AND account_status = 'active'" in query
        assert "patient_display_name" in query
        assert "ORDER BY last_name ASC, first_name ASC" in query

    def test_get_all_selectable_diet_plans(self, app, fake_db):
        rows = [{"plan_id": 5, "plan_name": "Keto"}]
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=rows)
        with app.app_context():
            assert diet_mod.get_all_selectable_diet_plans(2) == rows
        assert fake_db.params_for("is_public = TRUE OR creator_id = %s") == [(2,)]

    def test_get_all_selectable_diet_plans_error(self, app, fake_db):
        fake_db.error("is_public = TRUE OR creator_id = %s", mysql.connector.Error("boom"))
        with app.app_context():
            assert diet_mod.get_all_selectable_diet_plans(2) == []

    def test_get_paginated_diet_plans_search_filters_sort(self, app, fake_db):
        plans = [{"plan_id": 1, "plan_name": "Keto"}]
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS dp.*", rows=plans)
        fake_db.on("FOUND_ROWS()", one={"total": 7})
        with app.app_context():
            result = diet_mod.get_paginated_diet_plans(
                page=2,
                per_page=5,
                search_term="keto",
                sort_by="calories",
                sort_dir="desc",
                filters={"plan_type": "diabetes", "is_public": True},
            )
        assert result == {"items": plans, "total": 7}
        query = fake_db.queries[0][0]
        assert "AND (dp.plan_name LIKE %s OR dp.description LIKE %s OR dp.target_conditions LIKE %s)" in query
        assert "AND dp.plan_type = %s" in query
        assert "AND dp.is_public = %s" in query
        assert query.endswith("ORDER BY dp.calories DESC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [
            ("%keto%", "%keto%", "%keto%", "diabetes", 1, 5, 5)
        ]

    def test_get_paginated_diet_plans_private_filter_and_invalid_sort(self, app, fake_db):
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS dp.*", rows=[])
        fake_db.on("FOUND_ROWS()", one={"total": 0})
        with app.app_context():
            result = diet_mod.get_paginated_diet_plans(
                sort_by="not-a-column", sort_dir="sideways", filters={"is_public": False}
            )
        assert result == {"items": [], "total": 0}
        query = fake_db.queries[0][0]
        assert query.endswith("ORDER BY dp.plan_name ASC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [(0, 10, 0)]

    def test_get_paginated_diet_plans_handles_db_failures(self, app, fake_db):
        with app.app_context():
            assert diet_mod.get_paginated_diet_plans() == {"items": [], "total": 0}
        fake_db.error("SELECT SQL_CALC_FOUND_ROWS dp.*", mysql.connector.Error("boom"))
        with app.app_context():
            assert diet_mod.get_paginated_diet_plans() == {"items": [], "total": 0}

    def test_get_paginated_diet_plans_connection_failure(self, app, fake_db):
        fake_db.available = False
        with app.app_context():
            assert diet_mod.get_paginated_diet_plans() == {"items": [], "total": 0}

    def test_get_diet_plan_details_full(self, app, fake_db):
        plan = {"plan_id": 7, "plan_name": "Keto", "target_conditions": "Diabetes"}
        meals = [
            {"meal_id": 10, "meal_type": "breakfast", "time_of_day": timedelta(hours=8, minutes=15)},
            {"meal_id": 11, "meal_type": "lunch", "time_of_day": time(12, 30)},
        ]
        items = [
            {"meal_id": 10, "item_id": 1, "food_name": "Oats", "protein_grams": Decimal("4.50")},
            {"meal_id": 11, "item_id": 2, "food_name": "Rice", "protein_grams": Decimal("5.25")},
        ]
        fake_db.on("FROM diet_plans dp LEFT JOIN users", one=plan)
        fake_db.on("FROM diet_plan_meals WHERE plan_id = %s", rows=meals)
        fake_db.on("FROM diet_plan_food_items WHERE meal_id IN", rows=items)
        with app.app_context():
            details = diet_mod.get_diet_plan_details(7)
        assert details["plan"] == plan
        assert len(details["meals"]) == 2
        assert details["meals"][0]["time_of_day_obj"] == time(8, 15)
        assert details["meals"][1]["time_of_day_obj"] == time(12, 30)
        assert details["meals"][0]["food_items"][0]["protein_grams"] == 4.5
        assert details["meals"][1]["food_items"][0]["protein_grams"] == 5.25
        items_query = fake_db.executed("FROM diet_plan_food_items WHERE meal_id IN")[0]
        assert "IN (%s, %s)" in items_query
        assert fake_db.params_for("FROM diet_plan_food_items WHERE meal_id IN") == [(10, 11)]

    def test_get_diet_plan_details_no_meals(self, app, fake_db):
        plan = {"plan_id": 7, "plan_name": "Keto"}
        fake_db.on("FROM diet_plans dp LEFT JOIN users", one=plan)
        with app.app_context():
            details = diet_mod.get_diet_plan_details(7)
        assert details == {"plan": plan, "meals": []}
        assert fake_db.executed("FROM diet_plan_food_items") == []

    def test_get_diet_plan_details_not_found(self, app, fake_db):
        with app.app_context():
            assert diet_mod.get_diet_plan_details(7) is None

    def test_get_diet_plan_details_db_and_connection_failures(self, app, fake_db):
        fake_db.error("FROM diet_plans dp LEFT JOIN users", mysql.connector.Error("boom"))
        with app.app_context():
            assert diet_mod.get_diet_plan_details(7) is None
        fake_db.available = False
        with app.app_context():
            assert diet_mod.get_diet_plan_details(7) is None


# =============================================================================
# Diet plan routes
# =============================================================================

class TestDietPlanRoutes:
    def test_list_diet_plans_success_with_filters(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        plan_row = {"plan_id": 1, "plan_name": "Keto"}
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS dp.*", rows=[plan_row])
        fake_db.on("FOUND_ROWS()", one={"total": 12})
        on_enum(fake_db, "diet_plans", "plan_type", ["weight_loss", "diabetes"])

        resp = client.get(
            f"{DIET_BASE}/?search=keto&sort_by=calories&sort_dir=desc"
            "&filter_type=diabetes&filter_public=true&page=2"
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/diet_plan_list.html"
        assert ctx["plans"] == [plan_row]
        assert ctx["search_term"] == "keto"
        assert ctx["current_page"] == 2
        assert ctx["total_pages"] == 2
        assert ctx["sort_by"] == "calories"
        assert ctx["sort_dir"] == "DESC"
        assert ctx["filters"] == {"plan_type": "diabetes", "is_public": True}
        assert ctx["plan_types"] == ["weight_loss", "diabetes"]
        assert ctx["can_manage_plans"] is False
        assert ctx["request_args"].get("search") == "keto"
        query = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS dp.*")[0]
        assert "ORDER BY dp.calories DESC LIMIT %s OFFSET %s" in query
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [
            ("%keto%", "%keto%", "%keto%", "diabetes", 1, 10, 10)
        ]

    def test_list_diet_plans_private_filter_invalid_sort_and_manage_flag(
        self, client, login_as, fake_db, render_template_mock
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS dp.*", rows=[])
        fake_db.on("FOUND_ROWS()", one={"total": 0})
        on_enum(fake_db, "diet_plans", "plan_type", ["weight_loss"])

        resp = client.get(f"{DIET_BASE}/?sort_by=bogus&sort_dir=sideways&filter_public=false")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["plans"] == []
        assert ctx["total_pages"] == 0
        assert ctx["sort_by"] == "name"
        assert ctx["sort_dir"] == "ASC"
        assert ctx["filters"] == {"is_public": False}
        assert ctx["can_manage_plans"] is True
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [(0, 10, 0)]
        assert fake_db.params_for("FROM doctors doc") == [(2,)]

    @pytest.mark.parametrize("role", ["patient", "nutritionist"])
    def test_list_diet_plans_denied(self, client, login_as, fake_db, flashes, role):
        login_as(role)
        resp = client.get(f"{DIET_BASE}/")
        assert resp.status_code == 302
        assert resp.headers["Location"] == DASHBOARD
        assert flashes() == [("danger", "Access denied. Doctor or Dietitian role required to view diet plans.")]
        assert fake_db.queries == []

    def test_list_diet_plans_db_failure_renders_empty(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor")
        fake_db.error("SELECT SQL_CALC_FOUND_ROWS dp.*", mysql.connector.Error("plans boom"))
        fake_db.error("SHOW COLUMNS", mysql.connector.Error("enum boom"))

        resp = client.get(f"{DIET_BASE}/")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["plans"] == []
        assert ctx["total_pages"] == 0
        assert ctx["plan_types"] == []

    def test_view_diet_plan_success_details(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        plan = {
            "plan_id": 7,
            "plan_name": "Keto",
            "creator_id": 2,
            "is_public": 0,
            "target_conditions": "Diabetes, Hypertension , ,",
        }
        fake_db.on("FROM diet_plans dp LEFT JOIN users", one=plan)
        fake_db.on(
            "FROM diet_plan_meals WHERE plan_id = %s",
            rows=[{"meal_id": 10, "meal_type": "breakfast", "time_of_day": timedelta(hours=8, minutes=15)}],
        )
        fake_db.on(
            "FROM diet_plan_food_items WHERE meal_id IN",
            rows=[{"meal_id": 10, "item_id": 1, "food_name": "Oats", "protein_grams": Decimal("4.50")}],
        )

        resp = client.get(f"{DIET_BASE}/7")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/diet_plan_detail.html"
        assert ctx["details"]["plan"]["target_conditions_list"] == ["Diabetes", "Hypertension"]
        assert ctx["details"]["meals"][0]["time_of_day_obj"] == time(8, 15)
        assert ctx["details"]["meals"][0]["food_items"][0]["protein_grams"] == 4.5
        assert ctx["can_edit_this_plan"] is True

    @pytest.mark.parametrize(
        "is_dietitian,user_id,creator_id,is_public,expected",
        [
            (True, 2, 2, 0, True),
            (True, 2, 9, 1, True),
            (True, 2, 9, 0, False),
            (False, 2, 2, 1, False),
        ],
    )
    def test_view_diet_plan_can_edit_flag(
        self, client, login_as, fake_db, render_template_mock,
        is_dietitian, user_id, creator_id, is_public, expected
    ):
        if is_dietitian:
            allow_dietitian(fake_db)
        login_as("doctor", user_id=user_id)
        plan = {
            "plan_id": 7,
            "plan_name": "Keto",
            "creator_id": creator_id,
            "is_public": is_public,
            "target_conditions": None,
        }
        fake_db.on("FROM diet_plans dp LEFT JOIN users", one=plan)

        resp = client.get(f"{DIET_BASE}/7")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert bool(ctx["can_edit_this_plan"]) is expected

    def test_view_diet_plan_denied_patient(self, client, login_as, fake_db, flashes):
        login_as("patient", user_id=3)
        resp = client.get(f"{DIET_BASE}/7")
        assert resp.status_code == 302
        assert resp.headers["Location"] == DASHBOARD
        assert flashes() == [("danger", "Access denied. Doctor or Dietitian role required to view diet plan details.")]
        assert fake_db.queries == []

    def test_view_diet_plan_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor")
        resp = client.get(f"{DIET_BASE}/7")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("warning", "Diet plan not found.")]

    def test_view_diet_plan_db_error_becomes_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor")
        fake_db.error("FROM diet_plans dp LEFT JOIN users", mysql.connector.Error("boom"))
        resp = client.get(f"{DIET_BASE}/7")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("warning", "Diet plan not found.")]

    def test_add_diet_plan_get_form(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)

        resp = client.get(f"{DIET_BASE}/add")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["form_action"] == f"{DIET_BASE}/add"
        assert ctx["form_title"] == "Add New Diet Plan"
        assert ctx["plan"] is None
        assert ctx["meals"] == []
        assert ctx["plan_types"] == ["weight_loss", "diabetes"]
        assert ctx["meal_types"] == ["breakfast", "lunch", "dinner", "snack"]
        assert ctx["conditions"] == [{"condition_name": "Diabetes", "condition_display_name": "Diabetes"}]
        assert "errors" not in ctx

    def test_add_diet_plan_denied_patient(self, client, login_as, fake_db, flashes):
        login_as("patient", user_id=3)
        resp = client.get(f"{DIET_BASE}/add")
        assert resp.status_code == 302
        assert resp.headers["Location"] == DASHBOARD
        assert flashes() == [("danger", "Access denied. Registered Dietitian role required to add diet plans.")]
        assert fake_db.queries == []

    def test_add_diet_plan_denied_doctor_without_dietitian_specialization(
        self, client, login_as, fake_db, flashes
    ):
        deny_dietitian(fake_db)
        login_as("doctor", user_id=2)
        resp = client.get(f"{DIET_BASE}/add")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("danger", "Access denied. Registered Dietitian role required to add diet plans.")]

    def test_add_diet_plan_validation_errors(self, client, login_as, fake_db, render_template_mock, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        data = [
            ("plan_name", " "),
            ("plan_type", "invalid"),
            ("plan_calories", "-1"),
            ("plan_protein_grams", "abc"),
            ("plan_carbs_grams", "1.5"),
            ("target_conditions", "Diabetes"),
            ("target_conditions", "Hypertension"),
            ("is_public", "on"),
        ]

        resp = client.post(f"{DIET_BASE}/add", data=MultiDict(data))

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = [
            "Plan Name is required.",
            "Valid Plan Type is required.",
            "Plan Calories cannot be negative.",
            "Plan Protein must be a valid number.",
        ]
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["errors"] == expected_errors
        assert ctx["plan"]["target_conditions_list"] == ["Diabetes", "Hypertension"]
        assert ctx["plan"]["is_public"] is True
        assert flashes() == [("danger", error) for error in expected_errors]
        assert fake_db.executed("INSERT INTO diet_plans") == []

    def test_add_diet_plan_success(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("INSERT INTO diet_plans", lastrowid=42)
        data = [
            ("plan_name", "Keto Plan"),
            ("plan_type", "weight_loss"),
            ("description", " Low carb "),
            ("plan_calories", "1200"),
            ("plan_protein_grams", "75.5"),
            ("plan_carbs_grams", "20"),
            ("plan_fat_grams", "80.25"),
            ("plan_fiber_grams", "15"),
            ("plan_sodium_mg", "1500"),
            ("target_conditions", "Diabetes"),
            ("target_conditions", "Hypertension"),
            ("is_public", "on"),
        ]

        resp = client.post(f"{DIET_BASE}/add", data=MultiDict(data))

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/42/edit"
        assert flashes() == [
            ("success", "Diet plan 'Keto Plan' created. You can now add meals and food items.")
        ]
        assert fake_db.params_for("INSERT INTO diet_plans") == [
            (
                "Keto Plan",
                "weight_loss",
                "Low carb",
                1200,
                75.5,
                20,
                80.25,
                15,
                1500,
                True,
                2,
                "Diabetes,Hypertension",
                2,
            )
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_add_diet_plan_minimal_success_defaults(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("INSERT INTO diet_plans", lastrowid=43)

        resp = client.post(
            f"{DIET_BASE}/add",
            data=MultiDict([("plan_name", "Simple"), ("plan_type", "diabetes")]),
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/43/edit"
        assert fake_db.params_for("INSERT INTO diet_plans") == [
            ("Simple", "diabetes", None, None, None, None, None, None, None, False, 2, None, 2)
        ]

    def test_add_diet_plan_db_error_rolls_back(self, client, login_as, fake_db, render_template_mock, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.error("INSERT INTO diet_plans", mysql.connector.Error("insert failed"))

        resp = client.post(
            f"{DIET_BASE}/add",
            data={"plan_name": "Keto", "plan_type": "weight_loss", "description": "desc"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["plan"]["plan_name"] == "Keto"
        assert ctx["errors"] == []
        assert flashes() == [("danger", "Database error: insert failed")]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_add_diet_plan_unexpected_error_rolls_back(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.error("INSERT INTO diet_plans", RuntimeError("kaboom"))

        resp = client.post(
            f"{DIET_BASE}/add",
            data={"plan_name": "Keto", "plan_type": "weight_loss"},
        )

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["errors"] == []
        assert flashes() == [("danger", "An unexpected error occurred.")]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_edit_diet_plan_get_success(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        fake_db.on(
            "FROM diet_plans dp LEFT JOIN users",
            one={
                "plan_id": 7,
                "plan_name": "Keto",
                "plan_type": "weight_loss",
                "target_conditions": "Diabetes, Hypertension",
                "calories": 1200,
            },
        )

        resp = client.get(f"{DIET_BASE}/7/edit")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["form_action"] == f"{DIET_BASE}/7/edit"
        assert ctx["form_title"] == "Edit Diet Plan: Keto"
        assert ctx["plan"]["target_conditions_list"] == ["Diabetes", "Hypertension"]
        assert ctx["meals"] == []
        assert fake_db.params_for("SELECT creator_id, is_public FROM diet_plans") == [(7,)]

    def test_edit_diet_plan_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        resp = client.get(f"{DIET_BASE}/7/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("warning", "Diet plan not found.")]

    def test_edit_diet_plan_permission_db_error(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        fake_db.error("SELECT creator_id, is_public FROM diet_plans", mysql.connector.Error("boom"))
        resp = client.get(f"{DIET_BASE}/7/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("danger", "Database error checking permissions.")]

    @pytest.mark.parametrize(
        "role,user_id,creator_id,is_public,allow_diet_expected,location",
        [
            ("patient", 3, 2, 0, False, DASHBOARD),
            ("doctor", 2, 2, 1, False, f"{DIET_BASE}/7"),
            ("doctor", 2, 9, 0, True, f"{DIET_BASE}/7"),
        ],
    )
    def test_edit_diet_plan_denied_permissions(
        self, client, login_as, fake_db, flashes,
        role, user_id, creator_id, is_public, allow_diet_expected, location
    ):
        if allow_diet_expected:
            allow_dietitian(fake_db)
        login_as(role, user_id=user_id)
        fake_db.on(
            "SELECT creator_id, is_public FROM diet_plans",
            one={"creator_id": creator_id, "is_public": is_public},
        )

        resp = client.get(f"{DIET_BASE}/7/edit")

        assert resp.status_code == 302
        assert resp.headers["Location"] == location
        assert flashes() == [
            ("danger", "Access denied. You do not have permission to edit this diet plan.")
        ]

    def test_edit_diet_plan_get_missing_details(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})

        resp = client.get(f"{DIET_BASE}/7/edit")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("warning", "Diet plan not found.")]

    def test_edit_diet_plan_post_success_minimal(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        data = [
            ("plan_name", "Updated"),
            ("plan_type", "diabetes"),
            ("description", " hi "),
            ("is_public", "on"),
            ("target_conditions", "Diabetes"),
            ("target_conditions", "Hypertension"),
        ]

        resp = client.post(f"{DIET_BASE}/7/edit", data=MultiDict(data))

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/7"
        assert flashes() == [("success", "Diet plan 'Updated' updated successfully.")]
        assert fake_db.params_for("UPDATE diet_plans SET") == [
            ("Updated", "diabetes", "hi", True, "Diabetes,Hypertension", None, None, None, None, None, None, 2, 7),
            (None, None, None, None, None, None, 7),
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_edit_diet_plan_post_with_plan_nutrients_skips_calculated_update(
        self, client, login_as, fake_db, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        data = [
            ("plan_name", "Updated"),
            ("plan_type", "diabetes"),
            ("plan_calories", "500"),
            ("plan_protein_grams", "20.5"),
        ]

        resp = client.post(f"{DIET_BASE}/7/edit", data=MultiDict(data))

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/7"
        assert len(fake_db.executed("UPDATE diet_plans SET")) == 1
        assert fake_db.params_for("UPDATE diet_plans SET plan_name") == [
            ("Updated", "diabetes", None, False, None, 500, 20.5, None, None, None, None, 2, 7)
        ]

    def test_edit_diet_plan_post_validation_errors_before_update(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        data = [("plan_name", ""), ("plan_type", "bad"), ("plan_calories", "-5")]

        resp = client.post(f"{DIET_BASE}/7/edit", data=MultiDict(data))

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = [
            "Plan Calories cannot be negative.",
            "Plan Name is required.",
            "Valid Plan Type is required.",
        ]
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["errors"] == expected_errors
        assert ctx["plan"]["plan_id"] == 7
        assert ctx["plan"]["calories"] == "-5"
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("UPDATE diet_plans") == []
        assert sum(conn.rollbacks for conn in fake_db.connections) == 1
        assert sum(conn.commits for conn in fake_db.connections) == 0

    def test_edit_diet_plan_post_meal_validation_error_rolls_back(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        data = {
            "plan_name": "Updated",
            "plan_type": "diabetes",
            "meal_id": "4",
            "meal_name[4]": "",
            "meal_type[4]": "invalid",
        }

        resp = client.post(f"{DIET_BASE}/7/edit", data=MultiDict(data))

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = ["Meal Name required for meal ID 4.", "Meal Type for ''."]
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["errors"] == expected_errors
        assert ctx["form_title"] == "Edit Diet Plan: Updated"
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("UPDATE diet_plan_meals") == []
        assert len(fake_db.executed("UPDATE diet_plans SET plan_name")) == 1
        assert sum(conn.rollbacks for conn in fake_db.connections) == 1
        assert sum(conn.commits for conn in fake_db.connections) == 0

    def test_edit_diet_plan_post_meals_items_deletes_and_inserts(
        self, client, login_as, fake_db, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        fake_db.on("INSERT INTO diet_plan_meals", lastrowid=77)
        data = [
            ("plan_name", "Plan"),
            ("plan_type", "diabetes"),
            ("plan_calories", "800"),
            ("deleted_meal_ids", "3"),
            ("deleted_item_ids", "5"),
            ("meal_id", "4"),
            ("meal_name[4]", "Lunch"),
            ("meal_type[4]", "lunch"),
            ("meal_time[4]", "12:30"),
            ("meal_desc[4]", " midday "),
            ("item_id[4]", "10"),
            ("item_food_name[10]", "Rice"),
            ("item_serving_size[10]", "1 cup"),
            ("item_notes[10]", " cooked "),
            ("item_alternatives[10]", "Quinoa"),
            ("item_calories[10]", "200"),
            ("item_protein[10]", "5.5"),
            ("item_carbs[10]", "40.25"),
            ("item_fat[10]", "1.5"),
            ("new_item_food_name[4]", "Apple"),
            ("new_item_serving_size[4]", "1 medium"),
            ("new_item_notes[4]", " fresh "),
            ("new_item_alternatives[4]", "Pear"),
            ("new_item_calories[4]", "95"),
            ("new_item_protein[4]", "0.5"),
            ("new_item_carbs[4]", "25"),
            ("new_item_fat[4]", "0.3"),
            ("new_meal_name", "Snack"),
            ("new_meal_type", "snack"),
            ("new_meal_time", "15:00"),
            ("new_meal_desc", " afternoon "),
            ("new_item_food_name[new_0]", "Yogurt"),
            ("new_item_serving_size[new_0]", "100g"),
            ("new_item_notes[new_0]", ""),
            ("new_item_alternatives[new_0]", ""),
            ("new_item_calories[new_0]", "150"),
            ("new_item_protein[new_0]", "10"),
            ("new_item_carbs[new_0]", "12.5"),
            ("new_item_fat[new_0]", "5"),
        ]

        resp = client.post(f"{DIET_BASE}/7/edit", data=MultiDict(data))

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/7"
        assert flashes() == [("success", "Diet plan 'Plan' updated successfully.")]
        assert fake_db.params_for("DELETE FROM diet_plan_food_items WHERE meal_id IN") == [(3,)]
        assert fake_db.params_for("DELETE FROM diet_plan_meals WHERE meal_id IN") == [(3, 7)]
        assert fake_db.params_for("DELETE FROM diet_plan_food_items WHERE item_id IN") == [(5,)]
        assert fake_db.params_for("UPDATE diet_plan_food_items SET") == [
            ("Rice", "1 cup", "cooked", "Quinoa", 200, 5.5, 40.25, 1.5, 10, 4)
        ]
        assert fake_db.params_for("INSERT INTO diet_plan_food_items") == [
            (4, "Apple", "1 medium", "fresh", "Pear", 95, 0.5, 25, 0.3),
            (77, "Yogurt", "100g", None, None, 150, 10.0, 12.5, 5.0),
        ]
        assert fake_db.params_for("UPDATE diet_plan_meals SET") == [
            ("Lunch", "lunch", time(12, 30), "midday", 295, 6.0, 65.25, 1.8, None, None, 4, 7),
            (150, 10.0, 12.5, 5.0, None, None, 77),
        ]
        assert fake_db.params_for("INSERT INTO diet_plan_meals") == [
            (7, "Snack", "snack", time(15, 0), "afternoon")
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.rollbacks == 0

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error("edit boom"), "Database error updating plan: edit boom"),
            (RuntimeError("kaboom"), "An unexpected error occurred during update."),
        ],
    )
    def test_edit_diet_plan_post_update_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, error, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        setup_diet_plan_form_rules(fake_db)
        fake_db.on("SELECT creator_id, is_public FROM diet_plans", one={"creator_id": 2, "is_public": 0})
        fake_db.error("UPDATE diet_plans SET plan_name", error)

        resp = client.post(
            f"{DIET_BASE}/7/edit",
            data={"plan_name": "Plan", "plan_type": "diabetes", "plan_calories": "100"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/diet_plan_form.html"
        assert ctx["form_title"] == "Edit Diet Plan: Plan"
        assert ctx["errors"] == []
        assert flashes() == [("danger", expected_flash)]
        assert sum(conn.rollbacks for conn in fake_db.connections) == 1
        assert sum(conn.commits for conn in fake_db.connections) == 0

    def test_delete_diet_plan_success(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT plan_name, creator_id, is_public FROM diet_plans",
            one={"plan_name": "Keto", "creator_id": 2, "is_public": 0},
        )
        fake_db.on("SELECT 1 FROM user_diet_plans WHERE plan_id = %s AND active = TRUE", one=None)
        fake_db.on("DELETE FROM diet_plans WHERE plan_id = %s", rowcount=1)

        resp = client.post(f"{DIET_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("success", "Diet plan 'Keto' deleted successfully.")]
        assert len(fake_db.executed("DELETE FROM diet_plan_food_items")) == 1
        assert fake_db.params_for("DELETE FROM diet_plan_meals") == [(7,)]
        assert fake_db.params_for("DELETE FROM diet_plans") == [(7,)]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.rollbacks == 0
        assert conn.transactions == 1

    def test_delete_diet_plan_active_assignment_blocks(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT plan_name, creator_id, is_public FROM diet_plans",
            one={"plan_name": "Keto", "creator_id": 2, "is_public": 0},
        )
        fake_db.on("SELECT 1 FROM user_diet_plans WHERE plan_id = %s AND active = TRUE", one={"1": 1})

        resp = client.post(f"{DIET_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/7"
        assert flashes() == [
            ("warning", "Cannot delete plan 'Keto'. It is actively assigned to one or more patients.")
        ]
        assert fake_db.executed("DELETE FROM") == []
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_delete_diet_plan_zero_rowcount_rolls_back(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT plan_name, creator_id, is_public FROM diet_plans",
            one={"plan_name": "Keto", "creator_id": 2, "is_public": 0},
        )
        fake_db.on("DELETE FROM diet_plans WHERE plan_id = %s", rowcount=0)

        resp = client.post(f"{DIET_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [
            (
                "danger",
                "Could not delete plan 'Keto'. It might have historical assignments or related data preventing deletion.",
            )
        ]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (
                mysql.connector.Error(errno=1451, msg="fk"),
                "Cannot delete plan 'Keto'. It is referenced by other records (e.g., inactive assignments).",
            ),
            (
                mysql.connector.Error(errno=1045, msg="boom"),
                "Database error deleting plan: boom",
            ),
            (
                RuntimeError("kaboom"),
                "An unexpected error occurred while deleting 'Keto'.",
            ),
        ],
    )
    def test_delete_diet_plan_delete_errors(
        self, client, login_as, fake_db, flashes, error, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT plan_name, creator_id, is_public FROM diet_plans",
            one={"plan_name": "Keto", "creator_id": 2, "is_public": 0},
        )
        fake_db.error("DELETE FROM diet_plan_meals", error)

        resp = client.post(f"{DIET_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("danger", expected_flash)]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_delete_diet_plan_connection_error_on_delete(
        self, client, login_as, fake_db, flashes, monkeypatch
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT plan_name, creator_id, is_public FROM diet_plans",
            one={"plan_name": "Keto", "creator_id": 2, "is_public": 0},
        )
        original = diet_mod.get_db_connection
        calls = {"count": 0}

        def flaky_get_connection():
            calls["count"] += 1
            if calls["count"] == 1:
                return original()
            return None

        monkeypatch.setattr(diet_mod, "get_db_connection", flaky_get_connection)

        resp = client.post(f"{DIET_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("danger", "Database connection error.")]
        assert fake_db.executed("DELETE FROM") == []

    def test_delete_diet_plan_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        resp = client.post(f"{DIET_BASE}/7/delete")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("warning", "Diet plan not found.")]

    def test_delete_diet_plan_permission_db_error(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        fake_db.error("SELECT plan_name, creator_id, is_public FROM diet_plans", mysql.connector.Error("boom"))
        resp = client.post(f"{DIET_BASE}/7/delete")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/"
        assert flashes() == [("danger", "Database error checking permissions.")]

    @pytest.mark.parametrize(
        "role,user_id,creator_id,is_public,location",
        [
            ("patient", 3, 2, 0, DASHBOARD),
            ("doctor", 2, 2, 1, f"{DIET_BASE}/7"),
        ],
    )
    def test_delete_diet_plan_denied_permissions(
        self, client, login_as, fake_db, flashes, role, user_id, creator_id, is_public, location
    ):
        login_as(role, user_id=user_id)
        fake_db.on(
            "SELECT plan_name, creator_id, is_public FROM diet_plans",
            one={"plan_name": "Keto", "creator_id": creator_id, "is_public": is_public},
        )

        resp = client.post(f"{DIET_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == location
        assert flashes() == [
            ("danger", "Access denied. You do not have permission to delete this diet plan.")
        ]

    def test_assign_diet_plan_get_dietitian(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        patients = [{"user_id": 3, "patient_display_name": "Pat One"}]
        plans = [{"plan_id": 5, "plan_name": "Keto"}]
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=patients)
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=plans)

        resp = client.get(f"{DIET_BASE}/assign")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/assign_plan_form.html"
        assert ctx["patients"] == patients
        assert ctx["diet_plans"] == plans
        assert ctx["form_data"] is None
        assert fake_db.params_for("is_public = TRUE OR creator_id = %s") == [(2,)]

    @pytest.mark.parametrize(
        "role,user_id,location",
        [
            ("patient", 3, DASHBOARD),
            ("doctor", 2, f"{DIET_BASE}/assignments"),
        ],
    )
    def test_assign_diet_plan_denied(self, client, login_as, fake_db, flashes, role, user_id, location):
        if role == "doctor":
            deny_dietitian(fake_db)
        login_as(role, user_id=user_id)
        resp = client.get(f"{DIET_BASE}/assign")
        assert resp.status_code == 302
        assert resp.headers["Location"] == location
        assert flashes() == [
            ("danger", "Access denied. Registered Dietitian role required to assign diet plans.")
        ]

    def test_assign_diet_plan_post_validation_errors(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=[])
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=[])
        data = {"end_date": "not-a-date", "notes": "n"}

        resp = client.post(f"{DIET_BASE}/assign", data=data)

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = [
            "Patient selection is required.",
            "Diet Plan selection is required.",
            "Start Date is required.",
            "Invalid End Date format (YYYY-MM-DD).",
        ]
        assert template == "Doctor_Portal/DietPlans/assign_plan_form.html"
        assert ctx["form_data"] == {"end_date": "not-a-date", "notes": "n"}
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("INSERT INTO user_diet_plans") == []

    def test_assign_diet_plan_post_invalid_start_and_end_before_start(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=[])
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=[])

        resp = client.post(
            f"{DIET_BASE}/assign",
            data={
                "patient_user_id": "3",
                "plan_id": "5",
                "start_date": "2026-13-01",
                "end_date": "2026-05-01",
            },
        )
        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["form_data"]["start_date"] == "2026-13-01"
        assert flashes() == [("danger", "Invalid Start Date format (YYYY-MM-DD).")]

        resp = client.post(
            f"{DIET_BASE}/assign",
            data={
                "patient_user_id": "3",
                "plan_id": "5",
                "start_date": "2026-05-10",
                "end_date": "2026-05-09",
            },
        )
        assert resp.status_code == 200
        assert flashes()[-1] == ("danger", "End Date cannot be before Start Date.")

    def test_assign_diet_plan_success(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=[])
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=[])
        fake_db.on("SELECT 1 FROM user_diet_plans WHERE user_id = %s AND active = TRUE", one=None)

        resp = client.post(
            f"{DIET_BASE}/assign",
            data={
                "patient_user_id": "3",
                "plan_id": "5",
                "start_date": "2026-05-01",
                "end_date": "2026-06-01",
                "notes": "  low carb  ",
            },
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/assignments"
        assert flashes() == [("success", "Diet plan assigned successfully.")]
        assert fake_db.params_for("INSERT INTO user_diet_plans") == [
            (3, 5, 2, date(2026, 5, 1), date(2026, 6, 1), "low carb")
        ]
        assert fake_db.params_for("SELECT 1 FROM user_diet_plans WHERE user_id") == [(3,)]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.rollbacks == 0

    def test_assign_diet_plan_success_without_end_date(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=[])
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=[])

        resp = client.post(
            f"{DIET_BASE}/assign",
            data={"patient_user_id": "3", "plan_id": "5", "start_date": "2026-05-01"},
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/assignments"
        assert fake_db.params_for("INSERT INTO user_diet_plans") == [
            (3, 5, 2, date(2026, 5, 1), None, None)
        ]

    def test_assign_diet_plan_patient_already_active(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=[])
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=[])
        fake_db.on("SELECT 1 FROM user_diet_plans WHERE user_id = %s AND active = TRUE", one={"1": 1})

        resp = client.post(
            f"{DIET_BASE}/assign",
            data={
                "patient_user_id": "3",
                "plan_id": "5",
                "start_date": "2026-05-01",
            },
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/assign_plan_form.html"
        assert ctx["form_data"]["patient_user_id"] == "3"
        assert flashes() == [
            (
                "warning",
                "Patient already has an active diet plan assigned. Deactivate the existing one first or edit its end date.",
            )
        ]
        assert fake_db.executed("INSERT INTO user_diet_plans") == []
        assert fake_db.connections[-1].commits == 0

    @pytest.mark.parametrize(
        "error,expected_category,expected_flash",
        [
            (
                mysql.connector.Error(errno=1062, msg="dup"),
                "warning",
                "Failed to assign plan. A similar active assignment might exist.",
            ),
            (
                mysql.connector.Error(errno=1452, msg="fk"),
                "danger",
                "Invalid patient or plan selected. Please check your selections.",
            ),
            (
                mysql.connector.Error(errno=1045, msg="denied"),
                "danger",
                "Database error: denied",
            ),
            (
                RuntimeError("kaboom"),
                "danger",
                "An unexpected error occurred during assignment.",
            ),
        ],
    )
    def test_assign_diet_plan_db_errors(
        self, client, login_as, fake_db, render_template_mock, flashes,
        error, expected_category, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("WHERE user_type = 'patient' AND account_status = 'active'", rows=[])
        fake_db.on("is_public = TRUE OR creator_id = %s", rows=[])
        fake_db.error("INSERT INTO user_diet_plans", error)

        resp = client.post(
            f"{DIET_BASE}/assign",
            data={
                "patient_user_id": "3",
                "plan_id": "5",
                "start_date": "2026-05-01",
            },
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/assign_plan_form.html"
        assert ctx["form_data"]["start_date"] == "2026-05-01"
        assert flashes() == [(expected_category, expected_flash)]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_list_assignments_success(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        rows = [{"user_diet_plan_id": 1, "plan_name": "Keto"}]
        fake_db.on("FROM user_diet_plans udp", rows=rows)

        resp = client.get(f"{DIET_BASE}/assignments")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/assignments_list.html"
        assert ctx["assignments"] == rows
        assert ctx["can_manage_assignments"] is True
        assert len(fake_db.executed("FROM user_diet_plans udp")) == 1

    def test_list_assignments_doctor_not_dietitian_and_db_error(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("doctor", user_id=2)
        fake_db.error("FROM user_diet_plans udp", mysql.connector.Error("boom"))

        resp = client.get(f"{DIET_BASE}/assignments")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/assignments_list.html"
        assert ctx["assignments"] == []
        assert ctx["can_manage_assignments"] is False
        assert flashes() == [("danger", "Error fetching diet plan assignments.")]

    def test_list_assignments_denied_patient(self, client, login_as, fake_db, flashes):
        login_as("patient", user_id=3)
        resp = client.get(f"{DIET_BASE}/assignments")
        assert resp.status_code == 302
        assert resp.headers["Location"] == DASHBOARD
        assert flashes() == [("danger", "Access denied. Doctor or Dietitian role required to view assignments.")]
        assert fake_db.queries == []

    def test_deactivate_assignment_success(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)

        resp = client.post(f"{DIET_BASE}/assignments/44/deactivate")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/assignments"
        assert flashes() == [("success", "Assignment deactivated successfully.")]
        assert fake_db.params_for("UPDATE user_diet_plans SET active = FALSE") == [(44,)]
        assert fake_db.connections[-1].commits == 1

    def test_deactivate_assignment_rowcount_zero_still_commits(
        self, client, login_as, fake_db, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("UPDATE user_diet_plans SET active = FALSE", rowcount=0)

        resp = client.post(f"{DIET_BASE}/assignments/44/deactivate")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/assignments"
        assert flashes() == [("warning", "Assignment not found or already inactive.")]
        assert fake_db.connections[-1].commits == 1

    @pytest.mark.parametrize(
        "role,user_id,location",
        [
            ("patient", 3, DASHBOARD),
            ("doctor", 2, f"{DIET_BASE}/assignments"),
        ],
    )
    def test_deactivate_assignment_denied(self, client, login_as, fake_db, flashes, role, user_id, location):
        if role == "doctor":
            deny_dietitian(fake_db)
        login_as(role, user_id=user_id)
        resp = client.post(f"{DIET_BASE}/assignments/44/deactivate")
        assert resp.status_code == 302
        assert resp.headers["Location"] == location
        assert flashes() == [
            ("danger", "Access denied. Registered Dietitian role required to deactivate assignments.")
        ]

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error("db boom"), "Database error deactivating assignment."),
            (
                RuntimeError("kaboom"),
                "An unexpected error occurred while deactivating the assignment.",
            ),
        ],
    )
    def test_deactivate_assignment_errors(
        self, client, login_as, fake_db, flashes, error, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.error("UPDATE user_diet_plans SET active = FALSE", error)

        resp = client.post(f"{DIET_BASE}/assignments/44/deactivate")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/assignments"
        assert flashes() == [("danger", expected_flash)]
        assert fake_db.connections[-1].rollbacks == 1

    def test_nutrition_progress_patient_self(self, client, login_as, fake_db, render_template_mock):
        login_as("patient", user_id=3)
        fake_db.on(
            "FROM users WHERE user_id = %s AND user_type = 'patient'",
            one={"user_id": 3, "first_name": "Pat", "last_name": "One"},
        )
        logs = [{"log_id": 1, "log_date": date(2026, 1, 1)}]
        fake_db.on("FROM user_nutrition_logs", rows=logs)

        resp = client.get(f"{DIET_BASE}/progress/3")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/nutrition_progress.html"
        assert ctx["patient"] == {"user_id": 3, "first_name": "Pat", "last_name": "One"}
        assert ctx["logs"] == logs
        assert ctx["can_add_log"] is True
        assert isinstance(ctx["now"], datetime)
        assert fake_db.params_for("FROM user_nutrition_logs") == [(3,)]

    def test_nutrition_progress_doctor_view(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        fake_db.on(
            "FROM users WHERE user_id = %s AND user_type = 'patient'",
            one={"user_id": 3, "first_name": "Pat", "last_name": "One"},
        )

        resp = client.get(f"{DIET_BASE}/progress/3")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["patient"]["user_id"] == 3
        assert ctx["logs"] == []
        assert ctx["can_add_log"] is False

    @pytest.mark.parametrize(
        "role,user_id,patient_id",
        [
            ("patient", 3, 4),
            ("admin", 1, 3),
            ("nutritionist", 4, 3),
        ],
    )
    def test_nutrition_progress_denied(self, client, login_as, fake_db, flashes, role, user_id, patient_id):
        login_as(role, user_id=user_id)

        resp = client.get(f"{DIET_BASE}/progress/{patient_id}")

        assert resp.status_code == 302
        assert resp.headers["Location"] == DASHBOARD
        assert flashes() == [("danger", "Access denied to view this nutrition progress.")]
        assert fake_db.queries == []

    def test_nutrition_progress_patient_not_found(self, client, login_as, fake_db, flashes):
        login_as("patient", user_id=3)
        resp = client.get(f"{DIET_BASE}/progress/3")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{DIET_BASE}/assignments"
        assert flashes() == [("warning", "Patient not found.")]
        assert fake_db.executed("FROM user_nutrition_logs") == []

    def test_nutrition_progress_db_error_renders_empty(self, client, login_as, fake_db, render_template_mock, flashes):
        login_as("doctor", user_id=2)
        fake_db.error("FROM users WHERE user_id", mysql.connector.Error("boom"))

        resp = client.get(f"{DIET_BASE}/progress/3")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/DietPlans/nutrition_progress.html"
        assert ctx["patient"] is None
        assert ctx["logs"] == []
        assert flashes() == [("danger", "Database error fetching nutrition progress.")]

    def test_nutrition_progress_unexpected_error_renders_empty(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("patient", user_id=3)
        fake_db.on(
            "FROM users WHERE user_id = %s AND user_type = 'patient'",
            one={"user_id": 3, "first_name": "Pat", "last_name": "One"},
        )
        fake_db.error("FROM user_nutrition_logs", RuntimeError("kaboom"))

        resp = client.get(f"{DIET_BASE}/progress/3")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["patient"]["user_id"] == 3
        assert ctx["logs"] == []
        assert ctx["can_add_log"] is True
        assert flashes() == [
            ("danger", "An unexpected error occurred while fetching nutrition progress.")
        ]


# =============================================================================
# Food item helpers
# =============================================================================

class TestFoodItemHelpers:
    @pytest.mark.parametrize(
        "value,kwargs,expected,expected_errors",
        [
            (None, {}, None, []),
            (None, {"required": True}, None, ["Calories is required."]),
            ("", {"required": True}, None, ["Calories is required."]),
            ("  ", {}, None, []),
            ("42", {}, 42, []),
            ("-5", {}, None, ["Calories cannot be negative."]),
            ("-5", {"allow_negative": True}, -5, []),
            ("3.5", {"is_float": True}, 3.5, []),
            ("3.5", {}, None, ["Calories must be a valid number."]),
            ("abc", {}, None, ["Calories must be a valid number."]),
            (7, {}, 7, []),
        ],
    )
    def test_validate_numeric_food_item(self, value, kwargs, expected, expected_errors):
        errors = []
        result = food_mod.validate_numeric_food_item(value, "Calories", errors, **kwargs)
        assert result == expected
        assert errors == expected_errors

    def test_get_paginated_food_items_search_sort(self, app, fake_db):
        rows = [{"food_item_id": 1, "item_name": "Apple"}]
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS fi.*", rows=rows)
        fake_db.on("FOUND_ROWS()", one={"total": 31})
        with app.app_context():
            result = food_mod.get_paginated_food_items(
                page=2, per_page=5, search_term="apple", sort_by="calories", sort_dir="desc"
            )
        assert result == {"items": rows, "total": 31}
        query = fake_db.queries[0][0]
        assert "WHERE fi.is_active = TRUE" in query
        assert "AND (fi.item_name LIKE %s OR fi.notes LIKE %s)" in query
        assert query.endswith("ORDER BY fi.calories DESC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [("%apple%", "%apple%", 5, 5)]

    def test_get_paginated_food_items_invalid_sort_falls_back(self, app, fake_db):
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS fi.*", rows=[])
        fake_db.on("FOUND_ROWS()", one={"total": 0})
        with app.app_context():
            result = food_mod.get_paginated_food_items(sort_by="bogus", sort_dir="sideways")
        assert result == {"items": [], "total": 0}
        query = fake_db.queries[0][0]
        assert query.endswith("ORDER BY fi.item_name ASC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [(15, 0)]

    def test_get_paginated_food_items_without_total_row(self, app, fake_db):
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS fi.*", rows=[])
        with app.app_context():
            result = food_mod.get_paginated_food_items()
        assert result == {"items": [], "total": 0}

    def test_get_paginated_food_items_handles_db_and_connection_failures(self, app, fake_db):
        fake_db.error("SELECT SQL_CALC_FOUND_ROWS fi.*", mysql.connector.Error("boom"))
        with app.app_context():
            assert food_mod.get_paginated_food_items() == {"items": [], "total": 0}
        fake_db.available = False
        with app.app_context():
            assert food_mod.get_paginated_food_items() == {"items": [], "total": 0}

    def test_get_food_item_details(self, app, fake_db):
        item = {"food_item_id": 5, "item_name": "Apple"}
        fake_db.on("SELECT * FROM food_item_library WHERE food_item_id = %s", one=item)
        with app.app_context():
            assert food_mod.get_food_item_details(5) == item
        assert fake_db.params_for("SELECT * FROM food_item_library WHERE food_item_id") == [(5,)]

    def test_get_food_item_details_failures(self, app, fake_db):
        fake_db.error("SELECT * FROM food_item_library WHERE food_item_id", mysql.connector.Error("boom"))
        with app.app_context():
            assert food_mod.get_food_item_details(5) is None
        fake_db.available = False
        with app.app_context():
            assert food_mod.get_food_item_details(5) is None


# =============================================================================
# Food item routes
# =============================================================================

class TestFoodItemRoutes:
    def test_list_food_items_success(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        item = {"food_item_id": 1, "item_name": "Apple"}
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS fi.*", rows=[item])
        fake_db.on("FOUND_ROWS()", one={"total": 31})

        resp = client.get(f"{FOOD_BASE}/?search=apple&sort_by=calories&sort_dir=desc&page=2")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/FoodItems/food_item_list.html"
        assert ctx["items"] == [item]
        assert ctx["search_term"] == "apple"
        assert ctx["current_page"] == 2
        assert ctx["total_pages"] == 3
        assert ctx["sort_by"] == "calories"
        assert ctx["sort_dir"] == "DESC"
        assert ctx["valid_sort_columns"] == food_mod.VALID_SORT_COLUMNS
        assert ctx["can_manage_food_items"] is False
        assert ctx["request_args"].get("search") == "apple"
        query = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS fi.*")[0]
        assert query.endswith("ORDER BY fi.calories DESC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [("%apple%", "%apple%", 15, 15)]

    def test_list_food_items_dietitian_manage_flag_and_sort_fallback(
        self, client, login_as, fake_db, render_template_mock
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS fi.*", rows=[])
        fake_db.on("FOUND_ROWS()", one={"total": 0})

        resp = client.get(f"{FOOD_BASE}/?sort_by=bogus&sort_dir=sideways")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["sort_by"] == "name"
        assert ctx["sort_dir"] == "ASC"
        assert ctx["total_pages"] == 0
        assert ctx["can_manage_food_items"] is True
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [(15, 0)]

    @pytest.mark.parametrize("role", ["patient", "nutritionist"])
    def test_list_food_items_denied(self, client, login_as, fake_db, flashes, role):
        login_as(role)
        resp = client.get(f"{FOOD_BASE}/")
        assert resp.status_code == 302
        assert resp.headers["Location"] == DASHBOARD
        assert flashes() == [("danger", "Access denied. Doctor or Dietitian role required to view food library.")]
        assert fake_db.queries == []

    def test_list_food_items_db_failure_renders_empty(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("doctor")
        fake_db.error("SELECT SQL_CALC_FOUND_ROWS fi.*", mysql.connector.Error("boom"))

        resp = client.get(f"{FOOD_BASE}/")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["items"] == []
        assert ctx["total_pages"] == 0

    @pytest.mark.parametrize("role", ["patient", "doctor"])
    def test_add_food_item_denied(self, client, login_as, fake_db, flashes, role):
        if role == "doctor":
            deny_dietitian(fake_db)
        login_as(role, user_id=2 if role == "doctor" else 3)
        resp = client.get(f"{FOOD_BASE}/add")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [
            ("danger", "Access denied. Dietitian role required to add food items to the library.")
        ]

    def test_add_food_item_get_form(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)

        resp = client.get(f"{FOOD_BASE}/add")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["form_action"] == f"{FOOD_BASE}/add"
        assert ctx["form_title"] == "Add New Food Item"
        assert ctx["item"] is None
        assert ctx["errors"] == []

    def test_add_food_item_validation_errors(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        data = {
            "item_name": " ",
            "serving_size": "",
            "calories": "-5",
            "protein_grams": "abc",
            "carbs_grams": "10.5",
            "fat_grams": "",
            "fiber_grams": "-1",
            "sodium_mg": "bad",
        }

        resp = client.post(f"{FOOD_BASE}/add", data=data)

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = [
            "Item Name is required.",
            "Serving Size is required.",
            "Calories cannot be negative.",
            "Protein (g) must be a valid number.",
            "Fiber (g) cannot be negative.",
            "Sodium (mg) must be a valid number.",
        ]
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["item"] == data
        assert ctx["errors"] == expected_errors
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("INSERT INTO food_item_library") == []

    def test_add_food_item_duplicate_active_name(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT 1 FROM food_item_library WHERE item_name = %s AND is_active = TRUE",
            rows=[{"1": 1}],
        )

        resp = client.post(
            f"{FOOD_BASE}/add",
            data={"item_name": "Apple", "serving_size": "1 medium", "calories": "95"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_error = "A food item named 'Apple' already exists in the active library."
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["errors"] == [expected_error]
        assert ctx["item"]["item_name"] == "Apple"
        assert flashes() == [("danger", expected_error)]
        assert fake_db.params_for(
            "SELECT 1 FROM food_item_library WHERE item_name = %s AND is_active = TRUE"
        ) == [("Apple",)]
        assert fake_db.executed("INSERT INTO food_item_library") == []

    def test_add_food_item_success(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        data = {
            "item_name": " Apple ",
            "serving_size": " 1 medium ",
            "notes": "  fresh  ",
            "calories": "95",
            "protein_grams": "0.5",
            "carbs_grams": "25.25",
            "fat_grams": "0.3",
            "fiber_grams": "4.4",
            "sodium_mg": "1",
        }

        resp = client.post(f"{FOOD_BASE}/add", data=data)

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("success", "Food item 'Apple' added successfully.")]
        assert fake_db.params_for("INSERT INTO food_item_library") == [
            ("Apple", "1 medium", 95, 0.5, 25.25, 0.3, 4.4, 1, "fresh", 2)
        ]
        assert fake_db.params_for(
            "SELECT 1 FROM food_item_library WHERE item_name = %s AND is_active = TRUE"
        ) == [("Apple",)]
        conn = fake_db.connections[-1]
        assert conn.commits == 1

    def test_add_food_item_minimal_success_with_none_fields(
        self, client, login_as, fake_db, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)

        resp = client.post(
            f"{FOOD_BASE}/add",
            data={"item_name": "Apple", "serving_size": "1 medium"},
        )

        assert resp.status_code == 302
        assert fake_db.params_for("INSERT INTO food_item_library") == [
            ("Apple", "1 medium", None, None, None, None, None, None, None, 2)
        ]

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (
                mysql.connector.Error(errno=1062, msg="dup"),
                "Error: A food item with the name 'Apple' might already exist (possibly inactive).",
            ),
            (
                mysql.connector.Error(errno=1045, msg="denied"),
                "Database error occurred: denied",
            ),
            (
                RuntimeError("kaboom"),
                "An unexpected error occurred while adding the food item.",
            ),
        ],
    )
    def test_add_food_item_insert_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, error, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.error("INSERT INTO food_item_library", error)

        resp = client.post(
            f"{FOOD_BASE}/add",
            data={"item_name": "Apple", "serving_size": "1 medium"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["errors"] == []
        assert ctx["item"]["item_name"] == "Apple"
        assert flashes() == [("danger", expected_flash)]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_add_food_item_uniqueness_check_db_error(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.error(
            "SELECT 1 FROM food_item_library WHERE item_name = %s AND is_active = TRUE",
            mysql.connector.Error(msg="check failed"),
        )

        resp = client.post(
            f"{FOOD_BASE}/add",
            data={"item_name": "Apple", "serving_size": "1 medium"},
        )

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["errors"] == []
        assert flashes() == [("danger", "Database error occurred: check failed")]
        assert fake_db.executed("INSERT INTO food_item_library") == []

    def test_edit_food_item_denied(self, client, login_as, fake_db, flashes):
        deny_dietitian(fake_db)
        login_as("doctor", user_id=2)
        resp = client.get(f"{FOOD_BASE}/5/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("danger", "Access denied. Dietitian role required to edit food items.")]

    def test_edit_food_item_not_found(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        resp = client.get(f"{FOOD_BASE}/5/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("warning", "Food item not found.")]
        assert fake_db.params_for("SELECT * FROM food_item_library WHERE food_item_id") == [(5,)]

    def test_edit_food_item_get_success(self, client, login_as, fake_db, render_template_mock):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        item = {
            "food_item_id": 5,
            "item_name": "Apple",
            "serving_size": "1 medium",
            "calories": 95,
            "is_active": 1,
        }
        fake_db.on("SELECT * FROM food_item_library WHERE food_item_id = %s", one=item)

        resp = client.get(f"{FOOD_BASE}/5/edit")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["form_action"] == f"{FOOD_BASE}/5/edit"
        assert ctx["form_title"] == "Edit Food Item: Apple"
        assert ctx["item"] == item
        assert ctx["errors"] == []

    def test_edit_food_item_post_validation_error_preserves_state(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT * FROM food_item_library WHERE food_item_id = %s",
            one={"food_item_id": 5, "item_name": "Apple", "is_active": 0},
        )
        data = {"item_name": "New Name", "serving_size": "", "calories": "bad"}

        resp = client.post(f"{FOOD_BASE}/5/edit", data=data)

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = ["Serving Size is required.", "Calories must be a valid number."]
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["errors"] == expected_errors
        assert ctx["form_title"] == "Edit Food Item: New Name"
        assert ctx["form_action"] == f"{FOOD_BASE}/5/edit"
        assert ctx["item"]["item_name"] == "New Name"
        assert ctx["item"]["food_item_id"] == 5
        assert ctx["item"]["is_active"] == 0
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("UPDATE food_item_library") == []

    def test_edit_food_item_post_success_changed_name(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT * FROM food_item_library WHERE food_item_id = %s",
            one={"food_item_id": 5, "item_name": "Apple", "is_active": 1},
        )
        data = {
            "item_name": "Pear",
            "serving_size": "1 large",
            "calories": "100",
            "protein_grams": "0.5",
            "carbs_grams": "25",
            "fat_grams": "0.3",
            "fiber_grams": "5",
            "sodium_mg": "2",
            "notes": " ",
            "is_active": "on",
        }

        resp = client.post(f"{FOOD_BASE}/5/edit", data=data)

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("success", "Food item 'Pear' updated successfully.")]
        assert fake_db.params_for(
            "SELECT 1 FROM food_item_library WHERE item_name = %s AND food_item_id != %s"
        ) == [("Pear", 5)]
        assert fake_db.params_for("UPDATE food_item_library SET") == [
            ("Pear", "1 large", 100, 0.5, 25, 0.3, 5, 2, None, True, 5)
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1

    def test_edit_food_item_unchanged_name_skips_uniqueness_check(
        self, client, login_as, fake_db, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT * FROM food_item_library WHERE food_item_id = %s",
            one={"food_item_id": 5, "item_name": "Apple", "is_active": 1},
        )
        fake_db.on("UPDATE food_item_library SET", rowcount=0)

        resp = client.post(
            f"{FOOD_BASE}/5/edit",
            data={"item_name": "Apple", "serving_size": "1 medium", "calories": "95"},
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("warning", "Food item not found or no changes were made.")]
        assert fake_db.executed("food_item_id != %s") == []
        assert fake_db.connections[-1].commits == 0
        assert fake_db.params_for("UPDATE food_item_library SET") == [
            ("Apple", "1 medium", 95, None, None, None, None, None, None, 1, 5)
        ]

    def test_edit_food_item_duplicate_name(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT * FROM food_item_library WHERE food_item_id = %s",
            one={"food_item_id": 5, "item_name": "Apple", "is_active": 1},
        )
        fake_db.on(
            "SELECT 1 FROM food_item_library WHERE item_name = %s AND food_item_id != %s",
            rows=[{"1": 1}],
        )

        resp = client.post(
            f"{FOOD_BASE}/5/edit",
            data={"item_name": "Pear", "serving_size": "1", "calories": "50"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_error = "Another active food item named 'Pear' already exists."
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["errors"] == [expected_error]
        assert ctx["item"]["food_item_id"] == 5
        assert flashes() == [("danger", expected_error)]
        assert fake_db.executed("UPDATE food_item_library") == []

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (
                mysql.connector.Error(errno=1062, msg="dup"),
                "Error: A food item with the name 'Pear' might already exist.",
            ),
            (
                mysql.connector.Error(errno=1045, msg="denied"),
                "Database error: denied",
            ),
            (
                RuntimeError("kaboom"),
                "An unexpected error occurred while updating the food item.",
            ),
        ],
    )
    def test_edit_food_item_update_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, error, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT * FROM food_item_library WHERE food_item_id = %s",
            one={"food_item_id": 5, "item_name": "Apple", "is_active": 1},
        )
        fake_db.error("UPDATE food_item_library SET", error)

        resp = client.post(
            f"{FOOD_BASE}/5/edit",
            data={"item_name": "Pear", "serving_size": "1", "calories": "50"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/FoodItems/food_item_form.html"
        assert ctx["errors"] == []
        assert ctx["form_title"] == "Edit Food Item: Pear"
        assert flashes() == [("danger", expected_flash)]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_delete_food_item_denied(self, client, login_as, fake_db, flashes):
        deny_dietitian(fake_db)
        login_as("doctor", user_id=2)
        resp = client.post(f"{FOOD_BASE}/5/delete")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [
            ("danger", "Access denied. Dietitian role required to deactivate food items.")
        ]

    def test_delete_food_item_not_found(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        resp = client.post(f"{FOOD_BASE}/5/delete")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("warning", "Food item not found.")]
        assert fake_db.executed("UPDATE food_item_library") == []

    def test_delete_food_item_success(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT item_name FROM food_item_library WHERE food_item_id = %s",
            one={"item_name": "Apple"},
        )

        resp = client.post(f"{FOOD_BASE}/5/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("success", "Food item 'Apple' deactivated successfully.")]
        assert fake_db.params_for("UPDATE food_item_library SET is_active = FALSE") == [(5,)]
        assert fake_db.connections[-1].commits == 1

    def test_delete_food_item_zero_rowcount_warns(self, client, login_as, fake_db, flashes):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT item_name FROM food_item_library WHERE food_item_id = %s",
            one={"item_name": "Apple"},
        )
        fake_db.on("UPDATE food_item_library SET is_active = FALSE", rowcount=0)

        resp = client.post(f"{FOOD_BASE}/5/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [
            ("warning", "Could not deactivate food item 'Apple'. It might already be inactive.")
        ]
        assert fake_db.connections[-1].commits == 1

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error("db boom"), "Database error occurred: db boom"),
            (
                RuntimeError("kaboom"),
                "An unexpected error occurred while deactivating 'Apple'.",
            ),
        ],
    )
    def test_delete_food_item_update_errors(
        self, client, login_as, fake_db, flashes, error, expected_flash
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT item_name FROM food_item_library WHERE food_item_id = %s",
            one={"item_name": "Apple"},
        )
        fake_db.error("UPDATE food_item_library SET is_active = FALSE", error)

        resp = client.post(f"{FOOD_BASE}/5/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("danger", expected_flash)]
        assert fake_db.connections[-1].rollbacks == 1

    def test_delete_food_item_fetch_name_db_error(
        self, client, login_as, fake_db, flashes
    ):
        allow_dietitian(fake_db)
        login_as("doctor", user_id=2)
        fake_db.error(
            "SELECT item_name FROM food_item_library WHERE food_item_id = %s",
            mysql.connector.Error("db boom"),
        )

        resp = client.post(f"{FOOD_BASE}/5/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{FOOD_BASE}/"
        assert flashes() == [("danger", "Database error occurred: db boom")]
        assert fake_db.executed("UPDATE food_item_library") == []

    def test_search_food_items_json_denied(self, client, login_as, fake_db):
        login_as("patient", user_id=3)
        resp = client.get(f"{FOOD_BASE}/search?q=apple")
        assert resp.status_code == 403
        assert resp.get_json() == {"error": "Access Denied. Doctor or Dietitian role required."}
        assert fake_db.queries == []

    @pytest.mark.parametrize("url", [f"/search", "/search?q=", "/search?q=a"])
    def test_search_food_items_json_short_query_returns_empty(
        self, client, login_as, fake_db, url
    ):
        login_as("doctor", user_id=2)
        resp = client.get(FOOD_BASE + url)
        assert resp.status_code == 200
        assert resp.get_json() == []
        assert fake_db.queries == []

    def test_search_food_items_json_success_converts_types(
        self, client, login_as, fake_db
    ):
        login_as("doctor", user_id=2)
        row = {
            "food_item_id": 1,
            "item_name": "Apple",
            "serving_size": "1 medium",
            "calories": Decimal("95.5"),
            "protein_grams": Decimal("0.5"),
            "carbs_grams": 25,
            "fat_grams": Decimal("0.3"),
            "fiber_grams": Decimal("4.4"),
            "sodium_mg": 1,
            "notes": "fresh",
            "updated_at": date(2026, 1, 2),
        }
        fake_db.on("FROM food_item_library", rows=[row])

        resp = client.get(f"{FOOD_BASE}/search?q=ap&limit=5")

        assert resp.status_code == 200
        data = resp.get_json()
        assert data == [
            {
                "food_item_id": 1,
                "item_name": "Apple",
                "serving_size": "1 medium",
                "calories": 95.5,
                "protein_grams": 0.5,
                "carbs_grams": 25,
                "fat_grams": 0.3,
                "fiber_grams": 4.4,
                "sodium_mg": 1,
                "notes": "fresh",
                "updated_at": "2026-01-02",
            }
        ]
        assert fake_db.params_for("FROM food_item_library") == [("%ap%", "%ap%", "ap%", 5)]
        query = fake_db.executed("FROM food_item_library")[0]
        assert "WHERE is_active = TRUE AND (item_name LIKE %s OR notes LIKE %s)" in query
        assert "LIMIT %s" in query

        resp = client.get(f"{FOOD_BASE}/search?q=ap")
        assert resp.status_code == 200
        assert fake_db.params_for("FROM food_item_library")[-1] == ("%ap%", "%ap%", "ap%", 10)

    def test_search_food_items_json_db_error(self, client, login_as, fake_db):
        login_as("doctor", user_id=2)
        fake_db.error("FROM food_item_library", mysql.connector.Error("search boom"))
        resp = client.get(f"{FOOD_BASE}/search?q=apple")
        assert resp.status_code == 500
        assert resp.get_json() == {"error": "Database search failed"}

    def test_search_food_items_json_unexpected_error(self, client, login_as, fake_db):
        login_as("doctor", user_id=2)
        fake_db.error("FROM food_item_library", RuntimeError("kaboom"))
        resp = client.get(f"{FOOD_BASE}/search?q=apple")
        assert resp.status_code == 500
        assert resp.get_json() == {"error": "An unexpected error occurred during search"}


# =============================================================================
# Vaccine helpers
# =============================================================================

class TestVaccineHelpers:
    def test_is_doctor_helper(self, monkeypatch):
        monkeypatch.setattr(
            vaccine_mod, "current_user", SimpleNamespace(is_authenticated=True, user_type="doctor")
        )
        assert vaccine_mod.is_doctor() is True
        monkeypatch.setattr(
            vaccine_mod, "current_user", SimpleNamespace(is_authenticated=False, user_type="doctor")
        )
        assert vaccine_mod.is_doctor() is False
        monkeypatch.setattr(
            vaccine_mod, "current_user", SimpleNamespace(is_authenticated=True, user_type="patient")
        )
        assert vaccine_mod.is_doctor() is False

    def test_generate_custom_secure_filename(self, monkeypatch):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 2, 3, 4, 5, 60000)

        monkeypatch.setattr(vaccine_mod, "datetime", FrozenDateTime)
        assert (
            vaccine_mod.generate_custom_secure_filename("My Photo (1).PNG", prefix="cat_")
            == "cat_20260102030405060000_My_Photo_1.PNG"
        )
        assert (
            vaccine_mod.generate_custom_secure_filename("../../evil.png")
            == "20260102030405060000_evil.png"
        )

    def test_get_enum_values_parses_and_sanitizes(self, app, fake_db):
        fake_db.on(
            "SHOW COLUMNS FROM `vaccines` LIKE 'vaccine_type'",
            one={"Type": "enum('live','inactivated')"},
        )
        with app.app_context():
            assert vaccine_mod.get_enum_values("vaccines", "vaccine_type") == ["live", "inactivated"]
        assert fake_db.queries[0][0] == "SHOW COLUMNS FROM `vaccines` LIKE 'vaccine_type'"

        with app.app_context():
            assert vaccine_mod.get_enum_values("vac-cines;DROP", "type`col") == []
        assert fake_db.queries[1][0] == "SHOW COLUMNS FROM `vaccinesDROP` LIKE 'typecol'"

    def test_get_enum_values_errors_return_empty(self, app, fake_db):
        fake_db.error("SHOW COLUMNS", mysql.connector.Error("boom"))
        with app.app_context():
            assert vaccine_mod.get_enum_values("vaccines", "vaccine_type") == []

    def test_get_all_vaccine_categories_with_details(self, app, fake_db):
        rows = [{"category_id": 1, "category_name": "Flu", "vaccine_count": 2}]
        fake_db.on("FROM vaccine_categories vc", rows=rows)
        with app.app_context():
            assert vaccine_mod.get_all_vaccine_categories_with_details() == rows
            vaccine_mod.get_all_vaccine_categories_with_details(include_inactive=True)
        active_query = fake_db.queries[0][0]
        all_query = fake_db.queries[1][0]
        assert "WHERE vc.is_active = TRUE" in active_query
        assert "WHERE vc.is_active = TRUE" not in all_query
        assert "LEFT JOIN vaccines v ON vc.category_id = v.category_id AND v.is_active = TRUE" in all_query
        assert "GROUP BY" in all_query

    def test_get_all_vaccine_categories_with_details_error(self, app, fake_db):
        fake_db.error("FROM vaccine_categories vc", mysql.connector.Error("boom"))
        with app.app_context():
            assert vaccine_mod.get_all_vaccine_categories_with_details() == []

    def test_get_vaccine_category_by_id(self, app, fake_db):
        category = {"category_id": 1, "category_name": "Flu", "is_active": 1}
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)
        with app.app_context():
            assert vaccine_mod.get_vaccine_category_by_id(1) == category
        assert fake_db.params_for("FROM vaccine_categories WHERE category_id") == [(1,)]

    def test_get_vaccine_category_by_id_missing_or_error(self, app, fake_db):
        with app.app_context():
            assert vaccine_mod.get_vaccine_category_by_id(1) is None
        fake_db.error("FROM vaccine_categories WHERE category_id", mysql.connector.Error("boom"))
        with app.app_context():
            assert vaccine_mod.get_vaccine_category_by_id(1) is None

    def test_get_paginated_vaccines_search_filters_sort(self, app, fake_db):
        rows = [{"vaccine_id": 1, "vaccine_name": "Flu"}]
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id", rows=rows)
        fake_db.on("FOUND_ROWS()", one={"total": 20})
        with app.app_context():
            result = vaccine_mod.get_paginated_vaccines(
                page=2,
                per_page=6,
                search_term="flu",
                sort_by="type",
                sort_dir="desc",
                filters={"category_id": "2", "vaccine_type": "live"},
                category_id_filter=5,
            )
        assert result == {"items": rows, "total": 20}
        query = fake_db.queries[0][0]
        assert "WHERE v.is_active = TRUE" in query
        assert "AND (v.vaccine_name LIKE %s OR v.abbreviation LIKE %s OR v.diseases_prevented LIKE %s OR vc.category_name LIKE %s OR v.manufacturer LIKE %s)" in query
        assert query.endswith("ORDER BY v.vaccine_type DESC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [
            ("%flu%", "%flu%", "%flu%", "%flu%", "%flu%", "2", 5, "live", 6, 6)
        ]

    def test_get_paginated_vaccines_defaults_and_invalid_sort(self, app, fake_db):
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id", rows=[])
        fake_db.on("FOUND_ROWS()", one={"total": 0})
        with app.app_context():
            result = vaccine_mod.get_paginated_vaccines(sort_by="bogus", sort_dir="sideways")
        assert result == {"items": [], "total": 0}
        query = fake_db.queries[0][0]
        assert query.endswith("ORDER BY v.vaccine_name ASC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [(15, 0)]

    def test_get_paginated_vaccines_missing_total_row_keeps_items(self, app, fake_db):
        rows = [{"vaccine_id": 1}]
        fake_db.on("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id", rows=rows)
        with app.app_context():
            result = vaccine_mod.get_paginated_vaccines()
        assert result == {"items": rows, "total": 0}

    def test_get_paginated_vaccines_errors_return_empty(self, app, fake_db):
        fake_db.error("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id", mysql.connector.Error("boom"))
        with app.app_context():
            assert vaccine_mod.get_paginated_vaccines() == {"items": [], "total": 0}
        fake_db.available = False
        with app.app_context():
            assert vaccine_mod.get_paginated_vaccines() == {"items": [], "total": 0}

    def test_get_vaccine_details_full(self, app, fake_db):
        vaccine = {"vaccine_id": 7, "vaccine_name": "Flu", "category_name": "Respiratory"}
        fake_db.on("SELECT v.*, vc.category_name FROM vaccines v", one=vaccine)
        with app.app_context():
            assert vaccine_mod.get_vaccine_details_full(7) == vaccine
        assert fake_db.params_for("SELECT v.*, vc.category_name FROM vaccines v") == [(7,)]

    def test_get_vaccine_details_full_missing_or_error(self, app, fake_db):
        with app.app_context():
            assert vaccine_mod.get_vaccine_details_full(7) is None
        fake_db.error("SELECT v.*, vc.category_name FROM vaccines v", mysql.connector.Error("boom"))
        with app.app_context():
            assert vaccine_mod.get_vaccine_details_full(7) is None

    def test_get_vaccine_basic_info(self, app, fake_db):
        vaccine = {"vaccine_id": 7, "vaccine_name": "Flu"}
        fake_db.on("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE", one=vaccine)
        with app.app_context():
            assert vaccine_mod.get_vaccine_basic_info(7) == vaccine
        assert fake_db.params_for("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE") == [(7,)]

    def test_get_vaccine_basic_info_missing_or_error(self, app, fake_db):
        with app.app_context():
            assert vaccine_mod.get_vaccine_basic_info(7) is None
        fake_db.error(
            "SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE",
            mysql.connector.Error("boom"),
        )
        with app.app_context():
            assert vaccine_mod.get_vaccine_basic_info(7) is None


# =============================================================================
# Vaccine category routes
# =============================================================================

class TestVaccineCategoryRoutes:
    def test_list_vaccine_categories_success(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        categories = [{"category_id": 1, "category_name": "Flu", "vaccine_count": 2}]
        fake_db.on("FROM vaccine_categories vc", rows=categories)

        resp = client.get(f"{VACCINE_BASE}/categories")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_list.html"
        assert ctx["categories"] == categories
        query = fake_db.executed("FROM vaccine_categories vc")[0]
        assert "WHERE vc.is_active = TRUE" in query

    def test_list_vaccine_categories_db_failure_renders_empty(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("doctor", user_id=2)
        fake_db.error("FROM vaccine_categories vc", mysql.connector.Error("boom"))

        resp = client.get(f"{VACCINE_BASE}/categories")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["categories"] == []

    def test_list_vaccine_categories_forbidden_for_admin(self, client, login_as, fake_db):
        login_as("admin", user_id=1)
        resp = client.get(f"{VACCINE_BASE}/categories")
        assert resp.status_code == 403
        assert resp.get_json() == {"error": "Forbidden"}
        assert fake_db.queries == []

    def test_add_vaccine_category_get_form(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)

        resp = client.get(f"{VACCINE_BASE}/categories/add")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["form_title"] == "Add New Vaccine Category"
        assert ctx["category"] == {}
        assert ctx["form_action"] == f"{VACCINE_BASE}/categories/add"
        assert "errors" not in ctx

    def test_add_vaccine_category_missing_name(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("doctor", user_id=2)
        data = {"category_name": " ", "description": " desc ", "target_group": " kids "}

        resp = client.post(f"{VACCINE_BASE}/categories/add", data=data)

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["form_title"] == "Add New Vaccine Category"
        assert ctx["category"] == data
        assert ctx["form_action"] == f"{VACCINE_BASE}/categories/add"
        assert ctx["errors"] == ["Category Name is required."]
        assert flashes() == [("danger", "Category Name is required.")]
        assert fake_db.queries == []

    def test_add_vaccine_category_accepts_png_extension(
        self, client, login_as, app, fake_db, tmp_path, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        set_upload_config(monkeypatch, app, tmp_path, allowed=["png", "jpg", "jpeg"])
        fake_db.on("INSERT INTO vaccine_categories", lastrowid=7)
        data = {
            "category_name": "Flu",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.png"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/add", data=data, content_type="multipart/form-data"
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category 'Flu' added successfully.")]
        saved = list(tmp_path.glob("cat_*_photo.png"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == b"imgbytes"
        assert fake_db.params_for("INSERT INTO vaccine_categories")[0][3] == saved[0].name

    def test_add_vaccine_category_missing_upload_folder(
        self, client, login_as, app, fake_db, render_template_mock, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_VACCINE_CATEGORY_IMAGES", None)
        monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", ["png"])
        data = {
            "category_name": "Flu",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.image"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/add", data=data, content_type="multipart/form-data"
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["errors"] == ["Server error: Upload folder for category images not configured."]
        assert flashes() == [
            ("danger", "Server error: Upload folder for category images not configured.")
        ]
        assert fake_db.queries == []

    def test_add_vaccine_category_image_save_error(
        self, client, login_as, app, fake_db, tmp_path, render_template_mock, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        not_a_dir = tmp_path / "not_a_dir"
        not_a_dir.write_text("x")
        set_upload_config(monkeypatch, app, not_a_dir)
        data = {
            "category_name": "Flu",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.image"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/add", data=data, content_type="multipart/form-data"
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert len(ctx["errors"]) == 1
        assert ctx["errors"][0].startswith("Could not save image:")
        assert flashes()[0][0] == "danger"
        assert flashes()[0][1].startswith("Could not save image:")
        assert fake_db.queries == []

    def test_add_vaccine_category_success_without_image(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        fake_db.on("INSERT INTO vaccine_categories", lastrowid=5)
        data = {"category_name": " Flu ", "description": "  ", "target_group": " kids "}

        resp = client.post(f"{VACCINE_BASE}/categories/add", data=data)

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category 'Flu' added successfully.")]
        assert fake_db.params_for("INSERT INTO vaccine_categories") == [
            ("Flu", None, "kids", None)
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_add_vaccine_category_success_with_image(
        self, client, login_as, app, fake_db, tmp_path, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        set_upload_config(monkeypatch, app, tmp_path)
        fake_db.on("INSERT INTO vaccine_categories", lastrowid=6)
        data = {
            "category_name": "Flu",
            "description": "desc",
            "target_group": "kids",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.image"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/add", data=data, content_type="multipart/form-data"
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category 'Flu' added successfully.")]
        saved = list(tmp_path.glob("cat_*_photo.image"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == b"imgbytes"
        params = fake_db.params_for("INSERT INTO vaccine_categories")[0]
        assert params == ("Flu", "desc", "kids", saved[0].name)
        assert fake_db.connections[-1].commits == 1

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error("db boom"), "Database error adding category: db boom"),
            (RuntimeError("kaboom"), "An unexpected error occurred: kaboom"),
        ],
    )
    def test_add_vaccine_category_db_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, error, expected_flash
    ):
        login_as("doctor", user_id=2)
        fake_db.error("INSERT INTO vaccine_categories", error)

        resp = client.post(
            f"{VACCINE_BASE}/categories/add",
            data={"category_name": "Flu", "description": "desc"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["category"] == {"category_name": "Flu", "description": "desc"}
        assert ctx["errors"] == []
        assert flashes() == [("danger", expected_flash)]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_edit_vaccine_category_get_not_found(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        resp = client.get(f"{VACCINE_BASE}/categories/3/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("warning", "Vaccine category not found.")]
        assert fake_db.params_for("FROM vaccine_categories WHERE category_id") == [(3,)]

    def test_edit_vaccine_category_get_db_error_becomes_not_found(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        fake_db.error("FROM vaccine_categories WHERE category_id", mysql.connector.Error("boom"))
        resp = client.get(f"{VACCINE_BASE}/categories/3/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("warning", "Vaccine category not found.")]

    def test_edit_vaccine_category_get_success(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("doctor", user_id=2)
        category = {
            "category_id": 3,
            "category_name": "Flu",
            "description": "desc",
            "target_group": "kids",
            "image_filename": "old.png",
            "is_active": 1,
        }
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)

        resp = client.get(f"{VACCINE_BASE}/categories/3/edit")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["form_title"] == "Edit Category: Flu"
        assert ctx["category"] == category
        assert ctx["form_action"] == f"{VACCINE_BASE}/categories/3/edit"
        assert "errors" not in ctx

    def test_edit_vaccine_category_missing_name(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("doctor", user_id=2)
        category = {
            "category_id": 3,
            "category_name": "Flu",
            "description": "desc",
            "target_group": "kids",
            "image_filename": "old.png",
            "is_active": 1,
        }
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)
        data = {"category_name": " ", "description": "x"}

        resp = client.post(f"{VACCINE_BASE}/categories/3/edit", data=data)

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["form_title"] == "Edit Category: Flu"
        assert ctx["errors"] == ["Category name is required."]
        assert ctx["category"]["category_name"] == " "
        assert ctx["category"]["description"] == "x"
        assert ctx["category"]["image_filename"] == "old.png"
        assert flashes() == [("danger", "Category name is required.")]
        assert fake_db.executed("UPDATE vaccine_categories SET") == []

    def test_edit_vaccine_category_accepts_png_extension(
        self, client, login_as, app, fake_db, tmp_path, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        set_upload_config(monkeypatch, app, tmp_path, allowed=["png", "jpg"])
        category = {"category_id": 3, "category_name": "Flu", "image_filename": "old.png"}
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)
        data = {
            "category_name": "Flu",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.png"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data=data,
            content_type="multipart/form-data",
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category 'Flu' updated successfully.")]
        saved = list(tmp_path.glob("cat_*_photo.png"))
        assert len(saved) == 1
        assert fake_db.params_for("UPDATE vaccine_categories SET")[0][3] == saved[0].name

    def test_edit_vaccine_category_missing_upload_folder(
        self, client, login_as, app, fake_db, render_template_mock, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        monkeypatch.setitem(app.config, "UPLOAD_FOLDER_VACCINE_CATEGORY_IMAGES", None)
        monkeypatch.setitem(app.config, "ALLOWED_IMAGE_EXTENSIONS", ["png"])
        category = {"category_id": 3, "category_name": "Flu", "image_filename": "old.png"}
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)
        data = {
            "category_name": "Flu",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.image"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data=data,
            content_type="multipart/form-data",
        )

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["errors"] == ["Server error: Upload folder for category images not configured."]
        assert flashes() == [
            ("danger", "Server error: Upload folder for category images not configured.")
        ]
        assert fake_db.executed("UPDATE vaccine_categories SET") == []

    def test_edit_vaccine_category_image_save_error(
        self, client, login_as, app, fake_db, tmp_path, render_template_mock, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        not_a_dir = tmp_path / "not_a_dir"
        not_a_dir.write_text("x")
        set_upload_config(monkeypatch, app, not_a_dir)
        category = {"category_id": 3, "category_name": "Flu", "image_filename": "old.png"}
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)
        data = {
            "category_name": "Flu",
            "image_file": (io.BytesIO(b"imgbytes"), "photo.image"),
        }

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data=data,
            content_type="multipart/form-data",
        )

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert len(ctx["errors"]) == 1
        assert ctx["errors"][0].startswith("Could not save new image:")
        assert flashes()[0][1].startswith("Could not save new image:")
        assert fake_db.executed("UPDATE vaccine_categories SET") == []

    def test_edit_vaccine_category_success_without_image(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        category = {
            "category_id": 3,
            "category_name": "Flu",
            "description": "desc",
            "target_group": "kids",
            "image_filename": "old.png",
        }
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data={"category_name": "Flu 2", "description": " ", "target_group": ""},
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category 'Flu 2' updated successfully.")]
        assert fake_db.params_for("UPDATE vaccine_categories SET") == [
            ("Flu 2", None, None, "old.png", 3)
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_edit_vaccine_category_success_with_new_image_removes_old(
        self, client, login_as, app, fake_db, tmp_path, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        set_upload_config(monkeypatch, app, tmp_path)
        old_file = tmp_path / "old.png"
        old_file.write_bytes(b"old")
        category = {
            "category_id": 3,
            "category_name": "Flu",
            "description": "desc",
            "target_group": "kids",
            "image_filename": "old.png",
        }
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data={
                "category_name": "Flu 2",
                "description": "desc",
                "target_group": "kids",
                "image_file": (io.BytesIO(b"newbytes"), "new.image"),
            },
            content_type="multipart/form-data",
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category 'Flu 2' updated successfully.")]
        saved = list(tmp_path.glob("cat_*_new.image"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == b"newbytes"
        assert not old_file.exists()
        assert fake_db.params_for("UPDATE vaccine_categories SET") == [
            ("Flu 2", "desc", "kids", saved[0].name, 3)
        ]
        assert fake_db.connections[-1].commits == 1

    def test_edit_vaccine_category_old_image_delete_error_is_logged(
        self, client, login_as, app, fake_db, tmp_path, flashes, monkeypatch
    ):
        login_as("doctor", user_id=2)
        monkeypatch.setattr(
            vaccine_mod, "allowed_file", lambda filename, config_key: True
        )
        set_upload_config(monkeypatch, app, tmp_path)
        old_path = tmp_path / "old.png"
        old_path.mkdir()
        category = {
            "category_id": 3,
            "category_name": "Flu",
            "image_filename": "old.png",
        }
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data={
                "category_name": "Flu 2",
                "image_file": (io.BytesIO(b"newbytes"), "new.image"),
            },
            content_type="multipart/form-data",
        )

        assert resp.status_code == 302
        assert flashes() == [("success", "Vaccine category 'Flu 2' updated successfully.")]
        assert old_path.is_dir()
        saved = list(tmp_path.glob("cat_*_new.image"))
        assert len(saved) == 1
        assert fake_db.params_for("UPDATE vaccine_categories SET") == [
            ("Flu 2", None, None, saved[0].name, 3)
        ]
        assert fake_db.connections[-1].commits == 1

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (
                mysql.connector.Error("update boom"),
                "Database error updating category: update boom",
            ),
            (RuntimeError("kaboom"), "An unexpected error occurred: kaboom"),
        ],
    )
    def test_edit_vaccine_category_db_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, error, expected_flash
    ):
        login_as("doctor", user_id=2)
        category = {
            "category_id": 3,
            "category_name": "Flu",
            "description": "desc",
            "target_group": "kids",
            "image_filename": "old.png",
        }
        fake_db.on("FROM vaccine_categories WHERE category_id = %s", one=category)
        fake_db.error("UPDATE vaccine_categories SET", error)

        resp = client.post(
            f"{VACCINE_BASE}/categories/3/edit",
            data={"category_name": "Flu 2", "description": "desc"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/category_form.html"
        assert ctx["form_title"] == "Edit Category: Flu"
        assert ctx["category"]["category_name"] == "Flu 2"
        assert ctx["category"]["image_filename"] == "old.png"
        assert ctx["errors"] == []
        assert flashes() == [("danger", expected_flash)]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_delete_vaccine_category_with_active_vaccines(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT COUNT(*) as vaccine_count FROM vaccines WHERE category_id = %s AND is_active = TRUE",
            one={"vaccine_count": 3},
        )

        resp = client.post(f"{VACCINE_BASE}/categories/3/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [
            (
                "danger",
                "Cannot deactivate category: It still contains 3 active vaccine(s). Please deactivate or reassign them first.",
            )
        ]
        assert fake_db.executed("UPDATE vaccine_categories SET is_active = FALSE") == []
        conn = fake_db.connections[-1]
        assert conn.commits == 0
        assert conn.transactions == 0

    def test_delete_vaccine_category_success(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        # No COUNT row configured -> fetchone() returns None -> treated as 0 active vaccines.
        fake_db.on("UPDATE vaccine_categories SET is_active = FALSE", rowcount=1)

        resp = client.post(f"{VACCINE_BASE}/categories/3/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("success", "Vaccine category deactivated successfully.")]
        assert fake_db.params_for("UPDATE vaccine_categories SET is_active = FALSE") == [(3,)]
        assert fake_db.params_for("SELECT COUNT(*) as vaccine_count") == [(3,)]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_delete_vaccine_category_zero_rowcount_warns_without_commit(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT COUNT(*) as vaccine_count FROM vaccines",
            one={"vaccine_count": 0},
        )
        fake_db.on("UPDATE vaccine_categories SET is_active = FALSE", rowcount=0)

        resp = client.post(f"{VACCINE_BASE}/categories/3/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("warning", "Vaccine category not found or already inactive.")]
        assert fake_db.connections[-1].commits == 0

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error("db boom"), "Error deactivating category: db boom"),
            (RuntimeError("kaboom"), "Error deactivating category: kaboom"),
        ],
    )
    def test_delete_vaccine_category_errors(
        self, client, login_as, fake_db, flashes, monkeypatch, error, expected_flash
    ):
        patch_in_transaction(monkeypatch, vaccine_mod)
        login_as("doctor", user_id=2)
        fake_db.on(
            "SELECT COUNT(*) as vaccine_count FROM vaccines",
            one={"vaccine_count": 0},
        )
        fake_db.error("UPDATE vaccine_categories SET is_active = FALSE", error)

        resp = client.post(f"{VACCINE_BASE}/categories/3/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("danger", expected_flash)]
        assert fake_db.connections[-1].rollbacks == 1


# =============================================================================
# Vaccine item routes
# =============================================================================

class TestVaccineItemRoutes:
    def test_list_vaccines_success_with_filters(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        vaccine_rows = [{"vaccine_id": 1, "vaccine_name": "Flu"}]
        categories = [{"category_id": 1, "category_name": "Flu"}]
        setup_vaccine_list_rules(fake_db, vaccine_rows=vaccine_rows, total=16, categories=categories)

        resp = client.get(
            f"{VACCINE_BASE}/?search=flu&sort_by=type&sort_dir=desc"
            "&filter_category_id=2&filter_vaccine_type=live&page=2"
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_list.html"
        assert ctx["vaccines"] == vaccine_rows
        assert ctx["search_term"] == "flu"
        assert ctx["current_page"] == 2
        assert ctx["total_pages"] == 2
        assert ctx["sort_by"] == "type"
        assert ctx["sort_dir"] == "DESC"
        assert ctx["filters"] == {"category_id": "2", "vaccine_type": "live"}
        assert ctx["current_category_info"] is None
        assert ctx["category_id_filter"] is None
        assert ctx["valid_sort_columns"] == vaccine_mod.VALID_SORT_COLUMNS_VACCINES
        assert ctx["categories"] == categories
        assert ctx["vaccine_types"] == ["live", "inactivated"]
        assert ctx["request_args"]["search"] == "flu"
        query = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id")[0]
        assert query.endswith("ORDER BY v.vaccine_type DESC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [
            ("%flu%", "%flu%", "%flu%", "%flu%", "%flu%", "2", "live", 15, 15)
        ]

    def test_list_vaccines_invalid_sort_fallback(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        setup_vaccine_list_rules(fake_db, total=0)

        resp = client.get(f"{VACCINE_BASE}/?sort_by=bogus&sort_dir=sideways")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["sort_by"] == "name"
        assert ctx["sort_dir"] == "ASC"
        assert ctx["total_pages"] == 0
        query = fake_db.executed("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id")[0]
        assert query.endswith("ORDER BY v.vaccine_name ASC LIMIT %s OFFSET %s")
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [(15, 0)]

    def test_list_vaccines_category_filter_context(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        category = {
            "category_id": 5,
            "category_name": "Flu",
            "description": None,
            "target_group": None,
            "image_filename": None,
            "is_active": 1,
        }
        fake_db.on("FROM vaccine_categories WHERE category_id", one=category)
        setup_vaccine_list_rules(fake_db, total=1)

        resp = client.get(f"{VACCINE_BASE}/category/5?search=x&filter_category_id=9")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["current_category_info"] == category
        assert ctx["category_id_filter"] == 5
        assert ctx["filters"] == {"category_id": "9"}
        assert ctx["request_args"] == {"search": "x", "category_id_filter": 5}
        assert "filter_category_id" not in ctx["request_args"]
        assert fake_db.params_for("FROM vaccine_categories WHERE category_id") == [(5,)]
        assert fake_db.params_for("SQL_CALC_FOUND_ROWS") == [
            ("%x%", "%x%", "%x%", "%x%", "%x%", "9", 5, 15, 0)
        ]

    def test_list_vaccines_unknown_category_redirects(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        resp = client.get(f"{VACCINE_BASE}/category/99")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/categories"
        assert flashes() == [("warning", "Selected vaccine category not found.")]
        assert fake_db.params_for("FROM vaccine_categories WHERE category_id") == [(99,)]
        assert fake_db.executed("SQL_CALC_FOUND_ROWS") == []

    def test_list_vaccines_db_error_renders_empty(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_list_rules(fake_db, total=0)
        fake_db.error("SELECT SQL_CALC_FOUND_ROWS v.vaccine_id", mysql.connector.Error("boom"))

        resp = client.get(f"{VACCINE_BASE}/")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["vaccines"] == []
        assert ctx["total_pages"] == 0

    def test_view_vaccine_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        resp = client.get(f"{VACCINE_BASE}/view/7")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/"
        assert flashes() == [("warning", "Vaccine not found or is inactive.")]
        assert fake_db.params_for("SELECT v.*, vc.category_name FROM vaccines v") == [(7,)]

    def test_view_vaccine_db_error_becomes_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        fake_db.error(
            "SELECT v.*, vc.category_name FROM vaccines v", mysql.connector.Error("boom")
        )
        resp = client.get(f"{VACCINE_BASE}/view/7")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/"
        assert flashes() == [("warning", "Vaccine not found or is inactive.")]

    def test_view_vaccine_success(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        vaccine = {"vaccine_id": 7, "vaccine_name": "Flu", "category_name": "Flu"}
        fake_db.on("SELECT v.*, vc.category_name FROM vaccines v", one=vaccine)

        resp = client.get(f"{VACCINE_BASE}/view/7")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_detail.html"
        assert ctx["vaccine"] == vaccine

    def test_add_vaccine_get_form(self, client, login_as, fake_db, render_template_mock):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db, categories=[{"category_id": 1, "category_name": "Flu"}])

        resp = client.get(f"{VACCINE_BASE}/add")

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["form_action"] == f"{VACCINE_BASE}/add"
        assert ctx["form_title"] == "Add New Vaccine"
        assert ctx["vaccine"] == {}
        assert ctx["categories"] == [{"category_id": 1, "category_name": "Flu"}]
        assert ctx["vaccine_types_enum"] == ["live", "inactivated"]
        assert "errors" not in ctx

    def test_add_vaccine_get_form_with_category_context(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)

        resp = client.get(f"{VACCINE_BASE}/category/5/add")

        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["form_action"] == f"{VACCINE_BASE}/category/5/add"
        assert ctx["vaccine"] == {"category_id": 5}
        assert ctx["form_title"] == "Add New Vaccine"

    def test_add_vaccine_validation_errors(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)

        resp = client.post(
            f"{VACCINE_BASE}/category/5/add",
            data={"vaccine_name": " ", "diseases_prevented": ""},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = [
            "Vaccine Name is required.",
            "A valid Category is required.",
            "Diseases Prevented is required.",
        ]
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["errors"] == expected_errors
        assert ctx["form_title"] == "Add New Vaccine"
        assert ctx["form_action"] == f"{VACCINE_BASE}/category/5/add"
        assert ctx["vaccine"]["category_id"] == 5
        assert ctx["vaccine"]["vaccine_name"] == " "
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("INSERT INTO vaccines") == []

    def test_add_vaccine_success(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        fake_db.on("INSERT INTO vaccines", lastrowid=21)
        data = {
            "vaccine_name": " Flu ",
            "category_id": "3",
            "abbreviation": " FLU ",
            "diseases_prevented": " Influenza ",
            "recommended_for": " everyone ",
            "benefits": " protection ",
            "timing_schedule": " yearly ",
            "number_of_doses": "1",
            "booster_information": " annual ",
            "vaccine_type": "inactivated",
            "administration_route": " IM ",
            "common_side_effects": " soreness ",
            "contraindications_precautions": " allergy ",
            "manufacturer": " Acme ",
            "notes": " note ",
        }

        resp = client.post(f"{VACCINE_BASE}/add", data=data)

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/view/21"
        assert flashes() == [("success", "Vaccine 'Flu' added successfully.")]
        assert fake_db.params_for("INSERT INTO vaccines") == [
            (
                3, "Flu", "FLU", "Influenza", "everyone", "protection", "yearly", "1",
                "annual", "inactivated", "IM", "soreness", "allergy", "Acme", "note",
            )
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_add_vaccine_success_with_category_context(
        self, client, login_as, fake_db, flashes
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        fake_db.on("INSERT INTO vaccines", lastrowid=22)

        resp = client.post(
            f"{VACCINE_BASE}/category/5/add",
            data={"vaccine_name": "Flu", "category_id": "3", "diseases_prevented": "Influenza"},
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/category/5"
        assert flashes() == [("success", "Vaccine 'Flu' added successfully.")]
        assert fake_db.params_for("INSERT INTO vaccines") == [
            (3, "Flu", None, "Influenza") + (None,) * 11
        ]

    def test_add_vaccine_zero_lastrowid_rolls_back(
        self, client, login_as, fake_db, render_template_mock, flashes, monkeypatch
    ):
        patch_in_transaction(monkeypatch, vaccine_mod)
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        fake_db.on("INSERT INTO vaccines", lastrowid=0)

        resp = client.post(
            f"{VACCINE_BASE}/add",
            data={"vaccine_name": "Flu", "category_id": "3", "diseases_prevented": "Influenza"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["errors"] == []
        assert flashes() == [("danger", "Database error: Failed to insert vaccine.")]
        assert sum(conn.rollbacks for conn in fake_db.connections) == 1
        assert sum(conn.commits for conn in fake_db.connections) == 0

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error(msg="db boom"), "Database error: db boom"),
            (RuntimeError("kaboom"), "An unexpected error occurred: kaboom"),
        ],
    )
    def test_add_vaccine_db_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, monkeypatch,
        error, expected_flash
    ):
        patch_in_transaction(monkeypatch, vaccine_mod)
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        fake_db.error("INSERT INTO vaccines", error)

        resp = client.post(
            f"{VACCINE_BASE}/add",
            data={"vaccine_name": "Flu", "category_id": "3", "diseases_prevented": "Influenza"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["errors"] == []
        assert flashes() == [("danger", expected_flash)]
        assert sum(conn.rollbacks for conn in fake_db.connections) == 1
        assert sum(conn.commits for conn in fake_db.connections) == 0

    def test_add_vaccine_connection_error(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        fake_db.connect_error = ConnectionError("offline")

        resp = client.post(
            f"{VACCINE_BASE}/add",
            data={"vaccine_name": "Flu", "category_id": "3", "diseases_prevented": "Influenza"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["errors"] == []
        assert flashes() == [("danger", "Database error: offline")]

    def test_edit_vaccine_get_not_found(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        resp = client.get(f"{VACCINE_BASE}/7/edit")
        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/"
        assert flashes() == [("warning", "Vaccine not found or is inactive.")]
        assert fake_db.params_for("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE") == [(7,)]

    def test_edit_vaccine_get_success_and_category_context(
        self, client, login_as, fake_db, render_template_mock
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        vaccine = {
            "vaccine_id": 7,
            "vaccine_name": "Flu",
            "category_id": 3,
            "diseases_prevented": "Influenza",
        }
        fake_db.on("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE", one=vaccine)

        resp = client.get(f"{VACCINE_BASE}/7/edit")
        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["form_title"] == "Edit Vaccine: Flu"
        assert ctx["form_action"] == f"{VACCINE_BASE}/7/edit"
        assert ctx["vaccine"] == vaccine
        assert ctx["categories"] == [{"category_id": 1, "category_name": "Flu"}]
        assert ctx["vaccine_types_enum"] == ["live", "inactivated"]
        assert "errors" not in ctx

        resp = client.get(f"{VACCINE_BASE}/category/3/7/edit")
        assert resp.status_code == 200
        _, ctx = rendered(render_template_mock)
        assert ctx["form_action"] == f"{VACCINE_BASE}/category/3/7/edit"

    def test_edit_vaccine_post_validation_errors(
        self, client, login_as, fake_db, render_template_mock, flashes
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        vaccine = {
            "vaccine_id": 7,
            "vaccine_name": "Flu",
            "category_id": 3,
            "diseases_prevented": "Influenza",
        }
        fake_db.on("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE", one=vaccine)

        resp = client.post(
            f"{VACCINE_BASE}/7/edit",
            data={"vaccine_name": "", "category_id": "", "diseases_prevented": ""},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        expected_errors = [
            "Vaccine Name is required.",
            "A valid Category is required.",
            "Diseases Prevented is required.",
        ]
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["errors"] == expected_errors
        assert ctx["form_title"] == "Edit Vaccine: Flu"
        assert ctx["form_action"] == f"{VACCINE_BASE}/7/edit"
        assert ctx["vaccine"]["vaccine_name"] == ""
        assert ctx["vaccine"]["category_id"] == ""
        assert flashes() == [("danger", message) for message in expected_errors]
        assert fake_db.executed("UPDATE vaccines SET") == []

    @pytest.mark.parametrize(
        "path,category_id,expected_location",
        [
            (f"{VACCINE_BASE}/7/edit", 3, f"{VACCINE_BASE}/category/3"),
            (f"{VACCINE_BASE}/category/9/7/edit", 3, f"{VACCINE_BASE}/category/9"),
            (f"{VACCINE_BASE}/7/edit", None, f"{VACCINE_BASE}/"),
        ],
    )
    def test_edit_vaccine_post_zero_rowcount_redirects(
        self, client, login_as, fake_db, flashes, path, category_id, expected_location
    ):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        vaccine = {
            "vaccine_id": 7,
            "vaccine_name": "Flu",
            "category_id": category_id,
            "diseases_prevented": "Influenza",
        }
        fake_db.on("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE", one=vaccine)
        fake_db.on("UPDATE vaccines SET", rowcount=0)

        resp = client.post(
            path,
            data={"vaccine_name": "Flu 2", "category_id": "3", "diseases_prevented": "Influenza"},
        )

        assert resp.status_code == 302
        assert resp.headers["Location"] == expected_location
        assert flashes() == [
            ("warning", "Vaccine not found, already inactive, or no changes were made.")
        ]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    def test_edit_vaccine_post_success(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        vaccine = {
            "vaccine_id": 7,
            "vaccine_name": "Flu",
            "category_id": 3,
            "diseases_prevented": "Influenza",
        }
        fake_db.on("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE", one=vaccine)
        fake_db.on("UPDATE vaccines SET", rowcount=1)
        data = {
            "vaccine_name": " Flu 2 ",
            "category_id": "4",
            "abbreviation": " F2 ",
            "diseases_prevented": " Influenza ",
            "recommended_for": " all ",
            "benefits": " b ",
            "timing_schedule": " yearly ",
            "number_of_doses": " 2 ",
            "booster_information": " annual ",
            "vaccine_type": " live ",
            "administration_route": " oral ",
            "common_side_effects": " fever ",
            "contraindications_precautions": " allergy ",
            "manufacturer": " Acme ",
            "notes": " note ",
        }

        resp = client.post(f"{VACCINE_BASE}/7/edit", data=data)

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/view/7"
        assert flashes() == [("success", "Vaccine 'Flu 2' updated successfully.")]
        assert fake_db.params_for("UPDATE vaccines SET") == [
            (
                4, "Flu 2", "F2", "Influenza", "all", "b", "yearly", "2", "annual",
                "live", "oral", "fever", "allergy", "Acme", "note", 7,
            )
        ]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error(msg="db boom"), "Database error: db boom"),
            (RuntimeError("kaboom"), "An unexpected error occurred: kaboom"),
        ],
    )
    def test_edit_vaccine_post_db_errors(
        self, client, login_as, fake_db, render_template_mock, flashes, monkeypatch,
        error, expected_flash
    ):
        patch_in_transaction(monkeypatch, vaccine_mod)
        login_as("doctor", user_id=2)
        setup_vaccine_dropdowns(fake_db)
        vaccine = {
            "vaccine_id": 7,
            "vaccine_name": "Flu",
            "category_id": 3,
            "diseases_prevented": "Influenza",
        }
        fake_db.on("SELECT * FROM vaccines WHERE vaccine_id = %s AND is_active = TRUE", one=vaccine)
        fake_db.error("UPDATE vaccines SET", error)

        resp = client.post(
            f"{VACCINE_BASE}/7/edit",
            data={"vaccine_name": "Flu 2", "category_id": "3", "diseases_prevented": "Influenza"},
        )

        assert resp.status_code == 200
        template, ctx = rendered(render_template_mock)
        assert template == "Doctor_Portal/Vaccines/vaccine_form.html"
        assert ctx["form_title"] == "Edit Vaccine: Flu"
        assert ctx["errors"] == []
        assert ctx["vaccine"]["vaccine_name"] == "Flu 2"
        assert flashes() == [("danger", expected_flash)]
        assert sum(conn.rollbacks for conn in fake_db.connections) == 1
        assert sum(conn.commits for conn in fake_db.connections) == 0

    @pytest.mark.parametrize(
        "path,expected_location",
        [
            (f"{VACCINE_BASE}/7/delete", f"{VACCINE_BASE}/"),
            (f"{VACCINE_BASE}/category/5/7/delete", f"{VACCINE_BASE}/category/5"),
        ],
    )
    def test_delete_vaccine_success(self, client, login_as, fake_db, flashes, path, expected_location):
        login_as("doctor", user_id=2)
        fake_db.on("UPDATE vaccines SET is_active = FALSE", rowcount=1)

        resp = client.post(path)

        assert resp.status_code == 302
        assert resp.headers["Location"] == expected_location
        assert flashes() == [("success", "Vaccine successfully deactivated.")]
        assert fake_db.params_for("UPDATE vaccines SET is_active = FALSE") == [(7,)]
        conn = fake_db.connections[-1]
        assert conn.commits == 1
        assert conn.transactions == 1

    def test_delete_vaccine_zero_rowcount_rolls_back(self, client, login_as, fake_db, flashes):
        login_as("doctor", user_id=2)
        fake_db.on("UPDATE vaccines SET is_active = FALSE", rowcount=0)

        resp = client.post(f"{VACCINE_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/"
        assert flashes() == [("warning", "Vaccine not found or could not be deactivated.")]
        conn = fake_db.connections[-1]
        assert conn.rollbacks == 1
        assert conn.commits == 0

    @pytest.mark.parametrize(
        "error,expected_flash",
        [
            (mysql.connector.Error("db boom"), "Error deactivating vaccine: db boom"),
            (RuntimeError("kaboom"), "Error deactivating vaccine: kaboom"),
        ],
    )
    def test_delete_vaccine_errors(
        self, client, login_as, fake_db, flashes, monkeypatch, error, expected_flash
    ):
        patch_in_transaction(monkeypatch, vaccine_mod)
        login_as("doctor", user_id=2)
        fake_db.error("UPDATE vaccines SET is_active = FALSE", error)

        resp = client.post(f"{VACCINE_BASE}/7/delete")

        assert resp.status_code == 302
        assert resp.headers["Location"] == f"{VACCINE_BASE}/"
        assert flashes() == [("danger", expected_flash)]
        assert fake_db.connections[-1].rollbacks == 1


# =============================================================================
# Cross-route authorization checks
# =============================================================================

ALL_ASSIGNED_ROUTES = [
    ("get", f"{DIET_BASE}/"),
    ("get", f"{DIET_BASE}/1"),
    ("get", f"{DIET_BASE}/add"),
    ("post", f"{DIET_BASE}/add"),
    ("get", f"{DIET_BASE}/1/edit"),
    ("post", f"{DIET_BASE}/1/edit"),
    ("post", f"{DIET_BASE}/1/delete"),
    ("get", f"{DIET_BASE}/assign"),
    ("post", f"{DIET_BASE}/assign"),
    ("get", f"{DIET_BASE}/assignments"),
    ("post", f"{DIET_BASE}/assignments/1/deactivate"),
    ("get", f"{DIET_BASE}/progress/3"),
    ("get", f"{FOOD_BASE}/"),
    ("get", f"{FOOD_BASE}/add"),
    ("post", f"{FOOD_BASE}/add"),
    ("get", f"{FOOD_BASE}/5/edit"),
    ("post", f"{FOOD_BASE}/5/edit"),
    ("post", f"{FOOD_BASE}/5/delete"),
    ("get", f"{FOOD_BASE}/search?q=apple"),
    ("get", f"{VACCINE_BASE}/categories"),
    ("get", f"{VACCINE_BASE}/categories/add"),
    ("post", f"{VACCINE_BASE}/categories/add"),
    ("get", f"{VACCINE_BASE}/categories/1/edit"),
    ("post", f"{VACCINE_BASE}/categories/1/edit"),
    ("post", f"{VACCINE_BASE}/categories/1/delete"),
    ("get", f"{VACCINE_BASE}/"),
    ("get", f"{VACCINE_BASE}/category/1"),
    ("get", f"{VACCINE_BASE}/view/1"),
    ("get", f"{VACCINE_BASE}/add"),
    ("post", f"{VACCINE_BASE}/add"),
    ("get", f"{VACCINE_BASE}/category/1/add"),
    ("post", f"{VACCINE_BASE}/category/1/add"),
    ("get", f"{VACCINE_BASE}/1/edit"),
    ("post", f"{VACCINE_BASE}/1/edit"),
    ("get", f"{VACCINE_BASE}/category/1/1/edit"),
    ("post", f"{VACCINE_BASE}/category/1/1/edit"),
    ("post", f"{VACCINE_BASE}/1/delete"),
    ("post", f"{VACCINE_BASE}/category/1/1/delete"),
]


VACCINE_ROUTES_FORBIDDEN = [route for route in ALL_ASSIGNED_ROUTES if route[1].startswith(VACCINE_BASE)]


@pytest.mark.parametrize("method,path", ALL_ASSIGNED_ROUTES)
def test_all_assigned_routes_require_login(client, method, path):
    resp = getattr(client, method)(path)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


@pytest.mark.parametrize("method,path", VACCINE_ROUTES_FORBIDDEN)
def test_vaccine_routes_forbidden_for_patients(client, login_as, fake_db, method, path):
    login_as("patient", user_id=3)
    resp = getattr(client, method)(path)
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Forbidden"}
    assert fake_db.queries == []
