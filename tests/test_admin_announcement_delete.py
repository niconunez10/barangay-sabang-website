import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import app as site
from database import LocalDatabase
from werkzeug.security import generate_password_hash


class AdminAnnouncementDeleteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = LocalDatabase(Path(self.temp_dir.name) / "barangay.db")
        self.admin_id = self.database.create_admin(
            "Test Administrator", "test.admin",
            generate_password_hash("TestPassword12!"), None,
        )
        self.database.change_admin_password(
            self.admin_id,
            self.database.get_admin_by_id(self.admin_id)["password_hash"],
            require_change=False,
        )
        self.db_patch = patch.object(site, "LOCAL_DATABASE", self.database)
        self.db_patch.start()
        self.client = site.app.test_client()
        with self.client.session_transaction() as session:
            session["is_admin"] = True
            account = self.database.get_admin_by_id(self.admin_id)
            session["admin_id"] = account["admin_id"]
            session["session_version"] = account["session_version"]
            session["csrf"] = "test-csrf-token"

    def tearDown(self) -> None:
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_published_announcement_can_be_deleted(self) -> None:
        item = {
            "id": 900000001,
            "title": "Temporary test announcement",
            "status": "Published",
            "media": [],
        }
        site.announcements.append(item)
        try:
            with patch.object(site, "save_data") as save_data:
                response = self.client.delete(
                    f"/api/admin/announcements/{item['id']}",
                    headers={"X-CSRF-Token": "test-csrf-token"},
                )

            self.assertEqual(response.status_code, 200)
            self.assertNotIn(item, site.announcements)
            self.assertEqual(response.get_json()["message"], "Announcement deleted permanently.")
            save_data.assert_called_once()
        finally:
            if item in site.announcements:
                site.announcements.remove(item)

    def test_published_event_still_requires_archiving_before_delete(self) -> None:
        item = {
            "id": 900000002,
            "title": "Temporary test event",
            "status": "Published",
            "media": [],
        }
        site.events.append(item)
        try:
            with patch.object(site, "save_data"):
                response = self.client.delete(
                    f"/api/admin/events/{item['id']}",
                    headers={"X-CSRF-Token": "test-csrf-token"},
                )

            self.assertEqual(response.status_code, 400)
            self.assertIn(item, site.events)
        finally:
            site.events.remove(item)


if __name__ == "__main__":
    unittest.main()
