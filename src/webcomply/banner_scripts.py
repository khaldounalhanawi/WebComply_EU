# The JavaScript the banner search (`banner_detector.py`), the DOM measurement (`banner_dom.py`) and the settings
# layer's save test (`consent_records.py`) and the snapshots' Consent Mode reading (`consent_mode.py`) run in the page.
# Each script only reads the page.

# Shared by every script below. On the screen = rendered, not hidden, not transparent, has a size, inside the viewport;
# otherwise the reason it is not (`HiddenReason`, for N2).
ON_SCREEN_JS = """
	const hiddenReason = (element) => {
		if (!element.checkVisibility()) return "not_rendered";
		if (!element.checkVisibility({ visibilityProperty: true })) return "invisible";
		if (!element.checkVisibility({ opacityProperty: true })) return "transparent";
		const box = element.getBoundingClientRect();
		if (box.width === 0 || box.height === 0) return "zero_size";
		const inside = box.right > 0 && box.bottom > 0 && box.left < window.innerWidth && box.top < window.innerHeight;
		return inside ? null : "off_screen";
	};
	// innerText is empty for text that is not shown (visibility hidden): then the plain text of the page code
	const readText = (element) => (element.innerText || "").trim() || (element.textContent || "").trim();
	const describe = (element, textChars) => {
		const id = element.id ? `#${element.id}` : "";
		const classes = [...element.classList].slice(0, 3).map((name) => `.${name}`).join("");
		const box = element.getBoundingClientRect();
		return {
			element: element.tagName.toLowerCase() + id + classes,
			text: readText(element).slice(0, textChars),
			box: { x: box.x, y: box.y, width: box.width, height: box.height },
			hidden: hiddenReason(element),
			iframe: element.tagName === "IFRAME" ? { name: element.name || element.id, src: element.src } : null,
		};
	};
"""

# One element found by a selector: its description, with `hidden` null when it is on the screen and `iframe` (its
# name or id, and address) when it is an iframe.
READ_ELEMENT_JS = "(element, textChars) => {" + ON_SCREEN_JS + "return describe(element, textChars); }"

# Every script that searches for the banner returns the element it found as `node`, so node 8 starts from that
# element and not from its description.

# Shared by the searches that can hit a backdrop (needs `args.topic`, `args.answer`; `args.wantHidden` optional).
# A banner = topic words + an answer button. `narrowBanner`: a floating element over (almost) the whole screen is a
# backdrop, e.g. a full-screen dialog or a consent tool's dimmed layer: the banner is the part inside it that holds
# the cookie words and the consent answer; then, out of a backdrop, through wrappers that draw nothing themselves (no
# background, border or shadow), into the only child that holds all their text: the banner is the first box drawn.
# `climbToBanner` (needs `args.maxShare`, `args.maxTextChars`): from an element up to the nearest parent with topic
# words outside its own buttons and an answer button, on the screen and within the limits; a row of buttons whose
# labels say "cookies" is not the banner, but it is kept when no parent above it has the words. `growBanner`: a
# consent tool's selector or rule can name a part of the banner, e.g. its accept button (gov.uk); an element with no
# buttons inside can't be the banner, so it is climbed from. An iframe, a shadow host or a custom element may hold
# buttons we can't see, so it stays.
BANNER_PARTS_JS = """
	const topic = new RegExp(args.topic, "i");
	const answer = new RegExp(args.answer, "i");
	const controls = "button, a, [role=button], input[type=button], input[type=submit]";
	// a banner on the screen is judged by the text it shows; a hidden one (N2) by the text in its page code
	const textOf = (element) => (args.wantHidden ? readText(element) : element.innerText || "");
	const hasAnswer = (element) => [...element.querySelectorAll(controls)]
		.some((control) => answer.test(textOf(control) || control.value || ""));
	const isBanner = (element) => topic.test(textOf(element)) && hasAnswer(element);
	const coversScreen = (element) => {
		const box = element.getBoundingClientRect();
		return box.width * box.height >= 0.9 * window.innerWidth * window.innerHeight;
	};
	const childrenOf = (element) => [...(element.shadowRoot ? element.shadowRoot.children : []), ...element.children];
	const isClear = (color) => color === "transparent" || (color.startsWith("rgba(") && color.endsWith(", 0)"));
	const isDrawn = (element) => {
		const style = getComputedStyle(element);
		const border = ["top", "right", "bottom", "left"].some((side) =>
			parseFloat(style.getPropertyValue(`border-${side}-width`)) > 0
			&& style.getPropertyValue(`border-${side}-style`) !== "none"
			&& !isClear(style.getPropertyValue(`border-${side}-color`)));
		const painted = style.backgroundImage !== "none" || style.boxShadow !== "none";
		return !isClear(style.backgroundColor) || border || painted;
	};
	const narrowBanner = (element) => {
		let banner = element;
		while (coversScreen(banner)) {
			const inside = childrenOf(banner).find(isBanner);
			if (!inside) break;
			banner = inside;
		}
		while (banner !== element && !isDrawn(banner)) {
			const text = textOf(banner).trim();
			const inside = childrenOf(banner).find((child) => textOf(child).trim() === text);
			if (!inside) break;
			banner = inside;
		}
		return banner;
	};
	const holdsControls = (element) => element.tagName === "IFRAME" || element.shadowRoot !== null
		|| element.tagName.includes("-") || element.querySelector(controls) !== null;
	const outerParent = (node) => node.parentElement || node.getRootNode().host || null;
	const textOutsideControls = (element) => {
		let text = textOf(element);
		for (const control of element.querySelectorAll(controls)) text = text.replace(textOf(control), "");
		return text;
	};
	const climbToBanner = (start) => {
		const viewArea = window.innerWidth * window.innerHeight;
		let fallback = null;
		for (let node = outerParent(start); node && node !== document.documentElement; node = outerParent(node)) {
			if (textOf(node).length > args.maxTextChars) break;
			if (!isBanner(node)) continue;
			const box = node.getBoundingClientRect();
			if (hiddenReason(node) !== null || box.width * box.height > args.maxShare * viewArea) break;
			if (topic.test(textOutsideControls(node))) return node;
			fallback = fallback || node;
		}
		return fallback;
	};
	const growBanner = (element) => {
		if (!element.matches(controls) && holdsControls(element)) return element;
		return climbToBanner(element) || element;
	};
"""

# Known consent tools' banners (node 5): per `[cmp, selector]`, the first match in the page, else in the first open
# shadow root that has one; it counts when it is on the screen, or with `wantHidden` (N2) when it is not. One on the
# screen that is a part of the banner is grown to it, and one that is a backdrop narrowed to the banner inside it
# (Didomi's `#didomi-popup` is the dimmed layer).
SELECTOR_SEARCH_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ BANNER_PARTS_JS
	+ """
	const roots = [document];
	for (let index = 0; index < roots.length; index++) {
		for (const element of roots[index].querySelectorAll("*")) {
			if (element.shadowRoot) roots.push(element.shadowRoot);
		}
	}
	for (const [cmp, selector] of args.selectors) {
		const root = roots.find((candidate) => candidate.querySelector(selector) !== null);
		if (!root) continue;
		const element = root.querySelector(selector);
		const shown = hiddenReason(element) === null;
		if (shown === args.wantHidden) continue;
		const banner = shown ? narrowBanner(growBanner(element)) : element;
		return { cmp, selector, node: banner, ...describe(banner, args.textChars) };
	}
	return null;
}"""
)

# The innermost floating element (fixed, sticky, layered, or a dialog) with topic words and an answer button, also
# inside open shadow roots; innermost, so a full-page wrapper never counts as the banner. `wholeDocument`: in an
# iframe the banner often is the whole document, so its body counts too. `wantHidden` (N2): only elements that are
# not on the screen count, instead of only those that are.
KEYWORD_SEARCH_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ BANNER_PARTS_JS
	+ """
	const isFloating = (element, style) => style.position === "fixed" || style.position === "sticky"
		|| (style.position === "absolute" && parseInt(style.zIndex, 10) >= 10)
		|| element.tagName === "DIALOG" || ["dialog", "alertdialog"].includes(element.getAttribute("role"));
	const found = [];
	const visit = (root) => {
		for (const element of root.querySelectorAll("*")) {
			if (element.shadowRoot) visit(element.shadowRoot);
			const shown = hiddenReason(element) === null;
			if (isFloating(element, getComputedStyle(element)) && shown !== args.wantHidden && isBanner(element)) {
				found.push(element);
			}
		}
	};
	visit(document);
	if (found.length === 0 && args.wholeDocument && document.body && isBanner(document.body)) found.push(document.body);
	const inner = found.filter((element) => !found.some((other) => other !== element && element.contains(other)));
	if (inner.length === 0) return null;
	const banner = narrowBanner(inner[0]);
	return { node: banner, ...describe(banner, args.textChars) };
}"""
)


# Deep search (node 6, phase 2): a banner that sits in the page flow instead of floating over it, e.g. a bar at the
# top. Starts from each consent button on the screen (page and open shadow roots) and climbs to the banner around it
# (`climbToBanner`), so a page section or the whole page never counts. Climbing from the buttons keeps it cheap on
# big pages (no text read for every element).
DEEP_SEARCH_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ BANNER_PARTS_JS
	+ """
	const roots = [document];
	for (let index = 0; index < roots.length; index++) {
		for (const element of roots[index].querySelectorAll("*")) {
			if (element.shadowRoot) roots.push(element.shadowRoot);
		}
	}
	for (const root of roots) {
		for (const control of root.querySelectorAll(controls)) {
			if (hiddenReason(control) !== null || !answer.test(control.innerText || control.value || "")) continue;
			const banner = climbToBanner(control);
			if (banner) return { node: banner, ...describe(banner, args.textChars) };
		}
	}
	return null;
}"""
)

# autoconsent rules (node 6 step 1), checked the way autoconsent checks them (lib/cmps/base.ts, lib/dom-actions.ts at
# the pinned commit), but only read: a rule counts when its `detectCmp` steps and then its `detectPopup` steps pass
# (a failed step ends the rule unless it is `optional`). Waiting steps are checked at once (the search polls anyway);
# `eval` steps need autoconsent's own scripts, which are not run, so they fail; any other step is unknown and fails,
# as in autoconsent. A selector array is a chain through shadow roots and same-origin iframes. The element recorded is
# the first one on the screen named by the rule's popup check (then its other selectors); a rule whose elements are
# all off the screen does not count, so a hit always means a banner on the screen. A part of the banner is grown to
# it, a backdrop narrowed to the banner inside it.
CMP_RULES_JS = (
	"(args) => {"
	+ ON_SCREEN_JS
	+ BANNER_PARTS_JS
	+ r"""
	const queryOne = (selector, parent) => {
		if (selector.startsWith("xpath/")) {
			const snapshot = XPathResult.ORDERED_NODE_SNAPSHOT_TYPE;
			const found = document.evaluate(selector.slice(6), parent, null, snapshot, null);
			return Array.from({ length: found.snapshotLength }, (_, index) => found.snapshotItem(index));
		}
		if (/^(aria|text|pierce)\//.test(selector)) return [];
		if (parent.shadowRoot) return [...parent.shadowRoot.querySelectorAll(selector)];
		if (parent.contentDocument && parent.contentDocument.querySelectorAll) {
			return [...parent.contentDocument.querySelectorAll(selector)];
		}
		return [...parent.querySelectorAll(selector)];
	};
	const select = (selector) => {
		if (typeof selector === "string") return queryOne(selector, document);
		let parent = document;
		let matches = [];
		for (const part of selector) {
			matches = queryOne(part, parent);
			if (matches.length === 0) return [];
			parent = matches[0];
		}
		return matches;
	};
	// autoconsent's own idea of visible (lib/utils.ts isElementVisible)
	const ruleVisible = (element) => element.offsetParent !== null
		|| (getComputedStyle(element).position === "fixed" && getComputedStyle(element).display !== "none");
	const visibleCheck = (selector, check) => {
		const results = select(selector).map(ruleVisible);
		if (check === "none") return results.every((result) => !result);
		if (results.length === 0) return false;
		return check === "any" ? results.some(Boolean) : results.every(Boolean);
	};
	const runSteps = (steps) => steps.every((step) => evaluate(step) || step.optional);
	const evaluate = (step) => {
		if (step.eval) return false;
		const results = [];
		if (step.exists) results.push(select(step.exists).length > 0);
		if (step.visible) results.push(visibleCheck(step.visible, step.check || "all"));
		if (step.waitFor) results.push(select(step.waitFor).length > 0);
		if (step.waitForVisible) results.push(visibleCheck(step.waitForVisible, step.check || "any"));
		if (step.wait) results.push(true);
		if (step.cookieContains) results.push(document.cookie.includes(step.cookieContains));
		if (step.if) {
			if ((!step.if.exists && !step.if.visible) || !step.then) return false;
			const branch = evaluate(step.if) ? step.then : step.else;
			results.push(branch ? runSteps(branch) : true);
		}
		if (step.any) results.push(step.any.some((inner) => evaluate(inner)));
		if (results.length === 0) return false;
		const passed = results.every(Boolean);
		return step.negated ? !passed : passed;
	};
	const namedSelectors = (steps, keys, out) => {
		for (const step of steps || []) {
			if (step.negated) continue;
			for (const key of keys) if (step[key]) out.push(step[key]);
			namedSelectors(step.any, keys, out);
			namedSelectors(step.then, keys, out);
		}
		return out;
	};
	const bannerOf = (rule) => {
		const shown = ["visible", "waitForVisible"];
		const present = ["exists", "waitFor"];
		const selectors = namedSelectors(rule.detectPopup, shown, []);
		namedSelectors(rule.detectPopup, present, selectors);
		namedSelectors(rule.detectCmp, [...shown, ...present], selectors);
		for (const selector of selectors) {
			const element = select(selector).find((candidate) => hiddenReason(candidate) === null);
			if (element) return { selector: typeof selector === "string" ? selector : selector.join(" >> "), element };
		}
		return null;
	};
	for (const rule of args.rules) {
		try {
			const pattern = rule.runContext && rule.runContext.urlPattern;
			if (pattern && !window.location.href.match(pattern)) continue;
			if (!rule.detectCmp || !rule.detectPopup) continue;
			if (!runSteps(rule.detectCmp) || !runSteps(rule.detectPopup)) continue;
			const banner = bannerOf(rule);
			if (!banner) continue;
			const element = narrowBanner(growBanner(banner.element));
			return { rule: rule.name, selector: banner.selector, node: element, ...describe(element, args.textChars) };
		} catch (error) {
			// a selector or pattern this browser can't read: the rule does not count
		}
	}
	return null;
}"""
)


# The clickable elements inside a banner that are no button or link in the accessibility tree (node 8a, only when the
# tree gave no reject or no settings): a control the tree leaves out (inside `aria-hidden`), an element with a click
# handler attribute or in the tab order, or the outermost one with a pointer cursor (its children inherit it); form
# fields and labels are choices, not answers. Each is visible, shows 1 to 100 characters, and neither sits inside nor
# holds a real control, so a button is never counted twice. Page and open shadow roots; returns the elements.
CLICKABLES_JS = """(banner) => {
	const native = "button, a[href], [role=button], [role=link], input[type=button], input[type=submit]";
	const fields = "input, select, textarea, option, label";  // choices inside the banner, not answers
	const labelOf = (element) => ((element.innerText || element.value || element.getAttribute("aria-label") || "")
		.trim());
	const pointer = (element) => element instanceof Element && getComputedStyle(element).cursor === "pointer";
	const inTabOrder = (element) => element.hasAttribute("tabindex") && element.tabIndex >= 0;
	const isClickable = (element) => element.matches(native) || element.hasAttribute("onclick") || inTabOrder(element)
		|| (pointer(element) && !pointer(element.parentElement || element.getRootNode().host));
	const found = [];
	const visit = (root) => {
		for (const element of root.querySelectorAll("*")) {
			if (element.shadowRoot) visit(element.shadowRoot);
			const box = element.getBoundingClientRect();
			const label = labelOf(element);
			if (!element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
			if (box.width === 0 || box.height === 0 || label.length === 0 || label.length > 100) continue;
			if (!isClickable(element) || (element.matches(fields) && !element.matches(native))) continue;
			const insideNative = element.parentElement && element.parentElement.closest(native);
			const holdsNative = !element.matches(native) && element.querySelector(native) !== null;
			if (!insideNative && !holdsNative) found.push(element);
		}
	};
	if (banner.shadowRoot) visit(banner.shadowRoot);
	visit(banner);
	return found;
}"""

# Role, name and shown text of an element `CLICKABLES_JS` found.
READ_CLICKABLE_JS = """(element) => {
	const text = (element.innerText || element.value || "").trim().slice(0, 200);
	const isLink = element.matches("a[href], [role=link]");
	return { role: isLink ? "link" : "button", name: (element.getAttribute("aria-label") || text).trim(), text };
}"""


# The settings button's element as 8d needs it to find it again; `href` only for a real link to another page.
READ_TARGET_JS = """(element) => {
	const sameDocument = element.href && element.href.split("#")[0] === location.href.split("#")[0];
	const isLink = element.matches("a[href]") && /^https?:$/.test(element.protocol) && !sameDocument;
	return {
		tag: element.tagName.toLowerCase(),
		element_id: element.id || null,
		classes: [...element.classList].slice(0, 10),
		href: isLink ? element.href : null,
	};
}"""

# Shared by the DOM measurement's scripts and the click (8b). A web component shows the page's own elements and text
# through its <slot>s, so what is drawn inside an element is not always inside it in the page code: `parentOf` is the
# parent as drawn (the slot an element is shown in, else its parent, across a shadow root's boundary; a slot in a
# closed shadow root can't be seen from outside, so there the page-code parent), `isInside` also counts what the
# element's own slots show, and `reachesPoint` says whether a click at (x, y) lands on the element: the top element at
# that point, asked in the element's own shadow root (a closed one too: the code runs on a node inside it), is the
# element or drawn inside it. `seenOpacity`: an element's opacity with every parent's multiplied in.
PARENTS_JS = """
	const parentOf = (node) => node.assignedSlot || node.parentElement || node.getRootNode().host || null;
	const isInside = (element, node) => {
		const slots = [...element.querySelectorAll("slot"), ...(element.tagName === "SLOT" ? [element] : [])];
		const slotted = new Set(slots.flatMap((slot) => slot.assignedElements({ flatten: true })));
		for (let current = node; current; current = current.parentElement || current.getRootNode().host || null) {
			if (current === element || slotted.has(current)) return true;
		}
		return false;
	};
	const reachesPoint = (element, x, y) => {
		const top = element.getRootNode().elementsFromPoint(x, y)[0];
		return top !== undefined && isInside(element, top);
	};
	const seenOpacity = (element) => {
		let opacity = 1;
		for (let node = element; node !== null; node = parentOf(node)) {
			opacity *= parseFloat(getComputedStyle(node).opacity);
		}
		return opacity;
	};
"""

# The computed styles of one banner button or link (node 10a). Its background is its own colour, or the first
# non-transparent colour of a parent behind it; null when none has one (the page's default, usually white).
MEASURE_CONTROL_JS = (
	"(element) => {"
	+ PARENTS_JS
	+ """
	const isClear = (color) => color === "transparent" || (color.startsWith("rgba(") && color.endsWith(", 0)"));
	const style = getComputedStyle(element);
	let background = null;
	let backgroundFrom = null;
	let backgroundImage = false;
	for (let node = element; node !== null && background === null; node = parentOf(node)) {
		const nodeStyle = getComputedStyle(node);
		backgroundImage = backgroundImage || nodeStyle.backgroundImage !== "none";
		if (!isClear(nodeStyle.backgroundColor)) {
			background = nodeStyle.backgroundColor;
			backgroundFrom = node === element ? "self" : node.tagName.toLowerCase() + (node.id ? `#${node.id}` : "");
		}
	}
	const sides = ["top", "right", "bottom", "left"];
	const widest = sides.reduce((best, side) => {
		const width = parseFloat(style.getPropertyValue(`border-${side}-width`));
		return width > best.width ? { side, width } : best;
	}, { side: "top", width: 0 });
	const box = element.getBoundingClientRect();
	return {
		tag: element.tagName.toLowerCase(),
		text: (element.innerText || "").trim().slice(0, 200),
		color: style.color,
		background_color: background,
		background_from: backgroundFrom,
		background_image: backgroundImage,
		border_width: widest.width,
		border_style: style.getPropertyValue(`border-${widest.side}-style`),
		border_color: style.getPropertyValue(`border-${widest.side}-color`),
		padding: sides.map((side) => parseFloat(style.getPropertyValue(`padding-${side}`))),
		font_size: parseFloat(style.fontSize),
		font_weight: style.fontWeight,
		opacity: seenOpacity(element),
		on_top: reachesPoint(element, box.x + box.width / 2, box.y + box.height / 2),
	};
}"""
)

# Whether a click at (x, y) lands on the element (8b's check before the click).
# Whether a click at (x, y) reaches the element (8b): "" when it does, else what is on top there: tag, id, two classes
# and the start of its text, or that nothing is (the point is off the screen).
COVERED_BY_JS = (
	"(element, x, y) => {"
	+ PARENTS_JS
	+ """
	const top = element.getRootNode().elementsFromPoint(x, y)[0];
	if (top === undefined) return "nothing (off the screen)";
	if (isInside(element, top)) return "";
	const classes = [...top.classList].slice(0, 2).map((name) => "." + name).join("");
	const text = (top.innerText || "").trim().replace(/\\s+/g, " ").slice(0, 40);
	return top.tagName.toLowerCase() + (top.id ? "#" + top.id : "") + classes + (text ? ` ("${text}")` : "");
}"""
)

# From a banner button up to the banner: the nearest parent whose box is the banner's (within 2 px); its HTML and
# opacity. `box` null: the element itself. Null when no parent matches.
FIND_BANNER_JS = (
	"(element, box) => {"
	+ PARENTS_JS
	+ """
	const matches = (node) => {
		if (box === null) return true;
		const rect = node.getBoundingClientRect();
		return Math.abs(rect.x - box.x) <= 2 && Math.abs(rect.y - box.y) <= 2
			&& Math.abs(rect.width - box.width) <= 2 && Math.abs(rect.height - box.height) <= 2;
	};
	for (let node = element; node !== null; node = parentOf(node)) {
		if (matches(node)) return { html: node.outerHTML, opacity: seenOpacity(node) };
	}
	return null;
}"""
)


# The choice a TCF consent tool stored, from the page's own TCF interface (`getTCData`, version 2), already decoded:
# purpose consents and legitimate interests by purpose number, and how many vendors have either. Null when the page
# has no TCF interface or it gives no answer within `waitMs`.
TCF_DATA_JS = """(waitMs) => new Promise((resolve) => {
	if (typeof window.__tcfapi !== "function") return resolve(null);
	const timer = setTimeout(() => resolve(null), waitMs);
	const countTrue = (values) => Object.values(values || {}).filter(Boolean).length;
	try {
		window.__tcfapi("getTCData", 2, (data, success) => {
			clearTimeout(timer);
			if (!success || !data) return resolve(null);
			resolve({
				tc_string: data.tcString || "",
				cmp_id: Number.isInteger(data.cmpId) ? data.cmpId : null,
				purposes: data.purpose?.consents || {},
				legitimate_interests: data.purpose?.legitimateInterests || {},
				vendor_consents: countTrue(data.vendor?.consents),
				vendor_legitimate_interests: countTrue(data.vendor?.legitimateInterests),
			});
		});
	} catch (error) {
		clearTimeout(timer);
		resolve(null);
	}
})"""


# Google Consent Mode's state in the page: Google's tag keeps it in `google_tag_data.ics` (undocumented), one entry per
# consent type with `default` and `update` as true (granted) or false (denied). Null when the page has no such store.
CONSENT_MODE_JS = """() => {
	const store = window.google_tag_data?.ics;
	if (!store || typeof store.entries !== "object" || store.entries === null) return null;
	const flag = (value) => (typeof value === "boolean" ? value : null);
	const types = {};
	for (const [name, entry] of Object.entries(store.entries)) {
		types[name] = { default: flag(entry?.default), update: flag(entry?.update) };
	}
	return {
		types,
		used_default: store.usedDefault === true,
		used_update: store.usedUpdate === true,
		set_late: store.wasSetLate === true,
	};
}"""
