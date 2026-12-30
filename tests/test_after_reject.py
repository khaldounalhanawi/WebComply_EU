from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from playwright.async_api import Browser

from webcomply import after_reject
from webcomply.after_reject import sleep_until, watch_after_reject, watch_after_reload
from webcomply.banner_detector import search_for_banner
from webcomply.clicker import click_reject
from webcomply.config import WebComplySettings
from webcomply.loader import load_site
from webcomply.navigator import measure_first_layer
from webcomply.records import NetworkSnapshot, ReloadStep, RequestEntry


@pytest.fixture(autouse=True)
def short_watch(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(after_reject, "WATCH_S", 0.5)


async def reject_and_reload(
	browser: Browser, url: str, settings: WebComplySettings, tmp_path: Path
) -> tuple[list[NetworkSnapshot], ReloadStep]:
	"""Load `url`, click reject on its banner, then run 8c."""
	session, _ = await load_site(browser, url, settings, tmp_path, "")
	try:
		search, banner_node_id = await search_for_banner(session.page, tmp_path, settings)
		_, handles = await measure_first_layer(session.page, search, banner_node_id)
		assert handles is not None
		action_log = await click_reject(session.page, handles, tmp_path, settings.timeout_s)
		assert action_log.banner_closed
		clicked_at = action_log.actions[-1].at
		after_reject_snapshot = await watch_after_reject(session, clicked_at, "127.0.0.1", tmp_path, settings.timeout_s)
		after_reload, reload = await watch_after_reload(session, "127.0.0.1", tmp_path, settings, None)
		return [after_reject_snapshot, after_reload], reload
	finally:
		await session.close()


def tracker_requests(snapshot: NetworkSnapshot) -> list[str]:
	return [entry.url for entry in snapshot.requests if "tracker.gif" in entry.url]


async def test_sleep_until_counts_from_the_start() -> None:
	started = datetime.now(UTC)
	await sleep_until(started - timedelta(seconds=10), 5)  # already past: no wait
	assert (datetime.now(UTC) - started).total_seconds() < 0.1
	await sleep_until(started, 0.3)
	assert (datetime.now(UTC) - started).total_seconds() >= 0.3


@pytest.mark.browser
async def test_remembered_reject(browser: Browser, site_url: str, settings: WebComplySettings, tmp_path: Path) -> None:
	url = f"{site_url}/reject-store.html?store=rejected"
	snapshots, reload = await reject_and_reload(browser, url, settings, tmp_path)
	after_reject_snapshot, after_reload = snapshots
	assert (after_reject_snapshot.name, after_reload.name) == ("after_reject", "after_reload")
	assert after_reject_snapshot.screenshot_file == "screenshots/08_after_reject.png"
	assert after_reload.screenshot_file == "screenshots/09_after_reload.png"
	assert (tmp_path / "screenshots/09_after_reload.png").exists()
	assert reload.error is None
	assert reload.loaded_at is not None
	assert reload.status == 200
	assert reload.gate is not None
	assert reload.gate.status == "valid"
	assert reload.banner is None
	assert tracker_requests(after_reload) == []
	assert any("reject-store.html" in entry.url for entry in after_reload.requests)  # the reload is in its window
	assert (after_reload.taken_at - reload.loaded_at).total_seconds() >= 0.5


@pytest.mark.browser
async def test_reject_stored_as_accept_shows_after_the_reload(
	browser: Browser, site_url: str, settings: WebComplySettings, tmp_path: Path
) -> None:
	url = f"{site_url}/reject-store.html?store=accepted"
	snapshots, reload = await reject_and_reload(browser, url, settings, tmp_path)
	after_reject_snapshot, after_reload = snapshots
	assert tracker_requests(after_reject_snapshot) == []  # nothing to see without the reload
	assert len(tracker_requests(after_reload)) == 1
	assert reload.banner is None


@pytest.mark.browser
async def test_forgotten_reject_brings_the_banner_back(
	browser: Browser, site_url: str, settings: WebComplySettings, tmp_path: Path
) -> None:
	url = f"{site_url}/reject-store.html?store=none"
	_, reload = await reject_and_reload(browser, url, settings, tmp_path)
	assert reload.error is None
	assert reload.banner is not None
	assert reload.banner.element.startswith("div#onetrust-banner-sdk")


@pytest.mark.browser
async def test_reload_refused_by_the_site_is_not_judged(
	browser: Browser, site_url: str, settings: WebComplySettings, tmp_path: Path
) -> None:
	url = f"{site_url}/blocks-on-reload?id=refused&store=none"
	snapshots, reload = await reject_and_reload(browser, url, settings, tmp_path)
	_, after_reload = snapshots
	assert reload.status == 403
	assert reload.gate is not None
	assert (reload.gate.status, reload.gate.rule) == ("blocked", "V1")
	assert reload.banner is None  # not checked: the block page is no sign that the reject was remembered
	assert reload.error is None
	assert after_reload.refused_requests == 1


def test_refused_requests_count_only_the_sites_own() -> None:
	def request(status: int, third_party: bool) -> RequestEntry:
		return RequestEntry(
			url="https://example.com/x", domain="example.com", resource_type="image", method="GET",
			time=datetime.now(UTC), status=status, third_party=third_party,
		)  # fmt: skip

	requests = [request(403, False), request(429, False), request(404, False), request(200, False), request(403, True)]
	snapshot = NetworkSnapshot(name="before_click", taken_at=datetime.now(UTC), requests=requests)
	assert snapshot.refused_requests == 2
