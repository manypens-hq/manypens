from fastapi.testclient import TestClient

from manypens.main import create_app


def test_health_reports_database_ok():
    # The application runs on the database of development; without its lifespan (no with block),
    # which would set a new setup key there and start the background work, and with its pool
    # closed afterwards
    app = create_app(announce_setup_key=False)
    try:
        response = TestClient(app).get("/api/health")
    finally:
        app.state.engine.dispose()
    assert response.status_code == 200
    assert response.json()["database"] == "ok"
