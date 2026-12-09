from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import check_password, update_password

from builder.account_onboarding import is_password_needed, set_password

EMAIL = "cloud-signup@example.com"
PASSWORD = "Builder-onboarding-42!"


class TestAccountOnboarding(IntegrationTestCase):
	def setUp(self):
		self.user = frappe.db.get_value("User", {"email": EMAIL})
		if not self.user:
			user = frappe.new_doc("User")
			user.update({"email": EMAIL, "first_name": "Cloud"})
			user.append_roles("System Manager")
			self.user = user.insert(ignore_permissions=True).name
		frappe.db.delete("__Auth", {"doctype": "User", "name": self.user})
		cloud = patch("builder.account_onboarding.get_cloud_settings", return_value={"enabled": True})
		cloud.start()
		self.addCleanup(cloud.stop)
		frappe.set_user(self.user)
		self.addCleanup(frappe.set_user, "Administrator")

	def test_sets_the_password_and_makes_a_website_manager(self):
		self.assertTrue(is_password_needed())
		set_password(PASSWORD)
		self.assertEqual(check_password(self.user, PASSWORD), self.user)
		self.assertIn("Website Manager", frappe.get_roles(self.user))
		self.assertFalse(is_password_needed())

	def test_refuses_a_user_who_has_a_password(self):
		update_password(self.user, PASSWORD)
		with self.assertRaises(frappe.PermissionError):
			set_password("Another-password-42!")

	def test_refuses_outside_frappe_cloud(self):
		with patch("builder.account_onboarding.get_cloud_settings", return_value={"enabled": False}):
			self.assertFalse(is_password_needed())
			with self.assertRaises(frappe.PermissionError):
				set_password(PASSWORD)
