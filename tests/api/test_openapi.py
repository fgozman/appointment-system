from fastapi.testclient import TestClient
from openapi_spec_validator import validate


def test_T_P0_05_generated_openapi_validates(client: TestClient) -> None:
    document = client.get("/openapi.json").json()
    validate(document)
    assert document["openapi"].startswith("3.1")
    assert "/health" in document["paths"]
    assert "503" in document["paths"]["/ready"]["get"]["responses"]


def test_T_P0_05_problem_details_are_documented(client: TestClient) -> None:
    document = client.get("/openapi.json").json()
    problem = document["components"]["schemas"]["Problem"]
    assert {"type", "title", "status"} <= set(problem["required"])
    content = document["paths"]["/health"]["get"]["responses"]["default"]["content"]
    assert "application/problem+json" in content
