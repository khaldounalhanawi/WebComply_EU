import logging

import pytest
from playwright.async_api import Browser
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from webcomply.config import WebComplySettings
from webcomply.loader import describe_navigation_error, describe_redirect, load_site, log_first_look
from webcomply.records import FirstLook


@pytest.mark.parametrize(
	("message", "reason"),
	[
		("Page.goto: net::ERR_NAME_NOT_RESOLVED at http://x.invalid/", "domain not found (DNS)"),
		("Page.goto: net::ERR_CONNECTION_REFUSED at http://127.0.0.1:9/", "connection refused"),
		("Page.goto: net::ERR_CERT_DATE_INVALID at https://old.example/", "invalid TLS certificate"),
		("Page.goto: net::ERR_SOMETHING_NEW at https://example.com/", "ERR_SOMETHING_NEW"),
		("Page.goto: Download is starting", "the address is a file download, not a web page"),
		("Page.goto: Target page, context or browser has been closed", "the browser window was closed by the user"),
		("Page.goto: odd failure\nCall log: ...", "Page.goto: odd failure"),
	],
)
def test_describe_navigation_error(message: str, reason: str) -> None:
	assert describe_navigation_error(PlaywrightError(message), timeout_s=30) == reason


def test_describe_timeout() -> None:
	error = PlaywrightTimeoutError("Timeout 30000ms exceeded.")
	assert describe_navigation_error(error, timeout_s=30) == "page did not respond within 30 s"


REDIRECTED = FirstLook(
	attempts=1,
	status=200,
	final_url="https://other.example/",
	redirect_chain=["https://example.com/", "https://other.example/"],
	redirected_to_site="other.example",
	load_event_fired=True,
	network_idle=True,
)


def test_describe_redirect() -> None:
	assert describe_redirect(REDIRECTED) == (
		"site was redirected from https://example.com/ to https://other.example/ (another site: other.example)"
	)


def test_log_first_look_marks_redirect_to_other_site_important(caplog: pytest.LogCaptureFixture) -> None:
	with caplog.at_level(logging.WARNING):
		log_first_look(REDIRECTED)
	assert "IMPORTANT: site was redirected from https://example.com/" in caplog.text


@pytest.mark.browser
async def test_plain_page_loads(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, f"{site_url}/ok.html", settings)
	await session.close()
	assert first_look.error is None
	assert first_look.attempts == 1
	assert first_look.status == 200
	assert first_look.final_url == f"{site_url}/ok.html"
	assert first_look.t_load is not None
	assert first_look.load_event_fired
	assert first_look.network_idle


@pytest.mark.browser
async def test_http_error_is_recorded_not_retried(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, f"{site_url}/missing.html", settings)
	await session.close()
	assert first_look.error is None  # the site answered; the gate (V1) judges the status
	assert first_look.status == 404
	assert first_look.attempts == 1


@pytest.mark.browser
async def test_redirect_gives_final_url_and_chain(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, f"{site_url}/redirect", settings)
	await session.close()
	assert first_look.status == 200
	assert first_look.final_url == f"{site_url}/ok.html"
	assert first_look.redirect_chain == [f"{site_url}/redirect", f"{site_url}/ok.html"]
	assert first_look.redirected_to_site is None  # same site


@pytest.mark.browser
async def test_script_redirect_is_in_chain(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, f"{site_url}/js-redirect.html", settings)
	await session.close()
	assert first_look.redirect_chain == [f"{site_url}/js-redirect.html", f"{site_url}/ok.html"]


@pytest.mark.browser
async def test_plain_page_has_one_step_chain(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, f"{site_url}/ok.html", settings)
	await session.close()
	assert first_look.redirect_chain == [f"{site_url}/ok.html"]


@pytest.mark.browser
async def test_refused_connection_is_retried_then_recorded(
	browser: Browser, closed_port_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_site(browser, closed_port_url, settings)
	await session.close()
	assert first_look.error == "connection refused"
	assert first_look.attempts == 2
	assert first_look.status is None


@pytest.mark.browser
@pytest.mark.parametrize(
	("path", "reason"),
	[
		("/download", "the address is a file download, not a web page"),
		("/redirect-loop", "too many redirects"),
	],
)
async def test_hopeless_errors_are_not_retried(
	browser: Browser, site_url: str, settings: WebComplySettings, path: str, reason: str
) -> None:
	session, first_look = await load_site(browser, f"{site_url}{path}", settings)
	await session.close()
	assert first_look.error == reason
	assert first_look.attempts == 1


@pytest.mark.browser
async def test_unsafe_port_is_not_retried(browser: Browser, settings: WebComplySettings) -> None:
	session, first_look = await load_site(browser, "http://127.0.0.1:6000/", settings)
	await session.close()
	assert first_look.error == "port blocked by the browser"
	assert first_look.attempts == 1


@pytest.mark.browser
async def test_document_that_never_arrives_times_out(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.timeout_s = 1
	session, first_look = await load_site(browser, f"{site_url}/slow-document", settings)
	await session.close()
	assert first_look.error == "page did not respond within 1 s"
	assert first_look.attempts == 2


@pytest.mark.browser
async def test_late_load_event_still_gives_first_look(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.timeout_s = 1
	session, first_look = await load_site(browser, f"{site_url}/slow-load.html", settings)
	await session.close()
	assert first_look.error is None
	assert first_look.status == 200
	assert not first_look.load_event_fired
	assert first_look.t_load is not None


@pytest.mark.browser
async def test_busy_network_stops_waiting_at_traffic_wait(
	browser: Browser, site_url: str, settings: WebComplySettings
) -> None:
	settings.traffic_wait_s = 0.5
	session, first_look = await load_site(browser, f"{site_url}/busy.html", settings)
	await session.close()
	assert first_look.error is None
	assert first_look.load_event_fired
	assert not first_look.network_idle


@pytest.mark.browser
async def test_traffic_wait_zero_does_not_wait(browser: Browser, site_url: str, settings: WebComplySettings) -> None:
	settings.traffic_wait_s = 0  # Playwright would read a 0 ms timeout as "wait forever"
	session, first_look = await load_site(browser, f"{site_url}/busy.html", settings)
	await session.close()
	assert first_look.error is None
	assert not first_look.network_idle
