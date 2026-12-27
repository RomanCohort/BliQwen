"""Regression tests for the local deployment hardening."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


def load_panel_module():
    """Import local-chat.py as a module without hyphen import syntax."""
    spec = importlib.util.spec_from_file_location("local_panel", REPO_ROOT / "local-chat.py")
    module = importlib.util.module_from_spec(spec)
    with redirect_stdout(io.StringIO()):
        spec.loader.exec_module(module)
    return module


class LocalDeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel = load_panel_module()
        cls.panel.app.config["TESTING"] = True

    def setUp(self):
        # A fresh client per test: a shared client keeps the logged-in session
        # cookie across tests and makes the auth boundary test pass spuriously.
        self.client = self.panel.app.test_client()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.image_dir = Path(self.temp_dir.name) / "images"
        self.image_dir.mkdir()
        (self.image_dir / "public.png").write_bytes(b"\x89PNG\r\n\x1a\nlocal-test")
        self.original_image_dir = self.panel.IMAGE_DIR
        self.panel.IMAGE_DIR = str(self.image_dir)
        self.addCleanup(setattr, self.panel, "IMAGE_DIR", self.original_image_dir)

        self.private_dir = Path(self.temp_dir.name) / "private"
        self.private_dir.mkdir()
        (self.private_dir / "secret.json").write_text('{"SECRET":"do-not-serve"}', encoding="utf-8")

    def test_first_run_config_is_blank_and_automation_disabled(self):
        import local_deploy

        temp_root = Path(self.temp_dir.name) / "bootstrap"
        temp_root.mkdir()
        original_paths = (
            local_deploy.REPO_ROOT,
            local_deploy.CONFIG_FILE,
            local_deploy.CREDENTIALS_FILE,
            local_deploy.DATA_DIR,
            local_deploy.LOG_DIR,
            local_deploy.IMAGE_DIR,
            local_deploy.RUNTIME_DIR,
        )
        local_deploy.REPO_ROOT = str(temp_root)
        local_deploy.CONFIG_FILE = str(temp_root / "config.json")
        local_deploy.CREDENTIALS_FILE = str(temp_root / "data" / "local_credentials.json")
        local_deploy.DATA_DIR = str(temp_root / "data")
        local_deploy.LOG_DIR = str(temp_root / "data" / "logs")
        local_deploy.IMAGE_DIR = str(temp_root / "data" / "images")
        local_deploy.RUNTIME_DIR = str(temp_root / "data" / "run")

        def restore():
            (
                local_deploy.REPO_ROOT,
                local_deploy.CONFIG_FILE,
                local_deploy.CREDENTIALS_FILE,
                local_deploy.DATA_DIR,
                local_deploy.LOG_DIR,
                local_deploy.IMAGE_DIR,
                local_deploy.RUNTIME_DIR,
            ) = original_paths

        self.addCleanup(restore)
        captured = io.StringIO()
        with redirect_stdout(captured):
            credentials = local_deploy.ensure_local_setup()
        cfg = json.loads(Path(local_deploy.CONFIG_FILE).read_text(encoding="utf-8"))
        blank_keys = (
            "SESSDATA", "BILI_JCT", "DEDE_USER_ID", "REFRESH_TOKEN",
            "OR_API_KEY", "OR_BASE_URL", "OR_CHAT_MODEL",
            "SILICON_API_KEY", "EMBED_BASE_URL", "EMBED_MODEL",
        )
        for key in blank_keys:
            self.assertEqual(cfg[key], "", key)
        disabled_keys = (
            "ENABLE_WEB_SEARCH", "ENABLE_PROACTIVE", "ENABLE_DYNAMIC",
            "ENABLE_PERSONALITY_EVOLUTION", "ENABLE_MOOD", "ENABLE_AFFECTION",
            "ENABLE_PRIVATE_MESSAGES", "PRIVATE_MESSAGE_AUTO_REPLY",
            "PRIVATE_MESSAGE_AUTO_BLOCK", "PROACTIVE_LIKE", "PROACTIVE_COIN",
            "PROACTIVE_FAV", "PROACTIVE_FOLLOW", "PROACTIVE_COMMENT",
            "DYNAMIC_ENABLED",
        )
        for key in disabled_keys:
            self.assertIs(cfg[key], False, key)
        self.assertTrue(credentials["CHAT_PASSWORD"])
        self.assertTrue(credentials["SECRET_KEY"])
        self.assertNotIn(credentials["CHAT_PASSWORD"], captured.getvalue())
        self.assertTrue((Path(local_deploy.CREDENTIALS_FILE)).exists())

        # Existing configuration is preserved on a second bootstrap.
        cfg["OR_CHAT_MODEL"] = "user-selected-model"
        Path(local_deploy.CONFIG_FILE).write_text(json.dumps(cfg), encoding="utf-8")
        local_deploy.ensure_local_setup()
        self.assertEqual(
            json.loads(Path(local_deploy.CONFIG_FILE).read_text(encoding="utf-8"))["OR_CHAT_MODEL"],
            "user-selected-model",
        )

    def test_no_static_catch_all_and_private_paths_denied(self):
        self.assertIsNone(self.panel.app.static_folder)
        denied = (
            "/config.json",
            "/config.example.json",
            "/local-chat.py",
            "/local_deploy.py",
            "/.gitignore",
            "/.git/config",
            "/data/memory.json",
            "/data/local_credentials.json",
            "/data/../config.json",
            "/%2e%2e/config.json",
            "/%63onfig.json",
            "/data/%2e%2e/config.json",
            "/data/images/%2e%2e/local_credentials.json",
            "/data/images/..%2fconfig.json",
            "/data/images/..%5cconfig.json",
            "/data/images/secret.json",
            "/data/images/nested/public.png",
            "/data/images/public.png/../secret.json",
        )
        for path in denied:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertIn(response.status_code, (401, 404), path)
                self.assertNotEqual(response.status_code, 200, path)
                self.assertNotIn(b"do-not-serve", response.data, path)
                self.assertNotIn(b"local-test", response.data, path)

    def test_authenticated_private_paths_are_not_served_as_files(self):
        with self.client.session_transaction() as session:
            session["authed"] = True
        for path in ("/config.json", "/local-chat.py", "/data/memory.json"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404, path)

    def test_public_image_route_serves_only_simple_images(self):
        response = self.client.get("/data/images/public.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"\x89PNG\r\n\x1a\nlocal-test")
        # send_from_directory keeps the file handle open on Windows; close the
        # response explicitly so TemporaryDirectory.cleanup can remove the file.
        if hasattr(response, "close"):
            response.close()
        self.assertEqual(self.client.get("/data/images/absent.png").status_code, 404)
        self.assertEqual(self.client.get("/data/images/secret.json").status_code, 404)
        # Encoded traversal is rejected by before_request (401) or the route
        # allowlist (404); either is a denial, never a served file.
        self.assertIn(
            self.client.get("/data/images/..%2fsecret.json").status_code, (401, 404)
        )

    def test_root_health_and_auth_boundary(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/config").status_code, 401)
        self.assertEqual(self.client.post("/api/login", json={"password": "wrong"}).status_code, 403)
        password = self.panel.auth_password()
        self.assertTrue(password)
        self.assertEqual(self.client.post("/api/login", json={"password": password}).status_code, 200)
        self.assertEqual(self.client.get("/api/config").status_code, 200)

    def test_session_cookie_flags_and_loopback_defaults(self):
        config = self.panel.app.config
        self.assertTrue(config["SESSION_COOKIE_HTTPONLY"])
        self.assertEqual(config["SESSION_COOKIE_SAMESITE"], "Lax")
        self.assertFalse(config["SESSION_COOKIE_SECURE"])
        response = self.client.post("/api/login", json={"password": self.panel.auth_password()})
        cookie = response.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        source = (REPO_ROOT / "local-chat.py").read_text(encoding="utf-8")
        self.assertIn('PANEL_HOST", "127.0.0.1"', source)
        self.assertIn("use_reloader=False", source)
        self.assertNotIn("访问密码：", source)
        self.assertNotIn('host="0.0.0.0"', source)

    def test_missing_config_guards_paid_endpoints_without_network(self):
        from config import update_config

        original = {
            key: self.panel.model_config_error("chat")
            for key in ("chat", "vision", "search", "image")
        }
        if not all(original[key] for key in original):
            self.skipTest("User has configured real model credentials; blank-config test is not applicable.")

        import requests

        def fail_network(*args, **kwargs):
            raise AssertionError("No network request is allowed with missing credentials")

        original_post = requests.post
        original_get = requests.get
        requests.post = fail_network
        requests.get = fail_network
        self.addCleanup(setattr, requests, "post", original_post)
        self.addCleanup(setattr, requests, "get", original_get)

        with self.client.session_transaction() as session:
            session["authed"] = True
        endpoints = (
            ("post", "/api/chat", {"message": "hello"}),
            ("post", "/api/chat/regenerate", {}),
            ("post", "/api/chat/imagine", {"prompt": "a blue iris"}),
            ("get", "/api/summary", None),
            ("post", "/api/model/test", {"type": "chat"}),
            ("post", "/api/model/test", {"type": "image"}),
        )
        for method, path, payload in endpoints:
            with self.subTest(path=path, payload=payload):
                response = getattr(self.client, method)(path, json=payload) if payload is not None else getattr(self.client, method)(path)
                body = response.get_data(as_text=True)
                self.assertNotEqual(response.status_code, 500, path)
                self.assertIn(response.status_code, (400, 503), (path, response.status_code, body))
                if response.status_code == 503:
                    # The guard must report missing configuration, not an
                    # unrelated error, and never echo the API key.
                    self.assertIn("config_missing", body, (path, body))
                self.assertNotIn("api_key", body.lower())

        self.assertIn("尚未配置", self.panel.model_config_error("chat"))
        self.assertIsNone(self.panel.get_embed_client()[0])
        self.assertIsNone(self.panel.get_embedding("optional embedding disabled"))


class LocalRuntimeTests(unittest.TestCase):
    def test_bot_prerequisites_are_explicit(self):
        from local_deploy import bot_prerequisites

        blocker_text = "；".join(bot_prerequisites({}))
        for label in ("SESSDATA", "bili_jct", "DedeUserID", "API Base URL", "API Key", "对话模型 ID"):
            self.assertIn(label, blocker_text)


if __name__ == "__main__":
    unittest.main()
