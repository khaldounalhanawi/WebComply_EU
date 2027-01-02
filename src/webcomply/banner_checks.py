import html
import re

from webcomply.records import BoundingBox, ButtonMeaning, ControlStyle, LayerButton, RuleResult, ScanRecord
from webcomply.rule_book import RuleEntry

COLOUR = re.compile(r"rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?\)")
WHITE = (255.0, 255.0, 255.0)
# A privacy policy, not an imprint: narrower than 8a's privacy list, which also knows "Impressum"
PRIVACY_POLICY = re.compile(
	r"privacy|data protection|datenschutz|confidentialit|cookie[ -]?(policy|richtlinie|erklärung|hinweise)",
	re.IGNORECASE,
)
LINK = re.compile(r"<a\b[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
TAG = re.compile(r"<[^>]+>")
CODE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)  # an `<a` inside a script is no link

type Rgb = tuple[float, float, float]


def find_button(record: ScanRecord, meaning: ButtonMeaning) -> LayerButton | None:
	"""The first-layer button with this meaning the visitor sees: the
	first one on the screen, else the first; None without one."""
	layer = record.first_layer
	if layer is None:
		return None
	buttons = [button for button in layer.buttons if button.meaning == meaning]
	on_screen = [button for button in buttons if button.on_screen]
	if on_screen:
		return on_screen[0]
	return buttons[0] if buttons else None


def require_button(record: ScanRecord, meaning: ButtonMeaning) -> LayerButton:
	"""`find_button` for a check whose `needs` already made sure the
	button exists."""
	button = find_button(record, meaning)
	if button is None:
		raise ValueError(f"no {meaning} button: the rule's needs should have stopped the check")
	return button


def find_style(record: ScanRecord, button: LayerButton) -> ControlStyle | None:
	"""The measured style of a first-layer button (10a); None when it
	was not measured."""
	dom = record.banner_dom
	if dom is None:
		return None
	for style in dom.controls:
		if (style.role, style.name, style.frame_url) == (button.role, button.name, button.frame_url):
			return style
	return None


def describe_button(button: LayerButton) -> str:
	"""How the report names a button: its shown text, else its name."""
	return f'{button.meaning} "{button.text or button.name}"'


def read_colour(text: str, behind: Rgb = WHITE) -> Rgb | None:
	"""A computed `rgb()` / `rgba()` colour as drawn over `behind`;
	None for any other format."""
	found = COLOUR.fullmatch(text.strip())
	if found is None:
		return None
	red, green, blue, alpha = found.groups()
	opacity = float(alpha) if alpha is not None else 1.0
	mixed = [
		opacity * float(value) + (1 - opacity) * base for value, base in zip((red, green, blue), behind, strict=True)
	]
	return mixed[0], mixed[1], mixed[2]


def find_luminance(colour: Rgb) -> float:
	"""Relative luminance of an sRGB colour (WCAG 2.2)."""
	linear = []
	for channel in colour:
		value = channel / 255
		linear.append(value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
	return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def measure_contrast(style: ControlStyle) -> float | None:
	"""Contrast of a button's text against its background (WCAG
	ratio, 1–21); None when a colour can't be read."""
	if style.background_color is None:
		return None
	background = read_colour(style.background_color)
	if background is None:
		return None
	text = read_colour(style.color, background)
	if text is None:
		return None
	lighter, darker = sorted((find_luminance(text), find_luminance(background)), reverse=True)
	return round((lighter + 0.05) / (darker + 0.05), 2)


def check_c2(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C2: a reject button on the first layer, in view."""
	reject = find_button(record, "reject")
	search = record.banner
	screenshot = [search.screenshot_file] if search is not None and search.screenshot_file else []
	if reject is None:
		layer = record.first_layer
		buttons = layer.buttons if layer is not None else []
		labels = [describe_button(button) for button in buttons]
		return RuleResult(state="FAIL", reason="no reject button on the first layer", evidence=labels + screenshot)
	evidence = [describe_button(reject), *screenshot]
	by_llm = " (its meaning from the button LLM)" if reject.meaning_from == "llm" else ""
	if reject.on_screen:
		return RuleResult(state="PASS", reason=f"reject on the first layer, in view{by_llm}", evidence=evidence)
	reason = f"reject on the first layer, but in view only after scrolling the page{by_llm}"
	return RuleResult(state="WARN", reason=reason, evidence=evidence)


def check_c3a(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C3a: the reject text against its background, at least the
	threshold's contrast."""
	min_contrast = rule.threshold["min_contrast"]
	reject = require_button(record, "reject")
	evidence = [describe_button(reject)]
	style = find_style(record, reject)
	if style is None:
		return RuleResult(state="INCONCLUSIVE", reason="reject's colours were not measured", evidence=evidence)
	contrast = measure_contrast(style)
	measured = {"contrast": contrast, "color": style.color, "background_color": style.background_color}
	if contrast is None:
		reason = "reject's colours could not be read"
		return RuleResult(state="INCONCLUSIVE", reason=reason, measured=measured, evidence=evidence)
	if style.background_image:
		reason = f"reject drawn over an image or gradient: the measured {contrast}:1 may not be what is seen"
		return RuleResult(state="INCONCLUSIVE", reason=reason, measured=measured, evidence=evidence)
	if contrast < min_contrast:
		reason = f"reject text {contrast}:1 against its background, below {min_contrast}:1"
		return RuleResult(state="FAIL", reason=reason, measured=measured, evidence=evidence)
	reason = f"reject text {contrast}:1 against its background, at least {min_contrast}:1"
	return RuleResult(state="PASS", reason=reason, measured=measured, evidence=evidence)


def check_c3b(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C3b: reject not shown as plain text or a link next to a filled
	accept button."""
	reject = require_button(record, "reject")
	accept = require_button(record, "accept")
	evidence = [describe_button(accept), describe_button(reject)]
	reject_style = find_style(record, reject)
	accept_style = find_style(record, accept)
	if reject_style is None or accept_style is None:
		return RuleResult(state="INCONCLUSIVE", reason="accept's or reject's style was not measured", evidence=evidence)
	accept_filled = accept_style.background_from == "self"
	reject_filled = reject_style.background_from == "self"
	reject_border = reject_style.border_width > 0 and reject_style.border_style not in ("none", "hidden")
	measured = {"accept_filled": accept_filled, "reject_filled": reject_filled, "reject_border": reject_border}
	if accept_filled and not reject_filled and not reject_border:
		reason = "accept is a filled button, reject has no background and no border"
		return RuleResult(state="FAIL", reason=reason, measured=measured, evidence=evidence)
	reason = "reject is drawn as a button too" if accept_filled else "accept is not a filled button either"
	return RuleResult(state="PASS", reason=reason, measured=measured, evidence=evidence)


def find_area(box: BoundingBox) -> float:
	"""A box's area in CSS pixels, at least 1 so it can divide."""
	return max(box.width * box.height, 1.0)


def compare_contrast(record: ScanRecord, accept: LayerButton, reject: LayerButton) -> float | None:
	"""Accept's contrast divided by reject's; None when one of them
	can't be measured."""
	accept_style = find_style(record, accept)
	reject_style = find_style(record, reject)
	if accept_style is None or reject_style is None:
		return None
	accept_contrast = measure_contrast(accept_style)
	reject_contrast = measure_contrast(reject_style)
	if accept_contrast is None or reject_contrast is None:
		return None
	return round(accept_contrast / reject_contrast, 2)


def check_c3c(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C3c: accept's area and contrast at most the threshold's ratio
	of reject's."""
	max_ratio = rule.threshold["max_ratio"]
	reject = require_button(record, "reject")
	accept = require_button(record, "accept")
	evidence = [describe_button(accept), describe_button(reject)]
	area_ratio = round(find_area(accept.box) / find_area(reject.box), 2)
	contrast_ratio = compare_contrast(record, accept, reject)
	measured = {"area_ratio": area_ratio, "contrast_ratio": contrast_ratio}
	if area_ratio > max_ratio:
		reason = f"accept's area is {area_ratio}× reject's, more than {max_ratio}×"
		return RuleResult(state="FAIL", reason=reason, measured=measured, evidence=evidence)
	if contrast_ratio is None:
		reason = f"accept's area is {area_ratio}× reject's; their contrast could not be compared"
		return RuleResult(state="INCONCLUSIVE", reason=reason, measured=measured, evidence=evidence)
	if contrast_ratio > max_ratio:
		reason = f"accept's contrast is {contrast_ratio}× reject's, more than {max_ratio}×"
		return RuleResult(state="FAIL", reason=reason, measured=measured, evidence=evidence)
	reason = f"accept's area {area_ratio}× and contrast {contrast_ratio}× reject's, at most {max_ratio}×"
	return RuleResult(state="PASS", reason=reason, measured=measured, evidence=evidence)


def find_banner_privacy_link(record: ScanRecord) -> str | None:
	"""The label of the first-layer link or button that names a
	privacy policy; None without one."""
	layer = record.first_layer
	if layer is None:
		return None
	for button in layer.buttons:
		label = button.text or button.name
		if PRIVACY_POLICY.search(label):
			return label
	return None


def find_page_privacy_link(record: ScanRecord) -> str | None:
	"""The label of the first link in the first look's page code that
	names a privacy policy; None without one."""
	look = record.first_look
	if look is None or look.html_file is None:
		return None
	path = record.scan_dir / look.html_file
	if not path.is_file():
		return None
	page_code = path.read_text(encoding="utf-8", errors="replace")
	markup = CODE.sub(" ", page_code)
	for found in LINK.finditer(markup):
		text = TAG.sub(" ", found.group(1))
		label = " ".join(html.unescape(text).split())
		if PRIVACY_POLICY.search(label):
			return label[:80]
	return None


def check_i1(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""I1 (information only): a privacy policy link in the banner and
	on the page."""
	banner_link = find_banner_privacy_link(record)
	page_link = find_page_privacy_link(record)
	layer = record.first_layer
	banner_read = layer is not None and layer.error is None
	measured = {"banner_link": banner_link, "page_link": page_link}
	if banner_read and banner_link is None:
		return RuleResult(state="WARN", reason="no privacy policy link in the banner", measured=measured)
	if banner_link is None and page_link is None:
		return RuleResult(state="WARN", reason="no privacy policy link found on the page", measured=measured)
	return RuleResult(state="PASS", reason="privacy policy link present", measured=measured)


def check_n2(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""N2: a banner in the page code is also on the screen."""
	search = record.banner
	if search is None:
		return RuleResult(state="INCONCLUSIVE", reason="the banner search did not run")
	if search.hit is not None:
		return RuleResult(state="PASS", reason="banner on the screen")
	hidden = search.hidden_banner
	if hidden is not None:
		reason = f"banner in the page code but not on the screen ({hidden.hidden})"
		return RuleResult(state="WARN", reason=reason, evidence=[hidden.element])
	return RuleResult(state="N/A", reason="no banner in the page code either")
