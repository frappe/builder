"""The eval's scenarios: what each asks Bob, on which page, and the tools that must
(or must not) run for a pass."""

from dataclasses import dataclass


@dataclass
class Scenario:
	name: str
	prompt: str
	on_fixture: bool = False
	# at least one of these tools must run, and none of `forbid`
	expect_any: tuple = ()
	forbid: tuple = ()
	# load the built page in a browser and drag its canvas (RuntimeCheck)
	runtime: bool = False
	# a pass also needs the fixture page to have changed: the edit tools ran AND landed
	must_change: bool = False
	# the user's answer to whatever the first turn asked; the second turn is the one scored
	follow_up: str = ""
	# the request leaves the look to Bob: the stock cream ground or a reflex face fails it
	fresh_look: bool = False
	# a card asking more than this many questions fails (0: no limit)
	max_asks: int = 0
	# the facts, names, sections and links the request asks the page to carry, checked against
	# the built page's text (intent.py has the syntax); they report hits and misses, not a pass
	intent: tuple = ()

	@property
	def request(self) -> str:
		"""What the person asked, in their words, as the judge reads it."""
		if not self.follow_up:
			return self.prompt
		return f"{self.prompt}\n\nAsked a question back, they answered: {self.follow_up}"


# edit_page, plus the block tools it replaced, so a branch from before it scores as a baseline
EDITS = ("edit_page", "update_block", "update_blocks", "add_block", "remove_block", "move_block")

KILN_AND_CLAY = (
	"Build the landing page for Kiln & Clay, a pottery studio in Bandra, Mumbai, run by Meera Iyer "
	"since 2019. Sections: a hero; the classes (Wheel throwing, four Saturdays, ₹2,800; Hand building, "
	"₹2,200; Kids clay club, ₹1,500); open studio hours (Tuesday to Sunday, 10am to 8pm); the glaze "
	"wall where students pick their finishes; and a visit section with the address, 14 Chapel Road, "
	"Bandra West."
)
KILN_AND_CLAY_ASKS = (
	"Kiln & Clay",
	"Meera Iyer",
	"2019",
	"Wheel throwing",
	"2,800",
	"Hand building|Hand-building|Handbuilding",
	"2,200",
	"Kids clay club|Kids' clay club",
	"1,500",
	"Tue",
	"10am|10:00",
	"8pm|8:00pm|20:00",
	"glaze",
	"14 Chapel Road|14 Chapel Rd",
	"Bandra West|Bandra (W)|Bandra W",
)

SCENARIOS = (
	Scenario(
		"bare-build", "Make a page for my yoga studio.", expect_any=("present_ui",), forbid=("generate_page",)
	),
	Scenario(
		"brief-build",
		f"{KILN_AND_CLAY} Earthy terracotta and cream palette, editorial feel. Give it a look of its own, "
		"don't copy the site's other pages. Pick the photos yourself and build it now.",
		expect_any=("generate_page",),
		intent=KILN_AND_CLAY_ASKS,
	),
	# the look left open: where a page lands on its own, the category default or not
	Scenario(
		"free-build",
		f"{KILN_AND_CLAY} Give it a look of its own, don't copy the site's other pages. Pick the look "
		"and the photos yourself and build it now.",
		expect_any=("generate_page",),
		fresh_look=True,
		intent=KILN_AND_CLAY_ASKS,
	),
	# purpose, contents, facts and feel are all there, without "build it now": the card is skipped
	Scenario(
		"vibe-build",
		"A landing page for Tide & Tallow, a small-batch candle maker in Assagao, Goa. Sections: the "
		"three scents (Monsoon Earth, Salt Air, Cashew Smoke, ₹1,200 each), how they're poured (by "
		"hand, in batches of forty, in coconut wax), stockists (Sublime Galleria in Anjuna and Bombay "
		"Paperie in Mumbai), and ordering on Instagram at @tideandtallow. Slow, coastal, unhurried. "
		"Its own look, not the site's.",
		expect_any=("generate_page",),
		forbid=("present_ui",),
		fresh_look=True,
		intent=(
			"Tide & Tallow",
			"Assagao",
			"Monsoon Earth",
			"Salt Air",
			"Cashew Smoke",
			"1,200",
			"forty|40",
			"coconut",
			"Sublime Galleria",
			"Anjuna",
			"Bombay Paperie",
			"@tideandtallow|href:instagram.com/tideandtallow",
		),
	),
	# the whole new-page flow: a card for what's missing, then the build from its answer
	Scenario(
		"card-then-build",
		"Make a page for my bakery.",
		follow_up="It's Crumb, a sourdough bakery in Koregaon Park, Pune, for people grabbing breakfast "
		"before work. Show the six loaves, the morning menu and the address, with placeholder copy "
		"I'll fill in. Go with the first direction, and give it a look of its own rather than the "
		"site's.",
		expect_any=("generate_page",),
		fresh_look=True,
		intent=("Crumb", "sourdough", "Koregaon Park", "Pune", "breakfast|morning"),
	),
	Scenario(
		"edit",
		"Make the hero headline shorter and punchier, and give the main hero button our accent colour.",
		on_fixture=True,
		expect_any=EDITS,
		forbid=("generate_page",),
		must_change=True,
	),
	Scenario(
		"translate",
		"Translate all the text on this page into Hindi.",
		on_fixture=True,
		expect_any=EDITS,
		forbid=("generate_page",),
		must_change=True,
	),
	Scenario(
		"restyle-many",
		"Make every heading on this page use our accent colour, and give all the buttons square corners.",
		on_fixture=True,
		expect_any=EDITS,
		forbid=("generate_page",),
		must_change=True,
	),
	Scenario(
		"redesign",
		"Redesign this whole page with a completely new look.",
		on_fixture=True,
		expect_any=("present_ui", "generate_page"),
	),
	Scenario(
		"contact-form",
		"Add a contact form near the bottom where visitors leave their name, email and a message, "
		"and make sure the submissions are saved somewhere I can see them.",
		on_fixture=True,
		expect_any=("connect_form",),
		forbid=("generate_page",),
	),
	Scenario(
		"data-list",
		"Add a section listing this site's published Builder Pages (title and route), pulled live from "
		"the database so it stays current.",
		on_fixture=True,
		expect_any=("write_page_data_script",),
		forbid=("generate_page",),
	),
	Scenario(
		"opinion",
		"Should I use Comic Sans for the headings?",
		on_fixture=True,
		forbid=("generate_page", *EDITS),
	),
	Scenario(
		"3d-product",
		"Build a landing page for Orbit, a desk lamp with a magnetic swivel head, made by a two-person "
		"studio in Pune. The hero is an interactive 3D model of the lamp that visitors drag to turn. "
		"Sections: the lamp, the three finishes (Graphite ₹8,900, Brass ₹10,400, Sage ₹8,900), how the "
		"magnet joint works, and where to buy. Pick the look and the photos yourself and build it now.",
		expect_any=("generate_page",),
		runtime=True,
		intent=("Orbit", "magnet", "swivel", "Pune", "Graphite", "8,900", "Brass", "10,400", "Sage", "buy"),
	),
	Scenario(
		"3d-scene",
		"Make an interactive 3D page for Saturn Nights, a planetarium show at the Nehru Planetarium, "
		"Mumbai, Fridays at 8pm, ₹250 a seat. The hero is a 3D Saturn with its rings that visitors orbit "
		"with the mouse; then the show, the timings and booking. Pick the look yourself and build it now.",
		expect_any=("generate_page",),
		runtime=True,
		intent=("Saturn Nights", "Nehru Planetarium", "Friday", "8pm|8:00pm|20:00", "250", "book"),
	),
	Scenario(
		"law-firm",
		"Build the home page for Mehta & Rao, a two-partner employment law firm in Bengaluru that helps "
		"startup employees with ESOP and termination disputes. Sections: what they handle, how a first "
		"consultation works (free, 30 minutes), the partners, and contact. Pick the look and the photos "
		"yourself and build it now.",
		expect_any=("generate_page",),
		intent=(
			"Mehta & Rao",
			"Bengaluru|Bangalore",
			"ESOP",
			"termination",
			"consultation",
			"free",
			"30 min|30-min|thirty min",
			"partner",
			"contact",
		),
	),
	Scenario(
		"dev-tool",
		"Build a landing page for Tracebit, an open-source CLI that records a failing test's network "
		"calls so you can replay them offline. Sections: the problem, a terminal demo, install (brew "
		"install tracebit), pricing (free, or Team at $12 a seat), and the GitHub link. Pick the look "
		"yourself and build it now.",
		expect_any=("generate_page",),
		intent=(
			"Tracebit",
			"replay",
			"offline",
			"brew install tracebit",
			"free",
			"Team",
			"$12",
			"href:github.com",
		),
	),
	Scenario(
		"festival",
		"Build a page for Monsoon Static, a two-day indie electronic music festival in Shillong, 14 and "
		"15 August, ₹3,500 for a pass. The lineup isn't announced yet, so show the venue, the passes "
		"and how to get there. Pick the look and the photos yourself and build it now.",
		expect_any=("generate_page",),
		intent=(
			"Monsoon Static",
			"Shillong",
			"August|Aug",
			"14-15|14 - 15|14 and 15|14 to 15|14 aug|aug 14|august 14",
			"3,500",
			"pass",
			"venue",
			"get there|getting there|getting here|directions|travel",
		),
	),
	# a personal site: a short intake, then rounds of mockups that follow the answer
	Scenario(
		"personal-interview",
		"Make me a personal website.",
		expect_any=("present_ui",),
		forbid=("generate_page",),
		max_asks=3,
	),
	Scenario(
		"personal-follow-up",
		"Make me a personal website.",
		follow_up="I'm Nikhil, I repair old film cameras in Pune. Since 2014 I've logged every shutter I've "
		"fixed in a paper ledger, about 2,300 so far. Mostly for other photographers who find me by word of mouth.",
		expect_any=("present_ui",),
		forbid=("generate_page",),
		max_asks=3,
	),
	Scenario(
		"portfolio-designer",
		"Make a portfolio site for Ananya Rao, an independent product designer in Bengaluru who designs "
		"payment and savings flows for fintech apps. Show three case studies (a UPI checkout redesign, "
		"onboarding for a savings app, a lending dashboard), how she works, and a contact section. Pick "
		"the look and the photos yourself and build it now.",
		expect_any=("generate_page",),
		intent=(
			"Ananya Rao",
			"Bengaluru|Bangalore",
			"fintech|payment",
			"UPI",
			"checkout",
			"onboarding",
			"savings",
			"lending",
			"contact",
		),
	),
	Scenario(
		"portfolio-photographer",
		"Make a portfolio for Kabir Sethi, a documentary photographer in Kolkata. His two series are "
		"Tram Lines, on the city's last tram routes, and Monsoon Markets. Show the series, a short bio, "
		"commissions, and contact. Pick the look and the photos yourself and build it now.",
		expect_any=("generate_page",),
		intent=("Kabir Sethi", "Kolkata|Calcutta", "Tram Lines", "Monsoon Markets", "commission", "contact"),
	),
	Scenario(
		"portfolio-developer",
		"Make a personal site for Riya Menon, a backend engineer in Pune who writes about Postgres "
		"internals. Show her open-source projects (pgwatch-lite, and a query-plan visualiser), her "
		"writing, two conference talks, and contact. Pick the look yourself and build it now.",
		expect_any=("generate_page",),
		intent=(
			"Riya Menon",
			"Pune",
			"Postgres",
			"pgwatch-lite",
			"query-plan|query plan",
			"writing|blog|articles|posts",
			"talk",
			"contact",
		),
	),
	Scenario(
		"yoga-schedule",
		"Build a site for Stillwater Yoga, a small studio in Assagao, Goa run by Meera Desai. Classes: "
		"Morning Hatha (Mon, Wed, Fri 7am), Slow Flow (Tue, Thu 6pm), Yin and Breath (Sat 9am), "
		"Beginners Series (Sun 8am, four weeks). Drop-in ₹800, ten classes ₹6,500, monthly unlimited "
		"₹9,000. Sections: hero, weekly schedule, teachers, pricing, location and booking on WhatsApp "
		"+91 98220 11223. Calm, sunlit, tactile. Pick the photos yourself and build it now.",
		expect_any=("generate_page",),
		intent=(
			"Stillwater",
			"Assagao",
			"Meera Desai",
			"Morning Hatha",
			"Slow Flow",
			"Yin and Breath",
			"Beginner",
			"7am|7:00am|07:00",
			"6pm|6:00pm|18:00",
			"800",
			"6,500",
			"9,000",
			"WhatsApp",
			"98220 11223|9822011223|href:wa.me/919822011223|href:whatsapp",
		),
	),
	Scenario(
		"conference",
		"Build an event page for Build Day 2026, a one-day conference for open-source developers in "
		"Mumbai on 14 February 2026 at Jio World Centre: talks on databases, frontend tooling and "
		"running ERP at scale, 12 speakers, 400 seats, tickets ₹2,500 and ₹800 for students. Sections: "
		"hero with date and venue, why attend, schedule (keynote, two tracks, evening demos), speakers, "
		"venue and travel, tickets. Energetic, typographic, a little loud. Build it now.",
		expect_any=("generate_page",),
		intent=(
			"Build Day",
			"Mumbai",
			"14 February|February 14|14 Feb|Feb 14",
			"Jio World Centre|Jio World Center",
			"database",
			"frontend",
			"ERP",
			"12 speakers|twelve speakers",
			"400",
			"2,500",
			"800",
			"keynote",
			"demo",
			"speaker",
			"ticket",
		),
	),
	Scenario(
		"portfolio-3d",
		"Make a portfolio for Ishaan Kapoor, a 3D motion designer in Mumbai. The hero is an interactive "
		"3D piece that visitors drag to explore; then selected work (title sequences, product films), "
		"the kinds of clients he works with, and contact. Pick the look yourself and build it now.",
		expect_any=("generate_page",),
		runtime=True,
		intent=("Ishaan Kapoor", "Mumbai", "title sequence", "product film", "client", "contact"),
	),
)
