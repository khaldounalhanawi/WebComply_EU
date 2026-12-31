import json
import re
from dataclasses import dataclass
from typing import Any, NamedTuple

from playwright.async_api import CDPSession, Page
from playwright.async_api import Error as PlaywrightError

from webcomply.banner_scripts import CLICKABLES_JS, READ_CLICKABLE_JS, READ_ELEMENT_JS
from webcomply.banner_words import ANSWER_WORDS, TOPIC_WORDS
from webcomply.records import BannerButton, BoundingBox

TOPIC = re.compile(TOPIC_WORDS, re.IGNORECASE)
ANSWER = re.compile(ANSWER_WORDS, re.IGNORECASE)
CONTROL_ROLES = ("button", "link")
BUTTON_TEXT_CHARS = 200
SEARCH_GROUP = "webcomply-search"
LIST_GROUP = "webcomply-list"
WITHOUT_NODE_JS = "function () { const { node, ...rest } = this; return rest; }"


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
	backend_id: int | None  # its DOM node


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


async def evaluate_on_page(
	cdp: CDPSession, script: str, args: dict[str, Any]
) -> tuple[dict[str, Any] | None, int | None]:
	"""Run a search script on the main page; what it read about the
	element it found (its `node` taken out), and that element's
	backend ID. Both None when it found nothing."""
	expression = f"({script})({json.dumps(args)})"
	try:
		answer = await cdp.send("Runtime.evaluate", {"expression": expression, "objectGroup": SEARCH_GROUP})
		if "exceptionDetails" in answer:
			raise PlaywrightError(answer["exceptionDetails"].get("text", "the search script failed"))
		object_id = answer["result"].get("objectId")
		if object_id is None:
			return None, None
		read = {"objectId": object_id, "functionDeclaration": WITHOUT_NODE_JS, "returnByValue": True}
		found = await cdp.send("Runtime.callFunctionOn", read)
		pick = {"objectId": object_id, "functionDeclaration": "function () { return this.node; }"}
		node = await cdp.send("Runtime.callFunctionOn", pick | {"objectGroup": SEARCH_GROUP})
		described = await cdp.send("DOM.describeNode", {"objectId": node["result"]["objectId"]})
	finally:
		await cdp.send("Runtime.releaseObjectGroup", {"objectGroup": SEARCH_GROUP})
	return found["result"]["value"], described["node"]["backendNodeId"]


async def list_descendants(cdp: CDPSession, backend_id: int) -> set[int]:
	"""The backend IDs of a DOM node and every node drawn inside it:
	its children, closed shadow roots included, and the page's
	elements its slots show (a web component draws the page's own
	elements in its <slot>s), with theirs."""
	ids = set()
	pending = [backend_id]
	while pending:
		shown_id = pending.pop()
		if shown_id in ids:
			continue
		answer = await cdp.send("DOM.describeNode", {"backendNodeId": shown_id, "depth": -1, "pierce": True})
		stack = [answer["node"]]
		while stack:
			node = stack.pop()
			ids.add(node["backendNodeId"])
			stack.extend(node.get("children", []))
			stack.extend(node.get("shadowRoots", []))
			slotted = [shown["backendNodeId"] for shown in node.get("distributedNodes", [])]
			pending.extend(shown for shown in slotted if shown not in ids)
	return ids


async def list_elements(cdp: CDPSession, backend_id: int, script: str) -> list[int]:
	"""Run `script`, which returns a list of elements, on a DOM node
	(also inside a closed shadow root); the backend IDs of those
	elements."""
	node = await cdp.send("DOM.resolveNode", {"backendNodeId": backend_id, "objectGroup": LIST_GROUP})
	try:
		object_id = node["object"]["objectId"]
		call = {"objectId": object_id, "functionDeclaration": script, "arguments": [{"objectId": object_id}]}
		answer = await cdp.send("Runtime.callFunctionOn", call | {"objectGroup": LIST_GROUP})
		listed = await cdp.send(
			"Runtime.getProperties", {"objectId": answer["result"]["objectId"], "ownProperties": True}
		)
		ids = []
		for entry in listed["result"]:
			element_id = entry.get("value", {}).get("objectId")
			if entry["name"].isdigit() and element_id is not None:
				described = await cdp.send("DOM.describeNode", {"objectId": element_id})
				ids.append(described["node"]["backendNodeId"])
	finally:
		await cdp.send("Runtime.releaseObjectGroup", {"objectGroup": LIST_GROUP})
	return ids


async def list_code_controls(cdp: CDPSession, banner_id: int, known: set[int]) -> list[tuple[BannerButton, int]]:
	"""The clickable elements inside the banner that the accessibility
	tree has no button or link for (`CLICKABLES_JS`), each with its
	backend ID; those in `known` and those without a box left out."""
	controls = []
	for backend_id in await list_elements(cdp, banner_id, CLICKABLES_JS):
		read = await run_on_node(cdp, backend_id, READ_CLICKABLE_JS)
		box = await read_box(cdp, backend_id)
		if backend_id in known or read is None or box is None:
			continue
		controls.append((BannerButton(**read, box=box, found_in="page_code"), backend_id))
	return controls


def collect_text(nodes: dict[str, TreeNode], node_id: str, max_chars: int, skip_controls: bool = False) -> str:
	"""The text under `node_id`, in page order, without the text of
	its buttons and links with `skip_controls`; it stops once longer
	than `max_chars`."""
	parts = []
	length = 0
	stack = [node_id]
	while stack and length <= max_chars:
		current_id = stack.pop()
		node = nodes.get(current_id)
		if node is None or (skip_controls and current_id != node_id and node.role in CONTROL_ROLES):
			continue
		if node.role == "StaticText" and node.name and not node.ignored:
			parts.append(node.name)
			length += len(node.name) + 1
		stack.extend(reversed(node.children))
	return " ".join(parts)


async def list_controls(cdp: CDPSession) -> list[tuple[BannerButton, int]]:
	"""Every named button and link of the main page that has a box,
	each with its DOM node's backend ID, from Chromium's accessibility
	tree (closed shadow roots included), in the tree's order."""
	nodes = await read_tree(cdp)
	controls = []
	for node_id, node in nodes.items():
		if node.role not in CONTROL_ROLES or node.ignored or not node.name or node.backend_id is None:
			continue
		box = await read_box(cdp, node.backend_id)
		if box is not None:
			text = collect_text(nodes, node_id, BUTTON_TEXT_CHARS)
			controls.append((BannerButton(role=node.role, name=node.name, box=box, text=text), node.backend_id))
	return controls


@dataclass
class TreeSearch:
	"""Looks for a consent block in one read of the tree, with the
	deep search's limits."""

	nodes: dict[str, TreeNode]
	cdp: CDPSession
	max_area: float  # in CSS pixels: the deep search's share of the viewport
	max_text_chars: int

	async def list_buttons(self, node_id: str) -> list[BannerButton]:
		"""The named buttons and links under `node_id` that have a
		box."""
		buttons = []
		stack = [node_id]
		while stack:
			current_id = stack.pop()
			node = self.nodes[current_id]
			stack.extend(reversed(node.children))
			if node.role not in CONTROL_ROLES or node.ignored or not node.name:
				continue
			box = await read_box(self.cdp, node.backend_id)
			if box is not None:
				text = collect_text(self.nodes, current_id, BUTTON_TEXT_CHARS)
				buttons.append(BannerButton(role=node.role, name=node.name, box=box, text=text))
		return buttons

	async def climb(self, answer_id: str) -> ConsentBlock | None:
		"""From a consent-answer button up to the nearest parent
		element whose text has a cookie or consent word outside its
		buttons and links, on the screen and not too big; a parent
		with the word only on its buttons is kept in case no parent
		above has it. Too much text on the way up ends the climb."""
		fallback = None
		parent_id = self.nodes[answer_id].parent
		while parent_id is not None and parent_id in self.nodes:
			parent = self.nodes[parent_id]
			text = collect_text(self.nodes, parent_id, self.max_text_chars)
			if len(text) > self.max_text_chars:
				break
			found = await read_element(self.cdp, parent.backend_id, 0) if TOPIC.search(text) else None
			if found is not None:
				box = BoundingBox(**found["box"])
				if found["hidden"] is not None or box.width * box.height > self.max_area:
					break
				block = await self.read_block(parent_id, text, box)
				if TOPIC.search(collect_text(self.nodes, parent_id, self.max_text_chars, skip_controls=True)):
					return block
				fallback = fallback or block
			parent_id = parent.parent
		return fallback

	async def read_block(self, node_id: str, text: str, box: BoundingBox) -> ConsentBlock:
		"""The consent block at `node_id`, with its buttons."""
		node = self.nodes[node_id]
		buttons = await self.list_buttons(node_id)
		element = f'{node.role} "{node.name}"' if node.name else node.role
		return ConsentBlock(element=element, text=text, box=box, buttons=buttons, backend_id=node.backend_id)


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
