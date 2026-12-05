from tests.conftest import auth


def test_example(client, conn):
    conn.rows = [[{"n": 12}]]
    r = client.get("/api/v1/example", headers=auth())
    assert r.status_code == 200 and r.json()["feeders"] == 12


def test_wrong_role_is_403(client):
    assert client.get("/api/v1/example", headers=auth("planner")).status_code == 403
