import { websiteSettings } from "@/data/websiteSettings";
import { shortenNumber } from "@/utils/helpers";
import { useStorage } from "@vueuse/core";
import { createResource, debounce } from "frappe-ui";
import { computed, ref, watch } from "vue";
import { __ } from "@/translation";

export interface AnalyticsResponse {
	total_unique_views: number;
	total_views: number;
	data: any[];
	top_pages?: Array<{
		route: string;
		view_count: number;
		unique_view_count: number;
	}>;
	top_referrers?: Array<{
		domain: string;
		count: number;
	}>;
}

export interface CTRElement {
	label: string;
	blockId: string;
	route: string;
	clicks: number;
	unique_clicks: number;
	views: number;
	ctr: number;
}

export interface CTRResponse {
	total_views: number;
	total_clicks: number;
	ctr: number;
	elements: CTRElement[];
}

export interface CustomDateRange {
	from_date: string;
	to_date: string;
}

export type RouteFilterType = "exact" | "wildcard";

export type PageScope = "all" | "builder";

export interface RouteFilter {
	value: string;
	type: RouteFilterType;
}

export function useAnalytics({
	apiUrl,
	ctrApiUrl,
	initialRange = "last_30_days",
	initialInterval = "",
	initialRoute = "",
	initialRouteFilterType = "wildcard",
	routePersistKey,
	pageScopePersistKey,
	extraParams = {},
	onSuccess,
}: {
	apiUrl: string;
	ctrApiUrl?: string;
	initialRange?: string;
	initialInterval?: string;
	initialRoute?: string;
	initialRouteFilterType?: RouteFilterType;
	routePersistKey?: string;
	pageScopePersistKey?: string;
	extraParams?: Record<string, any>;
	onSuccess?: (res: AnalyticsResponse) => void;
}) {
	// undefined while settings load, so callers can avoid flashing the "tracking disabled" notice prematurely
	const trackingEnabled = computed(() =>
		websiteSettings.doc ? Boolean(websiteSettings.doc.enable_view_tracking) : undefined,
	);

	// range/customDateRange are page-independent, so they share one key across page & global analytics.
	// route is intrinsic to the page in page analytics, so it only persists when a caller (global) opts in.
	const range = useStorage("builderAnalyticsRange", initialRange);
	const interval = ref(initialInterval);
	const route = routePersistKey ? useStorage(routePersistKey, initialRoute) : ref(initialRoute);
	const routeFilterType = ref<RouteFilterType>(initialRouteFilterType);
	const pageScope = pageScopePersistKey
		? useStorage<PageScope>(pageScopePersistKey, "all")
		: ref<PageScope>("all");
	const customDateRange = useStorage("builderAnalyticsCustomDateRange", "");
	const analyticsData = ref<AnalyticsResponse>({
		total_unique_views: 0,
		total_views: 0,
		data: [],
		top_pages: [],
		top_referrers: [],
	});

	const themeColors = {
		textColor: "var(--ink-gray-5)",
		axisLineColor: "var(--ink-gray-4)",
		gridLineColor: "var(--outline-gray-1)",
		backgroundColor: "transparent",
		tooltipBg: "var(--surface-base)",
		tooltipBorder: "var(--outline-gray-1)",
		tooltipText: "var(--ink-gray-7)",
	};

	// echarts drops its own palette when a chart config leaves `colors` unset, so series stay invisible without this
	const seriesColors = ["var(--ink-blue-6)", "var(--ink-teal-6)"];
	const fillOpacity = 0.15;

	// a css var can't be parsed into a derived hover color, so the hovered state repeats the color instead
	const areaSeries = (name: string, color: string) => ({
		name,
		type: "area",
		fillOpacity,
		echartOptions: {
			emphasis: {
				lineStyle: { color },
				areaStyle: { color, opacity: fillOpacity },
				itemStyle: { color },
			},
		},
	});

	const getAxisStyle = (axisLabel: Record<string, any> = {}) => ({
		axisLine: { lineStyle: { color: themeColors.axisLineColor } },
		axisTick: { lineStyle: { color: themeColors.axisLineColor } },
		axisLabel: { color: themeColors.textColor, ...axisLabel },
		splitLine: { lineStyle: { color: themeColors.gridLineColor } },
	});

	const chartConfig = computed(() => ({
		data: analyticsData.value.data,
		title: "",
		colors: seriesColors,
		xAxis: {
			key: "interval",
			type: "category",
			// axis styling belongs here; a top-level echartOptions.xAxis/yAxis replaces the chart's own axis config
			echartOptions: getAxisStyle({ alignMaxLabel: "right" }),
		},
		yAxis: {
			title: __("Views"),
			echartOptions: getAxisStyle(),
		},
		series: [
			areaSeries("total_page_views", seriesColors[0]),
			areaSeries("unique_page_views", seriesColors[1]),
		],
		echartOptions: {
			backgroundColor: themeColors.backgroundColor,
			textStyle: { color: themeColors.textColor },
			grid: { borderColor: themeColors.gridLineColor },
			tooltip: {
				backgroundColor: themeColors.tooltipBg,
				borderColor: themeColors.tooltipBorder,
				textStyle: { color: themeColors.tooltipText },
			},
			legend: { textStyle: { color: themeColors.textColor } },
		},
	}));

	const chartConfigWithEvents = computed(() => ({
		...chartConfig.value,
		events: {
			click: (params: any) => {
				if (interval.value !== "hourly") {
					drillDown({ interval: params.name });
				}
			},
		},
	}));

	const processedAnalyticsData = computed(() => {
		return {
			top_referrers: analyticsData.value.top_referrers?.map((referrer) => ({
				...referrer,
				count: shortenNumber(referrer.count),
			})),
			top_pages: analyticsData.value.top_pages?.map((page) => ({
				...page,
				view_count: shortenNumber(page.view_count),
			})),
		};
	});

	const onPageRowClick = (row: { route: string }) => {
		window.open(`/${row.route}`, "_blank");
	};

	const formatDateToString = (date: Date): string => {
		const year = date.getFullYear();
		const month = String(date.getMonth() + 1).padStart(2, "0");
		const day = String(date.getDate()).padStart(2, "0");
		return `${year}-${month}-${day}`;
	};

	const getDateRangeFromPreset = (preset: string): CustomDateRange => {
		const toDate = new Date();
		const fromDate = new Date();

		switch (preset) {
			case "today":
				fromDate.setHours(0, 0, 0, 0);
				toDate.setHours(23, 59, 59, 999);
				break;
			case "this_week":
				const dayOfWeek = toDate.getDay();
				fromDate.setDate(toDate.getDate() - dayOfWeek);
				fromDate.setHours(0, 0, 0, 0);
				toDate.setHours(23, 59, 59, 999);
				break;
			case "last_7_days":
				fromDate.setDate(toDate.getDate() - 7);
				break;
			case "last_30_days":
				fromDate.setDate(toDate.getDate() - 30);
				break;
			case "last_90_days":
				fromDate.setDate(toDate.getDate() - 90);
				break;
			case "last_180_days":
				fromDate.setDate(toDate.getDate() - 180);
				break;
			case "this_year":
				fromDate.setFullYear(toDate.getFullYear(), 0, 1);
				fromDate.setHours(0, 0, 0, 0);
				toDate.setHours(23, 59, 59, 999);
				break;
			default:
				// Default to last 30 days
				fromDate.setDate(toDate.getDate() - 30);
		}

		return {
			from_date: formatDateToString(fromDate),
			to_date: formatDateToString(toDate),
		};
	};

	const getDefaultInterval = (preset: string, customRange?: CustomDateRange): string => {
		if (customRange) {
			return getIntervalFromDateRange(customRange.from_date, customRange.to_date);
		}

		const intervalMap: Record<string, string> = {
			today: "hourly",
			this_week: "daily",
			last_7_days: "daily",
			last_30_days: "daily",
			last_90_days: "weekly",
			last_180_days: "weekly",
			this_year: "monthly",
		};
		return intervalMap[preset] || "daily";
	};

	const getIntervalFromDateRange = (fromDate: string, toDate: string): string => {
		const from = new Date(fromDate);
		const to = new Date(toDate);
		const diffInMs = to.getTime() - from.getTime();
		const diffInDays = Math.ceil(diffInMs / (1000 * 60 * 60 * 24));

		if (diffInDays <= 1) {
			return "hourly";
		} else if (diffInDays <= 31) {
			return "daily";
		} else {
			return "monthly";
		}
	};

	const getDefaultDateRange = (): CustomDateRange => {
		return getDateRangeFromPreset("last_30_days");
	};

	const setCustomDateRange = (fromDate: string, toDate: string) => {
		customDateRange.value = `${fromDate},${toDate}`;
		range.value = "custom";
	};

	const drillDown = (dataPoint: { interval: string; [key: string]: any }) => {
		const currentInterval =
			interval.value ||
			getIntervalFromDateRange(
				range.value === "custom" && customDateRange.value
					? parseCustomDateRange(customDateRange.value)?.from_date || ""
					: getDateRangeFromPreset(range.value).from_date,
				range.value === "custom" && customDateRange.value
					? parseCustomDateRange(customDateRange.value)?.to_date || ""
					: getDateRangeFromPreset(range.value).to_date,
			);

		const clickedDate = new Date(dataPoint.interval);

		let newFromDate: string;
		let newToDate: string;
		let newInterval: string;

		if (currentInterval === "monthly") {
			const firstDayOfMonth = new Date(clickedDate.getFullYear(), clickedDate.getMonth(), 1);
			const lastDayOfMonth = new Date(clickedDate.getFullYear(), clickedDate.getMonth() + 1, 0);

			newFromDate = formatDateToString(firstDayOfMonth);
			newToDate = formatDateToString(lastDayOfMonth);
			newInterval = "daily";
		} else if (currentInterval === "daily") {
			const exactDate = new Date(clickedDate.getFullYear(), clickedDate.getMonth(), clickedDate.getDate());
			newFromDate = formatDateToString(exactDate);
			newToDate = formatDateToString(exactDate);
			newInterval = "hourly";
		} else {
			return;
		}

		setCustomDateRange(newFromDate, newToDate);
		interval.value = newInterval;
	};

	const parseCustomDateRange = (dateRangeString: string): CustomDateRange | null => {
		if (!dateRangeString || !dateRangeString.includes(",")) {
			return null;
		}
		const [from_date, to_date] = dateRangeString.split(",");
		return { from_date: from_date.trim(), to_date: to_date.trim() };
	};

	const getFormattedRoute = () => {
		if (!route.value) return "";
		return route.value;
	};

	const getParams = () => {
		const params: Record<string, any> = {
			...extraParams,
		};

		let dateRange: CustomDateRange;

		if (range.value === "custom" && customDateRange.value) {
			const parsedRange = parseCustomDateRange(customDateRange.value);
			if (parsedRange) {
				dateRange = parsedRange;
			} else {
				dateRange = getDefaultDateRange();
			}
		} else {
			dateRange = getDateRangeFromPreset(range.value);
		}

		params.from_date = dateRange.from_date;
		params.to_date = dateRange.to_date;

		if (range.value === "custom" && customDateRange.value) {
			params.interval = getIntervalFromDateRange(dateRange.from_date, dateRange.to_date);
		} else {
			params.interval = getDefaultInterval(range.value, dateRange);
		}

		if (interval.value) {
			params.interval = interval.value;
		}

		const formattedRoute = getFormattedRoute();
		if (formattedRoute) {
			params.route = formattedRoute;
			params.route_filter_type = routeFilterType.value;
		}

		if (pageScope.value === "builder") {
			params.builder_pages_only = true;
		}

		return params;
	};

	const analytics = createResource({
		method: "POST",
		url: apiUrl,
		params: getParams(),
		auto: true,
		onSuccess(res: AnalyticsResponse) {
			analyticsData.value = res;
			onSuccess?.(res);
		},
	});

	const ctrData = ref<CTRResponse>({
		total_views: 0,
		total_clicks: 0,
		ctr: 0,
		elements: [],
	});

	const ctr = ctrApiUrl
		? createResource({
				method: "POST",
				url: ctrApiUrl,
				params: getParams(),
				auto: true,
				onSuccess(res: CTRResponse) {
					ctrData.value = res;
				},
		  })
		: null;

	const debouncedSubmit = debounce(() => {
		analytics.submit(getParams());
		ctr?.submit(getParams());
	}, 100);

	watch(
		[range, interval, route, routeFilterType, customDateRange, pageScope],
		(newValues, oldValues) => {
			if (newValues[0] !== oldValues?.[0] && newValues[0] !== "custom") {
				interval.value = "";
			}
			debouncedSubmit();
		},
		{ deep: true },
	);

	return {
		range,
		interval,
		route,
		customDateRange,
		pageScope,
		trackingEnabled,
		analyticsData,
		chartConfigWithEvents,
		processedAnalyticsData,
		analytics,
		ctr,
		ctrData,
		onPageRowClick,
	};
}
