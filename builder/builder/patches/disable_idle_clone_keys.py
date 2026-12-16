from contextlib import suppress

import frappe
from requests.exceptions import RequestException

from builder.clone_onboarding import running_clone, start_lock

# the cloning tool couldn't answer: the key may still be in use
SERVICE_ERRORS = (RequestException, ValueError, OSError, frappe.ValidationError, frappe.PermissionError)


def execute():
	"""A start that failed before it reached the cloning tool left the clone user's fresh key live, with no clone to
	use it. Take back every key no running clone holds, except while a start holds the lock."""
	with start_lock() as held:
		if held:
			with suppress(*SERVICE_ERRORS):
				running_clone()
