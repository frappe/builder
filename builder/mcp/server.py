"""Builder's MCP endpoint: streamable HTTP, one JSON reply per POST, no sessions. handle(request, host) answers one
request. Builder serves it for the site itself at /api/method/builder.api.mcp; a hosting app may mount it at its own
address with its own host (builder.mcp.hosts), as frappe.page does at frappe.page/mcp.

Who gets in is whoever Frappe signed in from the request's Authorization header: an OAuth bearer token (Frappe's
OAuth provider, whose discovery a 401 points to) or an API key. A browser session never does, so a page open in the
user's browser can't call the tools as them."""

import json
import time

import frappe
from frappe.utils.response import json_handler
from werkzeug.wrappers import Response

from builder.mcp import protocol
from builder.mcp.protocol import INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, McpError

LISTING_TTL_MS = 3600000
# what one user may run here: tool calls a minute, and screenshots (a headless browser each) per ten minutes
CALLS_PER_MINUTE = 60
PREVIEWS_PER_TEN_MINUTES = 20
SLOW_DOWN = "Too many requests. Wait a minute, then carry on."


def handle(request, host) -> Response:
	return Exchange(request, host).respond()


class Exchange:
	"""One POST to the endpoint and its JSON-RPC reply."""

	def __init__(self, request, host):
		self.request = request
		self.host = host
		self.id = None
		self.version = protocol.OLDER_VERSIONS[0]
		self.method = None

	def respond(self) -> Response:
		try:
			return self.answer()
		except McpError as error:
			return self.error(error)
		except Exception:
			frappe.log_error("MCP request failed", "builder.mcp")
			if self.method == "tools/call":
				return self.reply(tool_result({"error": "Something went wrong on the server. Try again."}))
			return self.error(McpError(INTERNAL_ERROR, "Internal error", status=500))

	def answer(self) -> Response:
		if self.request.method != "POST":
			raise McpError(INVALID_REQUEST, "Only POST is supported", status=405)
		check_origin(self.request)
		self.authenticate()
		payload = parse_body(self.request)
		self.id = payload.get("id")
		params = payload.get("params", {})
		self.version = protocol.request_version(self.request.headers, params)
		if self.version == protocol.LATEST_VERSION:
			protocol.check_latest(self.request.headers, payload, params)
		if "id" not in payload:
			# a notification gets no reply
			return Response(status=202)
		self.method = payload["method"]
		return self.reply(self.dispatch(self.method, params))

	def authenticate(self) -> None:
		if not frappe.get_request_header("Authorization") or frappe.session.user == "Guest":
			raise McpError(INVALID_REQUEST, "Sign in to use this connector", status=401)
		self.host.check_access()

	def dispatch(self, method: str, params: dict) -> dict:
		latest = self.version == protocol.LATEST_VERSION
		if method == "initialize" and not latest:
			return self.initialize(params)
		if method == "server/discover" and latest:
			return {
				"supportedVersions": list(protocol.SUPPORTED_VERSIONS),
				"capabilities": {"tools": {}},
				**self.server_configuration(),
				"ttlMs": LISTING_TTL_MS,
				"cacheScope": "private",
			}
		if method == "ping":
			return {}
		if method == "tools/list":
			return {"tools": self.host.definitions(), "ttlMs": LISTING_TTL_MS, "cacheScope": "private"}
		if method == "tools/call":
			return self.call(params)
		raise McpError(METHOD_NOT_FOUND, f"Unknown MCP method: {method}", status=404)

	def initialize(self, params: dict) -> dict:
		requested = params.get("protocolVersion")
		if not isinstance(requested, str) or not isinstance(params.get("capabilities"), dict):
			raise McpError(INVALID_PARAMS, "initialize requires protocolVersion and capabilities")
		return {
			"protocolVersion": requested
			if requested in protocol.OLDER_VERSIONS
			else protocol.OLDER_VERSIONS[0],
			"capabilities": {"tools": {"listChanged": False}},
			**self.server_configuration(),
		}

	def call(self, params: dict) -> dict:
		name, arguments = params.get("name"), params.get("arguments") or {}
		if not isinstance(name, str) or not isinstance(arguments, dict):
			raise McpError(INVALID_PARAMS, "A tool call needs a name and an arguments object")
		if name not in {tool["name"] for tool in self.host.definitions()}:
			raise McpError(METHOD_NOT_FOUND, f"Unknown tool: {name}", status=404)
		if not within_limit("calls", CALLS_PER_MINUTE, 60) or (
			name == "preview_page" and not within_limit("previews", PREVIEWS_PER_TEN_MINUTES, 600)
		):
			return tool_result({"error": SLOW_DOWN})
		return tool_result(self.host.run(name, arguments))

	def server_info(self) -> dict:
		from builder import __version__

		return {"name": self.host.name, "title": "Frappe Builder", "version": __version__}

	def server_configuration(self) -> dict:
		return {"serverInfo": self.server_info(), "instructions": self.host.instructions()}

	def reply(self, result: dict) -> Response:
		return json_response(protocol.result_envelope(self.id, result, self.version, self.server_info()))

	def error(self, error: McpError) -> Response:
		response = json_response(
			protocol.error_envelope(self.id, error, self.version), error.http_status_code
		)
		if error.http_status_code == 405:
			response.headers["Allow"] = "POST"
		if error.http_status_code == 401:
			response.headers["WWW-Authenticate"] = challenge()
		return response


def tool_result(outcome: dict) -> dict:
	if "error" in outcome:
		return {"content": [{"type": "text", "text": outcome["error"]}], "isError": True}
	images = [{"type": "image", **image} for image in outcome.get("images") or []]
	return {"content": [{"type": "text", "text": outcome["text"]}, *images], "isError": False}


def within_limit(kind: str, limit: int, seconds: int) -> bool:
	"""Count one more `kind` for the signed-in user in this window; False once past `limit`."""
	window = int(time.time() // seconds)
	key = frappe.cache.make_key(f"builder_mcp_rate:{kind}:{frappe.session.user}:{window}")
	count = frappe.cache.incrby(key, 1)
	if count == 1:
		frappe.cache.expire(key, seconds)
	return count <= limit


def challenge() -> str:
	"""WWW-Authenticate for a request that isn't signed in. Where the site publishes its OAuth protected-resource
	metadata (Frappe 16 and later, OAuth Settings), it points there, and an MCP client signs in through it."""
	try:
		from frappe.integrations.oauth2 import get_resource_url, is_oauth_metadata_enabled
	except ImportError:
		return "Bearer"
	if not is_oauth_metadata_enabled("resource"):
		return "Bearer"
	return f'Bearer resource_metadata="{get_resource_url()}/.well-known/oauth-protected-resource"'


def check_origin(request) -> None:
	"""A browser's cross-site request is refused unless the site allows its origin (allow_cors), which stops a page
	elsewhere from reaching a server on the user's own network (DNS rebinding)."""
	origin = request.headers.get("Origin")
	if not origin or origin == request.host_url.rstrip("/"):
		return
	allowed = frappe.conf.get("allow_cors") or []
	if allowed == "*" or origin in (allowed if isinstance(allowed, list) else [allowed]):
		return
	raise McpError(INVALID_REQUEST, "Request origin is not allowed", status=403)


def parse_body(request) -> dict:
	if not request.is_json:
		raise McpError(INVALID_REQUEST, "Content-Type must be application/json", status=415)
	try:
		payload = json.loads(request.get_data())
	except (ValueError, UnicodeDecodeError):
		raise McpError(protocol.PARSE_ERROR, "Body is not valid JSON") from None
	if (
		not isinstance(payload, dict)
		or payload.get("jsonrpc") != "2.0"
		or not isinstance(payload.get("method"), str)
		or not isinstance(payload.get("params", {}), dict)
		or "result" in payload
		or "error" in payload
	):
		raise McpError(INVALID_REQUEST, "Body must be one JSON-RPC request or notification")
	if "id" in payload and type(payload["id"]) not in (str, int):
		raise McpError(INVALID_REQUEST, "Request id must be a string or integer")
	return payload


def json_response(body: dict, status: int = 200) -> Response:
	return Response(json.dumps(body, default=json_handler), status=status, mimetype="application/json")
