import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from douyin_translate_app.app import app

AUTH = ("admin", "test-password")
UPLOAD = "/api/bgm/tracks?filename=track.mp3"


class SecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("douyin_translate_app.app._admin_credentials", return_value=AUTH)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app)

    def test_api_docs_are_not_public(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_security_headers_on_public_and_protected_responses(self):
        for response in (self.client.get("/healthz"), self.client.get("/api/items"), self.client.get("/missing")):
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertEqual(response.headers["Content-Security-Policy"], "frame-ancestors 'none'")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(response.headers["Referrer-Policy"], "same-origin")

    def test_cross_site_writes_are_rejected_before_handler(self):
        cross_site_headers = (
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site", "Origin": "https://other.example.com"},
        )
        with patch("douyin_translate_app.app.save_bgm_upload") as save, patch(
            "douyin_translate_app.app._run_sandbox_auto_publish"
        ) as publish, patch("douyin_translate_app.app._resolve_dubbed_video"):
            for headers in cross_site_headers:
                with self.subTest(headers=headers):
                    self.assertEqual(self.client.post(UPLOAD, content=b"x", headers=headers, auth=AUTH).status_code, 403)
                    response = self.client.post(
                        "/api/tiktok/sandbox-auto-publish/7673440302506656939", headers=headers, auth=AUTH
                    )
                    self.assertEqual(response.status_code, 403)
            save.assert_not_called()
            publish.assert_not_called()

    def test_same_origin_and_non_browser_writes_are_allowed(self):
        allowed_headers = (
            {},
            {"Sec-Fetch-Site": "same-origin"},
            {"Origin": "http://testserver"},
        )
        with patch("douyin_translate_app.app.save_bgm_upload", return_value={"track_id": "a" * 16}) as save:
            for headers in allowed_headers:
                with self.subTest(headers=headers):
                    response = self.client.post(UPLOAD, content=b"x", headers=headers, auth=AUTH)
                    self.assertEqual(response.status_code, 200)
            self.assertEqual(save.call_count, len(allowed_headers))

    def test_cross_site_reads_still_work(self):
        response = self.client.get(
            "/api/tiktok/sandbox-auto-publish/missing", headers={"Sec-Fetch-Site": "cross-site"}, auth=AUTH
        )
        self.assertEqual(response.status_code, 404)

    def test_unauthenticated_cross_site_write_still_gets_401(self):
        response = self.client.post(UPLOAD, content=b"x", headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 401)

    def test_chunked_bgm_upload_over_limit_is_rejected_while_streaming(self):
        def chunks():
            for _ in range(4):
                yield b"0123456789"

        with patch("douyin_translate_app.app.MAX_BGM_UPLOAD_BYTES", 15), patch(
            "douyin_translate_app.app.save_bgm_upload"
        ) as save:
            response = self.client.post(UPLOAD, content=chunks(), auth=AUTH)
        self.assertEqual(response.status_code, 413)
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
