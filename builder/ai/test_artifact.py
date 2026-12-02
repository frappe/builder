from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from builder.ai.agent.artifact import (
	brief_image_parts,
	generation_history,
	image_url_resolves,
	may_reach_web,
	reference_geometry,
)
from builder.ai.models import ModelRegistry
from builder.ai.session import AISession
from builder.ai.test_agent_jobs import keep

PUBLIC = "https://cdn.example.com/hero.png"
PRIVATE = "https://internal.example.com/hero.png"


class Response:
	def __init__(self, status_code=200):
		self.status_code = status_code
		self.ok = status_code < 400

	def close(self):
		pass


def responding(status_code=200):
	return patch(
		"builder.ai.agent.artifact.public_session",
		**{"return_value.head.return_value": Response(status_code)},
	)


def blocking():
	return patch(
		"builder.ai.agent.artifact.public_session",
		**{"return_value.head.side_effect": frappe.PermissionError("private")},
	)


class TestImageUrlResolves(FrappeTestCase):
	def test_accepts_a_reachable_url(self):
		with responding(200):
			self.assertTrue(image_url_resolves(PUBLIC))

	def test_rejects_a_missing_url(self):
		with responding(404):
			self.assertFalse(image_url_resolves(PUBLIC))

	def test_accepts_a_redirect_without_following_it(self):
		with responding(302) as session:
			self.assertTrue(image_url_resolves(PUBLIC))

		self.assertFalse(session.return_value.head.call_args.kwargs["allow_redirects"])

	def test_rejects_a_private_url(self):
		with blocking():
			self.assertFalse(image_url_resolves(PRIVATE))

	def test_falls_back_to_get_when_head_is_refused(self):
		with responding(405) as session:
			session.return_value.get.return_value = Response(200)
			self.assertTrue(image_url_resolves(PUBLIC))

		self.assertFalse(session.return_value.get.call_args.kwargs["allow_redirects"])


class TestBriefImageParts(FrappeTestCase):
	def test_attaches_a_reachable_marker(self):
		with responding(200):
			parts = brief_image_parts(f"HERO IMAGE: {PUBLIC}")

		self.assertEqual(parts, [{"type": "image_url", "image_url": {"url": PUBLIC}}])

	def test_skips_a_private_marker(self):
		with blocking():
			parts = brief_image_parts(f"REFERENCE IMAGE: {PRIVATE}")

		self.assertEqual(parts, [])

	def test_skips_the_turns_own_images(self):
		with responding(200):
			parts = brief_image_parts(f"REFERENCE IMAGE: {PUBLIC}", skip={PUBLIC})

		self.assertEqual(parts, [])

	def test_a_run_kept_off_the_web_requests_no_marker_and_hands_none_on(self):
		with responding(200) as session:
			parts = brief_image_parts(f"HERO IMAGE: {PUBLIC}", web=False)

		self.assertEqual(parts, [])
		session.return_value.head.assert_not_called()
		session.return_value.get.assert_not_called()

	def test_a_run_is_off_the_web_once_a_hosting_app_withholds_a_web_tool(self):
		for withheld, on_the_web in (
			(set(), True),
			({"run_python"}, True),
			({"search_images"}, False),
			({"read_url", "search_images", "run_python"}, False),
		):
			with self.subTest(withheld=withheld):
				ctx = SimpleNamespace(registry=SimpleNamespace(withheld=withheld))
				self.assertEqual(may_reach_web(ctx), on_the_web)

	def test_stops_at_the_attachment_limit(self):
		brief = "\n".join(f"HERO IMAGE: https://cdn.example.com/{i}.png" for i in range(4))
		with responding(200):
			parts = brief_image_parts(brief)

		self.assertEqual(len(parts), 2)


class TestReferenceGeometry(FrappeTestCase):
	def test_no_reads_yields_nothing(self):
		self.assertEqual(reference_geometry(SimpleNamespace(reference_reads=[])), "")

	def test_single_read_stays_unlabelled(self):
		out = reference_geometry(SimpleNamespace(reference_reads=["Page A: geometry"]))
		self.assertIn("Page A: geometry", out)
		self.assertNotIn("PRIMARY REFERENCE", out)

	def test_first_read_is_primary_and_the_rest_secondary(self):
		out = reference_geometry(SimpleNamespace(reference_reads=["Page A: geometry", "Page B: geometry"]))
		self.assertLess(out.index("PRIMARY REFERENCE"), out.index("Page A: geometry"))
		self.assertLess(out.index("SECONDARY REFERENCE"), out.index("Page B: geometry"))
		self.assertEqual(out.count("PRIMARY REFERENCE"), 1)


class TestGenerationHistory(FrappeTestCase):
	def setUp(self):
		page = frappe.get_doc({"doctype": "Builder Page", "page_title": "Generation History"}).insert()
		self.session = AISession.create({"page": page.name})
		keep(self, patch.object(ModelRegistry, "supports_vision", return_value=False))

	def history(self, prompt: str) -> list[tuple[str, str]]:
		ctx = SimpleNamespace(session_id=self.session.name, model="test/model", prompt=prompt)
		return [(m["role"], m["content"]) for m in generation_history(ctx)]

	def test_a_chained_build_keeps_the_previous_builds_reply(self):
		self.session.append_message("user", "build the about and contact pages")
		self.session.append_message("assistant", "Built About.")

		self.assertEqual(
			self.history("The user approved the new page “Contact”. Build it now."),
			[("user", "build the about and contact pages"), ("assistant", "Built About.")],
		)

	def test_a_note_read_mid_turn_stays_and_the_prompt_is_left_out(self):
		self.session.append_message("user", "make a pricing page")
		self.session.append_message("user", "three tiers please")  # a note read_notes saved

		self.assertEqual(self.history("make a pricing page"), [("user", "three tiers please")])

	def test_a_long_chat_replays_only_its_newest_ten_rows(self):
		# this history is not cached, so it keeps the old window, not the chat budget
		for n in range(8):
			self.session.append_message("user", f"ask {n}")
			self.session.append_message("assistant", f"reply {n}")
		self.session.append_message("user", "build it")

		history = self.history("build it")
		self.assertEqual(len(history), AISession.CONTEXT_WINDOW)
		self.assertEqual(history[0], ("user", "ask 3"))
		self.assertEqual(history[-1], ("assistant", "reply 7"))
