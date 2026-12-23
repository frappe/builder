"""Clone an existing website into this site during onboarding, through Frappe's clone service. Frappe Cloud v2 and
frappe.page sites only.

The service needs a key to write into this site, so a dedicated user holds a short-lived one: it is created for the
clone and disabled as soon as the clone finishes, which the service reports itself (clone_finished) and clone_status
notices too. A start never replaces the key of a clone that is still running.

A frappe.page site has no System Manager at all, so there the clone user is a Website Manager. The service calls
/api/... at the root of the address it is given, so a host that serves the editor under a path of a shared host
(frappe.page/<sub>) names the site's own origin through the `builder_clone_site_url` hook.

A host app can also screen a start and follow the clone: `builder_clone_report` runs first and may refuse the start, or
name where the service reports how the clone goes; `builder_clone_started` then hears how that start ended. With
neither registered, a start is as it always was."""

import json
from contextlib import contextmanager, suppress

import frappe
from frappe import _
from frappe.utils import get_email_address
from frappe.utils.caching import redis_cache
from frappe.utils.password import remove_encrypted_password
from redis.exceptions import LockError
from requests.exceptions import RequestException

from builder.public_fetch import public_session
from builder.utils import is_mounted
from builder.www._builder import get_cloud_settings

SERVICE_URL = "https://clone.frappe.page"
CLONE_API = "clone.api"
LEGACY_API = "moveday.api"
CLONE_USER = "clone-service@example.com"
# Website Settings and the Builder doctypes need Website Manager; the rest of the copy needs System Manager
CLONE_ROLES = ("System Manager", "Website Manager")
# a frappe.page member is a Website Manager, which covers everything the clone writes there
MOUNTED_CLONE_ROLES = ("Website Manager",)
STATE_KEY = "builder_clone"
# hooks.persistent_cache_keys keeps it through a full clear_cache
START_LOCK = "builder_clone_start"
# outlasts a start: the status call (30 s), a host app's report hook (up to about 40 s), the probes and start_into
# (120 s)
START_LOCK_SECONDS = 300
NONCE_SECONDS = 10 * 60
LOOKS = {"clean_up", "as_is", "redesign"}
FINISHED = {"Done", "Failed", "Expired"}


def supports_cloning() -> bool:
	return bool(is_mounted() or get_cloud_settings().get("enabled"))


def service_url() -> str:
	return (frappe.conf.get("builder_clone_service_url") or SERVICE_URL).rstrip("/")


def live_service_api(base_url: str) -> str | None:
	"""Negotiate the RPC name with a read-only lookup, never by retrying a clone."""
	try:
		with public_session() as session:
			for api in (CLONE_API, LEGACY_API):
				response = session.get(
					f"{base_url}/api/method/{api}.countries", timeout=2, allow_redirects=False
				)
				if response.status_code in (404, 417) and api == CLONE_API:
					continue
				if response.status_code == 200:
					data = response.json()
					message = data.get("message") if isinstance(data, dict) else None
					if isinstance(message, dict) and isinstance(message.get("countries"), list):
						return api
				break
	except (RequestException, ValueError, OSError, frappe.PermissionError):
		return None
	return None


@redis_cache(ttl=15)
def recent_service_health(base_url: str) -> bool:
	return live_service_api(base_url) is not None


@frappe.whitelist(methods=["POST"])
def clone_available() -> bool:
	only_site_managers()
	return supports_cloning() and recent_service_health(service_url())


@frappe.whitelist(methods=["POST"])
def start_clone(url: str, look: str = "clean_up") -> dict | None:
	only_site_managers()
	if not supports_cloning():
		frappe.throw(_("Cloning a website is available on Frappe Cloud sites."))
	if look not in LOOKS:
		frappe.throw(_("Pick how the copy should look."))
	with start_lock() as held:
		if not held:
			frappe.throw(_("A clone into this site is starting. Try again in a minute."))
		if (running := running_clone()) is not None:
			return running
		start_new_clone(url, look)
	return clone_status()


@frappe.whitelist()
def clone_status() -> dict | None:
	only_site_managers()
	saved = saved_clone()
	if not saved:
		return None
	view = clone_view(saved)
	if view.get("status") in FINISHED:
		take_back_key(saved)
	return view


@frappe.whitelist(methods=["POST"])
def clone_finished(clone: str, status: str) -> dict:
	"""The clone service is done with its key. `clone` and `status` are only its word, so nothing acts on them."""
	if frappe.session.user != clone_user():
		frappe.throw(_("Only the clone service can report a finished clone."), frappe.PermissionError)
	disable_clone_user()
	frappe.db.commit()  # nosemgrep
	return {"ok": True}


@frappe.whitelist(allow_guest=True, methods=["GET"], rate_limit=None)  # nosemgrep
def confirm_clone_request(nonce: str) -> bool:
	"""The clone service calls back here: only this site knows the nonce it sent."""
	key = nonce_key(nonce)
	if not frappe.cache.get_value(key):
		return False
	frappe.cache.delete_value(key)
	return True


@contextmanager
def start_lock():
	"""One start at a time per site, across web workers. Yields whether this request holds it: another start (a double
	click) is refused at once rather than hold a web thread, and the first one's answer brings the page to its clone."""
	lock = frappe.cache.lock(frappe.cache.make_key(START_LOCK), timeout=START_LOCK_SECONDS)
	held = lock.acquire(blocking=False)
	try:
		if held:
			# end the snapshot taken before the lock, in which a clone the last holder saved doesn't show
			frappe.db.commit()  # nosemgrep
		yield held
	finally:
		if held:
			with suppress(LockError):  # it outlived START_LOCK_SECONDS
				lock.release()


def running_clone() -> dict | None:
	"""The service's view of the clone holding the key, while it runs. Otherwise no clone needs the key, so it goes.
	A status call that fails for a while raises instead, since a fresh key would cut off a clone that may run."""
	view = saved_view() if live_key() else None
	if view is not None and view.get("status") not in FINISHED:
		return view
	disable_clone_user()
	return None


def saved_view() -> dict | None:
	"""None if nothing is saved or the service has no such clone: it lost it, or the site now uses another service."""
	saved = saved_clone()
	if not saved:
		return None
	try:
		return clone_view(saved)
	except frappe.DoesNotExistError:
		# or a failed start would show this instead of its own error
		frappe.clear_last_message()
		return None


def take_back_key(finished: dict):
	"""Unless a start holds the lock or has since saved another clone: the key is that start's."""
	with start_lock() as held:
		if held and saved_clone() == finished:
			disable_clone_user()


def start_new_clone(url: str, look: str):
	"""A host app may refuse the start (report_target raises) before anything is minted. It hears how every start it
	gave a report target for ended, at the stage that ended it."""
	report = report_target(url, look)
	stage = "probe"
	try:
		api = live_service_api(service_url())
		if not api:
			frappe.throw(_("The clone service is unavailable. Try again later or start another way."))
		stage = "keys"
		payload = {**clone_request(url, look, report), **clone_user_keys()}
		stage = "start_into"
		started = start_into(api, payload)
	except Exception as e:
		clone_started(report, None, str(e) or type(e).__name__, stage)
		raise
	save_clone(started, api, url, look)
	clone_started(report, started["move"], None, "started")


def clone_request(url: str, look: str, report: dict | None) -> dict:
	nonce = frappe.generate_hash(length=32)
	frappe.cache.set_value(nonce_key(nonce), 1, expires_in_sec=NONCE_SECONDS)
	request = {
		"url": url,
		"site": site_url(),
		"nonce": nonce,
		"design": json.dumps(design_for(look)),
		"email": get_email_address(),
	}
	if report is not None:
		# a service that doesn't report ignores it
		request["report"] = json.dumps(report)
	return request


def save_clone(started: dict, api: str, url: str, look: str):
	state = {"clone": started["move"], "token": started["token"], "api": api, "url": url, "look": look}
	frappe.db.set_default(STATE_KEY, json.dumps(state))
	# before the lock goes, so a start waiting on it finds this clone
	frappe.db.commit()  # nosemgrep


def start_into(api: str, payload: dict) -> dict:
	"""The key in the payload is committed already, so a start that fails takes it back."""
	try:
		return call_service(api, "start_into", payload)
	except Exception:
		disable_clone_user()
		# the failed request rolls back
		frappe.db.commit()  # nosemgrep
		raise


def saved_clone() -> dict | None:
	"""From the table: the defaults cache can hold what a request with an older snapshot read before a start."""
	saved = frappe.db.get_value("DefaultValue", {"parent": "__default", "defkey": STATE_KEY}, "defvalue")
	return json.loads(saved or "null")


def clone_view(saved: dict) -> dict:
	view = call_service(
		saved.get("api", LEGACY_API), "status", {"move": saved["clone"], "token": saved["token"]}, http="GET"
	)
	# what the user picked, for a retry; clones saved before it was kept have none
	if saved.get("look"):
		view["look"] = saved["look"]
	return view


def only_site_managers():
	frappe.only_for("Website Manager" if is_mounted() else "System Manager")


def site_url() -> str:
	"""The origin at which the service reaches this site's API and the nonce callback."""
	if hook := frappe.get_hooks("builder_clone_site_url"):
		return frappe.get_attr(hook[-1])()
	return frappe.utils.get_url()


def report_target(url: str, look: str) -> dict | None:
	"""Where the service reports how the clone goes, {"url", "token"}, from a host app (`builder_clone_report`), or
	None. The host app may screen the source and refuse the start by raising."""
	if hook := frappe.get_hooks("builder_clone_report"):
		return frappe.get_attr(hook[-1])(url, look)
	return None


def clone_started(report: dict | None, clone: str | None, error: str | None, stage: str):
	"""Tells the host app that gave `report` how the start ended (`builder_clone_started`): "started", or the stage it
	failed at, "probe", "keys" or "start_into". Never raises, so the start's own outcome stands."""
	if report is None:
		return
	try:
		if hook := frappe.get_hooks("builder_clone_started"):
			frappe.get_attr(hook[-1])(report, clone, error, stage)
	except Exception:
		# the plain traceback: one with locals would carry the report token. Deferred, as a failed start rolls back
		frappe.log_error("Builder clone: the started hook failed", frappe.get_traceback(), defer_insert=True)


def design_for(look: str) -> dict:
	if look == "redesign":
		return {"mode": "redesign", "prompt": "The best modern website for this type of business."}
	return {"mode": look}


def clone_user_keys() -> dict:
	"""A fresh key for the clone service user. Committed now, since the service starts writing before this request ends."""
	user_id = clone_user()
	user = frappe.get_doc("User", user_id) if user_id else new_clone_user()
	secret = frappe.generate_hash(length=15)
	user.append_roles(*(MOUNTED_CLONE_ROLES if is_mounted() else CLONE_ROLES))
	user.enabled = 1
	user.api_key = frappe.generate_hash(length=15)
	user.api_secret = secret
	user.save(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep
	return {"api_key": user.api_key, "api_secret": secret}


def clone_user() -> str | None:
	return frappe.db.get_value("User", {"email": CLONE_USER})


def live_key() -> bool:
	return bool(frappe.db.exists("User", {"email": CLONE_USER, "enabled": 1, "api_key": ("is", "set")}))


def new_clone_user():
	"""Unsaved: clone_user_keys gives it its roles before it is inserted. A System User inserted without roles gets
	Frappe's "has no roles enabled" message, which became the first message of a refused first start."""
	return frappe.get_doc(
		{
			"doctype": "User",
			"email": CLONE_USER,
			"first_name": "Clone service",
			"user_type": "System User",
			"send_welcome_email": 0,
		}
	)


def disable_clone_user():
	user = frappe.db.get_value("User", {"email": CLONE_USER, "api_key": ("is", "set")})
	if not user:
		return
	frappe.db.set_value("User", user, {"enabled": 0, "api_key": None})
	remove_encrypted_password("User", user, "api_secret")


def call_service(api: str, endpoint: str, payload: dict, http: str = "POST") -> dict:
	url = f"{service_url()}/api/method/{api}.{endpoint}"
	with public_session() as session:
		if http == "GET":
			response = session.get(url, params=payload, timeout=30, allow_redirects=False)
		else:
			response = session.post(url, json=payload, timeout=120, allow_redirects=False)
	if response.is_redirect:
		frappe.throw(_("The clone service couldn't do that right now."))
	data = response.json()
	if response.status_code >= 400:
		# a 404 from the service: it has no such clone
		error = frappe.DoesNotExistError if response.status_code == 404 else frappe.ValidationError
		frappe.throw(service_error(data) or _("The clone service couldn't do that right now."), error)
	return data.get("message") or {}


def service_error(data: dict) -> str | None:
	"""The first message a Frappe error response carries."""
	for raw in json.loads(data.get("_server_messages") or "[]"):
		message = json.loads(raw).get("message")
		if message:
			return message
	return None


def nonce_key(nonce: str) -> str:
	return f"builder_clone_nonce:{nonce}"
