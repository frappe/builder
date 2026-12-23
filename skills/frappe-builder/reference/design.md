# Designing a page

A page should look like a studio made it for this one business or idea. Taste comes from the brief; the rules below
are the floor. They are the ones Builder's own AI designs by.

## 1. Direction before markup

Settle these, and tell the human in a few lines before you build:

- **Concept**: the page's idea in a phrase, from the brief's specifics (a bakery's week on a chalkboard, a radio you
  can tune), never the category ("a modern bakery website").
- **Layout system**: one from section 3.
- **Type**: two Google Fonts, a display face with character at 700-900 and a quiet body face at 400, each a Font
  token (a Font token in `font-family` loads its font). Not a face
  models reach for by reflex: Fraunces, Instrument Serif or Sans, DM Serif or Sans, Playfair Display, Cormorant,
  Lora, Crimson, Newsreader, Space Grotesk or Mono, IBM Plex, Syne, Outfit, Plus Jakarta Sans, Inter, Poppins,
  Montserrat, Roboto, Open Sans, Raleway, Merriweather.
- **Palette**: ink, paper and one or two accents, each a `Builder Token` (`reference/blocks.md`) with a dark value
  that keeps the pair readable, or fixed for a page that stays one theme.
- **Imagery**: where the pictures come from (section 5) and the one treatment every picture gets.
- **Signature move**: exactly one (section 4). Two compete; none is a template.

A brief for an object (a toy, an instrument, a game, a tool) makes the object the page: it fills the first screen,
works, and everything else is small (section 6).

## 2. Craft floor

- **Text steps down**: headings take the darkest colour; lead, body and captions about 72%, 55% and 36% of it
  (`color-mix(in srgb, $ink 55%, transparent)`, or rgba on a fixed palette).
- **Colours that sit together flip together**: the page follows each visitor's light or dark theme. A token with a
  dark value flips, a fixed hex doesn't, so a text colour and the background behind it are both tokens or both fixed.
  A dark band is background on the ink token with text on the paper token, never `#fff` text.
- **Type contrast**: the largest text is at least 3.5x the body. Display leading .9-1.0 with letter-spacing -0.03em;
  body 16-18px, line-height 1.6-1.75, max-width 60ch. Every display size has an `m{}` size.
- **Rhythm**: consistent vertical spacing; generous for poster and editorial systems, tight for dense ones.
- **Copy**: specific to this brand and the human's details, in its voice. Never lorem, never "Welcome to our website".
- **Text over a photo** sits on a scrim: an overlay with `linear-gradient(180deg, rgba(0,0,0,0) 40%, rgba(0,0,0,.65))`.
- **Interactive elements** have a hover (lift, fill, underline grow or invert with `transition:all .2s ease`) and a
  visible focus: every styled input defines `:focus{outline:none;…}` with a replacement on the same line.
- **One button shape** page-wide, as a style set: pill, sharp (0-4px) or soft (12-16px), never 8px; padding 14px 32px
  or more.
- **Nothing waits to appear**: no `opacity:0` start state for a script to reveal. The page reads complete as it renders.
- **Mobile is designed**: grids go to one column, section padding about 64px 24px, every absolute, sticky or rotated
  block and every vw font size has its `m{}` fallback on the same line, except controls placed in % over one
  picture (section 6).

## 3. Layout systems

The centred 1200px column is one system, not the default. Pick the boldest that fits the brand.

- **editorial-grid**: a visible 12-column grid (`display:grid;grid-template-columns:repeat(12, 1fr);column-gap:24px`),
  content placed asymmetrically with `grid-column`, hairline rules between zones.
- **split-screen**: two panes (`grid-template-columns:5fr 7fr`), one `position:sticky;top:0;height:100vh` with the
  image or wordmark, the other scrolling. Mobile: the sticky pane `m{position:static;height:auto}`.
- **bento**: one composition of unequal tiles (`grid-template-columns:repeat(4, 1fr);grid-auto-rows:180px`), tiles
  spanning 2, each owning its background.
- **poster-brutalist**: type is the image: display at 10-14vw, weight 800-900, 2-3px solid borders, flat colour, one
  block rotated a few degrees, no soft shadows or rounded corners.
- **dense-utility**: rows, not cards: hairline-ruled rows, small tracked labels, index numerals, left-aligned.
- **single-object stage**: one object huge (70-90vh), lit by a `radial-gradient` in the brand's hue, with a spec table
  and a detail crop around it.
- **zine-collage**: two or three blocks per section placed absolutely in %, rotated, layered, with taped-label
  captions and one calm anchor. Mobile: `m{position:static;transform:none}`.
- **classic-centered**: only when the brief asks for conservative: full-bleed bands, an inner 1200px column,
  100-140px section padding.

## 4. Signature moves

Type-as-image (a photo knocked through the display word with `background-clip:text`) · an oversized index numeral
(01, 02 at 8-10vw) opening each section · a repeating band of text cropped by `overflow:hidden` · the brand name at
18vw cropped by the footer · a vertical rail label (`writing-mode:vertical-rl`) · ruled ledger lines · the headline
echoed huge behind itself at opacity .06.

## 5. Imagery

- **Photos of real things** (food, people, places, products) come from the human, from an image you generate and
  upload as a `File`, or from a public URL you know is real: import it with `builder.api.import_remote_assets` so the
  site serves its own copy. Never guess a URL; a broken image is worse than none. With no photo, stage the subject
  with type and colour (a colour-blocked panel, the product name as the visual), not a drawing.
- **Uploading**: an image's bytes go to the URL an MCP server's upload tool gives (on frappe.page,
  `create_upload_url`). An SVG you write is a `File` created with its text as `content`:
  `{"file_name": "tiger.svg", "content": "<svg …>", "is_private": 0}`. Either way, use the `file_url` it returns.
- **A photo is never a plain cover-fit rectangle**: give every one the same treatment (full-bleed with scrim, a
  brand-colour wash with `mix-blend-mode:multiply`, an offset colour panel behind, an extreme crop), `object-fit:cover`,
  explicit size or `aspect-ratio`, and real alt text. The hero's picture runs edge to edge or bleeds off its section.
- **SVG** is for abstract and decorative art (blobs, patterns, seams, diagrams) and for illustration in one deliberate
  flat style: simple shapes, the page's palette, one line weight. A realistic object or face drawn in SVG reads
  amateur. SVG goes in as a div's text.
- **UI icons** are `icon(name)` (Lucide), never emoji.

## 6. Pages you play with

A toy, an instrument, a game or a tool is built the same way as any page, so the human can still edit it:

- **The art** is one picture: a generated image uploaded as a `File`, or SVG. Its wrapper is `position:relative` with
  no height of its own, and the picture inside is `width:100%;height:auto`, so % positions track the art at every
  width.
- **Controls are blocks**: a `button` per knob, key or pad, placed in % over the art, each with a class hook and an
  `aria-label`. Readouts (a display, a score) are text blocks the script updates. A visualiser is a `canvas` the
  script creates inside a sized block.
- **Behaviour is one JavaScript client script** that finds the hooks by class; keyframes and the styles of what it
  creates go in a CSS client script. Sound starts on the first tap (browsers block it before), with Web Audio or
  Tone.js from a CDN. Keyboard keys mirror the buttons, and motion stops under `prefers-reduced-motion`.

The radio, in markup (`$toy-ink`, `$toy-paper` and `$toy-accent` stand for your tokens' handles) and its script:

```
$key {position:absolute;top:63%;width:17%;aspect-ratio:1;border-radius:50%;border:3px solid $toy-ink;background-color:$toy-accent;cursor:pointer;transition:transform .12s ease} :active{transform:scale(.94)} :focus-visible{outline:3px solid $toy-ink;outline-offset:4px}
div {display:flex;flex-direction:column;align-items:center;background-color:$toy-paper;min-height:100vh} // body
  section {width:100%;display:flex;justify-content:center;padding:48px 24px} // Stage
    div {position:relative;width:720px;max-width:100%} // Radio
      img [src=/files/tumble-radio.webp alt="A chunky orange radio with three round station keys"] {display:block;width:100%;height:auto}
      p.toy-display "TUMBLE 88" {position:absolute;left:31%;top:23%;width:38%;margin:0px;text-align:center;font-family:VT323;font-size:30px;color:#9dff8a} m{font-size:18px}
      button.toy-key $key [aria-label="Station 88" data-station=0] {left:17%}
      button.toy-key $key [aria-label="Station 92" data-station=1] {left:41%}
      button.toy-key $key [aria-label="Station 96" data-station=2] {left:65%}
```

```js
const stations = [
	{ name: "TUMBLE 88", notes: [262, 330, 392] },
	{ name: "TUMBLE 92", notes: [294, 370, 440] },
	{ name: "TUMBLE 96", notes: [220, 277, 330] },
];
const display = document.querySelector(".toy-display");
let audio;

function play(index) {
	audio ??= new AudioContext();
	const station = stations[index];
	display.textContent = station.name;
	station.notes.forEach((frequency, i) => beep(frequency, audio.currentTime + i * 0.18));
}

function beep(frequency, at) {
	const tone = audio.createOscillator();
	const volume = audio.createGain();
	tone.frequency.value = frequency;
	volume.gain.setValueAtTime(0.2, at);
	volume.gain.exponentialRampToValueAtTime(0.001, at + 0.3);
	tone.connect(volume).connect(audio.destination);
	tone.start(at);
	tone.stop(at + 0.3);
}

document.querySelectorAll(".toy-key").forEach((key) => {
	key.addEventListener("click", () => play(Number(key.dataset.station)));
});
document.addEventListener("keydown", (event) => {
	if (["1", "2", "3"].includes(event.key)) play(Number(event.key) - 1);
});
```

## 7. AI tells

Visitors recognise machine-made pages on sight, and one tell makes the whole page read as generated:

- **Copy**: elevate, unlock, seamless, effortless, empower, crafted with care, where X meets Y, more than just, your
  journey starts here, look no further, nestled, curated, vibrant; "not just X, it's Y"; the same three-word cadence
  on every heading ("Fresh. Local. Honest."); Get started / Learn more where a specific verb fits; emoji; em or en
  dashes where a comma, colon or new sentence works.
- **Invented proof**: never make up statistics, ratings, review counts, testimonials, client logos or awards. Leave
  them out, or use marked placeholders and tell the human what to replace.
- **Layout**: a small uppercase label over every section heading (one on the page at most); a hero of badge,
  headline, subtitle and two buttons; three equal icon cards as the features; image and text rows zigzagging down the
  page; a stats band (10K+, 99%, 24/7); every section the same centred column with only the background changing.
- **Surface**: a warm off-white ground with a terracotta or rust accent and sage beside it; purple-to-pink gradients;
  gradient headline text; glass cards; glowing blobs as backgrounds; an icon in a tinted rounded square before every
  item; one rounded card with a soft shadow on everything; sparkle icons.

An element the brand genuinely needs is not a tell. The test is whether it is there because this business needs it
or because pages like it usually have it.

## 8. Check it

Screenshot the draft at desktop and mobile after each build or change, and in dark mode when its tokens flip; on
frappe.page, `screenshot_page`. Fix what it shows before you finish: text the screenshot note calls too faint, a band
that renders empty, a block that overflows or overlaps on mobile, a font that fell back, an image that didn't load.
A screenshot can't show a click or a sound: tell the human what you wired and how to try it.
