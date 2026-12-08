import { __ } from "@/translation";
import type { FieldKind } from "@/utils/search";

export const kindOptions = (): { value: FieldKind; label: string }[] => [
	{ value: "text", label: __("Text") },
	{ value: "name", label: __("Layer names") },
	{ value: "style", label: __("Styles") },
	{ value: "attribute", label: __("Attributes") },
	{ value: "class", label: __("Classes") },
	{ value: "tag", label: __("Tags") },
	{ value: "data", label: __("Data") },
];
