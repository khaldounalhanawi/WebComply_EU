from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Browser, Page
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from webcomply.banner_detector import search_for_banner
from webcomply.config import WebComplySettings
from webcomply.records import FirstLook
from webcomply.vision import run_vision_check
from webcomply.vision_llm import VisionAgent, create_vision_agent

pytestmark = pytest.mark.browser

# A page the detector can't read as a banner: no cookie words, no floating layer.
PLAIN_PAGE = '<main><h1>Willkommen</h1><button id="go">Weiter lesen</button></main>'
BANNER_REPLY: dict[str, Any] = {
	"seen": "a consent layer drawn as an image",
	"verdict": "consent_banner",
	"reject": {
		"name": "Alles ablehnen",
		"label": "Alles ablehnen",
		"box": {"x": 10, "y": 60, "width": 120, "height": 30},
	},
	"settings": {"name": None, "label": "Optionen", "box": {"x": 200, "y": 50, "width": 100, "height": 40}},
	"short_reason": "consent layer drawn as an image",
}


def answer_with(reply: dict[str, Any], received: list[list[ModelMessage]] | None = None) -> VisionAgent:
	"""A vision agent with a stand-in model that always gives `reply`
	(a dict with `raise` fails)."""

	def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
		if received is not None:
			received.append(messages)
		if "raise" in reply:
			raise RuntimeError(reply["raise"])
		return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])

	return create_vision_agent(FunctionModel(answer))


def make_first_look() -> FirstLook:
	return FirstLook(attempts=1, status=200, final_url="https://www.shop.example/", text="Willkommen")


@pytest.fixture
async def page(browser: Browser) -> AsyncGenerator[Page]:
	context = await browser.new_context(viewport={"width": 1366, "height": 768})
	yield await context.new_page()
	await context.close()


async def search_then_ask(page: Page, scan_dir: Path, settings: WebComplySettings, agent: VisionAgent | None):
	search, _ = await search_for_banner(page, scan_dir, settings)
	await run_vision_check(page, search, scan_dir, make_first_look(), agent, settings.timeout_s)
	return search


async def test_banner_seen_only_by_the_vision_check_becomes_the_hit(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(PLAIN_PAGE)
	received: list[list[ModelMessage]] = []
	search = await search_then_ask(page, tmp_path, settings, answer_with(BANNER_REPLY, received))
	assert search.hit is not None
	assert search.hit.found_by == "llm_vision"
	assert search.hit.method == "vision"
	assert search.hit.bounding_box.model_dump() == {"x": 10, "y": 50, "width": 290, "height": 40}  # around the buttons
	assert search.vision is not None
	assert search.vision.buttons_found == []  # no button with these names in the page: the model's boxes stand
	assert search.hit.text == "a consent layer drawn as an image"  # what the model saw
	assert search.phase == "vision"
	assert search.banner_unsure is None
	assert search.screenshot_file == "screenshots/05_vision.png"
	assert (tmp_path / "screenshots" / "05_vision.png").stat().st_size > 0
	assert search.vision is not None
	assert search.vision.screenshot_file == "screenshots/05_vision.png"
	assert [tree.file for tree in search.vision.trees] == ["accessibility/01_page.yaml"]
	assert 'button "Weiter lesen"' in search.vision.prompt  # the saved tree went into the call
	assert len(received) == 1


async def test_no_banner_answer_is_recorded_and_sure(page: Page, tmp_path: Path, settings: WebComplySettings) -> None:
	await page.set_content(PLAIN_PAGE)
	search = await search_then_ask(
		page,
		tmp_path,
		settings,
		answer_with({"seen": "the shop page, no popup", "verdict": "no_consent_banner", "short_reason": "plain"}),
	)
	assert search.hit is None
	assert search.banner_unsure is None
	assert search.vision is not None
	assert search.vision.answer is not None
	assert search.vision.answer.verdict == "no_consent_banner"
	assert search.screenshot_file is None  # only set when a banner was found


async def test_unclear_answer_leaves_no_banner_unconfirmed(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(PLAIN_PAGE)
	agent = answer_with(
		{"seen": "a layer in the middle", "verdict": "unclear", "short_reason": "layer may be a newsletter"}
	)
	search = await search_then_ask(page, tmp_path, settings, agent)
	assert search.hit is None
	assert search.banner_unsure == "unclear"


async def test_failed_call_leaves_no_banner_unconfirmed(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(PLAIN_PAGE)
	search = await search_then_ask(page, tmp_path, settings, answer_with({"raise": "rate limited"}))
	assert search.hit is None
	assert search.banner_unsure == "not_available"
	assert search.vision is not None
	assert search.vision.error == "RuntimeError: rate limited"


async def test_ai_off_makes_no_call_and_leaves_no_banner_unconfirmed(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(PLAIN_PAGE)
	search = await search_then_ask(page, tmp_path, settings, None)
	assert search.hit is None
	assert search.vision is None
	assert search.banner_unsure == "ai_off"
	assert not (tmp_path / "screenshots" / "05_vision.png").exists()


async def test_named_buttons_get_their_real_box_from_the_page(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(PLAIN_PAGE)
	real = await page.locator("#go").bounding_box()
	assert real is not None
	reply = {**BANNER_REPLY, "reject": {**BANNER_REPLY["reject"], "name": "Weiter lesen"}}
	search = await search_then_ask(page, tmp_path, settings, answer_with(reply))
	assert search.vision is not None
	found = search.vision.buttons_found
	assert [(button.role, button.name, button.frame_url) for button in found] == [("reject", "Weiter lesen", None)]
	assert found[0].box.model_dump() == real  # read from the page, not the model's guess (10, 60, 120, 30)
	assert search.hit is not None
	box = search.hit.bounding_box
	assert box.x == min(real["x"], 200)  # the real reject box and the model's settings box (no name)
	assert box.y == min(real["y"], 50)


async def test_banner_below_the_window_in_the_page_code_asks_for_a_human(
	page: Page, tmp_path: Path, settings: WebComplySettings
) -> None:
	await page.set_content(
		'<main style="height: 2000px">Artikel</main>'
		'<section aria-label="Cookie-Hinweis">Wir verwenden Cookies. <button>Alle akzeptieren</button></section>'
	)
	agent = answer_with({"seen": "the article page, no popup", "verdict": "no_consent_banner", "short_reason": "plain"})
	search = await search_then_ask(page, tmp_path, settings, agent)
	assert search.hit is None  # the visitor did not see it: no banner hit
	assert search.banner_unsure == "tree_disagrees"
	assert search.vision is not None
	assert search.vision.tree_hint is not None
	assert search.vision.tree_hint.startswith("accessibility/01_page.yaml: ")
