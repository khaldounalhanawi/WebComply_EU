from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, computed_field


class RequestEntry(BaseModel):
	"""One request the browser sent, with the answer it got. The
	recorder adds one entry per request."""

	url: str
	domain: str  # registrable domain, e.g. `google-analytics.com`
	resource_type: str  # document, script, image, xhr, fetch, ...
	method: str
	time: datetime  # UTC, when the browser sent it
	status: int | None = None  # None: no answer (yet), or the request failed
	failure: str | None = None  # e.g. `net::ERR_BLOCKED_BY_CLIENT`
	third_party: bool | None = None  # set when the first look is taken, against the final site
	# the names in its Cookie header, read once the answer came; None: not known (no answer when read, or the
	# page closed first)
	cookies_sent: list[str] | None = None


class CookieEntry(BaseModel):
	"""One cookie in the browser at the moment of the first look."""

	name: str
	value: str  # raw value (user's choice): may hold IDs, so scan folders stay private
	domain: str
	path: str
	expires: datetime | None  # None: session cookie
	http_only: bool
	secure: bool
	same_site: str
	third_party: bool


class FrameEntry(BaseModel):
	"""An iframe on the page: its address and the text it shows
	(consent banners often live in one)."""

	url: str
	text: str | None  # None: the frame could not be read (gone, or still navigating)


class DownloadEntry(BaseModel):
	"""A file the site tried to send. Kept only when `allow_downloads`
	is on (saved and hashed in step 3)."""

	file_name: str
	url: str
	time: datetime  # UTC
	kept: bool  # False: cancelled, because downloads are off
	file: str | None = None  # saved copy in the scan folder, e.g. `downloads/01_data.bin.download`
	size: int | None = None  # bytes
	sha256: str | None = None


class PopupEntry(BaseModel):
	"""A popup window the site tried to open. A note for the report,
	not a rule result (no rule covers it)."""

	url: str  # where the popup was going
	time: datetime  # UTC
	blocked: bool  # True: stopped before loading; False: it opened (e.g. after a real click) and was closed at once


class FirstLook(BaseModel):
	"""What the first visit to the site showed, before any click. Node
	1 fills it; the gate (node 2) reads it."""

	attempts: int
	error: str | None = None  # why the page could not be opened; None when it loaded
	status: int | None = None  # HTTP status of the main document
	final_url: str | None = None  # where the page ended up, after redirects
	redirect_chain: list[str] = []  # every address the main page passed through, typed URL first; also when it failed
	redirected_to_site: str | None = None  # set when the page ended on another site (report: IMPORTANT)
	t_load: datetime | None = None  # load event (UTC), or when waiting for it gave up
	load_event_fired: bool = False  # False: the load event did not come within the timeout
	network_idle: bool = False  # False: the network was still busy after `traffic_wait_s`
	t_snapshot: datetime | None = None  # when cookies and requests below were read (UTC)
	title: str | None = None
	text: str | None = None  # visible text of the page, including open shadow roots
	# Visible text of large overlays (fixed/sticky or layered elements covering >= 30% of the viewport), e.g. a
	# consent banner or a challenge box. None: no large overlay; empty: an overlay without readable text.
	overlay_text: str | None = None
	frames: list[FrameEntry] = []
	cookies: list[CookieEntry] = []
	requests: list[RequestEntry] = []  # every request from the first one up to `t_snapshot`
	downloads: list[DownloadEntry] = []
	popups: list[PopupEntry] = []
	html: str | None = Field(default=None, exclude=True)  # large: written to `html_file`
	screenshot: bytes | None = Field(default=None, exclude=True)  # PNG of the viewport, written to `screenshot_file`
	html_file: str | None = None  # paths inside the scan folder
	screenshot_file: str | None = None
	har_file: str | None = None  # network recording of this attempt; response bodies lie next to it

	@computed_field
	@property
	def loaded(self) -> bool:
		"""True when the page was opened; False when `error` says why
		not."""
		return self.error is None

	@computed_field
	@property
	def third_party_requests(self) -> int:
		"""How many requests went to other sites than the final one
		(gate V4)."""
		return sum(1 for entry in self.requests if entry.third_party)

	@computed_field
	@property
	def third_party_domains(self) -> list[str]:
		"""The other sites the page contacted, sorted."""
		domains = {entry.domain for entry in self.requests if entry.third_party}
		return sorted(domains)


class LlmUsage(BaseModel):
	"""Requests, tokens and seconds of one LLM step with all its
	attempts, or a sum of several."""

	requests: int = 0
	input_tokens: int = 0
	output_tokens: int = 0
	duration_s: float = 0.0

	def plus(self, other: "LlmUsage") -> "LlmUsage":
		"""The sum of this usage and `other`."""
		return LlmUsage(
			requests=self.requests + other.requests,
			input_tokens=self.input_tokens + other.input_tokens,
			output_tokens=self.output_tokens + other.output_tokens,
			duration_s=round(self.duration_s + other.duration_s, 2),
		)


class LlmStepUsage(BaseModel):
	"""The LLM usage of one step and model, added up over a run."""

	step: str  # e.g. "gate V5"
	model: str
	calls: int = 0
	usage: LlmUsage = Field(default_factory=LlmUsage)


class LlmCallRecord(BaseModel):
	"""Record of one LLM call for the evidence: what was sent and what
	came back (gate V5; later other LLM steps)."""

	model: str  # e.g. `anthropic:claude-haiku-5-5`
	prompt_hash: str  # SHA-256 of the instructions, so a changed prompt shows up in the evidence
	prompt: str  # the exact text sent (host, status, cleaned and shortened page text)
	label: Literal["normal", "error", "captcha", "blocked", "unclear"] | None = None  # None: no answer
	short_reason: str | None = None  # the LLM's one-line reason
	error: str | None = None  # why there is no answer (no key, timeout, rate limit, malformed answer, ...)
	usage: LlmUsage = Field(default_factory=LlmUsage)


class GateResult(BaseModel):
	"""The validity gate's answer (node 2): did the first look see the
	real site?"""

	status: Literal["valid", "captcha", "blocked"]  # blocked also covers error pages and pages that did not load
	rule: str | None = None  # the rule that decided, e.g. `V2`; None: the page did not load, or nothing was found
	reason: str  # e.g. "V2: Cloudflare challenge page"
	vendor: str | None = None  # bot protection, when known
	gate_unsure: bool = False  # valid, but not confirmed (V4, V5u, V5 off or failed): a human checks the screenshot
	llm: LlmCallRecord | None = None  # None: V5 did not run (page already decided, cost saver, or AI off)


CaptchaOutcome = Literal[
	"skipped",
	"no_human",
	"deferred",
	"no_captcha_on_reload",
	"captcha_on_reload",
	"solved",
	"captcha_after_human",
	"not_solved_in_time",
	"window_closed",
]


class CaptchaStep(BaseModel):
	"""What node 3 did with a site the gate called captcha.
	`ScanRecord.first_look` and `gate` always describe the latest
	look; the looks that showed a captcha before it are kept here as
	evidence."""

	outcome: CaptchaOutcome
	# skipped: `--captcha skip`; no_human: `ask`, but headless or no terminal; deferred: written to the pending file;
	# no_captcha_on_reload: the fresh load at the end of the batch showed none, no human needed;
	# captcha_on_reload: it did, and the human step has not ended (yet); solved: the page after the human step has
	# no captcha; captcha_after_human: "captcha still there after the human step"; not_solved_in_time: the wait ran
	# out; window_closed: the person closed the browser window during the wait
	first_gate: GateResult  # the gate's answer that sent the site here (vendor, reason)
	reload_gate: GateResult | None = None  # the gate's answer on the fresh load, when a human was asked after it
	captcha_looks: list[FirstLook] = []  # earlier looks that showed the captcha, oldest first
	human_assisted: bool = False  # a person was asked to solve it; stays true when the page after it is valid
	started_at: datetime | None = None  # when the person was asked (UTC)
	ended_at: datetime | None = None  # when the wait ended (UTC)
	ended_by: Literal["navigation", "done", "timeout", "window_closed"] | None = None  # what ended the wait
	# Names of the cookies in the browser when the new first look began (the solve navigation, or `done`): set while
	# the captcha was solved, so C1 / C2 must not count them against the site
	cookies_from_captcha: list[str] = []


class BoundingBox(BaseModel):
	"""Where an element sits on the screen, in CSS pixels from the top
	left of the viewport."""

	x: float
	y: float
	width: float
	height: float


# Why a banner element is not on the screen (N2): display none or in a hidden parent; visibility hidden; opacity 0;
# no width or height; outside the viewport.
HiddenReason = Literal["not_rendered", "invisible", "transparent", "zero_size", "off_screen"]


class BannerButton(BaseModel):
	"""A button or link inside a banner, as Chromium's accessibility
	tree has it, or as the page code has it when the tree doesn't."""

	role: str  # `button` or `link`
	name: str  # its accessible name, which can differ from its text (a longer `aria-label`)
	box: BoundingBox
	text: str = ""  # the text it shows; empty for an icon
	# page_code: clickable in the page but not a button or link in the tree (`aria-hidden`, a `<div onclick>`)
	found_in: Literal["tree", "page_code"] = "tree"


# detector: the quick check (node 5); cmp_rules: autoconsent's rules (node 6 step 1); deep_search: node 6 step 2;
# accessibility_tree: node 6 step 3. llm_vision: the vision check (node 7), when nothing else found one
FoundBy = Literal["detector", "cmp_rules", "deep_search", "accessibility_tree", "llm_vision"]


class BannerHit(BaseModel):
	"""A consent banner seen on the screen (node 5; later also node 6
	and node 7)."""

	found_by: FoundBy
	# a known consent tool's selector, an autoconsent rule, cookie words + a consent button (in the page's code or in
	# Chromium's accessibility tree), or the vision LLM
	method: Literal["cmp_selector", "cmp_rule", "keywords", "accessibility_tree", "vision"]
	cmp: str | None = None  # the consent tool or autoconsent rule name, e.g. `OneTrust`; None for a keyword hit
	# the CSS selector that matched (an autoconsent chain through shadow roots / iframes joined by ` >> `)
	selector: str | None = None
	element: str  # short description of the element, e.g. `div#onetrust-banner-sdk.otFlat`
	frame_url: str | None = None  # the iframe the banner text is in; None: the page itself
	bounding_box: BoundingBox  # on the screen; for a banner inside an iframe, the iframe's box
	text: str  # the start of the banner's text
	hidden: HiddenReason | None = None  # why it is not on the screen; None: it is (only a hidden banner has one)
	buttons: list[BannerButton] = []  # its buttons and links with their boxes; filled by the accessibility-tree finder


class ButtonSeen(BaseModel):
	"""One button of a banner as the vision call (node 7) saw it.
	Screenshot pixels are CSS pixels here."""

	name: str | None = Field(
		description="The button's name copied exactly from the accessibility tree; null if the tree does not have it."
	)
	label: str = Field(description="The text on the button as shown on the screenshot.")
	box: BoundingBox = Field(description="The button on the screenshot, in pixels from its top left corner.")


class VisionAnswer(BaseModel):
	"""The vision LLM's answer (structured output, node 7). `seen`
	comes first, so the model says what is on the screen before it
	picks a verdict (models write the fields in order)."""

	seen: str = Field(
		description="First, one line: which layer or popup is on top of the page, if any, and what it is about."
	)
	verdict: Literal["consent_banner", "no_consent_banner", "error_page", "unclear"] = Field(
		description=(
			"consent_banner: a layer asking to accept or refuse cookies or tracking. no_consent_banner: the real page, "
			"with no such layer (other popups don't count). error_page: no real page. unclear: you can't tell."
		)
	)
	accept: ButtonSeen | None = None  # the buttons only for a consent banner, each only if its first layer shows it
	reject: ButtonSeen | None = None
	settings: ButtonSeen | None = None
	short_reason: str = Field(description="One line, at most 100 characters.")


class TreeSent(BaseModel):
	"""How much of one accessibility file went into the vision
	call."""

	file: str  # e.g. `accessibility/01_page.yaml`
	sent_chars: int
	cut_chars: int  # left out to stay within the size limit


# Why the vision call's answer needs a human: the model said unclear; it said error_page but the page looks real
# (planted text can't end a real scan); it saw no consent banner, but the accessibility tree holds one (below the
# window, or hidden: the visitor did not see it); or there is no usable answer (failed twice, or a box off the
# screenshot).
VisionUnsure = Literal["unclear", "disagreed", "tree_disagrees", "not_available"]


class ButtonFound(BaseModel):
	"""A button the vision check named, found in the page by its role
	and exact name: its real box (node 7)."""

	role: Literal["accept", "reject", "settings"]
	name: str  # the accessible name the model copied from the tree
	box: BoundingBox  # on the screen, read from the page (the model's own box is only a fallback)
	frame_url: str | None = None  # the iframe it is in; None: the page itself


class VisionResult(BaseModel):
	"""Record of the vision call (node 7) for the evidence: what was
	sent, what came back, and whether it is sure."""

	model: str  # e.g. `anthropic:claude-haiku-5-5`
	prompt_hash: str  # SHA-256 of the instructions, so a changed prompt shows up in the evidence
	prompt: str  # the exact text sent with the screenshot (host, size, cleaned and cut accessibility trees)
	screenshot_file: str | None = None  # the screenshot sent, e.g. `screenshots/05_vision.png`
	trees: list[TreeSent] = []
	answer: VisionAnswer | None = None  # None: no usable answer
	error: str | None = None  # why there is no answer (no key, timeout, malformed answer, box off the screenshot, ...)
	unsure: VisionUnsure | None = None  # set: a human checks the screenshot; None: the answer stands
	# the part of the full accessibility tree that holds cookie words and an answer button, when the model saw no
	# consent banner (`tree_disagrees`), e.g. `accessibility/01_page.yaml: - region "Cookie notice":`
	tree_hint: str | None = None
	buttons_found: list[ButtonFound] = []  # the named buttons of a consent banner, found in the page
	usage: LlmUsage = Field(default_factory=LlmUsage)


# Why "no banner found" is not confirmed and a human checks the screenshot: the vision call's reason, or AI was off
# (no call made).
BannerUnsure = Literal["unclear", "disagreed", "tree_disagrees", "not_available", "ai_off"]


class AccessibilityFile(BaseModel):
	"""The accessibility tree of one frame (roles, names, nesting), as
	Playwright's ARIA snapshot (YAML)."""

	frame_url: str | None  # None: the page itself; the tree of a page does not go into its iframes
	file: str  # inside the scan folder, e.g. `accessibility/01_page.yaml`


class BannerSearch(BaseModel):
	"""What the banner detector (node 5) looked for after a valid
	gate, and what it saw."""

	started_at: datetime  # UTC, right after the gate
	ended_at: datetime | None = None  # UTC: when the search ended, its files written
	hit: BannerHit | None = None  # None: no banner seen within `banner_long_wait_s`
	found_after_s: float | None = None  # seconds from `started_at` to the check that found it
	# quick: within the first 5 s (node 5); long: after (node 6); vision: the vision check after the wait (node 7)
	phase: Literal["quick", "long", "vision"] | None = None
	screenshot_file: str | None = None  # the screen when the banner was found
	# N2: no banner on the screen, but one in the page code (a known tool's element, or cookie words with a consent
	# button), checked once after the wait. Rules C2/C3 may still read it.
	hidden_banner: BannerHit | None = None
	accessibility_files: list[AccessibilityFile] = []  # accessibility tree at the end of the search, one per frame
	error: str | None = None  # why the search stopped (the page went away), when it did
	cmp_rules: str | None = None  # the autoconsent rules checked, e.g. "autoconsent v18.9.0"; None: not used
	vision: VisionResult | None = None  # the vision check (node 7), when nothing was on the screen; None: not called
	banner_unsure: BannerUnsure | None = None  # set: "no banner found" is not confirmed, a human checks the screenshot


# What a banner's button or link does, read from its name with the EN / DE label lists (node 8a). save: confirms the
# choices ticked in the banner; privacy: a link to the privacy or cookie policy.
ButtonMeaning = Literal["reject", "save", "settings", "accept", "privacy", "other"]


class ButtonRead(BaseModel):
	"""The button LLM's meaning for one button it was asked about."""

	number: int = Field(description="The number in square brackets before the button.")
	meaning: ButtonMeaning | Literal["unclear"]


class ButtonAnswer(BaseModel):
	"""The button LLM's answer (structured output)."""

	buttons: list[ButtonRead]
	short_reason: str = Field(description="One line, at most 100 characters.")


class ButtonCall(BaseModel):
	"""Record of the button LLM's call (node 8a) for the evidence:
	what was sent and what came back."""

	model: str  # e.g. `anthropic:claude-haiku-5-5`
	prompt_hash: str  # SHA-256 of the instructions, so a changed prompt shows up in the evidence
	prompt: str  # the exact text sent (the start of the banner's text and its numbered buttons)
	answer: ButtonAnswer | None = None  # None: no answer
	error: str | None = None  # why no meaning was taken from it (no key, timeout, malformed or unusable answer, ...)
	usage: LlmUsage = Field(default_factory=LlmUsage)


class LayerButton(BaseModel):
	"""A button or link on the banner's first layer (node 8a)."""

	role: str  # `button` or `link`
	name: str  # its accessible name
	text: str = ""  # the text it shows; empty for an icon
	meaning: ButtonMeaning  # from its text, else from its name
	meaning_from: Literal["labels", "llm"] = "labels"  # the label lists, or the button LLM when no list knew it
	box: BoundingBox
	on_screen: bool  # its middle is inside the viewport: seen without scrolling the page
	frame_url: str | None = None  # the iframe it is in; None: the page itself
	found_in: Literal["tree", "page_code"] = "tree"  # see `BannerButton.found_in`


class SettingsTarget(BaseModel):
	"""The first layer's settings button as 8a matched it, so 8d can
	find it again in a fresh context."""

	role: str  # `button` or `link`
	name: str  # its accessible name
	text: str = ""  # the text it shows
	frame_name: str | None = None  # the iframe's name, else its id; None: the page itself
	frame_url: str | None = None  # the iframe's address; None: the page itself
	banner_found_by: FoundBy  # the banner's anchor: what found it, and the known tool's selector or rule if one did
	banner_cmp: str | None = None
	banner_selector: str | None = None
	tag: str | None = None  # None: the element could not be read
	element_id: str | None = None
	classes: list[str] = []
	href: str | None = None  # only a real link to another page (http or https, not `#` on the same page)


class FirstLayer(BaseModel):
	"""The banner's first layer before any click: its buttons and
	links, and what each one does (node 8a)."""

	measured_at: datetime  # UTC
	# Chromium's accessibility tree of the page, or the accessibility snapshot of the banner's iframe; None: not read
	read_from: Literal["page_tree", "iframe"] | None = None
	buttons: list[LayerButton] = []  # those whose middle is inside the banner's box, in page order
	error: str | None = None  # why the layer could not be read
	# asked when the label lists found no reject or no settings button, about the buttons no list knew
	button_llm: ButtonCall | None = None
	settings_target: SettingsTarget | None = None  # None: no settings button, so C6 is N/A


class ControlStyle(BaseModel):
	"""How a first-layer button or link is drawn, as the browser
	computed it (node 10a). Colours are CSS strings, e.g.
	`rgb(0, 0, 0)` or `rgba(0, 0, 0, 0.5)`."""

	role: str  # `button` or `link`, as in `FirstLayer.buttons`
	name: str  # its accessible name, as in `FirstLayer.buttons`
	frame_url: str | None = None  # the iframe it is in; None: the page itself
	tag: str  # e.g. `button`, `a`, `div`
	text: str  # its visible text, which can differ from its accessible name
	color: str  # the text colour
	# its own background colour, or the first non-transparent one of a parent behind it; None: no element has one
	# (the page's default, usually white)
	background_color: str | None
	background_from: str | None  # `self`, or the parent the colour came from, e.g. `div#onetrust-banner-sdk`
	background_image: bool  # an image or gradient on the way there: the colour may not be what is seen
	border_width: float  # of its widest side, in CSS pixels
	border_style: str  # of that side, e.g. `solid`, `none`
	border_color: str  # of that side
	padding: list[float]  # top, right, bottom, left, in CSS pixels
	font_size: float  # in CSS pixels
	font_weight: str  # e.g. `400`, `700`
	opacity: float  # its own opacity times every parent's
	# the element at its middle is this control or inside it: nothing covers it in its own frame (False off the screen)
	on_top: bool


class BannerDom(BaseModel):
	"""The banner's page code and how its first layer is drawn, read
	before any click (node 10a)."""

	measured_at: datetime  # UTC
	html_file: str | None = None  # the banner's HTML, e.g. `banner.html.txt`; None: its element was not found
	opacity: float | None = None  # the banner element's opacity times every parent's
	controls: list[ControlStyle] = []  # one per first-layer button found again, in the first layer's order
	missing: list[str] = []  # names of first-layer buttons that were gone when measured
	error: str | None = None  # why nothing could be measured


SnapshotName = Literal["before_click", "after_reject", "after_reload", "after_save"]


REFUSED_STATUSES = (403, 429)  # forbidden, too many requests: how bot protection refuses a request


class ConsentModeType(BaseModel):
	"""One consent type in Google's consent store (`ad_storage`,
	`analytics_storage`, …): True = granted, None = not set."""

	default: bool | None = None
	update: bool | None = None


class GoogleSignal(BaseModel):
	"""The consent state a request to Google carried in its address."""

	url: str
	gcs: str | None = None  # e.g. `G100`: ad storage denied, analytics storage denied
	gcd: str | None = None  # kept raw: its letter code is not published by Google
	ad_storage: bool | None = None  # from `gcs`
	analytics_storage: bool | None = None  # from `gcs`


class ConsentMode(BaseModel):
	"""Google Consent Mode at one snapshot: the page's consent store
	(`google_tag_data.ics`, undocumented) and the state Google's
	requests in the snapshot's window carried (`gcs`, `gcd`)."""

	store_found: bool = False
	types: dict[str, ConsentModeType] = {}
	used_default: bool = False  # a default was set
	used_update: bool = False  # an update was sent
	set_late: bool = False  # Google's `wasSetLate`: the default came after a tag had read the state
	signals: list[GoogleSignal] = []
	error: str | None = None  # why the store could not be read


class NetworkSnapshot(BaseModel):
	"""The cookies at one named moment of the navigator, and the
	requests sent since the previous snapshot (node 11)."""

	name: SnapshotName
	taken_at: datetime  # UTC: when the cookies were read and the window closed
	# its window: from the previous snapshot, or the start of the look, up to `taken_at`
	requests: list[RequestEntry] = []
	cookies: list[CookieEntry] = []
	screenshot_file: str | None = None
	consent_mode: ConsentMode | None = None
	error: str | None = None  # why the snapshot is incomplete

	@computed_field
	@property
	def refused_requests(self) -> int:
		"""How many of the site's own requests in this window were
		refused (HTTP 403 or 429): a sign that its bot protection
		flagged the scanner, so later traffic may be incomplete."""
		return sum(1 for entry in self.requests if entry.third_party is False and entry.status in REFUSED_STATUSES)


class NavAction(BaseModel):
	"""One action of the navigator on the page (node 9)."""

	action: Literal["click"]
	target: str  # the button's accessible name, as in `FirstLayer.buttons`
	meaning: ButtonMeaning
	# coordinates: a mouse click at the middle of the button's DOM node in the page, after scrolling it into view;
	# locator: Playwright's click on the locator 8a found the button in its iframe with (role and exact name)
	method: Literal["coordinates", "locator"]
	point: tuple[float, float] | None = None  # where the mouse clicked, for `coordinates`
	at: datetime  # UTC, right before the click
	clicked: bool  # the click was made; whether it closed the banner is `ActionLog.banner_closed`
	error: str | None = None  # why it was not made


class ReloadStep(BaseModel):
	"""The one reload after the reject (node 8c): measured, never
	clicked."""

	started_at: datetime  # UTC
	loaded_at: datetime | None = None  # UTC: the reloaded document arrived; `after_reload` is 5 s after it
	status: int | None = None  # HTTP status of the reloaded document
	# the gate's plain checks (V1–V4, no LLM) on the reloaded page, at `after_reload`. Not valid: the site refused the
	# scanner (e.g. its bot protection answered 403), so the banner was not checked and the reload is not judged
	gate: GateResult | None = None
	# a banner on the screen again at the `after_reload` snapshot (one check, no click): the reject was not remembered
	banner: BannerHit | None = None
	error: str | None = None  # why the reload failed, or why the banner was not checked


class ActionLog(BaseModel):
	"""What the navigator did on the first layer and whether the
	reject click closed the banner (nodes 8b, 9). Whether the site
	respected the reject is C5's judgment."""

	actions: list[NavAction] = []  # in the order made
	banner_closed: bool | None = None  # None: no click made
	checked_at: datetime | None = None  # UTC: when the banner was seen closed, or when the wait for it ended
	clicks_to_reject: int | None = None  # clicks until the banner closed; None: it did not close
	clicks_to_accept: int | None = None  # counted, not clicked: 1 when accept is on the first layer; None: it isn't
	screenshot_file: str | None = None  # the screen after the click
	error: str | None = None  # why no click was made, or why the log is incomplete
	reload: ReloadStep | None = None  # only when the reject click closed the banner (node 8c)


class ConsentRecord(BaseModel):
	"""The choice a consent tool stored after "Save" in the settings
	layer (node 8d-3), as the tool itself reports it."""

	# tcf: the page's TCF interface (`__tcfapi("getTCData")`); onetrust: its `OptanonConsent` cookie; cookiebot: its
	# `CookieConsent` cookie
	tool: Literal["tcf", "onetrust", "cookiebot"]
	# per purpose, consent given: TCF purpose numbers ("1" to "11"), OneTrust group ids ("C0002"), Cookiebot categories
	# ("statistics")
	purposes: dict[str, bool] = {}
	legitimate_interests: dict[str, bool] = {}  # tcf: per purpose, legitimate interest not objected to
	vendor_consents: int | None = None  # tcf: vendors with consent
	vendor_legitimate_interests: int | None = None  # tcf: vendors with legitimate interest
	cmp_id: int | None = None  # tcf: the registered id of the consent tool
	raw: str  # the TC string, or the cookie's value


class SettingsLayer(BaseModel):
	"""The settings layer, opened in a fresh context after the reject
	path (node 8d). Never touches the reject path's facts."""

	target: SettingsTarget  # the settings button 8a described
	started_at: datetime  # UTC, after the pause
	loaded_url: str  # the site's address, or the settings link's when it leads to another page
	final_url: str | None = None  # after redirects
	status: int | None = None  # HTTP status of the loaded document
	gate: GateResult | None = None  # the gate's plain checks (V1–V4, no LLM); not valid: the layer was not reached
	# recorded: found again by its recorded role and name; href: its link loaded directly (no click); full_search: the
	# banner search and 8a once more; None: not found
	matched_by: Literal["recorded", "href", "full_search"] | None = None
	click: NavAction | None = None  # None: no button to click, or its link was loaded directly
	# what the click opened, within 3 s: a new or changed dialog (or banner), a new iframe, a new page; none: nothing
	opened_as: Literal["dialog", "iframe", "navigation", "none"] | None = None
	layer_frame_url: str | None = None  # the iframe the layer is in; None: the page itself
	screenshot_file: str | None = None  # the screen with the layer open
	# the save test (8d-3): "Save" clicked without changing anything, found by the label lists or the button LLM
	save_click: NavAction | None = None
	save_click_screenshot: str | None = None  # the screen when the save click could not be made
	save_found_by: Literal["labels", "llm"] | None = None
	save_llm: ButtonCall | None = None  # the button LLM's call, when the lists found no single save button
	after_save: NetworkSnapshot | None = None  # 5 s after the save click: cookies, and the requests since the click
	consent_records: list[ConsentRecord] = []
	har_file: str | None = None  # this context's own network recording
	downloads: list[DownloadEntry] = []  # files the site tried to send in this context
	popups: list[PopupEntry] = []  # popups it tried to open in this context
	error: str | None = None  # e.g. "settings layer not reached: …"


class ScanRecord(BaseModel):
	"""The facts of one scan, written to `scan_record.json` and sealed
	by node 13. Nodes 1–12 add their own fields; judgments (verdict,
	rule results, findings) go to `result.json` and later files
	outside the seal."""

	scan_id: str
	url: str
	site_domain: str
	scan_dir: Path
	started_at: datetime
	first_look: FirstLook | None = None
	gate: GateResult | None = None
	captcha: CaptchaStep | None = None  # set only when the gate said captcha (node 3)
	banner: BannerSearch | None = None  # set only when the latest look passed the gate (node 5)
	first_layer: FirstLayer | None = None  # set only when a banner was on the screen (node 8a)
	banner_dom: BannerDom | None = None  # set only when the first layer was read (node 10a)
	snapshots: list[NetworkSnapshot] = []  # in the order taken (node 11); none without a first layer to click on
	action_log: ActionLog | None = None  # set only when the first layer was read (nodes 8b, 9)
	settings_layer: SettingsLayer | None = None  # set only when the first layer had a settings button (node 8d)


# The verdict on a scan (node 4, or the judge: node 15). Not a fact: it lives in `result.json`, outside the seal.
ScanStatus = Literal["complete", "partial", "INCONCLUSIVE", "pending"]
RuleState = Literal["PASS", "FAIL", "WARN", "N/A", "INCONCLUSIVE"]
# Why a scan never saw the real site (INCONCLUSIVE), or why it is not judged yet (pending: `captcha_deferred`).
ReasonCode = Literal[
	"not_loaded",
	"http_error",
	"bot_wall",
	"error_page",
	"captcha_skipped",
	"captcha_unsolved",
	"captcha_window_closed",
	"captcha_after_human",
	"vision_error_page",
	"captcha_deferred",
]


class RuleResult(BaseModel):
	"""The judge's decision on one rule (node 15), with what it
	measured and the evidence it rests on."""

	state: RuleState
	reason: str  # readable, e.g. "reject text 3.1:1 against its background, below 4.5:1"
	measured: dict[str, float | str | bool | None] = {}  # e.g. {"contrast": 3.1}
	threshold: dict[str, float] = {}  # from `rules.yaml`, e.g. {"min_contrast": 4.5}
	evidence: list[str] = []  # button names, cookie names, files in the scan folder
	sources: list[str] = []  # source IDs from `rules.yaml`


class ScanResult(BaseModel):
	"""The verdict on one scan, written to `result.json` next to the
	sealed files. It can be judged again (e.g. after a `rules.yaml`
	change) without touching the evidence, and cites the seal hash of
	the facts it is based on."""

	scan_id: str
	url: str
	status: ScanStatus
	reason_code: ReasonCode | None = None  # None: the scan saw the real site
	reason: str  # readable, e.g. "V2: Akamai 'Access Denied' page"
	rules: dict[str, RuleResult] = {}  # rule ID -> decision; empty while the scan is pending
	rules_version: int | None = None  # the `rules.yaml` version judged against; None while pending
	decided_at: datetime  # UTC
	seal_hash: str | None = None  # SHA-256 of `SHA256SUMS`, set once node 13 has sealed the folder
	# Pointers to the evidence behind the verdict, all in `scan_record.json` or the scan folder
	screenshot_file: str | None = None  # the latest look's screenshot
	gate_rule: str | None = None  # e.g. `V2`
	vendor: str | None = None  # bot protection, when known
	llm_label: str | None = None  # V5's label, when it decided
	captcha_outcome: CaptchaOutcome | None = None  # what node 3 did, for a captcha site
