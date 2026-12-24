from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, computed_field


class RequestEntry(BaseModel):
	"""One request the browser sent, with the answer it got. The recorder adds one entry per request."""

	url: str
	domain: str  # registrable domain, e.g. `google-analytics.com`
	resource_type: str  # document, script, image, xhr, fetch, ...
	method: str
	time: datetime  # UTC, when the browser sent it
	status: int | None = None  # None: no answer (yet), or the request failed
	failure: str | None = None  # e.g. `net::ERR_BLOCKED_BY_CLIENT`
	third_party: bool | None = None  # set when the first look is taken, against the final site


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
	"""An iframe on the page: its address and the text it shows (consent banners often live in one)."""

	url: str
	text: str | None  # None: the frame could not be read (gone, or still navigating)


class DownloadEntry(BaseModel):
	"""A file the site tried to send. Kept only when `allow_downloads` is on (saved and hashed in step 3)."""

	file_name: str
	url: str
	time: datetime  # UTC
	kept: bool  # False: cancelled, because downloads are off
	file: str | None = None  # saved copy in the scan folder, e.g. `downloads/01_data.bin.download`
	size: int | None = None  # bytes
	sha256: str | None = None


class PopupEntry(BaseModel):
	"""A popup window the site tried to open. A note for the report, not a rule result (no rule covers it)."""

	url: str  # where the popup was going
	time: datetime  # UTC
	blocked: bool  # True: stopped before loading; False: it opened (e.g. after a real click) and was closed at once


class FirstLook(BaseModel):
	"""What the first visit to the site showed, before any click. Node 1 fills it; the gate (node 2) reads it."""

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
	title: str | None = None  # the page's <title>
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
		"""True when the page was opened; False when `error` says why not."""
		return self.error is None

	@computed_field
	@property
	def third_party_requests(self) -> int:
		"""How many requests went to other sites than the final one (gate V4)."""
		return sum(1 for entry in self.requests if entry.third_party)

	@computed_field
	@property
	def third_party_domains(self) -> list[str]:
		"""The other sites the page contacted, sorted."""
		domains = {entry.domain for entry in self.requests if entry.third_party}
		return sorted(domains)


class LlmCallRecord(BaseModel):
	"""Record of one LLM call for the evidence: what was sent and what came back (gate V5; later other LLM steps)."""

	model: str  # e.g. `anthropic:claude-haiku-5-5`
	prompt_hash: str  # SHA-256 of the instructions, so a changed prompt shows up in the evidence
	prompt: str  # the exact text sent (host, status, cleaned and shortened page text)
	label: Literal["normal", "error", "captcha", "blocked", "unclear"] | None = None  # None: no answer
	short_reason: str | None = None  # the LLM's one-line reason
	error: str | None = None  # why there is no answer (no key, timeout, rate limit, malformed answer, ...)


class GateResult(BaseModel):
	"""The validity gate's answer (node 2): did the first look see the real site?"""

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
	"""What node 3 did with a site the gate called captcha. `ScanRecord.first_look` and `gate` always describe the
	latest look; the looks that showed a captcha before it are kept here as evidence."""

	outcome: CaptchaOutcome
	# skipped: `--captcha skip`; no_human: `ask`, but headless or no terminal; deferred: written to the pending file;
	# no_captcha_on_reload: the fresh load at the end of the batch showed none, no human needed;
	# captcha_on_reload: it did, and the human step has not ended (yet); solved: the page after the human step has
	# no captcha; captcha_after_human: "captcha still there after the human step"; not_solved_in_time: the wait ran
	# out; window_closed: the person closed the browser window during the wait
	first_gate: GateResult  # the gate's answer that sent the site here (vendor, reason)
	captcha_looks: list[FirstLook] = []  # earlier looks that showed the captcha, oldest first
	human_assisted: bool = False  # a person was asked to solve it; stays true when the page after it is valid
	started_at: datetime | None = None  # when the person was asked (UTC)
	ended_at: datetime | None = None  # when the wait ended (UTC)
	ended_by: Literal["navigation", "done", "timeout", "window_closed"] | None = None  # what ended the wait
	# Names of the cookies in the browser when the new first look began (the solve navigation, or `done`): set while
	# the captcha was solved, so C1 / C2 must not count them against the site
	cookies_from_captcha: list[str] = []


class BoundingBox(BaseModel):
	"""Where an element sits on the screen, in CSS pixels from the top left of the viewport."""

	x: float
	y: float
	width: float
	height: float


# Why a banner element is not on the screen (N2): display none or in a hidden parent; visibility hidden; opacity 0;
# no width or height; outside the viewport.
HiddenReason = Literal["not_rendered", "invisible", "transparent", "zero_size", "off_screen"]


class BannerHit(BaseModel):
	"""A consent banner seen on the screen (node 5; later also node 6 and node 7)."""

	# detector: the quick check (node 5); cmp_rules: autoconsent's rules (node 6 step 1); deep_search: node 6 step 2.
	# Later: llm_a11y
	found_by: Literal["detector", "cmp_rules", "deep_search"]
	# a known consent tool's selector, an autoconsent rule, or cookie words + a consent button
	method: Literal["cmp_selector", "cmp_rule", "keywords"]
	cmp: str | None = None  # the consent tool or autoconsent rule name, e.g. `OneTrust`; None for a keyword hit
	# the CSS selector that matched (an autoconsent chain through shadow roots / iframes joined by ` >> `)
	selector: str | None = None
	element: str  # short description of the element, e.g. `div#onetrust-banner-sdk.otFlat`
	frame_url: str | None = None  # the iframe the banner text is in; None: the page itself
	bounding_box: BoundingBox  # on the screen; for a banner inside an iframe, the iframe's box
	text: str  # the start of the banner's text
	hidden: HiddenReason | None = None  # why it is not on the screen; None: it is (only a hidden banner has one)


class AccessibilityFile(BaseModel):
	"""The accessibility tree of one frame (roles, names, nesting), as Playwright's ARIA snapshot (YAML)."""

	frame_url: str | None  # None: the page itself; the tree of a page does not go into its iframes
	file: str  # inside the scan folder, e.g. `accessibility/01_page.yaml`


class BannerSearch(BaseModel):
	"""What the banner detector (node 5) looked for after a valid gate, and what it saw."""

	started_at: datetime  # UTC, right after the gate
	ended_at: datetime | None = None  # UTC: when the search ended, its files written
	hit: BannerHit | None = None  # None: no banner seen within `banner_long_wait_s`
	found_after_s: float | None = None  # seconds from `started_at` to the check that found it
	phase: Literal["quick", "long"] | None = None  # quick: within the first 5 s (node 5); long: after (node 6)
	screenshot_file: str | None = None  # the screen when the banner was found
	# N2: no banner on the screen, but one in the page code (a known tool's element, or cookie words with a consent
	# button), checked once after the wait. Rules C2/C3 may still read it.
	hidden_banner: BannerHit | None = None
	accessibility_files: list[AccessibilityFile] = []  # accessibility tree at the end of the search, one per frame
	error: str | None = None  # why the search stopped (the page went away), when it did
	cmp_rules: str | None = None  # the autoconsent rules checked, e.g. "autoconsent v18.9.0"; None: not used


class ScanRecord(BaseModel):
	"""The facts of one scan, written to `scan_record.json` and sealed by node 13. Nodes 1–12 add their own fields;
	judgments (verdict, rule results, findings) go to `result.json` and later files outside the seal."""

	scan_id: str
	url: str
	site_domain: str
	scan_dir: Path
	started_at: datetime
	first_look: FirstLook | None = None
	gate: GateResult | None = None
	captcha: CaptchaStep | None = None  # set only when the gate said captcha (node 3)
	banner: BannerSearch | None = None  # set only when the latest look passed the gate (node 5)


# The verdict on a scan (node 4, later node 15). Not a fact: it lives in `result.json`, outside the seal.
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


class ScanResult(BaseModel):
	"""The verdict on one scan, written to `result.json` next to the sealed files. It can be judged again (e.g. after
	a `rules.yaml` change) without touching the evidence, and cites the seal hash of the facts it is based on."""

	scan_id: str
	url: str
	status: ScanStatus
	reason_code: ReasonCode | None = None  # None: the scan saw the real site
	reason: str  # readable, e.g. "V2: Akamai 'Access Denied' page"
	rules: dict[str, RuleState] = {}  # rule ID -> state; empty while the scan is pending
	decided_at: datetime  # UTC
	seal_hash: str | None = None  # SHA-256 of `SHA256SUMS`, set once node 13 has sealed the folder
	# Pointers to the evidence behind the verdict, all in `scan_record.json` or the scan folder
	screenshot_file: str | None = None  # the latest look's screenshot
	gate_rule: str | None = None  # e.g. `V2`
	vendor: str | None = None  # bot protection, when known
	llm_label: str | None = None  # V5's label, when it decided
	captcha_outcome: CaptchaOutcome | None = None  # what node 3 did, for a captcha site
