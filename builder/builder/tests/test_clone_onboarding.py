# Copyright (c) 2026, Frappe Technologies Pvt Ltd and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.clone_onboarding import (
	CLONE_USER,
	STATE_KEY,
	call_service,
	clone_available,
	clone_status,
	clone_user_keys,
	confirm_clone_request,
	design_for,
	disable_clone_user,
	live_service_api,
	nonce_key,
	start_clone,
)

CLOUD = "builder.clone_onboarding.get_cloud_settings"
SERVICE = "builder.clone_onboarding.call_service"
SESSION = "builder.clone_onboarding.public_session"
HEALTH = "builder.clone_onboarding.live_service_api"


def clone_user_id() -> str | None:
	return frappe.db.get_value("User", {"email": CLONE_USER})


class CloneTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.db.set_default(STATE_KEY, "")
		# the module commits so the service can use the key mid-request; the class rollback must still undo it
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)


class TestStartClone(CloneTestCase):
	def test_refuses_outside_frappe_cloud(self):
		with patch(CLOUD, return_value={"enabled": False}):
			self.assertRaises(frappe.ValidationError, start_clone, "example.com")

	def test_refuses_an_unknown_look(self):
		with patch(CLOUD, return_value={"enabled": True}):
			self.assertRaises(frappe.ValidationError, start_clone, "example.com", "glitter")

	def test_hands_the_service_a_fresh_key_and_a_nonce(self):
		confirmed = []

		def service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
			self.assertEqual(api, "clone.api")
			if endpoint == "status":
				return {"status": "Queued", "source_url": "https://example.com"}
			confirmed.append(confirm_clone_request(payload["nonce"]))
			return {"move": "m1", "token": "t1"}

		with (
			patch(CLOUD, return_value={"enabled": True}),
			patch(HEALTH, return_value="clone.api"),
			patch(SERVICE, side_effect=service) as called,
		):
			view = start_clone("example.com", "redesign")
		payload = called.call_args_list[0].args[2]
		self.assertEqual(view["status"], "Queued")
		self.assertEqual(confirmed, [True])
		self.assertEqual(frappe.db.get_value("User", clone_user_id(), "api_key"), payload["api_key"])
		self.assertTrue({"System Manager", "Website Manager"} <= set(frappe.get_roles(clone_user_id())))
		self.assertEqual(json.loads(payload["design"])["mode"], "redesign")
		self.assertEqual(
			json.loads(frappe.db.get_default(STATE_KEY)), {"clone": "m1", "token": "t1", "api": "clone.api"}
		)

	def test_other_looks_go_through_as_they_are(self):
		self.assertEqual(design_for("as_is"), {"mode": "as_is"})

	def test_offline_before_nonce_or_credentials(self):
		with (
			patch(CLOUD, return_value={"enabled": True}),
			patch(HEALTH, return_value=None),
			patch("builder.clone_onboarding.clone_user_keys") as keys,
			patch("builder.clone_onboarding.nonce_key") as nonce,
		):
			self.assertRaisesRegex(frappe.ValidationError, "unavailable", start_clone, "example.com")
		keys.assert_not_called()
		nonce.assert_not_called()


class TestServiceHealth(IntegrationTestCase):
	def test_probes_the_clone_app_without_credentials_or_redirects(self):
		with patch(SESSION) as make_session:
			get = make_session.return_value.__enter__.return_value.get
			get.return_value.status_code = 200
			get.return_value.json.return_value = {"message": {"countries": ["India"]}}
			self.assertEqual(live_service_api("https://clone.example"), "clone.api")
			get.assert_called_once_with(
				"https://clone.example/api/method/clone.api.countries", timeout=2, allow_redirects=False
			)

	def test_old_services_are_discovered_with_get_only(self):
		for missing in (404, 417):
			with self.subTest(missing=missing), patch(SESSION) as make_session:
				session = make_session.return_value.__enter__.return_value
				healthy = MagicMock(status_code=200)
				healthy.json.return_value = {"message": {"countries": []}}
				session.get.side_effect = [MagicMock(status_code=missing), healthy]
				self.assertEqual(live_service_api("https://clone.example"), "moveday.api")
				self.assertEqual(
					[call.args[0] for call in session.get.call_args_list],
					[
						"https://clone.example/api/method/clone.api.countries",
						"https://clone.example/api/method/moveday.api.countries",
					],
				)
				session.post.assert_not_called()

	def test_unavailable_or_unexpected_responses_hide_the_option(self):
		with patch(SESSION) as make_session:
			get = make_session.return_value.__enter__.return_value.get
			for status, data in [
				(503, {}),
				(302, {}),
				(200, {"message": "pong"}),
				(200, []),
				(200, {"message": {"countries": None}}),
			]:
				with self.subTest(status=status, data=data):
					get.return_value.status_code = status
					get.return_value.json.return_value = data
					self.assertIsNone(live_service_api("https://clone.example"))
					self.assertEqual(get.call_count, 1)
					get.reset_mock()
			get.return_value.json.side_effect = ValueError("not JSON")
			self.assertIsNone(live_service_api("https://clone.example"))
			get.side_effect = TimeoutError()
			self.assertIsNone(live_service_api("https://clone.example"))

	def test_ineligible_site_does_not_probe(self):
		with patch(CLOUD, return_value={"enabled": False}), patch(HEALTH) as probe:
			self.assertFalse(clone_available())
		probe.assert_not_called()


class TestCloneStatus(CloneTestCase):
	def test_nothing_started(self):
		self.assertIsNone(clone_status())

	def test_a_finished_clone_disables_the_key(self):
		frappe.db.set_default(STATE_KEY, json.dumps({"clone": "m1", "token": "t1"}))
		clone_user_keys()
		with patch(SERVICE, return_value={"status": "Done"}) as service:
			self.assertEqual(clone_status()["status"], "Done")
		service.assert_called_once_with("moveday.api", "status", {"move": "m1", "token": "t1"}, http="GET")
		self.assertEqual(frappe.db.get_value("User", clone_user_id(), ["enabled", "api_key"]), (0, None))
		disable_clone_user()


class TestConfirmCloneRequest(UnitTestCase):
	def test_a_nonce_confirms_once(self):
		frappe.cache.set_value(nonce_key("abc"), 1)
		self.assertTrue(confirm_clone_request("abc"))
		self.assertFalse(confirm_clone_request("abc"))


class TestCallService(UnitTestCase):
	def service(self, status: int, body: dict) -> MagicMock:
		response = MagicMock(status_code=status, is_redirect=False)
		response.json.return_value = body
		session = MagicMock()
		session.__enter__.return_value = session
		session.get.return_value = session.post.return_value = response
		return session

	def test_posts_and_unwraps_the_message(self):
		session = self.service(200, {"message": {"move": "m1"}})
		with patch(SESSION, return_value=session):
			self.assertEqual(call_service("clone.api", "start_into", {"url": "example.com"}), {"move": "m1"})
		self.assertTrue(session.post.call_args.args[0].endswith("/api/method/clone.api.start_into"))
		self.assertFalse(session.post.call_args.kwargs["allow_redirects"])

	def test_status_is_a_get(self):
		session = self.service(200, {"message": {"status": "Queued"}})
		with patch(SESSION, return_value=session):
			call_service("moveday.api", "status", {"move": "m1"}, http="GET")
		self.assertEqual(session.get.call_args.kwargs["params"], {"move": "m1"})

	def test_shows_the_service_reason(self):
		reason = "A clone into this site is already running."
		messages = json.dumps([json.dumps({"message": ""}), json.dumps({"message": reason})])
		session = self.service(417, {"_server_messages": messages})
		with patch(SESSION, return_value=session):
			with self.assertRaises(frappe.ValidationError) as caught:
				call_service("clone.api", "start_into", {})
		self.assertIn(reason, str(caught.exception))
		session.post.assert_called_once()

	def test_falls_back_without_a_reason(self):
		with patch(SESSION, return_value=self.service(502, {})):
			self.assertRaises(frappe.ValidationError, call_service, "clone.api", "status", {}, "GET")
