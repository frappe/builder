"""The MCP revisions this server speaks, and its JSON-RPC envelopes. They follow Frappe's own MCP endpoint
(frappe.mcp, Frappe 17), which Builder can't import on the Frappe 15 and 16 it also runs on."""

import base64
import binascii
from typing import Any

# The newest revision is stateless: server/discover replaces initialize, and every request carries its revision,
# method and tool name in headers and its client's details in _meta. The 2025 revisions are answered alike.
LATEST_VERSION = "2026-07-28"
OLDER_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS = (LATEST_VERSION, *OLDER_VERSIONS)
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT = "io.modelcontextprotocol/clientInfo"
META_SERVER = "io.modelcontextprotocol/serverInfo"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
HEADER_MISMATCH = -32020
UNSUPPORTED_VERSION = -32022


class McpError(Exception):
	"""An error in the protocol, rather than a tool that failed (which is a result the model reads)."""

	def __init__(self, code: int, message: str, status: int = 400, data: dict | None = None):
		super().__init__(message)
		self.code = code
		self.http_status_code = status
		self.data = data


def result_envelope(request_id, result: dict, version: str, server_info: dict) -> dict[str, Any]:
	if version == LATEST_VERSION:
		result = {
			**result,
			"resultType": "complete",
			"_meta": {**result.get("_meta", {}), META_SERVER: server_info},
		}
	else:
		result = {key: value for key, value in result.items() if key not in ("ttlMs", "cacheScope")}
	return {"jsonrpc": "2.0", "id": request_id, "result": result}


def error_envelope(request_id, error: McpError, version: str) -> dict[str, Any]:
	envelope = {"jsonrpc": "2.0", "error": {"code": error.code, "message": str(error)}}
	if request_id is not None or version != LATEST_VERSION:
		envelope["id"] = request_id
	if error.data is not None:
		envelope["error"]["data"] = error.data
	return envelope


def request_version(headers, params: dict) -> str:
	"""The revision a request speaks: its MCP-Protocol-Version header, which older clients leave out."""
	version = headers.get("MCP-Protocol-Version")
	if not version:
		meta = params.get("_meta")
		if isinstance(meta, dict) and meta.get(META_VERSION) == LATEST_VERSION:
			raise McpError(HEADER_MISMATCH, "MCP-Protocol-Version header is required")
		return OLDER_VERSIONS[0]
	if version not in SUPPORTED_VERSIONS:
		raise McpError(
			UNSUPPORTED_VERSION,
			"Unsupported MCP protocol version",
			data={"supported": list(SUPPORTED_VERSIONS), "requested": version},
		)
	return version


def check_latest(headers, payload: dict, params: dict) -> None:
	"""What the newest revision requires of each request: headers that agree with its body, and its client's
	capabilities in _meta."""
	meta = params.get("_meta")
	if not isinstance(meta, dict) or headers.get("MCP-Protocol-Version") != meta.get(META_VERSION):
		raise McpError(HEADER_MISMATCH, "Protocol version header must match request metadata")
	if headers.get("Mcp-Method") != payload["method"]:
		raise McpError(HEADER_MISMATCH, "Mcp-Method header must match method")
	if payload["method"] == "tools/call" and decode_name(headers.get("Mcp-Name")) != params.get("name"):
		raise McpError(HEADER_MISMATCH, "Mcp-Name header must match the tool name")
	if not isinstance(meta.get(META_CAPABILITIES), dict):
		raise McpError(INVALID_PARAMS, "Client capabilities must be provided as an object")


def decode_name(value: str | None) -> str | None:
	"""A tool name from the Mcp-Name header, where a name that isn't plain ASCII comes base64-encoded."""
	if value is None:
		return None
	if not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value):
		raise McpError(HEADER_MISMATCH, "Mcp-Name header contains invalid characters")
	if value.startswith("=?base64?") and value.endswith("?="):
		try:
			return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
		except (binascii.Error, UnicodeDecodeError):
			raise McpError(HEADER_MISMATCH, "Mcp-Name header is not valid base64") from None
	return value
