import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import check_password_hash, generate_password_hash

import app as site
from database import LocalDatabase


class AdminAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = LocalDatabase(Path(self.temp_dir.name) / "barangay.db")
        self.password = "ValidTemporary12!"
        self.admin_id = self.database.create_admin(
            "Primary Administrator",
            "primary.admin",
            generate_password_hash(self.password),
            None,
        )
        self.database.change_admin_password(
            self.admin_id,
            self.database.get_admin_by_id(self.admin_id)["password_hash"],
            require_change=False,
        )
        self.patch = patch.object(site, "LOCAL_DATABASE", self.database)
        self.patch.start()
        self.client = site.app.test_client()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def login(self, username="primary.admin", password=None):
        return self.client.post(
            "/admin/login",
            data={"username": username, "password": password or self.password},
            follow_redirects=False,
        )

    def authenticated_session(self):
        account = self.database.get_admin_by_id(self.admin_id)
        with self.client.session_transaction() as session:
            session["is_admin"] = True
            session["admin_id"] = account["admin_id"]
            session["admin_name"] = account["full_name"]
            session["session_version"] = account["session_version"]
            session["csrf"] = "admin-test-csrf"

    def test_database_admin_schema_and_password_hash(self):
        account = self.database.get_admin_by_id(self.admin_id)
        self.assertEqual(account["username"], "primary.admin")
        self.assertTrue(check_password_hash(account["password_hash"], self.password))
        self.assertNotEqual(account["password_hash"], self.password)
        self.assertEqual(account["must_change_password"], 0)

    def test_login_and_inactive_account(self):
        response = self.login()
        self.assertEqual(response.status_code, 302)
        account = self.database.get_admin_by_id(self.admin_id)
        self.database.set_admin_active(self.admin_id, False)
        self.client.get("/admin/logout")
        response = self.login()
        self.assertEqual(response.status_code, 401)

    def test_mandatory_password_change_blocks_dashboard(self):
        self.database.reset_admin_password(
            self.admin_id,
            generate_password_hash("TemporaryReset12!"),
        )
        response = self.login(password="TemporaryReset12!")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin/change-password"))
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin/change-password"))

    def test_create_duplicate_and_status_guard(self):
        self.authenticated_session()
        response = self.client.post(
            "/api/admin/accounts",
            headers={"X-CSRF-Token": "admin-test-csrf"},
            json={
                "full_name": "Second Administrator",
                "username": "Second.Admin",
                "password": "SecondTemporary12!",
                "confirmation": "SecondTemporary12!",
                "current_password": self.password,
            },
        )
        self.assertEqual(response.status_code, 200)
        second = self.database.get_admin_by_username("second.admin")
        self.assertIsNotNone(second)
        self.assertEqual(second["must_change_password"], 1)

        duplicate = self.client.post(
            "/api/admin/accounts",
            headers={"X-CSRF-Token": "admin-test-csrf"},
            json={
                "full_name": "Duplicate",
                "username": "SECOND.ADMIN",
                "password": "DuplicatePassword12!",
                "confirmation": "DuplicatePassword12!",
                "current_password": self.password,
            },
        )
        self.assertEqual(duplicate.status_code, 409)

        deactivate = self.client.post(
            f"/api/admin/accounts/{self.admin_id}/status",
            headers={"X-CSRF-Token": "admin-test-csrf"},
            json={"is_active": False, "current_password": self.password},
        )
        self.assertIn(deactivate.status_code, (400, 409))

    def test_password_reset_invalidates_previous_session_and_create_reset_log(self):
        self.authenticated_session()
        old_version = self.database.get_admin_by_id(self.admin_id)["session_version"]
        response = self.client.post(
            f"/api/admin/accounts/{self.admin_id}/reset-password",
            headers={"X-CSRF-Token": "admin-test-csrf"},
            json={
                "password": "ResetTemporary12!",
                "confirmation": "ResetTemporary12!",
                "current_password": self.password,
            },
        )
        self.assertEqual(response.status_code, 200)
        account = self.database.get_admin_by_id(self.admin_id)
        self.assertGreater(account["session_version"], old_version)
        self.assertEqual(account["must_change_password"], 1)

        dashboard = self.client.get("/admin")
        self.assertEqual(dashboard.status_code, 401 if False else 302)
        logs, total = self.database.list_audit_logs(
            search="password_reset", limit=25, offset=0
        )
        self.assertGreaterEqual(total, 1)
        self.assertTrue(logs)
        self.assertNotIn("ResetTemporary12!", str(logs))

    def test_local_developer_setup_creates_four_required_change_accounts(self):
        setup_database = LocalDatabase(Path(self.temp_dir.name) / "setup.db")
        passwords = [
            "TestReanPassword12!",
            "TestNicoPassword12!",
            "TestGlexierPassword12!",
            "TestElijaPassword12!",
        ]
        prompted = [value for password in passwords for value in (password, password)]
        with patch.object(site, "LOCAL_DATABASE", setup_database), \
                patch("getpass.getpass", side_effect=prompted):
            result = site.app.test_cli_runner().invoke(
                args=["setup-dev-admins"],
                input="y\n",
            )
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertNotIn("TestReanPassword12!", result.output)
            expected = {
                "rean.dev": ("Rean Riddick Guinto", passwords[0]),
                "nico.dev": ("Nico S. Nuñez", passwords[1]),
                "glexier.dev": ("Glexier R. Tumala", passwords[2]),
                "elija.dev": ("Elija Kian Rowvic C. Ventura", passwords[3]),
            }
            accounts = {
                account["username"]: account
                for account in setup_database.list_admins()
            }
            self.assertEqual(set(accounts), set(expected))
            for username, (full_name, password) in expected.items():
                account = setup_database.get_admin_by_username(username)
                self.assertEqual(account["full_name"], full_name)
                self.assertEqual(account["must_change_password"], 1)
                self.assertTrue(check_password_hash(account["password_hash"], password))

            clients = [site.app.test_client() for _ in expected]
            for client, (username, (_full_name, password)) in zip(clients, expected.items()):
                response = client.post(
                    "/admin/login",
                    data={"username": username, "password": password},
                )
                self.assertEqual(response.status_code, 302)
                with client.session_transaction() as session:
                    self.assertEqual(session["admin_name"], expected[username][0])
                    csrf = session["csrf"]
                changed_password = f"Changed{username.replace('.', '')}Pass12!"
                changed = client.post(
                    "/admin/change-password",
                    data={
                        "_csrf": csrf,
                        "current_password": password,
                        "new_password": changed_password,
                        "confirmation": changed_password,
                    },
                )
                self.assertEqual(changed.status_code, 200)
                relogin = client.post(
                    "/admin/login",
                    data={"username": username, "password": changed_password},
                )
                self.assertEqual(relogin.status_code, 302)
                dashboard = client.get("/admin")
                self.assertEqual(dashboard.status_code, 200)
                self.assertIn(expected[username][0], dashboard.get_data(as_text=True))

            with clients[0].session_transaction() as first_session:
                first_id = first_session["admin_id"]
            with clients[1].session_transaction() as second_session:
                second_id = second_session["admin_id"]
            self.assertNotEqual(first_id, second_id)
            with clients[0].session_transaction() as first_session:
                first_csrf = first_session["csrf"]
            clients[0].post("/admin/logout", data={"_csrf": first_csrf})
            with clients[0].session_transaction() as first_session:
                self.assertNotIn("admin_id", first_session)
            with clients[1].session_transaction() as second_session:
                self.assertEqual(second_session["admin_id"], second_id)
            self.assertEqual(clients[1].get("/admin").status_code, 200)

            old_credentials = clients[0].post(
                "/admin/login",
                data={"username": "admin", "password": "admin"},
            )
            self.assertEqual(old_credentials.status_code, 401)

    def test_developer_setup_cannot_repeat(self):
        with patch.object(site, "LOCAL_DATABASE", self.database):
            result = site.app.test_cli_runner().invoke(
                args=["setup-dev-admins"],
            )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("already exist", result.output)

    def test_developer_setup_refuses_production_environment(self):
        setup_database = LocalDatabase(Path(self.temp_dir.name) / "production.db")
        with patch.object(site, "LOCAL_DATABASE", setup_database), \
                patch.dict("os.environ", {"APP_ENV": "production"}):
            result = site.app.test_cli_runner().invoke(
                args=["setup-dev-admins"],
                input="y\n",
            )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("cannot be provisioned in production", result.output)
        self.assertEqual(setup_database.count_admins()["total"], 0)

    def test_last_active_account_cannot_be_deactivated(self):
        with self.assertRaisesRegex(ValueError, "(?i)at least one"):
            self.database.set_admin_active_safely(
                self.admin_id, False, actor_id=999999
            )


if __name__ == "__main__":
    unittest.main()
