import pytest
from playwright.async_api import Browser

from webcomply.config import WebComplySettings
from webcomply.guard import NavigationGuard, find_next_address
from webcomply.loader import load_site

PAGE = {"url": "https://example.com/start"}


def test_request_stage_gives_request_url() -> None:
	assert find_next_address({"request": PAGE}) == "https://example.com/start"


def test_redirect_response_gives_absolute_target() -> None:
	event = {"request": PAGE, "responseStatusCode": 302, "responseHeaders": [{"name": "Location", "value": "/next"}]}
	assert find_next_address(event) == "https://example.com/next"


def test_ordinary_response_gives_nothing() -> None:
	event = {"request": PAGE, "responseStatusCode": 200, "responseHeaders": [{"name": "Content-Type", "value": "x"}]}
	assert find_next_address(event) is None


def test_network_error_gives_nothing() -> None:
	assert find_next_address({"request": PAGE, "responseErrorReason": "Failed"}) is None


@pytest.mark.parametrize(("start", "allow_local"), [("http://127.0.0.1:8000/", True), ("https://example.com/", False)])
def test_guard_allows_local_only_for_local_scans(start: str, allow_local: bool) -> None:
	assert NavigationGuard(start).allow_local is allow_local


@pytest.mark.browser
async def test_public_site_redirecting_into_local_network_is_blocked(
	mapped_browser: Browser, public_site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_site(mapped_browser, f"{public_site_url}/to-local", settings)
	await session.close()
	assert first_look.error is not None
	assert "redirect into the local network was blocked" in first_look.error
	assert first_look.attempts == 1  # never retried
	assert not first_look.loaded
	port = public_site_url.rsplit(":", 1)[1]
	# the evidence: where the site tried to send the browser, ending with the refused address
	assert first_look.redirect_chain == [f"{public_site_url}/to-local", f"http://127.0.0.1:{port}/ok.html"]


@pytest.mark.browser
async def test_script_navigation_into_local_network_is_blocked(
	mapped_browser: Browser, public_site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_site(mapped_browser, f"{public_site_url}/js-to-local", settings)
	await session.close()
	assert first_look.error is not None
	assert "local network" in first_look.error
	port = public_site_url.rsplit(":", 1)[1]
	assert first_look.redirect_chain == [f"{public_site_url}/js-to-local", f"http://127.0.0.1:{port}/ok.html"]


@pytest.mark.browser
async def test_redirect_to_another_site_is_flagged(
	mapped_browser: Browser, public_site_url: str, settings: WebComplySettings
) -> None:
	session, first_look = await load_site(mapped_browser, f"{public_site_url}/to-other-site", settings)
	await session.close()
	assert first_look.error is None
	assert first_look.redirected_to_site == "other.test"
	assert first_look.redirect_chain[0] == f"{public_site_url}/to-other-site"
	assert first_look.redirect_chain[-1].startswith("http://other.test:")
