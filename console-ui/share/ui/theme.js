/* PiKVM Console UI - themes (built-in + uploaded). Author: Kristopher Warnock. License: GPLv3. */
"use strict";

/*
 * Themes are .css files with a header comment (@name, @author, @version, @description, @type).
 *   - Color themes (@type colors, @base blue|carbon): one ":root { }" block of color variables.
 *   - Layout themes (@type layout): any CSS, minus anything that loads from the network.
 * The kvmd-ui-themes service (/ui-themes/) validates and stores them on the PiKVM, and one of
 * each is active for every browser. Without the service, only the built-in color themes are
 * offered and the pick is remembered in this browser.
 */

export const FORMAT = "pikvm-console-ui-theme/1";
export const API = new URL("../../ui-themes/", import.meta.url).href;
export const MAX_BYTES = 64 * 1024;

export const TOKENS = [
	"bg", "topbar", "panel", "surface", "surface-2", "surface-3",
	"border", "border-strong", "text", "text-dim", "text-faint",
	"accent", "accent-hover", "accent-fg", "accent-text", "accent-soft", "accent-border",
	"label", "danger", "danger-soft", "ok", "warn", "kbd-bg", "kbd-border", "track",
];

export const BUILTINS = [
	{id: "blue", name: "Blue", author: "Built in", base: "blue", builtin: true,
		swatch: ["#0d0f13", "#22262e", "#3b6ee0", "#e8eaee"]},
	{id: "carbon", name: "Carbon", author: "Built in", base: "carbon", builtin: true,
		swatch: ["#050505", "#1f1f1f", "#e8e8e8", "#9b9b9b"]},
];

// Same rule as the service: hex, or rgb()/rgba()/hsl()/hsla() made of numbers only.
const VALUE_RE = /^(#[0-9a-fA-F]{3,4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}|(rgb|rgba|hsl|hsla)\([0-9.%\s,/+\-deg]{1,60}\))$/;
const CACHE_KEY = "ui.themeCache";
const LAYOUT_CACHE_KEY = "ui.layoutCache";


export function swatchOf(theme) {
	if (theme.builtin) {
		return theme.swatch;
	}
	let base = BUILTINS.find((b) => b.id === theme.base) || BUILTINS[0];
	let c = theme.colors || {};
	return [c["bg"] || base.swatch[0], c["surface-2"] || base.swatch[1], c["accent"] || base.swatch[2], c["text"] || base.swatch[3]];
}


/* How light a color is, 0 to 1, or 0 if it's missing. The canvas turns any color into #rrggbb. */
function lightness(color) {
	let ctx = document.createElement("canvas").getContext("2d");
	ctx.fillStyle = color || "#000000";
	let rgb = /^#(..)(..)(..)$/.exec(ctx.fillStyle);
	return (rgb ? (0.2126 * parseInt(rgb[1], 16) + 0.7152 * parseInt(rgb[2], 16) + 0.0722 * parseInt(rgb[3], 16)) / 255 : 0);
}

export function themeCss(theme) {
	let lines = [];
	for (let name of TOKENS) {
		let value = theme.colors && theme.colors[name];
		if (typeof value === "string" && VALUE_RE.test(value.trim())) {
			lines.push(`\t--${name}: ${value.trim()};`);
		}
	}
	// The UI is dark by default. On a light theme its white logo and white hover text would disappear.
	let colors = theme.colors || {};
	if (lightness(colors["topbar"]) > 0.55) {
		lines.push("\t--logo-filter: brightness(0);");
	}
	if (lightness(colors["bg"]) > 0.55) {
		lines.push("\t--login-logo-filter: brightness(0);");
	}
	if (lightness(colors["panel"]) > 0.55) {
		lines.push("\t--hover-fg: var(--text);");
	}
	return `html[data-custom-theme] {\n${lines.join("\n")}\n}\n`;
}


/* Apply a theme: a built-in (no colors) or an uploaded one (base + colors). */
export function apply(theme) {
	let root = document.documentElement;
	let base = (theme && BUILTINS.some((b) => b.id === theme.base)) ? theme.base : "blue";
	let style = document.getElementById("ui-theme-custom");
	let cache = {id: (theme && theme.id) || base, base: base};
	if (theme && !theme.builtin && theme.colors) {
		cache.css = themeCss(theme);
		if (!style) {
			style = document.createElement("style");
			style.id = "ui-theme-custom";
			document.head.appendChild(style);
		}
		style.textContent = cache.css;
		root.dataset.customTheme = cache.id;
	} else {
		delete root.dataset.customTheme;
		if (style) {
			style.remove();
		}
	}
	root.dataset.theme = base;
	try {
		localStorage.setItem(CACHE_KEY, JSON.stringify(cache));
		localStorage.setItem("ui.theme", base); // read by older pages
	} catch { /* private mode */ }
}


/* Apply a layout theme ({id, css}), or the built-in Standard layout (null). Its <style> goes
 * last in <head>, after the UI's own stylesheets, so it wins ties. */
export function applyLayout(layout) {
	let root = document.documentElement;
	let style = document.getElementById("ui-theme-layout");
	if (layout && layout.css) {
		if (!style) {
			style = document.createElement("style");
			style.id = "ui-theme-layout";
		}
		document.head.appendChild(style); // (re)append: always last
		style.textContent = layout.css;
		root.dataset.layoutTheme = layout.id;
	} else {
		if (style) {
			style.remove();
		}
		delete root.dataset.layoutTheme;
	}
	try {
		if (layout && layout.css) {
			localStorage.setItem(LAYOUT_CACHE_KEY, JSON.stringify({id: layout.id, css: layout.css}));
		} else {
			localStorage.removeItem(LAYOUT_CACHE_KEY);
		}
	} catch { /* private mode, or too big to cache */ }
}

// kvmd's scripts add stylesheets of their own later on (x-desktop.css, x-mobile.css); keep the
// layout theme's <style> after them so it still wins ties.
new MutationObserver(function() {
	let style = document.getElementById("ui-theme-layout");
	if (style && document.head.lastElementChild !== style) {
		document.head.appendChild(style);
	}
}).observe(document.head, {childList: true});

export function cachedId() {
	try {
		let cache = JSON.parse(localStorage.getItem(CACHE_KEY) || "null");
		if (cache && cache.id) {
			return cache.id;
		}
		return localStorage.getItem("ui.theme") || "blue";
	} catch {
		return "blue";
	}
}


/* Talk to the theme service. Resolves with "result"; rejects with an Error whose
 * .status is the HTTP status (0 = the service isn't installed or isn't reachable). */
export async function api(method, path, body, contentType="application/json") {
	let opts = {method: method, cache: "no-store", credentials: "same-origin", headers: {"X-UI-Themes": "1"}};
	if (body !== undefined) {
		opts.headers["Content-Type"] = contentType;
		opts.body = (typeof body === "string" ? body : JSON.stringify(body));
	}
	let resp;
	try {
		resp = await fetch(API + path, opts);
	} catch (ex) {
		let err = new Error("Can't reach the theme service");
		err.status = 0;
		throw err;
	}
	let data = null;
	try {
		data = await resp.json();
	} catch { /* HTML error page: nginx without the extra, or a login redirect */ }
	if (data === null || typeof data.ok !== "boolean") {
		let err = new Error(resp.status === 413 ? "That's too big to save" : "The theme service isn't installed or isn't running");
		err.status = (resp.status === 413 ? 413 : 0);
		throw err;
	}
	if (!data.ok) {
		let err = new Error((data.result && data.result.error) || `Error ${resp.status}`);
		err.status = resp.status;
		throw err;
	}
	return data.result;
}


/* For pages that only need to show the active theme (home, sign in). */
export async function syncActive() {
	try {
		let result = await api("GET", "active");
		if (result.theme) {
			apply(result.theme);
		} else {
			let builtin = BUILTINS.find((b) => b.id === result.id) || BUILTINS[0];
			apply(builtin);
		}
		applyLayout(result.layout || null);
	} catch { /* no service: keep what the page already applied from the cache */ }
}


/* Read a picked theme file (.css, or a .json color theme from 0.4.x). The service does the real checks. */
export async function readThemeFile(file) {
	if (file.size > MAX_BYTES) {
		throw new Error("Theme file is too big (max 64 KB)");
	}
	let text = (await file.text()).replace(/^\uFEFF/, "");
	let isJson = /^\s*\{/.test(text);
	if (!isJson && !/@name\s/.test(text)) {
		throw new Error("That doesn't look like a theme: it needs a header comment with @name (get a template to see the format)");
	}
	return {body: text, contentType: (isJson ? "application/json" : "text/css")};
}


/* ---------- Community themes ------------------------------------------------
 * The themes/ folder of this project's repo is the one place where they live. Every PiKVM and every
 * hub lists them straight from there, so a theme that's added or updated in the repo shows up
 * everywhere without a new release. The browser asks GitHub, only when someone opens a theme list;
 * the PiKVM or hub never does. Picking one uploads it like any other theme, with the same checks. */
export const COMMUNITY = "https://raw.githubusercontent.com/kdw623/pikvm-console-ui/main/themes/";
const COMMUNITY_EVERY = 10 * 60 * 1000;
let __community = null; // {time, themes}

async function fromCommunity(path) {
	let resp = await fetch(COMMUNITY + path, {cache: "no-cache", credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(10000)});
	if (!resp.ok) {
		throw new Error(`GitHub answered with error ${resp.status}`);
	}
	return resp;
}

/* Resolves with {colors: [...], layout: [...]}, each like the service's own lists but without a layout's CSS */
export async function communityThemes() {
	if (__community && Date.now() - __community.time < COMMUNITY_EVERY) {
		return __community.themes;
	}
	let index = await (await fromCommunity("index.json")).json();
	let clean = (list) => (Array.isArray(list) ? list : []).filter((t) => t && /^[a-z0-9-]{1,32}$/.test(t.id) && typeof t.name === "string" && /^(colors|layouts)\/[a-z0-9-]+\.css$/.test(t.file)).map((t) => ({
		id: t.id, file: t.file, name: t.name, author: String(t.author || ""), version: String(t.version || ""), description: String(t.description || ""), base: t.base,
		pair: String(t.pair || ""), // Colors: the layout they go with. A layout: the colors made with it
		colors: Object.fromEntries(Object.entries(t.colors || {}).filter(([_, value]) => VALUE_RE.test(value))),
	}));
	__community = {time: Date.now(), themes: {colors: clean(index.colors), layout: clean(index.layouts)}};
	return __community.themes;
}

export async function communityCss(theme) {
	return await (await fromCommunity(theme.file)).text();
}


/* A starting point for a color theme: every color of the theme on screen right now. */
export function makeColorTemplate(name) {
	let cs = getComputedStyle(document.documentElement);
	let decls = "";
	for (let token of TOKENS) {
		let value = cs.getPropertyValue("--" + token).trim();
		if (VALUE_RE.test(value)) {
			decls += `\t--${token}: ${value};\n`;
		}
	}
	return [
		"/*",
		` * @name ${name || "My colors"}`,
		" * @author Your name",
		" * @version 1.0",
		" * @description What it looks like, in a sentence.",
		" * @type colors",
		` * @base ${document.documentElement.dataset.theme || "blue"}`,
		" *",
		" * Only color variables, in one :root block. Values: #hex, rgb(), rgba(), hsl() or hsla().",
		" * Delete any line you don't want to change; it then comes from the base theme.",
		" */",
		":root {",
		decls + "}",
		"",
	].join("\n");
}

/* A starting point for a layout theme. */
export function makeLayoutTemplate() {
	return `/*
 * @name My layout
 * @author Your name
 * @version 1.0
 * @description What it changes, in a sentence.
 * @type layout
 *
 * Any CSS is allowed except things that load from the network or could leak what you type:
 * url(), @import, image-set(), src(), backslash escapes and "<". The size limit is 64 KB.
 * Element ids and classes: open the browser's developer tools (F12) and inspect the page.
 * Phones (720px wide and under) have their own layout; wrap rules in a media query to target
 * one or the other, like the examples below.
 */

/* Bigger screens only */
@media (min-width: 721px) {
	/* A narrower tool panel (standard: 380px) */
	#panel { width: 340px; }

	/* A shorter top bar (standard: 56px) */
	#topbar { height: 50px; }
}

/* Phones only */
@media (max-width: 720px) {
	/* Bigger phone keyboard keys */
	/* #keyboard-phone .kp-row .key { height: 42px; } */
}
`;
}

export function downloadText(filename, text, type="text/css") {
	let blob = new Blob([text], {type: type});
	let url = URL.createObjectURL(blob);
	let a = document.createElement("a");
	a.href = url;
	a.download = filename;
	document.body.appendChild(a);
	a.click();
	a.remove();
	setTimeout(() => URL.revokeObjectURL(url), 2000);
}


export function downloadJson(filename, doc) {
	let blob = new Blob([JSON.stringify(doc, null, "\t") + "\n"], {type: "application/json"});
	let url = URL.createObjectURL(blob);
	let a = document.createElement("a");
	a.href = url;
	a.download = filename;
	document.body.appendChild(a);
	a.click();
	a.remove();
	setTimeout(() => URL.revokeObjectURL(url), 2000);
}
