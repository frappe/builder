import { ref } from "vue";
import { describe, expect, it, vi } from "vitest";
import { useCommandMenu, type MenuLevel } from "./commandMenu";

// the real helpers pull in the canvas store and frappe-ui
vi.mock("@/utils/helpers", () => ({ getErrorMessage: (_: unknown, fallback: string) => fallback }));

const level = (title: string): MenuLevel => ({ title, items: () => [] });
const titles = (menu: ReturnType<typeof useCommandMenu>) => menu.stack.value.map((l) => l.title);

describe("useCommandMenu toggle", () => {
	it("opens a button's menu, and a second click closes it", async () => {
		const menu = useCommandMenu(ref(""));

		await menu.toggle(level("Model"));
		expect(titles(menu)).toEqual(["Model"]);

		await menu.toggle(level("Model"));
		expect(menu.isOpen.value).toBe(false);
	});

	it("puts another button's menu in place of the one showing", async () => {
		const menu = useCommandMenu(ref(""));

		await menu.toggle(level("Model"));
		await menu.toggle(level("Thinking effort"));

		expect(titles(menu)).toEqual(["Thinking effort"]);
	});

	it("closes from a level the button's menu led to", async () => {
		const menu = useCommandMenu(ref(""));

		await menu.toggle(level("Model"));
		await menu.open(level("Add a model from"));
		await menu.toggle(level("Model"));

		expect(menu.isOpen.value).toBe(false);
	});

	it("gives back the draft the menu set aside", async () => {
		const prompt = ref("make the hero bigger");
		const menu = useCommandMenu(prompt);

		await menu.toggle(level("Model"));
		prompt.value = "opus";
		await menu.toggle(level("Thinking effort"));
		await menu.toggle(level("Thinking effort"));

		expect(prompt.value).toBe("make the hero bigger");
	});
});
