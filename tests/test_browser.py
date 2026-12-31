import subprocess
import sys
from pathlib import Path

import pytest
from playwright.async_api import Browser

from webcomply.browser import BrowserUnavailableError, explain_launch_error, open_browser, open_session
from webcomply.config import WebComplySettings


def test_explain_missing_chromium() -> None:
	message = "BrowserType.launch: Executable doesn't exist at /somewhere/chrome\n╔═══╗"
	assert "playwright install chromium" in explain_launch_error(message, headless=False)


def test_explain_missing_screen_suggests_headless() -> None:
	message = "Missing X server or $DISPLAY"
	assert "--headless" in explain_launch_error(message, headless=False)


@pytest.mark.parametrize(
	"message",
	[
		"[FATAL:zygote_host_impl_linux.cc] No usable sandbox! If you are running on Ubuntu 23.10+ ...",
		"Running as root without --no-sandbox is not supported.",
	],
)
def test_explain_sandbox_error_suggests_turning_it_off(message: str) -> None:
	assert "WEBCOMPLY_SANDBOX=false" in explain_launch_error(message, headless=True)


def test_explain_other_error_keeps_first_line() -> None:
	message = "BrowserType.launch: something odd\nmore details"
	assert explain_launch_error(message, headless=True) == "Could not start Chromium: BrowserType.launch: something odd"


async def test_missing_chromium_gives_clear_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
	monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))  # an empty folder: no browser installed
	with pytest.raises(BrowserUnavailableError, match="playwright install chromium"):
		async with open_browser(WebComplySettings(headless=True)):
			pass


@pytest.mark.browser
async def test_each_session_starts_without_cookies(browser: Browser, site_url: str) -> None:
	first = await open_session(browser, site_url)
	await first.page.goto(f"{site_url}/set-cookie.html")
	assert await first.context.cookies() != []
	await first.close()
	second = await open_session(browser, site_url)
	assert await second.context.cookies() == []
	await second.close()


@pytest.mark.browser
async def test_session_uses_german_locale_and_timezone(browser: Browser, site_url: str) -> None:
	session = await open_session(browser, site_url)
	await session.page.goto(f"{site_url}/ok.html")
	language = await session.page.evaluate("navigator.language")
	timezone = await session.page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
	await session.close()
	assert language == "de-DE"
	assert timezone == "Europe/Berlin"


@pytest.mark.browser
async def test_download_started_by_the_page_is_cancelled(browser: Browser, site_url: str) -> None:
	session = await open_session(browser, site_url)
	async with session.page.expect_download() as download_info:
		await session.page.goto(f"{site_url}/auto-download.html")
	download = await download_info.value
	failure = await download.failure()
	await session.close()
	assert failure is not None  # cancelled: nothing was saved


@pytest.mark.browser
async def test_download_is_kept_when_allowed(browser: Browser, site_url: str) -> None:
	session = await open_session(browser, site_url, allow_downloads=True)
	async with session.page.expect_download() as download_info:
		await session.page.goto(f"{site_url}/auto-download.html")
	download = await download_info.value
	failure = await download.failure()
	await session.close()
	assert failure is None


@pytest.mark.browser
async def test_closing_a_session_twice_is_harmless(browser: Browser, site_url: str) -> None:
	session = await open_session(browser, site_url)
	await session.close()
	await session.close()


@pytest.mark.browser
async def test_closed_browser_gives_clear_error(browser: Browser, site_url: str) -> None:
	await browser.close()
	with pytest.raises(BrowserUnavailableError, match="browser was closed"):
		await open_session(browser, site_url)


def list_page_processes() -> dict[str, str]:
	"""Chromium page (renderer) processes from Playwright's browsers:
	process id -> command line."""
	processes = {}
	output = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
	for line in output.splitlines():
		pid, _, command = line.strip().partition(" ")
		if "--type=renderer" in command and "ms-playwright" in command:
			processes[pid] = command
	return processes


@pytest.mark.browser
@pytest.mark.skipif(sys.platform != "darwin", reason="Linux runners (CI) may refuse the sandbox; checked on macOS")
@pytest.mark.parametrize("sandbox", [True, False])
async def test_sandbox_setting_reaches_the_page_processes(
	settings: WebComplySettings, site_url: str, sandbox: bool
) -> None:
	settings.sandbox = sandbox
	before = list_page_processes()
	async with open_browser(settings) as browser:
		session = await open_session(browser, site_url)
		await session.page.goto(f"{site_url}/ok.html")
		new_processes = [command for pid, command in list_page_processes().items() if pid not in before]
		await session.close()
	assert new_processes
	sandboxed = ["--no-sandbox" not in command for command in new_processes]
	assert sandboxed == [sandbox] * len(new_processes)


@pytest.mark.browser
@pytest.mark.skipif(sys.platform != "darwin", reason="needs a screen for a visible window; checked on macOS")
async def test_visible_window_lays_out_an_iframe_from_another_site_like_the_page(
	settings: WebComplySettings, site_url: str
) -> None:
	"""cinestar.de: on a Retina screen, Sourcepoint's full-window
	iframe was laid out at twice the window's size, its message
	centred on the window's corner and its buttons out of reach."""
	settings.headless = False
	async with open_browser(settings) as browser:
		session = await open_session(browser, site_url)
		await session.page.goto(f"{site_url}/cross-site-frame.html")
		frame = session.page.frame_locator("#consent")
		await frame.locator("#reject").click(timeout=3000)
		frame_size = await frame.locator("body").evaluate("() => [innerWidth, innerHeight]")
		await session.close()
	assert frame_size == [1366, 768]
