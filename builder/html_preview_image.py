import base64
import html as html_parser
import re

import frappe

# What a blocking capture's page may load: this site's own files, data: and blob:. Chromium then
# refuses anything else itself, before the request starts, so none depends on Frappe's
# interceptor still running: Page.close turns it off before the tab closes, and a request the
# page starts then goes out from the server (render_full_page's `inspect` flips the theme just
# before, which asks for dark-only images and fonts).
SITE_ONLY_POLICY = (
	'<meta http-equiv="Content-Security-Policy" '
	"content=\"default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'\">"
)
LEADING_DOCTYPE = re.compile(r"\s*(?:<!doctype[^>]*>)?", re.IGNORECASE)


def generate_preview(html, output_path, width: int = 1280, height: int = 720, block_external: bool = False):
	image = render(html, width=width, height=height, block_external=block_external)
	with open(output_path, "wb") as f:
		f.write(image)


def render(html: str, width: int = 1280, height: int = 720, block_external: bool = False) -> bytes:
	"""`block_external`: the page gets only what this site serves itself, for a host that keeps the
	server off the web (render_full_page)."""
	if block_external:
		return render_full_page(html, width=width, height=height, max_height=height, block_external=True)
	# Newer Frappe versions ship a built-in headless-Chromium screenshot generator,
	# so we render previews in-process — no external service, and local assets
	# resolve. Older versions don't have this helper; fall back to the
	# preview_generator HTTP service there (which renders at its own fixed size).
	try:
		from frappe.utils.preview import capture_screenshot
	except ImportError:
		return render_via_service(html)

	return capture_screenshot("webp", html=html, width=width, height=height)


def render_full_page(
	html: str,
	width: int = 1280,
	height: int = 900,
	max_height: int = 8000,
	block_external: bool = False,
	inspect=None,
	color_scheme: str | None = None,
) -> bytes:
	"""Screenshot the whole document from a real-sized viewport, so vh units keep the
	size they have in a browser instead of stretching to the capture height. With
	`block_external` Chromium fails every request off this site's host (Frappe's
	interceptor) instead of fetching it from the server: fonts, images and styles
	from elsewhere are missing, as they are on a host whose pages load nothing from
	outside (frappe.page's own site). `inspect` is called with the rendered page once
	the screenshot is taken, under the same blocking."""
	try:
		from frappe.utils.chromium import CDPSocketClient, ChromiumManager, Page
		from frappe.utils.pdf import get_host_url
		from frappe.utils.preview import safe_execute
	except ImportError:
		if block_external:
			# the other renderers fetch what the page names, or send it to an outside service
			raise RuntimeError("No renderer here keeps a page off the web") from None
		return render(html, width=width, height=max_height)

	generator, browser_id = ChromiumManager.acquire()
	session = page = None
	try:
		try:
			if not generator._devtools_url:
				generator._set_devtools_url()
			session = CDPSocketClient(generator._devtools_url)
			session.connect()
			context, error = session.send("Target.createBrowserContext", {"disposeOnDetach": True})
			if error:
				raise RuntimeError(f"Error creating browser context: {error}")
			page = Page(session, context["browserContextId"], "screenshot")
			page.block_external_requests = block_external
			page.is_print_designer = False
			emulate_media(page, color_scheme)
			page.set_device_metrics(width, height)
			page.set_tab_url(get_host_url())
			page.wait_for_navigate()
			page.set_content(
				site_only(html) if block_external else html,
				wait_for=["load", "DOMContentLoaded", "networkIdle"],
			)
			page.wait_for_set_content()
			image = capture_document(page, width, max_height)
			if inspect:
				inspect(page)
			return image
		finally:
			safe_execute(page and page.close)
			safe_execute(session and session.disconnect)
			generator.remove_browser(browser_id)
	except Exception:
		# same recovery as frappe.utils.preview.capture_screenshot: reset only a dead local Chrome
		proc = generator._chromium_process
		if proc is not None and proc.poll() is not None:
			generator._close_browser()
		raise


def emulate_media(page, color_scheme: str | None = None) -> None:
	"""Screen media, and the visitor's light or dark preference when one is given: a page's own
	prefers-color-scheme media queries then match the theme its tokens render in."""
	if not color_scheme:
		page.set_media_emulation("screen")
		return
	feature = {"name": "prefers-color-scheme", "value": color_scheme}
	page.send("Emulation.setEmulatedMedia", {"media": "screen", "features": [feature]})


def site_only(html: str) -> str:
	"""`html` with SITE_ONLY_POLICY ahead of everything it loads. Placed after the doctype,
	which must come first (anything before it puts the page in quirks mode), and before
	<html>, which the parser then folds into the head it opened for the policy."""
	start = LEADING_DOCTYPE.match(html).end()
	return html[:start] + SITE_ONLY_POLICY + html[start:]


def evaluate(page, function: str):
	"""What a JS function returns when run in the rendered page."""
	result, error = page.send("Runtime.evaluate", {"expression": f"({function})()", "returnByValue": True})
	if error or (result or {}).get("exceptionDetails"):
		raise RuntimeError(f"Error evaluating in the page: {error or result['exceptionDetails']}")
	return result["result"].get("value")


def render_screens(documents: list[str], width: int = 1280, height: int = 800) -> list[bytes]:
	"""Screenshot the first screen of several HTML documents at once: each is its own
	top-level page in one browser context, so their loads overlap and the call waits
	about as long as one. Top-level matters: the request interceptor serves only a
	page's main frame, so a document in an iframe would stall on its fonts and images.
	Raises ImportError where Frappe has no in-process Chromium."""
	from frappe.utils.chromium import CDPSocketClient, ChromiumManager, Page
	from frappe.utils.pdf import get_host_url
	from frappe.utils.preview import safe_execute

	generator, browser_id = ChromiumManager.acquire()
	session, pages = None, []
	try:
		try:
			if not generator._devtools_url:
				generator._set_devtools_url()
			session = CDPSocketClient(generator._devtools_url)
			session.connect()
			context, error = session.send("Target.createBrowserContext", {"disposeOnDetach": True})
			if error:
				raise RuntimeError(f"Error creating browser context: {error}")
			for _ in documents:
				page = Page(session, context["browserContextId"], "screenshot")
				page.is_print_designer = False
				page.set_media_emulation("screen")
				page.set_device_metrics(width, height)
				page.set_tab_url(get_host_url())
				pages.append(page)
			for page in pages:
				page.wait_for_navigate()
			for page, document in zip(pages, documents, strict=True):
				page.set_content(document, wait_for=["load", "DOMContentLoaded", "networkIdle"])
			for page in pages:
				page.wait_for_set_content()
			return [page.capture_screenshot(image_format="webp", quality=82) for page in pages]
		finally:
			for page in pages:
				safe_execute(page.close)
			safe_execute(session and session.disconnect)
			generator.remove_browser(browser_id)
	except Exception:
		# same recovery as frappe.utils.preview.capture_screenshot: reset only a dead local Chrome
		proc = generator._chromium_process
		if proc is not None and proc.poll() is not None:
			generator._close_browser()
		raise


def capture_document(page, width: int, max_height: int) -> bytes:
	metrics, error = page.send("Page.getLayoutMetrics")
	if error:
		raise RuntimeError(f"Error measuring the page: {error}")
	content = metrics.get("cssContentSize") or metrics["contentSize"]
	clip = {"x": 0, "y": 0, "width": width, "height": min(max_height, content["height"]), "scale": 1}
	params = {"format": "webp", "quality": 80, "captureBeyondViewport": True, "clip": clip}
	result, error = page.send("Page.captureScreenshot", params)
	if error:
		raise RuntimeError(f"Error capturing screenshot: {error}")
	return base64.b64decode(result["data"])


def render_via_service(html: str) -> bytes:
	# Note: while working locally, "preview.frappe.cloud" can't reach the local
	# server for assets, so set `preview_generator_url` to a local/self-hosted
	# preview_generator (https://github.com/frappe/preview_generator).
	import requests

	url = (
		frappe.conf.preview_generator_url
		or "https://preview.frappe.cloud/api/method/preview_generator.api.generate_preview"
	)
	response = requests.post(url, json={"html": html_parser.escape(html), "format": "webp"})
	if response.status_code != 200:
		raise Exception(frappe.parse_json(response.json().get("exc"))[0])
	return response.content
