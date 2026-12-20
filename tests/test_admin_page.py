"""/admin is a bookmarkable deep link into the single-page app.

The dashboard lives on the same page as the public form; visiting /admin must
serve that page and the page must open the sign-in panel by itself, otherwise
the URL looks like a 404 to anyone who types it.
"""

from fastapi.testclient import TestClient

from app.main import app


def test_admin_path_serves_the_single_page_app():
    with TestClient(app) as client:
        response = client.get("/admin")
        assert response.status_code == 200
        assert "Committee sign in" in response.text
        assert "text/html" in response.headers["content-type"]


def test_admin_path_auto_opens_the_sign_in_panel():
    with TestClient(app) as client:
        body = client.get("/admin").text
        assert "endsWith('/admin')" in body
        assert "showAdmin()" in body


def test_home_page_still_serves_the_public_form():
    with TestClient(app) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "Student registration" in response.text


def test_trailing_slash_on_admin_redirects():
    with TestClient(app) as client:
        response = client.get("/admin/", follow_redirects=False)
        assert response.status_code in (307, 308)
        assert response.headers["location"].endswith("/admin")
