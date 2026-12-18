"""One render of a page, captured at each viewport in turn. The page loads once: a resize lays it
out again for the next viewport, so a mobile view after the desktop one costs no second load.
While the page is open, it measures the text left unreadable against the colour behind it and,
given a selector, where those elements sit at each viewport."""

import logging

import frappe

logger = frappe.logger("builder.ai.agent.capture")
logger.setLevel(logging.INFO)

VIEWPORTS = {"desktop": (1280, 900), "tablet": (768, 1024), "mobile": (390, 844)}
# The tallest document captured; generated pages run 2500-6000px.
CAPTURE_HEIGHT = 8000


class Capture:
	def __init__(
		self,
		markup: str,
		viewports: tuple[str, ...] = ("desktop",),
		block_external: bool = False,
		scope: str | None = None,
	):
		"""`block_external` for a run its hosting app keeps off the web (artifact.may_reach_web):
		the server's Chromium then fetches nothing from outside for the capture or the checks.
		`scope` is a selector the contrast check keeps to, and whose elements' extent is measured."""
		self.markup = markup
		self.viewports = viewports
		self.block_external = block_external
		self.scope = scope
		self.images: dict[str, bytes] = {}
		# (top, bottom) in page pixels of the scope's visible elements, at each viewport
		self.spans: dict[str, tuple[float, float]] = {}
		# the unreadable text (CONTRAST_CHECK's rows); None when it couldn't be measured
		self.unreadable: list[dict] | None = None

	def run(self) -> "Capture":
		"""Raises when the first viewport can't be captured; a later one that fails is left out."""
		from builder.html_preview_image import render_full_page

		first = self.viewports[0]
		width, height = VIEWPORTS[first]
		image = render_full_page(
			self.markup,
			width=width,
			height=height,
			max_height=CAPTURE_HEIGHT,
			block_external=self.block_external,
			inspect=self.inspect,
		)
		# inspect captured the later views before this one returned; keep the order asked for
		self.images = {first: image, **self.images}
		return self

	def inspect(self, page) -> None:
		"""Runs once the first viewport is captured, with the page still open."""
		from builder.html_preview_image import capture_document

		first, *rest = self.viewports
		self.unreadable = self.evaluate(page, CONTRAST_CHECK)
		self.measure(page, first)
		if rest:
			self.evaluate(page, HOLD_STILL)
		for viewport in rest:
			width, height = VIEWPORTS[viewport]
			try:
				page.set_device_metrics(width, height)
				self.images[viewport] = capture_document(page, width, CAPTURE_HEIGHT)
			except Exception:
				logger.warning("capture: the %s view failed", viewport, exc_info=True)
				continue
			self.measure(page, viewport)

	def measure(self, page, viewport: str) -> None:
		if self.scope and (span := self.evaluate(page, SPAN_CHECK)):
			self.spans[viewport] = (span[0], span[1])

	def evaluate(self, page, function: str):
		from builder.html_preview_image import evaluate

		try:
			return evaluate(page, function, self.scope)
		except Exception:
			logger.warning("capture: a check in the page failed", exc_info=True)
			return None


# Where the scope's visible elements start and end down the page, or null when none shows.
SPAN_CHECK = r"""(scope) => {
  const boxes = [...document.querySelectorAll(scope)].map((el) => el.getBoundingClientRect()).filter((box) => box.width > 0 && box.height > 0);
  if (!boxes.length) return null;
  return [Math.min(...boxes.map((box) => box.top)) + scrollY, Math.max(...boxes.map((box) => box.bottom)) + scrollY];
}"""

# A resize must not catch a transition halfway between the two layouts.
HOLD_STILL = r"""() => {
  const still = document.createElement('style');
  still.textContent = '*, *::before, *::after { transition: none !important; }';
  document.head.appendChild(still);
}"""

# Text unreadable against the colour behind it, light then dark on one render (the root's
# data-prefers-color-scheme flips light-dark() tokens); `scope`, a selector, keeps to its elements.
CONTRAST_CHECK = r"""(scope) => {
  const parse = (c) => {
    let m = c.match(/^rgba?\(([^)]+)\)/);
    if (m) { const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(parseFloat); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; }
    m = c.match(/^color\(srgb ([^)]+)\)/);
    if (m) { const p = m[1].split(/[\s\/]+/).filter(Boolean).map(parseFloat); return {r: p[0] * 255, g: p[1] * 255, b: p[2] * 255, a: p.length > 3 ? p[3] : 1}; }
    return null;
  };
  const over = (top, under) => ({r: top.r * top.a + under.r * (1 - top.a), g: top.g * top.a + under.g * (1 - top.a), b: top.b * top.a + under.b * (1 - top.a), a: 1});
  const lum = (c) => [c.r, c.g, c.b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const hex = (c) => '#' + [c.r, c.g, c.b].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');
  const behind = (el, dark) => {
    const layers = [];
    for (let n = el; n; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.backgroundImage !== 'none') return null;
      const c = parse(cs.backgroundColor);
      if (c && c.a > 0) { layers.push(c); if (c.a >= 1) break; }
    }
    let out = layers.length && layers[layers.length - 1].a >= 1 ? layers.pop() : (dark ? {r: 18, g: 18, b: 18, a: 1} : {r: 255, g: 255, b: 255, a: 1});
    while (layers.length) out = over(layers.pop(), out);
    return out;
  };
  const items = [];
  const roots = scope ? [...document.querySelectorAll(scope)] : [document.body];
  for (const el of new Set(roots.flatMap((root) => [root, ...root.querySelectorAll('*')]))) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
    const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
    const text = own || (['INPUT', 'TEXTAREA'].includes(el.tagName) ? (el.value || el.placeholder || '').trim() : '');
    if (!text) continue;
    const box = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    if (box.width < 1 || box.height < 1 || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
    items.push({el, text: text.slice(0, 60), tag: el.tagName.toLowerCase()});
  }
  const measure = (dark) => items.map(({el}) => {
    const cs = getComputedStyle(el); let fg = parse(cs.color); const bg = behind(el, dark);
    if (!fg || !bg || fg.a === 0) return null;
    const own = cs.color;
    if (fg.a < 1) fg = over(fg, bg);
    const [a, b] = [lum(fg), lum(bg)];
    const size = parseFloat(cs.fontSize); const large = size >= 24 || (parseInt(cs.fontWeight) >= 700 && size >= 18.66);
    return {own, fg: hex(fg), bg: hex(bg), ratio: Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 10) / 10, need: large ? 3 : 4.5};
  });
  // a transition would hand back the old theme's colour for its first frame
  const still = document.createElement('style');
  still.textContent = '*, *::before, *::after { transition: none !important; animation: none !important; }';
  document.head.appendChild(still);
  const root = document.documentElement; const before = root.getAttribute('data-prefers-color-scheme');
  root.setAttribute('data-prefers-color-scheme', 'light'); const light = measure(false);
  root.setAttribute('data-prefers-color-scheme', 'dark'); const dark = measure(true);
  if (before === null) root.removeAttribute('data-prefers-color-scheme'); else root.setAttribute('data-prefers-color-scheme', before);
  still.remove();
  const seen = new Set(); const out = [];
  items.forEach((item, i) => {
    for (const [scheme, m, other] of [['light', light[i], dark[i]], ['dark', dark[i], light[i]]]) {
      if (!m || m.ratio >= m.need) continue;
      const key = [scheme, item.text, m.fg, m.bg].join('|');
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({scheme, text: item.text, tag: item.tag, fg: m.fg, bg: m.bg, ratio: m.ratio, fgFixed: !!other && other.own === m.own, bgFixed: !!other && other.bg === m.bg});
    }
  });
  return out;
}"""
