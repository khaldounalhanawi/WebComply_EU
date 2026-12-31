from datetime import UTC, datetime

import pytest
from playwright.async_api import Browser
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.gate import LONG_PAGE_CHARS, REAL_PAGE_CHARS, SHORT_PAGE_CHARS, check_validity, run_gate
from webcomply.gate_llm import GateAgent, create_gate_agent
from webcomply.pipeline import scan
from webcomply.records import FirstLook, FrameEntry, RequestEntry

LONG_TEXT = "A normal news page with plenty of articles. " * 40  # well over SHORT_PAGE_CHARS


def make_tracker(
	url: str = "https://www.google-analytics.com/collect", domain: str = "google-analytics.com"
) -> RequestEntry:
	return RequestEntry(
		url=url,
		domain=domain,
		resource_type="script",
		method="GET",
		time=datetime.now(UTC),
		third_party=True,
	)


def make_first_look(**fields: object) -> FirstLook:
	"""A loaded page with long text and one third-party request: valid
	unless the test changes something."""
	values: dict[str, object] = {"attempts": 1, "status": 200, "text": LONG_TEXT, "requests": [make_tracker()]}
	values.update(fields)
	return FirstLook.model_validate(values)


def test_normal_page_is_valid() -> None:
	gate = check_validity(make_first_look())
	assert gate.status == "valid"
	assert gate.rule is None
	assert gate.gate_unsure is False


def test_page_that_did_not_load_is_blocked() -> None:
	gate = check_validity(make_first_look(error="connection refused", status=None))
	assert gate.status == "blocked"
	assert gate.reason == "page not loaded: connection refused"


@pytest.mark.parametrize("status", [403, 404, 500, 503])
def test_v1_http_error(status: int) -> None:
	gate = check_validity(make_first_look(status=status))
	assert gate.status == "blocked"
	assert gate.rule == "V1"
	assert str(status) in gate.reason


@pytest.mark.parametrize(
	("html", "status", "vendor"),
	[
		("<script>window._cf_chl_opt={cvId:'3'}</script>", "captcha", "Cloudflare"),
		('<div id="cf-error-details">Sorry, you have been blocked</div>', "blocked", "Cloudflare"),
		('<a href="https://errors.edgesuite.net/18.abc">Reference</a>', "blocked", "Akamai"),
		("<p>Request unsuccessful. Incapsula incident ID: 123</p>", "blocked", "Imperva"),
		("<div id='px-captcha'></div>", "captcha", "HUMAN"),
	],
)
def test_v2_signature_in_page_code(html: str, status: str, vendor: str) -> None:
	gate = check_validity(make_first_look(html=html, status=403))
	assert gate.status == status
	assert gate.rule == "V2"  # checked before V1, so a solvable challenge with 403 is still a captcha
	assert gate.vendor == vendor


@pytest.mark.parametrize(
	("url", "status"),
	[
		("https://geo.captcha-delivery.com/captcha/?initialCid=abc&t=fe", "captcha"),
		("https://geo.captcha-delivery.com/captcha/?initialCid=abc&t=bv", "blocked"),
		("https://example.com/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1", "captcha"),
	],
)
def test_v2_signature_in_request_address(url: str, status: str) -> None:
	gate = check_validity(make_first_look(requests=[make_tracker(url)]))
	assert gate.status == status
	assert gate.rule == "V2"


SHOP_BOT_CHECK_TEXT = "Klicke auf die Schaltfläche unten, um mit dem Einkauf fortzufahren\nWeiter shoppen"


@pytest.mark.parametrize(
	"form",
	[
		'<form method="get" action="/errors_page/validateCaptcha"><button>Weiter shoppen</button></form>',  # Amazon
		"<form action='https://shop.example/verify/captcha/check' method='post'><img src='c.jpg'></form>",
		'<FORM ACTION="/Captcha/Submit"><input name="answer"></FORM>',  # page code is lowercased first
		"<form method=post action = /captcha/check><button>Go</button></form>",  # spaces, no quotes
	],
)
def test_v2_captcha_form_on_short_page(form: str) -> None:
	gate = check_validity(make_first_look(html=f"<h4>Please continue</h4>{form}", text=SHOP_BOT_CHECK_TEXT))
	assert gate.status == "captcha"
	assert gate.rule == "V2"
	assert gate.vendor is None
	assert gate.reason == "V2: captcha form on a short page"


def test_v2_captcha_form_on_long_page_does_not_count() -> None:
	# e.g. a contact form with its own captcha at the bottom of a real page
	gate = check_validity(make_first_look(html='<form action="/contact/captcha-check"></form>'))
	assert gate.status == "valid"


@pytest.mark.parametrize(
	"html",
	[
		'<form action="/login"><input name="captcha_answer"></form>',  # only the field is called captcha
		'<a href="/errors/validateCaptcha">help</a>',  # a link, not a form
		'<form data-action="/captcha" action="/search"></form>',  # another attribute ending in "action"
	],
)
def test_v2_captcha_word_outside_a_form_address_does_not_count(html: str) -> None:
	gate = check_validity(make_first_look(html=html, text="Sign in to continue."))
	assert gate.status == "valid"


def test_v2_known_vendor_named_before_the_captcha_form() -> None:
	html = "<form action='/captcha/verify'><div id='px-captcha'></div></form>"
	gate = check_validity(make_first_look(html=html, text="Press and hold."))
	assert gate.vendor == "HUMAN"


def test_v2_vendor_script_alone_does_not_count() -> None:
	scripts = [make_tracker("https://js.datadome.co/tags.js"), make_tracker("https://example.com/cdn-cgi/zaraz/s.js")]
	gate = check_validity(make_first_look(requests=scripts, html="<script src='turnstile/v0/api.js'></script>"))
	assert gate.status == "valid"


RECAPTCHA_FRAME = "https://www.google.com/recaptcha/api2/anchor?ar=1&k=abc&size=normal&cb=1"
HCAPTCHA_FRAME = "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=checkbox&id=1"


@pytest.mark.parametrize("frame_url", [RECAPTCHA_FRAME, HCAPTCHA_FRAME])
def test_v2_captcha_widget_on_short_page(frame_url: str) -> None:
	frames = [FrameEntry(url=frame_url, text=None)]
	gate = check_validity(make_first_look(text="Please complete the check.", frames=frames))
	assert gate.status == "captcha"
	assert gate.rule == "V2"


@pytest.mark.parametrize("frame_url", [RECAPTCHA_FRAME, HCAPTCHA_FRAME])
def test_v2_captcha_widget_on_long_page_does_not_count(frame_url: str) -> None:
	frames = [FrameEntry(url=frame_url, text=None)]  # e.g. a login form on a normal page
	gate = check_validity(make_first_look(frames=frames))
	assert gate.status == "valid"


def test_v2_invisible_hcaptcha_does_not_count() -> None:
	frames = [FrameEntry(url=HCAPTCHA_FRAME.replace("frame=checkbox", "frame=checkbox-invisible"), text=None)]
	gate = check_validity(make_first_look(text="Short page.", frames=frames))
	assert gate.status == "valid"


@pytest.mark.parametrize(
	("text", "status"),
	[
		("Sorry, this site can’t be reached right now.", "blocked"),  # curly apostrophe, as on the real page
		("Zugriff verweigert", "blocked"),
		("Checking your browser. Please verify you are human.", "captcha"),
		("Bitte bestätigen Sie, dass Sie ein Mensch sind.", "captcha"),
		("Access denied. Verify you are human to continue.", "captcha"),  # captcha wins: it can be solved
	],
)
def test_v3_phrase_on_short_page(text: str, status: str) -> None:
	gate = check_validity(make_first_look(text=text))
	assert gate.status == status
	assert gate.rule == "V3"


def test_v3_phrase_on_long_page_does_not_count() -> None:
	text = LONG_TEXT + " Our editor explains why access denied messages annoy readers."
	assert len(text) >= SHORT_PAGE_CHARS
	gate = check_validity(make_first_look(text=text))
	assert gate.status == "valid"


def test_v3_captcha_phrase_beats_http_error() -> None:
	gate = check_validity(make_first_look(status=429, text="Our systems have detected unusual traffic."))
	assert gate.status == "captcha"


def test_v4_no_cookies_and_no_third_party_is_valid_but_unsure() -> None:
	gate = check_validity(make_first_look(requests=[], cookies=[]))
	assert gate.status == "valid"
	assert gate.rule == "V4"
	assert gate.gate_unsure is True


def test_v3_phrase_in_overlay_counts_on_a_long_page() -> None:
	gate = check_validity(make_first_look(overlay_text="Please verify you are human to continue"))
	assert gate.status == "captcha"
	assert gate.rule == "V3"


def test_consent_banner_overlay_is_not_a_v3_match() -> None:
	banner = "We use cookies to improve your experience. Accept all / Reject all / Settings"
	gate = check_validity(make_first_look(overlay_text=banner))
	assert gate.status == "valid"


# V5: the text LLM, with stand-in models (no real calls)
BUSY_TRAFFIC = [make_tracker(domain=f"cdn{number}.example") for number in range(3)]  # 3 other sites


def make_agent(label: str) -> GateAgent:
	return create_gate_agent(TestModel(custom_output_args={"label": label, "short_reason": "seen"}))


def make_failing_agent() -> GateAgent:
	def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
		raise ConnectionError("rate limited")

	return create_gate_agent(FunctionModel(fail))


@pytest.mark.parametrize(
	("label", "status", "unsure"),
	[
		("normal", "valid", False),
		("captcha", "captcha", False),
		("blocked", "blocked", False),
		("error", "blocked", False),
		("unclear", "valid", True),
	],
)
async def test_v5_label_decides(label: str, status: str, unsure: bool) -> None:
	gate = await run_gate(make_first_look(), make_agent(label))
	assert gate.status == status
	assert gate.gate_unsure is unsure
	assert gate.llm is not None
	assert gate.llm.label == label


async def test_v5_runs_only_after_v1_to_v4_said_valid() -> None:
	gate = await run_gate(make_first_look(status=404), make_agent("normal"))
	assert gate.status == "blocked"
	assert gate.llm is None


@pytest.mark.parametrize(("label", "status"), [("normal", "valid"), ("unclear", "valid"), ("captcha", "captcha")])
async def test_v5u_near_empty_page(label: str, status: str) -> None:
	gate = await run_gate(make_first_look(text="Hello."), make_agent(label))
	assert gate.status == status
	if status == "valid":  # a near-empty page can't be confirmed as real from text alone
		assert gate.gate_unsure is True
		assert gate.rule == "V5u"


@pytest.mark.parametrize("label", ["captcha", "blocked"])
async def test_v5_label_alone_cannot_knock_out_a_real_looking_page(label: str) -> None:
	text = "A normal news page with plenty of articles. " * 80
	assert REAL_PAGE_CHARS < len(text) < LONG_PAGE_CHARS
	first_look = make_first_look(text=text, requests=BUSY_TRAFFIC)  # 3 other sites, no overlay
	gate = await run_gate(first_look, make_agent(label))
	assert gate.status == "valid"
	assert gate.gate_unsure is True
	assert "V5 disagreed" in gate.reason


async def test_v5_blocked_counts_on_a_block_page_with_a_long_explanation() -> None:
	"""adidas: a 1,380-character block page that still loads 5 other
	sites, with HTTP 200 and "HTTP 403 - Forbidden" only in its text."""
	text = "Leider können wir im Moment keinen Zugriff auf unsere Seite geben. " * 20 + "HTTP 403 - Forbidden"
	assert SHORT_PAGE_CHARS < len(text) < REAL_PAGE_CHARS
	first_look = make_first_look(text=text, requests=BUSY_TRAFFIC)
	gate = await run_gate(first_look, make_agent("blocked"))
	assert gate.status == "blocked"
	assert gate.rule == "V5"


async def test_v5_label_counts_on_a_page_with_an_overlay() -> None:
	first_look = make_first_look(requests=BUSY_TRAFFIC, overlay_text="One moment please")
	gate = await run_gate(first_look, make_agent("captcha"))
	assert gate.status == "captcha"


async def test_cost_saver_skips_v5_on_a_long_busy_page() -> None:
	text = "Long article text. " * (LONG_PAGE_CHARS // 10)
	gate = await run_gate(make_first_look(text=text, requests=BUSY_TRAFFIC), make_failing_agent())
	assert gate.status == "valid"
	assert gate.gate_unsure is False
	assert gate.llm is None
	assert "V5 skipped" in gate.reason


async def test_cost_saver_does_not_apply_with_an_overlay() -> None:
	first_look = make_first_look(text="x" * (LONG_PAGE_CHARS + 1), requests=BUSY_TRAFFIC, overlay_text="")
	gate = await run_gate(first_look, make_agent("normal"))
	assert gate.llm is not None


async def test_llm_failure_never_breaks_the_scan() -> None:
	gate = await run_gate(make_first_look(), make_failing_agent())
	assert gate.status == "valid"
	assert gate.gate_unsure is True
	assert "V5 not available: ConnectionError: rate limited" in gate.reason
	assert gate.llm is not None
	assert gate.llm.error is not None


async def test_ai_off_marks_valid_pages_unsure() -> None:
	gate = await run_gate(make_first_look(), None)
	assert gate.status == "valid"
	assert gate.gate_unsure is True
	assert "V5 off" in gate.reason


async def test_ai_off_keeps_plain_results() -> None:
	gate = await run_gate(make_first_look(status=503), None)
	assert gate.status == "blocked"
	assert gate.gate_unsure is False


@pytest.mark.browser
async def test_scan_records_captcha_for_a_challenge_page(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	record = await scan(f"{site_url}/challenge", ScannerSetup(settings=settings), browser)
	assert record.gate is not None
	assert record.gate.status == "captcha"
	assert record.gate.vendor == "Cloudflare"
	saved = (record.scan_dir / "scan_record.json").read_text()
	assert '"gate"' in saved


@pytest.mark.browser
@pytest.mark.parametrize(
	("path", "status", "rule"),
	[
		("/error-page", "blocked", "V3"),
		("/no-such-page.html", "blocked", "V1"),
		("/ok.html", "valid", "V4"),
		("/third-party.html", "valid", None),
	],
)
async def test_scan_runs_the_gate(
	browser: Browser, site_url: str, settings: WebComplySettings, path: str, status: str, rule: str | None
) -> None:
	record = await scan(f"{site_url}{path}", ScannerSetup(settings=settings), browser)
	assert record.gate is not None
	assert record.gate.status == status
	assert record.gate.rule == rule


@pytest.mark.browser
async def test_scan_of_a_page_that_did_not_load_is_blocked(
	browser: Browser, closed_port_url: str, settings: WebComplySettings
) -> None:
	settings.pause_s = 0
	record = await scan(closed_port_url, ScannerSetup(settings=settings), browser)
	assert record.gate is not None
	assert record.gate.status == "blocked"
	assert record.gate.reason.startswith("page not loaded")


@pytest.mark.browser
async def test_scan_records_the_llm_call(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	setup = ScannerSetup(settings=settings, gate_agent=make_agent("normal"))
	record = await scan(f"{site_url}/third-party.html", setup, browser)
	assert record.gate is not None
	assert record.gate.llm is not None
	assert record.gate.llm.label == "normal"
	saved = (record.scan_dir / "scan_record.json").read_text()
	assert '"prompt_hash"' in saved
	assert "<website_content>" in saved  # the exact text sent is part of the evidence
