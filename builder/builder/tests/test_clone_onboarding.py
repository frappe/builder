# Copyright (c) 2026, Frappe Technologies Pvt Ltd and Contributors
# See license.txt

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.cache_manager import clear_defaults_cache, clear_user_cache
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils.password import get_decrypted_password
from requests.exceptions import Timeout

from builder.clone_onboarding import (
	CLONE_USER,
	START_LOCK,
	START_LOCK_SECONDS,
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
	start_new_clone,
)

CLOUD = "builder.clone_onboarding.get_cloud_settings"
SERVICE = "builder.clone_onboarding.call_service"
SESSION = "builder.clone_onboarding.public_session"
HEALTH = "builder.clone_onboarding.live_service_api"
MOUNTED = "builder.clone_onboarding.is_mounted"
KEYS = "builder.clone_onboarding.clone_user_keys"
RUNNING = {"clone": "m0", "token": "t0", "api": "clone.api"}
REPORT_HOOK = "builder_clone_report"
STARTED_HOOK = "builder_clone_started"
REPORT = {"url": "https://host.example/api/method/host.clones.report", "token": "a" * 40}


def clone_user_id() -> str | None:
	return frappe.db.get_value("User", {"email": CLONE_USER})


def clone_key() -> tuple | None:
	return frappe.db.get_value("User", {"email": CLONE_USER}, ["enabled", "api_key"])


def clone_secret() -> str | None:
	return get_decrypted_password("User", clone_user_id(), "api_secret", raise_exception=False)


def queued_service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
	"""A service that takes every start and queues it."""
	if endpoint == "start_into":
		confirm_clone_request(payload["nonce"])
		return {"move": "m1", "token": "t1"}
	return {"status": "Queued", "source_url": "https://example.com"}


def report_hook(url: str, look: str) -> dict | None:
	"""A host app's builder_clone_report, once a test plugs it in (CloneTestCase.plug_in_host_app)."""


def started_hook(report: dict, clone: str | None, error: str | None, stage: str):
	"""A host app's builder_clone_started, once a test plugs it in."""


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
		# a host app's hooks (frappe_page's, on a pool site) stay out unless a test plugs its own in
		self.hooks = {REPORT_HOOK: [], STARTED_HOOK: []}
		self.real_get_hooks = frappe.get_hooks
		self.patched(patch.object(frappe, "get_hooks", side_effect=self.get_hooks))
		# nor does any start reach a real service
		self.patched(patch(HEALTH, return_value="clone.api"))
		self.patched(patch(SERVICE, side_effect=queued_service))
		frappe.db.set_default(STATE_KEY, "")

	def patched(self, patcher) -> MagicMock:
		mock = patcher.start()
		self.addCleanup(patcher.stop)
		return mock

	def get_hooks(self, hook=None, *args, **kwargs):
		return self.hooks[hook] if hook in self.hooks else self.real_get_hooks(hook, *args, **kwargs)

	def plug_in_host_app(self) -> tuple[MagicMock, MagicMock]:
		"""Its report hook answers REPORT. The last hook registered wins, as with builder_clone_site_url."""
		self.hooks[REPORT_HOOK] = ["builder.no_such_hook", f"{__name__}.report_hook"]
		self.hooks[STARTED_HOOK] = ["builder.no_such_hook", f"{__name__}.started_hook"]
		report = self.patched(patch(f"{__name__}.report_hook", return_value=REPORT))
		started = self.patched(patch(f"{__name__}.started_hook"))
		return report, started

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
			json.loads(frappe.db.get_default(STATE_KEY)),
			{"clone": "m1", "token": "t1", "api": "clone.api", "url": "example.com", "look": "redesign"},
		)
		self.assertNotIn("report", payload)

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

	def test_a_refused_first_start_says_only_why(self):
		def refuse(api: str, endpoint: str, payload: dict, http: str = "POST"):
			confirm_clone_request(payload["nonce"])
			raise frappe.ValidationError("That address goes to go.dev.")

		self.assertIsNone(clone_user_id())
		frappe.clear_messages()
		with patch(SERVICE, side_effect=refuse):
			self.assertRaises(frappe.ValidationError, start_clone, "golang.org")
		self.assertFalse([m for m in frappe.local.message_log if "no roles" in str(m)])
		self.assertTrue(frappe.get_roles(clone_user_id()))

	def test_the_lock_outlasts_a_host_app_screening_the_start(self):
		self.assertGreaterEqual(START_LOCK_SECONDS, 300)


class TestHostAppHooks(CloneTestCase):
	def test_the_report_hook_comes_before_the_probe(self):
		report, _started = self.plug_in_host_app()
		order = []
		report.side_effect = lambda *args: order.append("report") or REPORT
		with (
			patch(HEALTH, side_effect=lambda *args: order.append("probe") or "clone.api"),
			patch(KEYS, side_effect=lambda: order.append("keys") or clone_user_keys()),
		):
			start_clone("example.com", "as_is")
		report.assert_called_once_with("example.com", "as_is")
		self.assertEqual(order, ["report", "probe", "keys"])

	def test_a_refusing_report_hook_mints_nothing(self):
		report, started = self.plug_in_host_app()
		report.side_effect = frappe.ValidationError("We can't copy sites like my-bank.com on frappe.page.")
		user, key = clone_user_id(), clone_key()
		with patch(HEALTH) as probe, patch(SERVICE) as service:
			self.assertRaisesRegex(frappe.ValidationError, "my-bank.com", start_clone, "my-bank.com")
		probe.assert_not_called()
		service.assert_not_called()
		started.assert_not_called()
		self.assertEqual((clone_user_id(), clone_key()), (user, key))

	def test_the_service_gets_a_report_target_only_from_a_host_app(self):
		def sent_report():
			with patch(SERVICE, side_effect=queued_service) as service:
				start_new_clone("example.com", "clean_up")
			return service.call_args_list[0].args[2].get("report")

		self.assertIsNone(sent_report())
		report, _started = self.plug_in_host_app()
		self.assertEqual(json.loads(sent_report()), REPORT)
		report.return_value = None
		self.assertIsNone(sent_report())

	def test_the_host_app_hears_once_how_each_start_ended(self):
		unavailable = patch(HEALTH, return_value=None)
		no_keys = patch(KEYS, side_effect=RuntimeError)
		running = "A clone into this site is already running."
		refused = patch(SERVICE, side_effect=frappe.ValidationError(running))
		for stage, failure, error in [
			("probe", unavailable, "The clone service is unavailable. Try again later or start another way."),
			("keys", no_keys, "RuntimeError"),
			("start_into", refused, running),
		]:
			with self.subTest(stage=stage), failure:
				_report, started = self.plug_in_host_app()
				self.assertRaises(Exception, start_new_clone, "example.com", "clean_up")
				started.assert_called_once_with(REPORT, None, error, stage)
		_report, started = self.plug_in_host_app()
		start_new_clone("example.com", "clean_up")
		started.assert_called_once_with(REPORT, "m1", None, "started")

	def test_the_host_app_hears_of_a_start_after_it_is_saved(self):
		_report, started = self.plug_in_host_app()
		started.side_effect = lambda *args: self.assertEqual(saved_clone()["clone"], "m1")
		start_new_clone("example.com", "clean_up")
		started.assert_called_once()

	def test_a_failing_started_hook_leaves_the_start_standing(self):
		_report, started = self.plug_in_host_app()
		started.side_effect = RuntimeError("the host app is down")
		with patch.object(frappe, "log_error") as log_error:
			self.assertEqual(start_clone("example.com")["status"], "Queued")
		self.assertEqual(saved_clone()["clone"], "m1")
		log_error.assert_called_once()
		self.assertNotIn(REPORT["token"], str(log_error.call_args))

	def test_a_failing_started_hook_is_logged_past_a_failed_start(self):
		_report, started = self.plug_in_host_app()
		started.side_effect = RuntimeError("the host app is down")
		with patch(HEALTH, return_value=None), patch.object(frappe, "log_error") as log_error:
			# the start's own error, not the hook's
			self.assertRaisesRegex(
				frappe.ValidationError, "unavailable", start_new_clone, "example.com", "clean_up"
			)
		# in Redis until the scheduler saves it: the failed request rolls back an Error Log inserted now
		self.assertTrue(log_error.call_args.kwargs.get("defer_insert"))

	def test_a_start_without_a_report_target_tells_nobody(self):
		report, started = self.plug_in_host_app()
		report.return_value = None
		start_new_clone("example.com", "clean_up")
		started.assert_not_called()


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

	def test_the_view_says_which_look_was_picked(self):
		for saved, look in [({**RUNNING, "look": "as_is"}, "as_is"), (RUNNING, None)]:
			with self.subTest(look=look):
				frappe.db.set_default(STATE_KEY, json.dumps(saved))
				with patch(SERVICE, return_value={"status": "Queued"}):
					self.assertEqual(clone_status().get("look"), look)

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
