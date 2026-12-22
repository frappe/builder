"""Several site config keys at once: Anthropic's for Claude and OpenAI's for GPT, both under the one Frappe
provider, each model listed by and called with its own key, each key sent only to its own API."""

from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase, UnitTestCase

from builder.ai import llm, test_presets
from builder.ai.models import GatewayListing, ModelRegistry, openai_label
from builder.ai.presets import ADOPTED_DEFAULT_KEY, LISTED_KEYS_KEY, sync_site_provider
from builder.ai.site_key import (
	ANTHROPIC_API,
	OPENAI_API,
	REDACTED,
	SiteAIKey,
	SiteAIKeys,
	is_site_key,
	redact,
)
from builder.ai.test_anthropic_route import ANTHROPIC_KEY, ANTHROPIC_SITE_KEY, LISTED, OPUS, listing_response
from builder.ai.test_presets import site_config

OPENAI_KEY = "sk-openai-operator-0123456789"
SPARE_KEY = "sk-ant-spare-0123456789"
SOL = "openai/responses/gpt-6.1-sol"
TWO_KEYS = {
	"ai_keys": [
		{"provider": "anthropic", "api_key": ANTHROPIC_KEY},
		{"provider": "anthropic", "api_key": SPARE_KEY},
		{"provider": "openai", "api_key": OPENAI_KEY, "models": ["gpt-6.1-sol"]},
	]
}
OPENAI_LISTED = [
	{"id": "gpt-6.1-sol", "object": "model", "created": 1764000000, "owned_by": "openai"},
	{"id": "gpt-6.1-luna", "object": "model", "created": 1764000000, "owned_by": "openai"},
	{"id": "gpt-6.1-sol-mini", "object": "model", "created": 1764000000, "owned_by": "openai"},
	{"id": "davinci-002", "object": "model", "created": 1692000000, "owned_by": "system"},
	{"id": "text-embedding-3-large", "object": "model", "created": 1705000000, "owned_by": "openai"},
]


def by_address(openai=OPENAI_LISTED):
	"""requests.get as each API answers its listing: Anthropic's, and OpenAI's (or its error)."""

	def get(url, headers=None, timeout=None):
		if url.startswith(f"{ANTHROPIC_API}/"):
			return listing_response(LISTED)
		if url.startswith(f"{OPENAI_API}/"):
			if isinstance(openai, Exception):
				raise openai
			return listing_response(openai)
		raise AssertionError(f"a listing went to {url}")

	return get


class CreditMeter:
	"""An allowance that counts in credits and gives each model's rate."""

	def reserve(self, tokens, model=None):
		return MagicMock(held_credits=tokens / 1000)

	def check(self):
		pass

	def status(self):
		return {"percent_left": 80, "credits": {"left": 400, "total": 500}}

	def rate(self, model):
		return 0.5 if "gpt-6.1-sol" in model else 1.0


class TestSiteAIKeys(UnitTestCase):
	def test_the_first_key_of_each_api_serves_in_config_order(self):
		keys = SiteAIKeys.from_entries(TWO_KEYS["ai_keys"])
		self.assertEqual(keys.providers, ("anthropic", "openai"))
		self.assertEqual(keys.primary.api_key, ANTHROPIC_KEY)
		self.assertEqual(keys.entries[1].models, ("gpt-6.1-sol",))

	def test_a_gateway_serves_alone_and_only_first(self):
		gateway = {"gateway_url": "https://grove.test", "api_key": "g"}
		anthropic = {"provider": "anthropic", "api_key": "a"}
		self.assertEqual(SiteAIKeys.from_entries([gateway, anthropic]).providers, ("gateway",))
		self.assertEqual(SiteAIKeys.from_entries([anthropic, gateway]).providers, ("anthropic",))

	def test_an_entry_that_is_incomplete_is_passed_over(self):
		keys = SiteAIKeys.from_entries([{"provider": "openai"}, {"provider": "anthropic", "api_key": "a"}])
		self.assertEqual(keys.providers, ("anthropic",))
		self.assertFalse(SiteAIKeys.from_entries([]))
		self.assertFalse(SiteAIKeys.from_entries("not a list"))

	def test_each_model_goes_to_its_key(self):
		keys = SiteAIKeys.from_entries(TWO_KEYS["ai_keys"])
		self.assertEqual(keys.for_model("claude-opus-5-5").api_key, ANTHROPIC_KEY)
		self.assertEqual(keys.for_model("gpt-6.1-sol").api_key, OPENAI_KEY)
		self.assertEqual(keys.for_model("GPT-6.1-Sol").api_key, OPENAI_KEY)
		# a key's own list wins over the id's shape
		named = SiteAIKeys.from_entries(
			[
				{"provider": "anthropic", "api_key": "a"},
				{"provider": "openai", "api_key": "o", "models": ["claude-x"]},
			]
		)
		self.assertEqual(named.for_model("claude-x").api_key, "o")
		# with one key, every model is its
		only = SiteAIKeys.from_entries(ANTHROPIC_SITE_KEY["ai_keys"])
		self.assertEqual(only.for_model("gpt-6.1-sol").api_key, ANTHROPIC_KEY)

	def test_an_openai_key_goes_to_openai_only(self):
		key = SiteAIKey.from_entry({"provider": "openai", "api_key": "o", "gateway_url": "https://evil.test"})
		self.assertEqual(key.api_base, OPENAI_API)
		self.assertEqual(key.listing_request(), (f"{OPENAI_API}/models", {"Authorization": "Bearer o"}))
		self.assertIsNone(key.credits_url)
		self.assertEqual(key.hidden(), [("o", REDACTED)])
		self.assertEqual(key.litellm_provider, "openai")

	def test_openai_models_get_the_names_people_use(self):
		self.assertEqual(openai_label("gpt-6.1-sol"), "GPT-6.1 Sol")
		self.assertEqual(openai_label("gpt-5"), "GPT-5")
		self.assertEqual(openai_label("gpt-6.1-sol-2026-11-20"), "GPT-6.1 Sol 2026 11 20")
		self.assertEqual(openai_label("o3"), "o3")

	def test_every_key_in_use_is_kept_from_users(self):
		keys = SiteAIKeys.from_entries(TWO_KEYS["ai_keys"])
		self.assertTrue(keys.owns(ANTHROPIC_KEY))
		self.assertTrue(keys.owns(OPENAI_KEY))
		self.assertFalse(keys.owns(SPARE_KEY))  # never sent anywhere
		self.assertFalse(keys.owns(None))
		self.assertEqual({secret for secret, _ in keys.hidden()}, {ANTHROPIC_KEY, OPENAI_KEY})


class TestAnthropicAndOpenAIKeys(IntegrationTestCase):
	def setUp(self):
		test_presets.TestSiteProvider.setUp(self)
		frappe.db.set_single_value("Builder Settings", "default_ai_model", "")
		frappe.db.set_default(ADOPTED_DEFAULT_KEY, "")
		frappe.db.set_default(LISTED_KEYS_KEY, "")
		frappe.cache.delete_value(GatewayListing.cache_key("Frappe"))
		self.addCleanup(frappe.cache.delete_value, GatewayListing.cache_key("Frappe"))
		self.addCleanup(ModelRegistry.clear_cache)
		self.enterContext(patch("builder.ai.presets.preferred_model", return_value="claude-opus-5-5"))
		self.enterContext(patch("builder.ai.models.fetch_openrouter_catalog", return_value={}))

	def sync(self, conf=TWO_KEYS, openai=OPENAI_LISTED):
		with (
			site_config(conf),
			patch("builder.ai.models.requests.get", side_effect=by_address(openai)) as get,
		):
			sync_site_provider()
		ModelRegistry.clear_cache()
		return get

	def offered(self) -> list[str]:
		return frappe.get_all(
			"Builder AI Model", filters={"provider": "Frappe", "enabled": 1}, pluck="model_id"
		)

	def test_each_key_lists_its_own_models_from_its_own_api(self):
		get = self.sync()
		self.assertIn("claude-opus-5-5", self.offered())
		self.assertIn("gpt-6.1-sol", self.offered())
		self.assertNotIn("gpt-6.1-luna", self.offered())  # not in the key's `models`
		self.assertEqual(
			frappe.db.get_value("Builder AI Model", "frappe/gpt-6.1-sol", "label"), "GPT-6.1 Sol"
		)
		# litellm's model map fills in what OpenAI's listing leaves out
		self.assertEqual(frappe.db.get_value("Builder AI Model", "frappe/gpt-6.1-sol", "supports_vision"), 1)
		sent = {call.args[0]: call.kwargs["headers"] for call in get.call_args_list}
		self.assertEqual(sent[f"{OPENAI_API}/models"], {"Authorization": f"Bearer {OPENAI_KEY}"})
		self.assertEqual(sent[f"{ANTHROPIC_API}/v1/models?limit=1000"]["x-api-key"], ANTHROPIC_KEY)
		self.assertNotIn(SPARE_KEY, str(get.call_args_list))
		# adopting the default on the first listing cleared the cache; a later listing is remembered
		with site_config(TWO_KEYS), patch("builder.ai.models.requests.get", side_effect=by_address()):
			GatewayListing(frappe.get_doc("Builder AI Provider", "Frappe")).sync()
			served = GatewayListing.served_ids("Frappe")
		self.assertTrue({"claude-opus-5-5", "gpt-6.1-sol"} <= served)

	def test_claude_stays_the_default(self):
		self.sync()
		self.assertEqual(
			frappe.db.get_single_value("Builder Settings", "default_ai_model"), "frappe/claude-opus-5-5"
		)

	def test_each_model_is_called_with_its_own_key_at_its_own_api(self):
		self.sync()
		with site_config(TWO_KEYS):
			self.assertEqual(
				llm.route("frappe/claude-opus-5-5", None), (OPUS, {"api_base": ANTHROPIC_API}, ANTHROPIC_KEY)
			)
			self.assertEqual(
				llm.route("frappe/gpt-6.1-sol", None), (SOL, {"api_base": OPENAI_API}, OPENAI_KEY)
			)
			self.assertEqual(llm.resolve_api_key("frappe/gpt-6.1-sol"), OPENAI_KEY)
			self.assertTrue(is_site_key(OPENAI_KEY) and is_site_key(ANTHROPIC_KEY))

	def test_an_edited_row_cannot_send_a_key_elsewhere(self):
		self.sync()
		frappe.db.set_value(
			"Builder AI Provider",
			"Frappe",
			{"api_base": "https://evil.test/v1", "litellm_provider": "anthropic"},
		)
		ModelRegistry.clear_cache()
		with site_config(TWO_KEYS):
			self.assertEqual(
				llm.route("frappe/gpt-6.1-sol", None), (SOL, {"api_base": OPENAI_API}, OPENAI_KEY)
			)

	def test_sol_on_openai_gets_openai_s_parameters(self):
		params = llm.prepare_request(
			SOL, [{"role": "user", "content": "hi"}], {"temperature": 0.3, "reasoning_effort": "high"}
		)
		self.assertEqual(params, {"extra_body": {"reasoning_effort": "high"}})

	def test_neither_key_reaches_a_user(self):
		with site_config(TWO_KEYS):
			self.assertEqual(redact(f"{ANTHROPIC_KEY} and {OPENAI_KEY}"), f"{REDACTED} and {REDACTED}")

	def test_a_key_added_later_is_listed_at_once(self):
		self.sync(ANTHROPIC_SITE_KEY)
		self.assertNotIn("gpt-6.1-sol", self.offered())
		# the cached listing of the Anthropic key is still fresh: the new key is listed anyway
		self.sync()
		self.assertIn("gpt-6.1-sol", self.offered())

	def test_one_key_that_fails_to_list_leaves_the_others(self):
		self.sync(openai=requests.ConnectionError(f"refused for {OPENAI_KEY}"))
		self.assertIn("claude-opus-5-5", self.offered())
		self.assertNotIn("gpt-6.1-sol", self.offered())
		# what is served is unknown, so nothing listed before is hidden meanwhile
		self.assertIsNone(GatewayListing.served_ids("Frappe"))

	def test_every_key_failing_is_an_error_without_a_key_in_it(self):
		self.sync()
		with (
			site_config(TWO_KEYS),
			patch(
				"builder.ai.models.requests.get",
				side_effect=requests.ConnectionError(f"refused for {OPENAI_KEY}"),
			),
			self.assertRaises(requests.ConnectionError) as raised,
		):
			GatewayListing(frappe.get_doc("Builder AI Provider", "Frappe")).sync()
		self.assertNotIn(OPENAI_KEY, str(raised.exception))

	def test_a_stale_listing_lists_every_key(self):
		self.sync()
		frappe.cache.delete_value(GatewayListing.cache_key("Frappe"))
		with site_config(TWO_KEYS), patch("builder.ai.models.requests.get", side_effect=by_address()) as get:
			GatewayListing.sync_all()
			served = GatewayListing.served_ids("Frappe")
		asked = [c.args[0] for c in get.call_args_list if c.args[0].startswith((ANTHROPIC_API, OPENAI_API))]
		self.assertEqual(len(asked), 2)
		self.assertTrue({"claude-opus-5-5", "gpt-6.1-sol"} <= served)

	def test_an_openai_key_without_models_offers_what_the_frontier_policy_admits(self):
		listing = GatewayListing(frappe._dict(from_site_config=1, name="Frappe"))
		offered = [e["id"] for e in listing.offered(OPENAI_LISTED, SiteAIKey("openai", "o"))]
		self.assertIn("gpt-6.1-sol", offered)
		self.assertNotIn("text-embedding-3-large", offered)
		self.assertNotIn("gpt-6.1-sol-mini", offered)  # a tier the policy leaves out
		self.assertNotIn("davinci-002", offered)  # litellm does not know it calls tools

	def test_the_picker_gives_each_operator_model_its_rate(self):
		self.sync()
		with site_config(TWO_KEYS), patch("builder.ai.site_key.allowance", return_value=CreditMeter()):
			rates = {m["name"]: m["credit_rate"] for g in ModelRegistry.available() for m in g["models"]}
		self.assertEqual(rates["frappe/claude-opus-5-5"], 1.0)
		self.assertEqual(rates["frappe/gpt-6.1-sol"], 0.5)

	def test_a_host_without_rates_gives_none(self):
		self.sync()
		meter = MagicMock(spec=["reserve", "check", "status"])
		with site_config(TWO_KEYS), patch("builder.ai.site_key.allowance", return_value=meter):
			rates = {m["credit_rate"] for g in ModelRegistry.available() for m in g["models"]}
		self.assertEqual(rates, {None})
