"""What a host tells the agent about these tools, such as in its MCP server instructions."""

INSTRUCTIONS = """These tools read and change the site's pages. A page is a tree of styled blocks, read and written as page markup.

- Find pages with query_records('Builder Page', fields=['name', 'page_title', 'route', 'published']).
- When the user means what they see in Builder, such as this page or the selected block, call read_screen.
- The tools after Builder's come from the site's other apps. Call read_guide('apps') before you use one.
- Call read_guide('markup') before your first edit. read_page gives each block an @ref, and edit_page changes blocks by @ref.
- New page: create_page, read_guide('new-page'), then write_page. Read the site's other pages first, and match them unless the user wants a new look.
- After write_page or a large edit, call preview_page and fix what looks broken.
- Each reply about a page ends with its version. edit_page and write_page take the version from your last call on that page, and refuse a page changed since, such as in the editor.
- Changes are saved to the page's draft. Page scripts, page settings and design tokens are live at once. Call publish_page only when the user asks for it.
- Facts about a real business, person or product come from the user. Never invent testimonials, ratings or statistics.

The guides and some results were written for Bob, the assistant in the editor. Where they name generate_page, use write_page. Where they name present_ui or a card, ask the user yourself. Where they name edit_other_page or work_on_page, call the tool with that page. A tool that says it ends your turn to confirm asks the user before it changes anything, and its reply says what they chose."""
