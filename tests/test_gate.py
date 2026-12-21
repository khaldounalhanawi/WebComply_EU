from datetime import UTC, datetime

import pytest
from playwright.async_api import Browser

from webcomply.config import ScannerSetup, WebComplySettings
from webcomply.gate import SHORT_PAGE_CHARS, check_validity
from webcomply.pipeline import scan
from webcomply.records import FirstLook, FrameEntry, RequestEntry

LONG_TEXT = "A normal news page with plenty of articles. " * 40  # well over SHORT_PAGE_CHARS


def make_tracker(url: str = "https://www.google-analytics.com/collect") -> RequestEntry:
	return RequestEntry(
		url=url,
		domain="google-analytics.com",
		resource_type="script",
		method="GET",
		time=datetime.now(UTC),
		third_party=True,
	)


def make_first_look(**fields: object) -> FirstLook:
	"""A loaded page with long text and one third-party request: valid unless the test changes something."""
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
