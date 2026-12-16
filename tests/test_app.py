import pytest


@pytest.fixture(scope="module")
def client():
    from maildata import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.mark.parametrize("path", ["/", "/dashboard", "/emails", "/search", "/mailboxes", "/senders"])
def test_pages_render_on_empty_database(client, path):
    response = client.get(path)
    assert response.status_code == 200, f"{path} returned {response.status_code}"


def test_link_gate_page_renders(client):
    response = client.get("/security/link-gate?url=http%3A%2F%2F185.220.101.5%2Flogin&text=bank")
    assert response.status_code == 200
    assert b"185.220.101.5" in response.data
