from pathlib import Path

import pytest


TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _template_names():
    return sorted(
        str(path.relative_to(TEMPLATES_DIR)).replace("\\", "/")
        for path in TEMPLATES_DIR.rglob("*.html")
    )


@pytest.mark.parametrize("name", _template_names())
def test_template_compiles(app, name):
    app.jinja_env.get_template(name)


def test_login_template_renders_for_real(client):
    resp = client.get("/login")
    assert resp.status_code == 200
    assert b"<form" in resp.data.lower()


def test_register_template_renders_for_real(client, fake_db):
    fake_db.on("FROM departments", rows=[{"department_id": 1, "name": "Cardiology"}])
    resp = client.get("/register")
    assert resp.status_code == 200
    assert b"<form" in resp.data.lower()
