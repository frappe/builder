"""Builder's MCP endpoint (builder.mcp.server, protocol): who gets in, the revisions it speaks, and replies a client can
read."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from builder.mcp import protocol, server
from builder.mcp.hosts import LocalHost
from builder.mcp.protocol import LATEST_VERSION, McpError

LATEST_META = {protocol.META_VERSION: LATEST_VERSION, protocol.META_CAPABILITIES: {}}


@contextmanager
def request(body=None, http_method="POST", headers=None, auth="Bearer t"):
	headers = {**({"Authorization": auth} if auth else {}), **(headers or {})}
	builder = EnvironBuilder(
		path="/api/method/builder.api.mcp", method=http_method, json=body, headers=headers
	)
	with patch.object(frappe.local, "request", Request(builder.get_environ()), create=True):
		yield frappe.local.request


def rpc(method: str, params=None, rid=1, **kwargs):
	body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
	if rid is not None:
		body["id"] = rid
	with request(body, **kwargs) as req:
		response = server.handle(req, LocalHost())
	return response.status_code, (json.loads(response.data) if response.data else None), response


class TestEndpoint(IntegrationTestCase):
	def test_a_guest_or_a_browser_session_is_asked_to_sign_in(self):
		frappe.set_user("Guest")
		try:
			status, _, response = rpc("tools/list")
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(status, 401)
		self.assertTrue(response.headers["WWW-Authenticate"].startswith("Bearer"))
		status = rpc("tools/list", auth=None)[0]
		self.assertEqual(status, 401)

	def test_an_account_that_cannot_edit_pages_is_refused(self):
		with patch("frappe.has_permission", return_value=False):
			status, body, _ = rpc("tools/list")
		self.assertEqual(status, 403)
		self.assertIn("can't edit", body["error"]["message"])

	def test_only_post(self):
		status, _, response = rpc("tools/list", http_method="GET")
		self.assertEqual((status, response.headers["Allow"]), (405, "POST"))

	def test_initialize_offers_the_clients_revision_and_instructions(self):
		status, body, _ = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
		result = body["result"]
		self.assertEqual((status, result["protocolVersion"]), (200, "2025-06-18"))
		self.assertIn("read_guide('markup')", result["instructions"])
		self.assertEqual(result["serverInfo"]["name"], frappe.local.site)
		_, body, _ = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
		self.assertEqual(body["result"]["protocolVersion"], protocol.OLDER_VERSIONS[0])

	def test_a_notification_gets_no_reply(self):
		status, body, _ = rpc("notifications/initialized", rid=None)
		self.assertEqual((status, body), (202, None))

	def test_tools(self):
		_, body, _ = rpc("tools/list")
		self.assertIn("read_page", [tool["name"] for tool in body["result"]["tools"]])
		self.assertNotIn("ttlMs", body["result"])
		_, body, _ = rpc("tools/call", {"name": "read_page", "arguments": {"page": "no-such-page-here"}})
		self.assertTrue(body["result"]["isError"])
		self.assertIn("query_records", body["result"]["content"][0]["text"])
		_, body, _ = rpc("tools/call", {"name": "drop_tables", "arguments": {}})
		self.assertEqual(body["error"]["code"], protocol.METHOD_NOT_FOUND)

	def test_too_many_calls_slow_the_agent_down(self):
		with patch.object(server, "CALLS_PER_MINUTE", 0):
			_, body, _ = rpc("tools/call", {"name": "read_guide", "arguments": {"name": "markup"}})
		self.assertEqual(body["result"]["content"][0]["text"], server.SLOW_DOWN)

	def test_the_newest_revision(self):
		headers = {"MCP-Protocol-Version": LATEST_VERSION, "Mcp-Method": "server/discover"}
		_, body, _ = rpc("server/discover", {"_meta": LATEST_META}, headers=headers)
		self.assertEqual(body["result"]["resultType"], "complete")
		self.assertIn(LATEST_VERSION, body["result"]["supportedVersions"])
		headers["Mcp-Method"] = "tools/list"
		_, body, _ = rpc("server/discover", {"_meta": LATEST_META}, headers=headers)
		self.assertEqual(body["error"]["code"], protocol.HEADER_MISMATCH)

	def test_a_page_elsewhere_cant_call_in(self):
		status, _, _ = rpc("tools/list", headers={"Origin": "https://evil.example"})
		self.assertEqual(status, 403)


class TestProtocol(IntegrationTestCase):
	def test_request_version(self):
		self.assertEqual(protocol.request_version({}, {}), protocol.OLDER_VERSIONS[0])
		self.assertEqual(protocol.request_version({"MCP-Protocol-Version": "2025-03-26"}, {}), "2025-03-26")
		with self.assertRaises(McpError) as caught:
			protocol.request_version({}, {"_meta": LATEST_META})
		self.assertEqual(caught.exception.code, protocol.HEADER_MISMATCH)
		with self.assertRaises(McpError) as caught:
			protocol.request_version({"MCP-Protocol-Version": "1999-01-01"}, {})
		self.assertEqual(caught.exception.code, protocol.UNSUPPORTED_VERSION)

	def test_tool_names_may_come_base64_encoded(self):
		self.assertEqual(protocol.decode_name("=?base64?cmVhZF9wYWdl?="), "read_page")
		with self.assertRaises(McpError):
			protocol.decode_name("=?base64?!!?=")

	def test_envelopes(self):
		info = {"name": "x"}
		latest = protocol.result_envelope(1, {"ttlMs": 5}, LATEST_VERSION, info)["result"]
		self.assertEqual((latest["resultType"], latest["_meta"][protocol.META_SERVER]), ("complete", info))
		self.assertEqual(protocol.result_envelope(1, {"ttlMs": 5}, "2025-11-25", info)["result"], {})
		error = McpError(protocol.INVALID_REQUEST, "no")
		self.assertNotIn("id", protocol.error_envelope(None, error, LATEST_VERSION))
		self.assertIsNone(protocol.error_envelope(None, error, "2025-11-25")["id"])

	def test_tool_results(self):
		self.assertEqual(
			server.tool_result({"error": "no"}),
			{"content": [{"type": "text", "text": "no"}], "isError": True},
		)
		image = {"mimeType": "image/webp", "data": "AAAA"}
		content = server.tool_result({"text": "ok", "images": [image]})["content"]
		self.assertEqual(content[1], {"type": "image", **image})
