from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from builder.ai.models import GatewayListing, ModelRegistry

PROVIDER = "Test Gateway"


def listing(*ids):
	response = MagicMock()
	response.json.return_value = {"data": [{"id": i} for i in ids]}
	return response


class TestGatewayListing(IntegrationTestCase):
	def setUp(self):
		self.provider = frappe.get_doc(
			{
				"doctype": "Builder AI Provider",
				"provider_name": PROVIDER,
				"api_base": "https://gw.test/v1",
				"api_key": "gw-key",
				"enabled": 1,
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.delete("Builder AI Model", {"provider": PROVIDER})
		frappe.delete_doc("Builder AI Provider", PROVIDER, force=True, ignore_permissions=True)
		frappe.cache.delete_value(GatewayListing.cache_key(PROVIDER))
		ModelRegistry.clear_cache()

	def sync(self, *ids):
		with patch("builder.ai.models.requests.get", return_value=listing(*ids)) as get:
			result = GatewayListing(self.provider).sync()
		return result, get

	def served_names(self):
		with patch("builder.ai.models.fetch_openrouter_catalog", return_value={}):
			return {m["name"] for group in ModelRegistry.available() for m in group["models"]}

	def test_adds_a_row_per_listed_chat_model(self):
		result, _ = self.sync("vendor/chat-a", "vendor/text-embedding-3")
		self.assertEqual(result["added"], ["vendor/chat-a"])
		self.assertEqual(result["skipped"], ["vendor/text-embedding-3"])
		self.assertEqual(
			frappe.db.get_value("Builder AI Model", "test-gateway/vendor/chat-a", "label"), "chat-a"
		)

	def test_leaves_a_switched_off_model_off(self):
		self.sync("vendor/chat-a")
		frappe.db.set_value("Builder AI Model", "test-gateway/vendor/chat-a", "enabled", 0)
		result, _ = self.sync("vendor/chat-a")
		self.assertEqual(result["added"], [])
		self.assertEqual(frappe.db.get_value("Builder AI Model", "test-gateway/vendor/chat-a", "enabled"), 0)

	def test_hides_a_model_the_gateway_stopped_listing(self):
		self.sync("vendor/chat-a", "vendor/chat-b")
		self.sync("vendor/chat-a")
		self.assertIn("test-gateway/vendor/chat-a", self.served_names())
		self.assertNotIn("test-gateway/vendor/chat-b", self.served_names())

	def test_an_unreachable_gateway_hides_nothing(self):
		self.sync("vendor/chat-a")
		with patch("builder.ai.models.requests.get", side_effect=ConnectionError("down")):
			with self.assertRaises(ConnectionError):
				GatewayListing(self.provider).sync()
		self.assertIn("test-gateway/vendor/chat-a", self.served_names())

	def test_asks_an_openai_gateway_with_a_bearer_key(self):
		_, get = self.sync()
		self.assertEqual(get.call_args.args[0], "https://gw.test/v1/models")
		self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bearer gw-key"})

	def test_asks_an_anthropic_gateway_its_own_way(self):
		self.provider.db_set({"api_base": "https://gw.test/anthropic", "litellm_provider": "anthropic"})
		_, get = self.sync()
		self.assertEqual(get.call_args.args[0], "https://gw.test/anthropic/v1/models")
		self.assertEqual(get.call_args.kwargs["headers"]["x-api-key"], "gw-key")

	def test_one_dead_gateway_does_not_hold_up_the_others(self):
		other = frappe.get_doc(
			{
				"doctype": "Builder AI Provider",
				"provider_name": "Dead Gateway",
				"api_base": "https://dead.test/v1",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(
			frappe.delete_doc, "Builder AI Provider", other.name, force=True, ignore_permissions=True
		)

		def respond(url, **kwargs):
			if "dead.test" in url:
				raise ConnectionError("down")
			return listing("vendor/chat-a")

		with patch("builder.ai.models.requests.get", side_effect=respond):
			GatewayListing.sync_all(force=True)
		self.assertTrue(frappe.db.exists("Builder AI Model", "test-gateway/vendor/chat-a"))
		self.assertIsNone(GatewayListing.served_ids("Dead Gateway"))

	def test_credits_never_send_the_shared_key_to_a_gateway(self):
		keyless = frappe.get_doc(
			{
				"doctype": "Builder AI Provider",
				"provider_name": "Keyless Gateway",
				"api_base": "https://free.test/v1",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(
			frappe.delete_doc, "Builder AI Provider", keyless.name, force=True, ignore_permissions=True
		)
		settings = MagicMock()
		settings.get_password.return_value = "shared-key"
		reply = MagicMock()
		reply.json.return_value = {"balance": 5.5, "spent": 1}
		with (
			patch("builder.ai.models.frappe.get_single", return_value=settings),
			patch("builder.ai.models.requests.get", return_value=reply) as get,
		):
			credits = GatewayListing(keyless).credits()
		self.assertEqual(credits, {"balance": 5.5, "spent": 1})
		self.assertEqual(get.call_args.args[0], "https://free.test/v1/credits")
		# The Builder Settings key is an OpenRouter key; this api_base gets no key at all.
		self.assertEqual(get.call_args.kwargs["headers"], {})

	def test_credits_drop_a_spend_that_is_not_a_number(self):
		reply = MagicMock()
		reply.json.return_value = {"balance": 2, "spent": "n/a"}
		with patch("builder.ai.models.requests.get", return_value=reply):
			self.assertEqual(GatewayListing(self.provider).credits(), {"balance": 2, "spent": None})

	def test_the_settings_default_is_marked_and_used(self):
		self.sync("model-a", "model-b")
		default = f"{self.provider.route_prefix}/model-b"
		frappe.db.set_single_value("Builder Settings", "default_ai_model", default)
		with patch("builder.ai.models.fetch_openrouter_catalog", return_value={}):
			marked = [
				m["name"] for group in ModelRegistry.available() for m in group["models"] if m["default"]
			]
			self.assertEqual(marked, [default])
			self.assertEqual(ModelRegistry.get_default("openrouter"), default)

	def test_a_default_that_is_not_available_falls_back_to_the_first_model(self):
		self.sync("model-a")
		frappe.db.set_single_value("Builder Settings", "default_ai_model", "frappe/openai/not-served")
		with patch("builder.ai.models.fetch_openrouter_catalog", return_value={}):
			self.assertEqual(ModelRegistry.get_default("openrouter"), ModelRegistry.catalog()[0]["name"])

	def test_deleting_a_provider_takes_its_models_along(self):
		from builder.ai.api import delete_ai_provider

		self.sync("vendor/chat-a", "vendor/chat-b")
		delete_ai_provider(PROVIDER)
		self.assertFalse(frappe.db.exists("Builder AI Provider", PROVIDER))
		self.assertFalse(frappe.db.count("Builder AI Model", {"provider": PROVIDER}))

	def test_the_picker_never_waits_on_a_gateway(self):
		from builder.ai.api import get_ai_models

		with (
			patch("builder.ai.models.requests.get", side_effect=AssertionError("fetched inline")),
			patch("builder.ai.models.frappe.enqueue") as enqueue,
			patch("builder.ai.models.fetch_openrouter_catalog", return_value={}),
		):
			get_ai_models()
		# discovery queues its own job beside this one
		queued = [call.kwargs.get("job_id") for call in enqueue.call_args_list]
		self.assertIn("builder_ai_gateway_sync", queued)
