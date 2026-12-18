"""What an outside agent needs to know to work like Bob: how to go about it, and the markup and page-building guides
Bob's own prompts carry (builder/ai/prompts.py), so the two write pages the same way."""

from builder.ai.host_policy import with_rules
from builder.ai.prompts import Prompts
from builder.mcp.tools.base import Result, Tool, ToolError

INSTRUCTIONS = """These tools build and edit the pages of a Frappe Builder website. A page is a tree of styled blocks, read and written as page markup.

How to work:
- list_pages, then read_page the page you will change. Before building a new page, read the site's existing pages (the home page first) and match their fonts, colours, spacing and shared components, unless the user wants a new look.
- A targeted change (text, a style, adding, moving or removing a section): edit_page, with the @refs from your latest read_page of that page.
- An empty page or a full redesign: write_page (create_page for a new page), after reading get_guide('build').
- After writing a page or a big edit, preview_page and fix what looks broken.
- Everything you change is saved to the page's draft, which the user sees in the editor. publish_page puts it live: publish only when the user asks.
- Facts about a real business, person or product come from the user, never from invention. Never make up testimonials, ratings or statistics.
- What you didn't make (pages, blocks, scripts) is the user's: say what will go before deleting or replacing it wholesale.

"""

BUILD_PREFACE = """# Building a whole page with write_page
This is the guide the site's own page builder follows. Its "brief" is what the user asked for plus what you learned from reading the site's pages. Images come from URLs the user gave you or that you found; there is no PHOTOS AVAILABLE list or REFERENCE PAGE GEOMETRY message here, so read_page the pages to match yourself. The markup goes in write_page's `markup`.

"""

TOPICS = {
	"markup": lambda: f"{Prompts.MARKUP}\n\n{Prompts.STYLING_RULES}",
	"build": lambda: BUILD_PREFACE + Prompts.GENERATION.rsplit("\n\n", 1)[0],
}


def instructions() -> str:
	"""How to work here, the markup, and the hosting app's content rules (host_policy), which Bob gets too."""
	return with_rules(INSTRUCTIONS + Prompts.MARKUP)


def get_guide(topic: str) -> Result:
	if topic not in TOPICS:
		raise ToolError(f"There is no guide '{topic}'. Pick one of {', '.join(TOPICS)}.")
	return Result(TOPICS[topic]())


TOOLS = (
	Tool(
		name="get_guide",
		title="Read a guide",
		description=(
			"How to write pages here. 'markup': the page markup and styling rules, for any edit. 'build': how to "
			"design and write a whole page (layout systems, type, colour, imagery, what makes a page look "
			"generated); read it before write_page."
		),
		properties={"topic": {"type": "string", "enum": list(TOPICS)}},
		required=("topic",),
		handler=get_guide,
		read_only=True,
	),
)
