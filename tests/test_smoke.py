def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.data == b"OK"


def test_heartbeat(client):
    resp = client.get("/api/0/organizations/health-guide/heartbeat_check/abc")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok", "uuid": "abc"}


def test_admin_dashboard_requires_login(client):
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_admin_dashboard_logged_in(client, login_as, fake_db, render_template_mock):
    login_as("admin")
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 200
    assert render_template_mock.called
