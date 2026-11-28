"""Application and endpoint tests for NexaCRM AI."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import APP_VERSION, create_app


class ApplicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(
            _env_file=None,
            app_name="NexaCRM AI Test",
            app_env="testing",
            debug=False,
            cors_origins=["http://localhost:3000"],
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_application_metadata(self) -> None:
        self.assertEqual(self.app.title, "NexaCRM AI Test")
        self.assertEqual(self.app.version, APP_VERSION)
        self.assertEqual(self.app.docs_url, "/docs")
        self.assertFalse(self.app.debug)

    def test_root_endpoint(self) -> None:
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "name": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
                "docs_url": "/docs",
                "health_url": "/health",
            },
        )

    def test_health_endpoint(self) -> None:
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "ok",
                "service": "NexaCRM AI Test",
                "version": APP_VERSION,
                "environment": "testing",
            },
        )

    def test_openapi_metadata(self) -> None:
        response = self.client.get("/openapi.json")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["info"]["title"], "NexaCRM AI Test")
        self.assertEqual(payload["info"]["version"], APP_VERSION)

    def test_allowed_cors_origin(self) -> None:
        response = self.client.get(
            "/health",
            headers={"Origin": "http://localhost:3000"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get("access-control-allow-origin"),
            "http://localhost:3000",
        )

    def test_disallowed_cors_origin_has_no_allow_header(self) -> None:
        response = self.client.get(
            "/health",
            headers={"Origin": "https://not-allowed.example.test"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("access-control-allow-origin", response.headers)


if __name__ == "__main__":
    unittest.main()
