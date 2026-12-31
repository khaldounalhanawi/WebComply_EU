import socket
import threading
import time
from collections.abc import AsyncGenerator, Generator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.async_api import Browser, async_playwright
from pydantic_ai import models

from webcomply.browser import open_browser
from webcomply.config import WebComplySettings

SITE_DIR = Path(__file__).parent / "fixtures" / "site"
SLOW_SECONDS = 3  # how long the slow routes keep the browser waiting
# Made-up "public" domains that Chromium resolves to the local test server (see `mapped_browser`).
PUBLIC_HOST = "public.test"
OTHER_HOST = "other.test"

models.ALLOW_MODEL_REQUESTS = False  # tests never call a real LLM provider; TestModel / FunctionModel still work


@pytest.fixture(autouse=True)
def test_run_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
	"""CLI runs in tests skip the LLM (no key here; tests of the AI
	path set it back on), the banner wait and LLM traces (even when
	`.env` sets an OTLP endpoint)."""
	monkeypatch.setenv("WEBCOMPLY_USE_AI", "false")
	monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
	monkeypatch.setenv("WEBCOMPLY_BANNER_LONG_WAIT_S", "0")  # one banner look: pages without a banner don't wait 8 s


CHALLENGE_PAGE = "<title>Just a moment...</title><script>window._cf_chl_opt = {};</script>"
REAL_PAGE = (
	"<h1>Welcome to the shop</h1><p>Our products and news.</p>"
	'<script>setTimeout(() => { document.cookie = "site_tracker=1; path=/"; }, 500);</script>'
)


class FixtureSiteHandler(SimpleHTTPRequestHandler):
	"""Serves tests/fixtures/site/, plus a few routes that misbehave
	on purpose."""

	seen_paths: set[str] = set()  # for `/challenge-once`, shared by all requests of the test run
	visits: dict[str, int] = {}  # for `/settings-blocks-third`, shared like `seen_paths`

	def __init__(self, *args, **kwargs) -> None:
		super().__init__(*args, directory=str(SITE_DIR), **kwargs)

	def do_GET(self) -> None:
		if self.path == "/redirect":
			self.send_redirect("/ok.html")
		elif self.path == "/redirect-loop":
			self.send_redirect("/redirect-loop")
		elif self.path == "/to-local":
			self.send_redirect(f"http://127.0.0.1:{self.port}/ok.html")
		elif self.path == "/to-other-site":
			self.send_redirect(f"http://{OTHER_HOST}:{self.port}/ok.html")
		elif self.path == "/js-to-local":
			self.send_page(f'<script>location.href = "http://127.0.0.1:{self.port}/ok.html";</script>')
		elif self.path == "/challenge":  # looks like a bot-protection challenge page, with its usual 403
			self.send_page(CHALLENGE_PAGE, status=403)
		elif self.path.startswith("/challenge-once"):  # challenge on the first visit only; add ?id=... per test
			self.send_challenge_once()
		elif self.path.startswith(
			"/challenge-clears"
		):  # 1st visit a challenge; later ones clear themselves after 1.5 s
			self.send_challenge_that_clears()
		elif self.path.startswith("/challenge-slow"):  # a challenge whose load event takes long (slow image)
			self.send_page(CHALLENGE_PAGE + '<img src="/slow-image">', status=403)
		elif self.path.startswith("/challenge-reloads"):  # a challenge that moves on to another challenge
			reload_script = '<script>setTimeout(() => location.href = "/challenge", 300);</script>'
			self.send_page(CHALLENGE_PAGE + reload_script, status=403)
		elif self.path.startswith("/captcha-solved"):  # like a solved challenge: clearance cookie, then the real page
			self.send_response(302)
			self.send_header("Set-Cookie", "cf_clearance=solved; Path=/")
			self.send_header("Location", "/real-page")
			self.end_headers()
		elif self.path.startswith("/captcha-solve"):  # a challenge the "human" solves by following its link
			self.send_page(CHALLENGE_PAGE + '<a id="solve" href="/captcha-solved">I am human</a>', status=403)
		elif self.path.startswith("/real-page"):  # sets its own cookie a little later, like a tracker script
			self.send_page(REAL_PAGE)
		elif self.path.startswith("/settings-blocks-third"):  # the settings page twice (load, reload), then 403
			self.send_blocked_third_visit()
		elif self.path.startswith("/blocks-on-reload"):  # the reject-store page, then 403 like Akamai's block page
			self.send_blocked_on_reload()
		elif self.path == "/error-page":  # an error page that still answers 200
			self.send_page("<h1>Sorry, this site can’t be reached right now.</h1>")
		elif self.path == "/download":
			self.send_response(200)
			self.send_header("Content-Type", "application/octet-stream")
			self.send_header("Content-Disposition", "attachment; filename=data.bin")
			self.end_headers()
			self.wfile.write(b"0" * 16)
		elif self.path in ("/slow-image", "/slow-document"):
			time.sleep(SLOW_SECONDS)  # the browser gives up first; the write may then fail, which is fine
			super().do_GET()
		else:
			super().do_GET()

	@property
	def port(self) -> int:
		host = self.headers["Host"]  # e.g. public.test:54321
		return int(host.rsplit(":", 1)[1])

	def send_challenge_that_clears(self) -> None:
		if self.path not in self.seen_paths:
			self.seen_paths.add(self.path)
			self.send_page(CHALLENGE_PAGE, status=403)
			return
		clearing = (
			'<script>document.cookie = "cf_chl=1; path=/";'
			' setTimeout(() => location.href = "/real-page", 1500);</script>'
		)
		self.send_page(CHALLENGE_PAGE + clearing, status=403)

	def send_challenge_once(self) -> None:
		if self.path in self.seen_paths:
			self.send_page("<h1>Welcome</h1><p>The real page.</p>")
			return
		self.seen_paths.add(self.path)
		self.send_page(CHALLENGE_PAGE, status=403)

	def send_blocked_third_visit(self) -> None:
		self.visits[self.path] = self.visits.get(self.path, 0) + 1
		if self.visits[self.path] > 2:
			self.send_page("<h1>Access Denied</h1><p>You don't have permission to access this server.</p>", 403)
			return
		self.send_response(200)
		self.send_header("Content-Type", "text/html; charset=utf-8")
		self.end_headers()
		self.wfile.write((SITE_DIR / "settings-layer.html").read_bytes())

	def send_blocked_on_reload(self) -> None:
		if self.path in self.seen_paths:
			self.send_page('<h1>Access Denied</h1><p>You don\'t have permission to access "/" on this server.</p>', 403)
			return
		self.seen_paths.add(self.path)
		self.send_response(200)
		self.send_header("Content-Type", "text/html; charset=utf-8")
		self.end_headers()
		self.wfile.write((SITE_DIR / "reject-store.html").read_bytes())

	def send_page(self, body: str, status: int = 200) -> None:
		self.send_response(status)
		self.send_header("Content-Type", "text/html; charset=utf-8")
		self.end_headers()
		self.wfile.write(f"<!DOCTYPE html><html><body>{body}</body></html>".encode())

	def send_redirect(self, location: str) -> None:
		self.send_response(302)
		self.send_header("Location", location)
		self.end_headers()

	def log_message(self, format: str, *args: object) -> None:
		pass  # keep test output clean


@pytest.fixture(scope="session")
def site_url() -> Generator[str]:
	"""Base URL of a local web server for the fixture pages, e.g.
	http://127.0.0.1:54321."""
	server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureSiteHandler)
	server.daemon_threads = True
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	yield f"http://127.0.0.1:{server.server_port}"
	server.shutdown()


@pytest.fixture
def closed_port_url() -> str:
	"""A local address where nothing listens, so the connection is
	refused."""
	with socket.socket() as probe:
		probe.bind(("127.0.0.1", 0))
		port = probe.getsockname()[1]
	return f"http://127.0.0.1:{port}/"


@pytest.fixture
def settings(tmp_path: Path) -> WebComplySettings:
	"""Fast, headless settings for tests: short waits, no pauses."""
	return WebComplySettings(
		scans_dir=tmp_path / "scans",
		headless=True,
		timeout_s=10,
		traffic_wait_s=1,
		banner_long_wait_s=0,
		pause_s=0,
	)


@pytest.fixture
async def browser(settings: WebComplySettings) -> AsyncGenerator[Browser]:
	async with open_browser(settings) as started:
		yield started


@pytest.fixture
async def mapped_browser() -> AsyncGenerator[Browser]:
	"""Headless Chromium that resolves the made-up public domains to
	127.0.0.1, to test a public site's redirects."""
	rules = f"MAP {PUBLIC_HOST} 127.0.0.1, MAP {OTHER_HOST} 127.0.0.1"
	async with async_playwright() as playwright:
		started = await playwright.chromium.launch(headless=True, args=[f"--host-resolver-rules={rules}"])
		yield started
		await started.close()


@pytest.fixture
def public_site_url(site_url: str) -> str:
	"""The local test server under a made-up public domain, e.g.
	http://public.test:54321."""
	port = site_url.rsplit(":", 1)[1]
	return f"http://{PUBLIC_HOST}:{port}"
