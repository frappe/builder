# Copyright (c) 2026, Frappe Technologies Pvt Ltd and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.cache_manager import clear_defaults_cache, clear_user_cache
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils.password import get_decrypted_password
from requests.exceptions import Timeout

from builder.builder.patches.disable_idle_clone_keys import execute as disable_idle_clone_keys
from builder.clone_onboarding import (
	CLONE_USER,
	START_LOCK,
	STATE_KEY,
	call_service,
	clone_available,
	clone_finished,
	clone_status,
	clone_user_keys,
	confirm_clone_request,
	design_for,
	live_service_api,
	nonce_key,
	saved_clone,
	start_clone,
)

CLOUD = "builder.clone_onboarding.get_cloud_settings"
SERVICE = "builder.clone_onboarding.call_service"
SESSION = "builder.clone_onboarding.public_session"
HEALTH = "builder.clone_onboarding.live_service_api"
MOUNTED = "builder.clone_onboarding.is_mounted"
RUNNING = {"clone": "m0", "token": "t0", "api": "clone.api"}


def clone_user_id() -> str | None:
	return frappe.db.get_value("User", {"email": CLONE_USER})


def clone_key() -> tuple | None:
	return frappe.db.get_value("User", {"email": CLONE_USER}, ["enabled", "api_key"])


def clone_secret() -> str | None:
	return get_decrypted_password("User", clone_user_id(), "api_secret", raise_exception=False)


class CloneTestCase(IntegrationTestCase):
	"""Commits nothing, and leaves no clone user, key or saved clone behind, nor a cache that remembers one."""

	def setUp(self):
		# the module commits so the service can use the key mid-request
		commit = patch.object(frappe.db, "commit")
		self.commit = commit.start()
		self.addCleanup(commit.stop)
		# a frappe.page request, whose clone user is a Website Manager: a tenant can't give System Manager
		mounted = patch(MOUNTED, return_value=True)
		mounted.start()
		self.addCleanup(mounted.stop)
		frappe.db.set_default(STATE_KEY, "")

	def hold_the_start_lock(self):
		"""As another web worker would. The lock outlives the full cache clear that saving a default runs."""
		held = frappe.cache.make_key(START_LOCK)
		frappe.cache.set(held, "another worker", ex=5)
		self.addCleanup(frappe.cache.delete, held)
		frappe.clear_cache()

	def tearDown(self):
		user = clone_user_id()
		frappe.db.rollback()
		if user:
			clear_user_cache(user)
		clear_defaults_cache("__default")


class TestStartClone(CloneTestCase):
	def test_refuses_outside_frappe_cloud(self):
		with patch(MOUNTED, return_value=False), patch(CLOUD, return_value={"enabled": False}):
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
		self.assertIn("Website Manager", frappe.get_roles(clone_user_id()))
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

	def test_a_running_clone_comes_back_instead_of_a_second_start(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		key = clone_user_keys()["api_key"]
		with (
			patch(HEALTH, return_value="clone.api"),
			patch(SERVICE, return_value={"status": "Importing"}) as service,
		):
			self.assertEqual(start_clone("example.com")["status"], "Importing")
		service.assert_called_once_with("clone.api", "status", {"move": "m0", "token": "t0"}, http="GET")
		self.assertEqual(clone_key(), (1, key))

	def test_a_clone_the_service_cannot_report_on_keeps_its_key(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		key = clone_user_keys()["api_key"]
		with (
			patch(HEALTH, return_value="clone.api"),
			patch(SERVICE, side_effect=frappe.ValidationError("down")) as service,
		):
			self.assertRaises(frappe.ValidationError, start_clone, "example.com")
		service.assert_called_once()
		self.assertEqual(service.call_args.args[1], "status")
		self.assertEqual(clone_key(), (1, key))

	def test_a_finished_clone_makes_way_for_a_new_one(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		old_key = clone_user_keys()["api_key"]

		def service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
			if endpoint == "start_into":
				confirm_clone_request(payload["nonce"])
				return {"move": "m1", "token": "t1"}
			return {"status": "Done" if payload["move"] == "m0" else "Queued"}

		with patch(HEALTH, return_value="clone.api"), patch(SERVICE, side_effect=service):
			self.assertEqual(start_clone("example.com")["status"], "Queued")
		self.assertEqual(saved_clone()["clone"], "m1")
		enabled, key = clone_key()
		self.assertEqual(enabled, 1)
		self.assertNotIn(key, (None, old_key))

	def test_a_start_during_another_never_reaches_the_service(self):
		def service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
			if endpoint == "status":
				return {"status": "Queued"}
			# a double click: the second request comes while the first is at the service
			self.assertRaisesRegex(frappe.ValidationError, "starting", start_clone, "example.com")
			confirm_clone_request(payload["nonce"])
			return {"move": "m1", "token": "t1"}

		with patch(HEALTH, return_value="clone.api"), patch(SERVICE, side_effect=service) as called:
			start_clone("example.com")
		self.assertEqual([call.args[1] for call in called.call_args_list], ["start_into", "status"])

	def test_a_start_while_another_holds_the_lock_is_refused_at_once(self):
		key = clone_user_keys()["api_key"]
		self.hold_the_start_lock()
		with patch(HEALTH, return_value="clone.api"), patch(SERVICE) as service:
			self.assertRaisesRegex(frappe.ValidationError, "starting", start_clone, "example.com")
		service.assert_not_called()
		self.assertEqual(clone_key(), (1, key))

	def test_a_lost_clone_makes_way_for_a_new_one(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		old_key = clone_user_keys()["api_key"]

		def service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
			if endpoint == "start_into":
				confirm_clone_request(payload["nonce"])
				return {"move": "m1", "token": "t1"}
			if payload["move"] == "m0":
				# the service lost it, or the site now uses another service
				frappe.throw("We couldn't find that copy.", frappe.DoesNotExistError)
			return {"status": "Queued"}

		messages = len(frappe.message_log)
		with patch(HEALTH, return_value="clone.api"), patch(SERVICE, side_effect=service):
			self.assertEqual(start_clone("example.com")["status"], "Queued")
		self.assertEqual(saved_clone()["clone"], "m1")
		self.assertNotIn(clone_key()[1], (None, old_key))
		# not left for a later error to hide behind
		self.assertEqual(len(frappe.message_log), messages)

	def test_a_clone_without_a_live_key_is_not_asked_about(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))

		def service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
			if endpoint == "start_into":
				confirm_clone_request(payload["nonce"])
				return {"move": "m1", "token": "t1"}
			self.assertEqual(payload["move"], "m1")
			return {"status": "Queued"}

		with patch(HEALTH, return_value="clone.api"), patch(SERVICE, side_effect=service) as called:
			start_clone("example.com")
		self.assertEqual([call.args[1] for call in called.call_args_list], ["start_into", "status"])

	def test_a_failed_start_takes_its_fresh_key_back(self):
		def refuse(api: str, endpoint: str, payload: dict, http: str = "POST"):
			confirm_clone_request(payload["nonce"])
			raise frappe.ValidationError("A clone into this site is already running.")

		committed = []
		self.commit.side_effect = lambda: committed.append(clone_key())
		with patch(HEALTH, return_value="clone.api"), patch(SERVICE, side_effect=refuse):
			self.assertRaisesRegex(frappe.ValidationError, "already running", start_clone, "example.com")
		self.assertEqual(clone_key(), (0, None))
		self.assertIsNone(clone_secret())
		# committed, as the failed request rolls back
		self.assertEqual(committed[-1], (0, None))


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
		self.assertEqual(clone_key(), (0, None))

	def test_a_finished_clone_leaves_the_key_to_a_start_in_flight(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		key = clone_user_keys()["api_key"]
		self.hold_the_start_lock()
		with patch(SERVICE, return_value={"status": "Done"}):
			self.assertEqual(clone_status()["status"], "Done")
		self.assertEqual(clone_key(), (1, key))

	def test_a_finished_clone_leaves_the_key_of_the_one_that_replaced_it(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))

		def service(*args, **kwargs) -> dict:
			# a start saved a new clone, with a fresh key, while the service answered for the old one
			frappe.db.set_default(STATE_KEY, json.dumps({"clone": "m1", "token": "t1", "api": "clone.api"}))
			return {"status": "Done"}

		key = clone_user_keys()["api_key"]
		with patch(SERVICE, side_effect=service):
			clone_status()
		self.assertEqual(clone_key(), (1, key))


class TestDisableIdleCloneKeys(CloneTestCase):
	def test_a_key_no_clone_holds_goes(self):
		clone_user_keys()
		with patch(SERVICE) as service:
			disable_idle_clone_keys()
		service.assert_not_called()
		self.assertEqual(clone_key(), (0, None))
		self.assertIsNone(clone_secret())

	def test_the_key_of_a_running_clone_stays(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		key = clone_user_keys()["api_key"]
		with patch(SERVICE, return_value={"status": "Importing"}):
			disable_idle_clone_keys()
		self.assertEqual(clone_key(), (1, key))

	def test_the_key_of_a_finished_clone_goes(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		clone_user_keys()
		with patch(SERVICE, return_value={"status": "Failed"}):
			disable_idle_clone_keys()
		self.assertEqual(clone_key(), (0, None))

	def test_the_key_stays_when_the_service_cannot_say_or_a_start_holds_the_lock(self):
		frappe.db.set_default(STATE_KEY, json.dumps(RUNNING))
		key = clone_user_keys()["api_key"]
		for error in (frappe.ValidationError("down"), Timeout("unreachable"), ValueError("not JSON")):
			with self.subTest(error=error), patch(SERVICE, side_effect=error):
				disable_idle_clone_keys()
		frappe.db.set_default(STATE_KEY, "")
		self.hold_the_start_lock()
		disable_idle_clone_keys()
		self.assertEqual(clone_key(), (1, key))

	def test_a_site_without_a_clone_user_is_untouched(self):
		with patch(SERVICE) as service:
			disable_idle_clone_keys()
		service.assert_not_called()
		self.assertIsNone(clone_user_id())


class TestCloneFinished(CloneTestCase):
	def test_only_the_clone_user_may_report(self):
		key = clone_user_keys()["api_key"]
		self.assertRaises(frappe.PermissionError, clone_finished, "m1", "Done")
		self.assertEqual(clone_key(), (1, key))

	def test_the_clone_service_gives_its_key_back(self):
		clone_user_keys()
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user(clone_user_id())
		self.commit.reset_mock()
		for _ in range(2):
			# the clone id is only the caller's word: any will do
			self.assertEqual(clone_finished("not-a-clone", "Failed"), {"ok": True})
		self.assertEqual(clone_key(), (0, None))
		self.assertIsNone(clone_secret())
		self.commit.assert_called()

	def test_is_a_post(self):
		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func[clone_finished]), ["POST"])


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

	def test_a_clone_the_service_does_not_have_is_not_found(self):
		messages = json.dumps([json.dumps({"message": "We couldn't find that copy."})])
		with patch(SESSION, return_value=self.service(404, {"_server_messages": messages})):
			self.assertRaises(frappe.DoesNotExistError, call_service, "clone.api", "status", {}, "GET")
		with patch(SESSION, return_value=self.service(503, {"_server_messages": messages})):
			with self.assertRaises(frappe.ValidationError) as caught:
				call_service("clone.api", "status", {}, "GET")
		self.assertNotIsInstance(caught.exception, frappe.DoesNotExistError)
