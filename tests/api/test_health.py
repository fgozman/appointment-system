from fastapi.testclient import TestClient


def test_T_P0_01_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_T_D_05_health_needs_no_database(client: TestClient) -> None:
    # The fixture's DATABASE_URL points at a closed port.
    assert client.get("/health").status_code == 200
