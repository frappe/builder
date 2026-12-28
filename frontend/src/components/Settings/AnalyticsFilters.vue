<template>
	<div class="flex flex-wrap gap-2">
		<Autocomplete
			size="sm"
			:placeholder="__('Filter by route')"
			v-model="modelRoute"
			:getOptions="getRouteOptions"
			:allowArbitraryValue="true"
			:showInputAsOption="true"
			class="w-44" />
		<Select v-if="pageScope" size="sm" v-model="modelPageScope" :options="pageScopeOptions" />
		<Select size="sm" v-model="modelRange" :options="rangeOptions" />
		<DateRangePicker
			v-if="modelRange === 'custom'"
			v-model="customDateRangeValue"
			:placeholder="__('Select date range')"
			format="MMM D, YYYY"
			size="sm"
			class="!w-56" />
	</div>
</template>

<script setup lang="ts">
import { __ } from "@/translation";
import Autocomplete from "@/components/Controls/Autocomplete.vue";
import type { PageScope } from "@/composables/useAnalytics";
import { webPages } from "@/data/webPage";
import { BuilderPage } from "@/types/doctypes";
import { filterOptions } from "@/utils/autocompleteOptions";
import { DateRangePicker, Select, type DateRangeValue } from "frappe-ui";
import { computed } from "vue";

interface SelectOption {
	label: string;
	value: string;
}

const props = defineProps({
	range: {
		type: String,
		required: true,
	},
	route: {
		type: String,
		default: "",
	},
	customDateRange: {
		type: String,
		default: "",
	},
	// left out where the figures are already of a single page
	pageScope: {
		type: String as () => PageScope,
		required: false,
	},
	rangeOptions: {
		type: Array as () => SelectOption[],
		required: false,
		default: () => [
			{ label: __("Today"), value: "today" },
			{ label: __("Last 7 Days"), value: "last_7_days" },
			{ label: __("Last 30 Days"), value: "last_30_days" },
			{ label: __("This Year"), value: "this_year" },
			{ label: __("Custom"), value: "custom" },
		],
	},
});
const emit = defineEmits(["update:range", "update:route", "update:customDateRange", "update:pageScope"]);

const pageScopeOptions: SelectOption[] = [
	{ label: __("All Pages"), value: "all" },
	{ label: __("Builder Pages"), value: "builder" },
];

const modelRange = computed({
	get: () => props.range,
	set: (val) => {
		emit("update:range", val);
		// Clear custom date range when switching away from custom
		if (val !== "custom") {
			emit("update:customDateRange", "");
		} else if (val === "custom" && !props.customDateRange) {
			// Set default date range when custom is selected without existing range
			const defaultRange = getDefaultDateRange();
			emit("update:customDateRange", `${defaultRange.from_date},${defaultRange.to_date}`);
		}
	},
});

// Helper function to get default date range (last 30 days)
const getDefaultDateRange = () => {
	const toDate = new Date();
	const fromDate = new Date();
	fromDate.setDate(toDate.getDate() - 30);

	return {
		from_date: fromDate.toISOString().split("T")[0],
		to_date: toDate.toISOString().split("T")[0],
	};
};
const modelRoute = computed({
	get: () => props.route,
	set: (val) => emit("update:route", val),
});
const modelPageScope = computed({
	get: () => props.pageScope,
	set: (val) => emit("update:pageScope", val),
});
// DateRangePicker works with a [from, to] tuple; we persist it as a "from,to" string.
const customDateRangeValue = computed<DateRangeValue>({
	get: (): DateRangeValue => {
		const [from, to] = props.customDateRange?.split(",") ?? [];
		return from && to ? [from, to] : [];
	},
	set: (val: DateRangeValue) => emit("update:customDateRange", val.join(",")),
});

const getRouteOptions = async (query: string) => {
	if (!webPages.data?.length) {
		await webPages.fetch();
	}

	const routeOptions = (webPages.data ?? [])
		.filter((page: BuilderPage) => page.route && !page.dynamic_route)
		.map((page: BuilderPage) => ({ value: page.route as string, label: page.route as string }));

	return filterOptions(routeOptions, query || "");
};
</script>
