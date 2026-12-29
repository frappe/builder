import { describe, expect, it } from "vitest";
import { parseAndSetBackground } from "./cssUtils";

describe("parseAndSetBackground", () => {
	it("reads position and size around an unspaced slash", () => {
		const styles: BlockStyleMap = { background: "url(a.png) center/cover no-repeat" };
		parseAndSetBackground(styles);
		expect(styles).toEqual({
			backgroundImage: "url(a.png)",
			backgroundPosition: "center",
			backgroundSize: "cover",
			backgroundRepeat: "no-repeat",
		});
	});
});
