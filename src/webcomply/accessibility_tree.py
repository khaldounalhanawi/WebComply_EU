import re
from dataclasses import dataclass
from typing import Any, NamedTuple

from playwright.async_api import CDPSession, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.banner_scripts import READ_ELEMENT_JS
from webcomply.banner_words import ANSWER_WORDS, TOPIC_WORDS
from webcomply.records import BannerButton, BoundingBox

TOPIC = re.compile(TOPIC_WORDS, re.IGNORECASE)
ANSWER = re.compile(ANSWER_WORDS, re.IGNORECASE)
CONTROL_ROLES = ("button", "link")


class TreeNode(NamedTuple):
	"""One entry of Chromium's accessibility tree."""

	role: str
	name: str
	ignored: bool  # left out of what assistive tools see, e.g. not rendered
	parent: str | None
	children: list[str]
	backend_id: int | None  # the DOM node behind it, for its box


class ConsentBlock(NamedTuple):
	"""A consent banner found in the accessibility tree."""

	element: str  # its role and name, e.g. `region "Banner zur Cookie-Zustimmung"`
	text: str
	box: BoundingBox
	buttons: list[BannerButton]


async def read_tree(cdp: CDPSession) -> dict[str, TreeNode]:
	"""Chromium's accessibility tree of the main page, by node ID.
	Built by the browser, it also holds what sits in closed shadow
	roots, which the page's own JavaScript can't open."""
	nodes = {}
	answer = await cdp.send("Accessibility.getFullAXTree")
	for raw in answer["nodes"]:
		nodes[raw["nodeId"]] = TreeNode(
			role=raw.get("role", {}).get("value", ""),
			name=str(raw.get("name", {}).get("value", "")).strip(),
			ignored=raw.get("ignored", False),
			parent=raw.get("parentId"),
			children=raw.get("childIds", []),
			backend_id=raw.get("backendDOMNodeId"),
		)
	return nodes


async def read_box(cdp: CDPSession, backend_id: int | None) -> BoundingBox | None:
	"""A DOM node's border box on the screen; None when it has no box
	(not rendered, `display: contents`)."""
	if backend_id is None:
		return None
	try:
		answer = await cdp.send("DOM.getBoxModel", {"backendNodeId": backend_id})
	except PlaywrightError:
		return None
	model = answer["model"]
	quad = model["border"]
	return BoundingBox(x=min(quad[0::2]), y=min(quad[1::2]), width=model["width"], height=model["height"])


async def run_on_node(cdp: CDPSession, backend_id: int | None, script: str, *args: Any) -> Any:
	"""Run `script` with a DOM node as its first argument and `args`
	after it, also for a node inside a closed shadow root; its answer,
	or None when the node is gone or not an element."""
	if backend_id is None:
		return None
	try:
		node = await cdp.send("DOM.resolveNode", {"backendNodeId": backend_id})
		object_id = node["object"]["objectId"]
		values = [{"value": arg} for arg in args]
		call = {
			"objectId": object_id,
			"functionDeclaration": script,
			"arguments": [{"objectId": object_id}, *values],
			"returnByValue": True,
		}
		answer = await cdp.send("Runtime.callFunctionOn", call)
	except PlaywrightError:
		return None
	return answer["result"].get("value")


async def read_element(cdp: CDPSession, backend_id: int | None, text_chars: int) -> dict[str, Any] | None:
	"""The banner search's own reading of a DOM node
	(`READ_ELEMENT_JS`: box, text, why it is not on the screen), also
	for one inside a closed shadow root, so a tree hit is judged on
	screen like every other hit. None when the node is gone or not an
	element."""
	return await run_on_node(cdp, backend_id, READ_ELEMENT_JS, text_chars)


async def list_controls(cdp: CDPSession) -> list[tuple[BannerButton, int]]:
	"""Every named button and link of the main page that has a box,
	each with its DOM node's backend ID, from Chromium's accessibility
	tree (closed shadow roots included), in the tree's order."""
	nodes = await read_tree(cdp)
	controls = []
	for node in nodes.values():
		if node.role not in CONTROL_ROLES or node.ignored or not node.name or node.backend_id is None:
			continue
		box = await read_box(cdp, node.backend_id)
		if box is not None:
			controls.append((BannerButton(role=node.role, name=node.name, box=box), node.backend_id))
	return controls


@dataclass
class TreeSearch:
	"""Looks for a consent block in one read of the tree, with the
	deep search's limits."""

	nodes: dict[str, TreeNode]
	cdp: CDPSession
	max_area: float  # in CSS pixels: the deep search's share of the viewport
	max_text_chars: int

	def collect_text(self, node_id: str) -> str:
		"""The text under `node_id`, in page order; it stops once
		longer than `max_text_chars`."""
		parts = []
		length = 0
		stack = [node_id]
		while stack and length <= self.max_text_chars:
			node = self.nodes.get(stack.pop())
			if node is None:
				continue
			if node.role == "StaticText" and node.name and not node.ignored:
				parts.append(node.name)
				length += len(node.name) + 1
			stack.extend(reversed(node.children))
		return " ".join(parts)

	async def list_buttons(self, node_id: str) -> list[BannerButton]:
		"""The named buttons and links under `node_id` that have a
		box."""
		buttons = []
		stack = [node_id]
		while stack:
			node = self.nodes[stack.pop()]
			stack.extend(reversed(node.children))
			if node.role not in CONTROL_ROLES or node.ignored or not node.name:
				continue
			box = await read_box(self.cdp, node.backend_id)
			if box is not None:
				buttons.append(BannerButton(role=node.role, name=node.name, box=box))
		return buttons

	async def climb(self, answer_id: str) -> ConsentBlock | None:
		"""From a consent-answer button up to the nearest parent
		element whose text has a cookie or consent word; that parent
		is the banner if it is on the screen and not too big. Too much
		text on the way up ends the climb."""
		parent_id = self.nodes[answer_id].parent
		while parent_id is not None and parent_id in self.nodes:
			parent = self.nodes[parent_id]
			text = self.collect_text(parent_id)
			if len(text) > self.max_text_chars:
				return None
			found = await read_element(self.cdp, parent.backend_id, 0) if TOPIC.search(text) else None
			if found is not None:
				box = BoundingBox(**found["box"])
				if found["hidden"] is not None or box.width * box.height > self.max_area:
					return None
				buttons = await self.list_buttons(parent_id)
				element = f'{parent.role} "{parent.name}"' if parent.name else parent.role
				return ConsentBlock(element=element, text=text, box=box, buttons=buttons)
			parent_id = parent.parent
		return None


async def find_consent_block(page: Page, cdp: CDPSession, max_share: float, max_text_chars: int) -> ConsentBlock | None:
	"""The first banner in Chromium's accessibility tree of the main
	page: the nearest block around a button with a consent answer
	whose text has a cookie or consent word, on the screen, within
	`max_share` of the viewport and `max_text_chars`."""
	viewport = page.viewport_size
	if viewport is None:
		return None
	nodes = await read_tree(cdp)
	max_area = max_share * viewport["width"] * viewport["height"]
	search = TreeSearch(nodes, cdp, max_area, max_text_chars)
	for node_id, node in nodes.items():
		if node.role not in CONTROL_ROLES or node.ignored or not ANSWER.search(node.name):
			continue
		block = await search.climb(node_id)
		if block is not None:
			return block
	return None
