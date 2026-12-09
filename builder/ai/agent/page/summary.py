"""A turn's page changes in words, for a round or reply the model left without any."""

from collections import Counter

# Built the page in one go: a summary of its ops would only count blocks.
GENERATED = "Created the page. Ask me to refine it — adjust styles, add sections, or change the layout."

BLOCK_OPS = (
	("add_block", "added"),
	("update_block", "updated"),
	("remove_block", "removed"),
	("move_block", "moved"),
)
PAGE_OPS = (
	("set_page_blocks", "updated the page"),
	("set_page_script", "added a script"),
	("update_script", "updated a script"),
	("detach_page_script", "removed a script"),
)


def describe_changes(operations: list[dict]) -> str:
	counts = Counter(op.get("tool_name") for op in operations)
	if counts.get("generate_page"):
		return GENERATED
	parts = [
		f"{verb} {n} {'block' if n == 1 else 'blocks'}" for name, verb in BLOCK_OPS if (n := counts.get(name))
	]
	parts += [words for name, words in PAGE_OPS if counts.get(name)]
	if not parts:
		n = len(operations)
		return f"Applied {n} change{'s' if n != 1 else ''} to the page"
	sentence = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
	# no trailing period: these render as timeline rows, which carry none
	return sentence[0].upper() + sentence[1:]
