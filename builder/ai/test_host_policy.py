from unittest.mock import patch

from frappe.tests import UnitTestCase

from builder.ai import host_policy


def hooks(**found):
	return patch.object(host_policy, "host_hook", side_effect=lambda name: found.get(name))


class TestHostPolicy(UnitTestCase):
	def test_without_a_host_nothing_changes(self):
		with hooks():
			host_policy.check_prompt("anything")
			self.assertEqual(host_policy.with_rules("SYSTEM"), "SYSTEM")

	def test_a_refusal_stops_the_message(self):
		with hooks(builder_ai_prompt_policy=lambda prompt: "Not here." if "bad" in prompt else None):
			host_policy.check_prompt("a good page")
			with self.assertRaises(host_policy.PolicyRefusal):
				host_policy.check_prompt("a bad page")

	def test_an_empty_message_is_not_checked(self):
		with hooks(builder_ai_prompt_policy=lambda prompt: self.fail("checked")):
			host_policy.check_prompt("  ")

	def test_rules_end_the_system_prompt(self):
		with hooks(builder_ai_policy_rules=lambda: "# Rules\nNo."):
			self.assertEqual(host_policy.with_rules("SYSTEM"), "SYSTEM\n\n# Rules\nNo.")
		with hooks(builder_ai_policy_rules=lambda: None):
			self.assertEqual(host_policy.with_rules("SYSTEM"), "SYSTEM")
