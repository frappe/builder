import { useElementBounding } from "@vueuse/core";
import { nextTick, reactive } from "vue";

function setPanAndZoom(
	target: HTMLElement,
	panAndZoomAreaElement: HTMLElement,
	props: CanvasProps,
	zoomLimits = { min: 0.1, max: 10 },
) {
	const targetBound = reactive(useElementBounding(target));
	let pointFromCenterX = 0;
	let pointFromCenterY = 0;
	let startX = 0;
	let startY = 0;
	let pinchPointSet = false;
	let wheeling: undefined | NodeJS.Timeout;

	const setZoom = (scale: number, pinchPoint: { x: number; y: number } | "center" = "center") => {
		const clampedScale = Math.min(Math.max(scale, zoomLimits.min), zoomLimits.max);
		const oldScale = props.scale;

		let pinchX: number;
		let pinchY: number;

		if (pinchPoint === "center") {
			const areaBound = panAndZoomAreaElement.getBoundingClientRect();
			pinchX = areaBound.left + areaBound.width / 2;
			pinchY = areaBound.top + areaBound.height / 2;
		} else {
			pinchX = pinchPoint.x;
			pinchY = pinchPoint.y;
		}

		const middleX = targetBound.left + targetBound.width / 2;
		const middleY = targetBound.top + targetBound.height / 2;
		const pointFromCenterX = (pinchX - middleX) / oldScale;
		const pointFromCenterY = (pinchY - middleY) / oldScale;

		props.scale = clampedScale;

		nextTick(() => {
			// Recalculate the middle after scale change
			const newMiddleX = targetBound.left + targetBound.width / 2;
			const newMiddleY = targetBound.top + targetBound.height / 2;

			// Calculate where the pinch point ended up after scaling
			const pinchLocationX = newMiddleX + pointFromCenterX * clampedScale;
			const pinchLocationY = newMiddleY + pointFromCenterY * clampedScale;

			// Adjust translation to keep the pinch point in place
			const diffX = pinchX - pinchLocationX;
			const diffY = pinchY - pinchLocationY;

			props.translateX += diffX / clampedScale;
			props.translateY += diffY / clampedScale;
		});
	};

	const updatePanAndZoom = (e: WheelEvent) => {
		clearTimeout(wheeling);
		if (e.ctrlKey || e.metaKey) {
			props.scaling = true;
			if (!pinchPointSet) {
				// set pinch point before setting new scale value
				const middleX = targetBound.left + targetBound.width / 2;
				const middleY = targetBound.top + targetBound.height / 2;
				pointFromCenterX = (e.clientX - middleX) / props.scale;
				pointFromCenterY = (e.clientY - middleY) / props.scale;
				startX = e.clientX;
				startY = e.clientY;
				pinchPointSet = true;
				let clearPinchPoint = () => {
					pinchPointSet = false;
				};
				panAndZoomAreaElement.addEventListener("mousemove", clearPinchPoint, { once: true });
			}

			let sensitivity = 0.008;
			function tooMuchScroll() {
				if (e.deltaY > 30 || e.deltaY < -30) {
					return true;
				}
			}
			if (tooMuchScroll()) {
				// If the user scrolls too much, reduce the sensitivity
				// this mostly happens when the user uses mouse wheel to scroll
				// probably not the best way to handle this, but works for now
				sensitivity = 0.001;
			}

			// Multiplying with scale to make the zooming feel consistent
			let scale = props.scale - e.deltaY * sensitivity * props.scale;
			scale = Math.min(Math.max(scale, zoomLimits.min), zoomLimits.max);
			props.scale = scale;
			nextTick(() => {
				const middleX = targetBound.left + targetBound.width / 2;
				const middleY = targetBound.top + targetBound.height / 2;

				const pinchLocationX = middleX + pointFromCenterX * scale;
				const pinchLocationY = middleY + pointFromCenterY * scale;

				const diffX = startX - pinchLocationX;
				const diffY = startY - pinchLocationY;

				props.translateX += diffX / scale;
				props.translateY += diffY / scale;
			});
		} else {
			props.panning = true;
			pinchPointSet = false;
			// Dividing with scale to make the panning feel consistent
			props.translateX -= e.deltaX / props.scale;
			props.translateY -= e.deltaY / props.scale;
		}
		wheeling = setTimeout(() => {
			props.scaling = false;
			props.panning = false;
		}, 200);
	};

	panAndZoomAreaElement.addEventListener(
		"wheel",
		(e) => {
			e.preventDefault();
			requestAnimationFrame(() => updatePanAndZoom(e));
		},
		{ passive: false },
	);

	// a phone has no wheel: one finger pans, and two fingers pinch to zoom around their midpoint
	let lastTouch = { x: 0, y: 0 };
	let pinch = { distance: 1, scale: 1 };
	const getTouchCenter = (touches: TouchList) => ({
		x: (touches[0].clientX + touches[touches.length - 1].clientX) / 2,
		y: (touches[0].clientY + touches[touches.length - 1].clientY) / 2,
	});
	const getTouchDistance = (touches: TouchList) =>
		Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY);

	// also on a lifted finger, so the remaining one does not jump the canvas
	const startTouch = (e: TouchEvent) => {
		if (!e.touches.length) return;
		lastTouch = getTouchCenter(e.touches);
		if (e.touches.length === 2) pinch = { distance: getTouchDistance(e.touches), scale: props.scale };
	};
	const moveTouch = (e: TouchEvent) => {
		e.preventDefault();
		const center = getTouchCenter(e.touches);
		updatePanAndZoom(
			new WheelEvent("wheel", { deltaX: lastTouch.x - center.x, deltaY: lastTouch.y - center.y }),
		);
		lastTouch = center;
		if (e.touches.length === 2) setZoom((pinch.scale * getTouchDistance(e.touches)) / pinch.distance, center);
	};
	panAndZoomAreaElement.addEventListener("touchstart", startTouch, { passive: true });
	panAndZoomAreaElement.addEventListener("touchend", startTouch, { passive: true });
	panAndZoomAreaElement.addEventListener("touchmove", moveTouch, { passive: false });

	return { setZoom };
}

export default setPanAndZoom;
