/* ==========================================================================
   PiKVM Console UI - console glue
   Author: Kristopher Warnock.  Built against kvmd 4.246.

   kvmd's stock modules (Session, wm, hid, atx, msd, ...) do all the real work.
   They find their controls by id, so this layout just puts those ids where the
   new design wants them. This file only handles the new chrome: panels, tabs,
   the status bar, power confirmations, the terminal view and the theme.
   ========================================================================== */
"use strict";

import {ROOT_PREFIX} from "../js/vars.js";
import {tools, $, $$$} from "../js/tools.js";
import {checkBrowser} from "../js/bb.js";
import {wm, initWindowManager} from "../js/wm.js";
import {Session} from "../js/kvm/session.js";
import {clipboard} from "../js/kvm/clipboard.js";
// Loaded with this file's ?v= so a CDN (e.g. Cloudflare) can't serve a stale copy after an update
const uiTheme = await import(new URL("./theme.js" + new URL(import.meta.url).search, import.meta.url).href);
const hub = await import(new URL("./hub.js" + new URL(import.meta.url).search, import.meta.url).href);
const macros = await import(new URL("./macros.js" + new URL(import.meta.url).search, import.meta.url).href);


const BUILT_FOR_KVMD = "4.246";

const store = {
	get: (key, def) => { try { let v = localStorage.getItem(key); return (v === null ? def : v); } catch { return def; } },
	set: (key, value) => { try { localStorage.setItem(key, value); } catch { /* private mode */ } },
};

const watch = (el, fn, opts = {attributes: true, childList: true, characterData: true, subtree: true}) => {
	if (el) {
		new MutationObserver(fn).observe(el, opts);
		fn();
	}
};


export function main() {
	if (!checkBrowser(null, null)) {
		return;
	}

	// Same startup as the stock kvm/main.js, minus the old navbar bits
	tools.radio.clickValue("page-ui-type-radio", tools.storage.get("page.ui.type", "auto"));
	tools.radio.setOnClick("page-ui-type-radio", function() {
		let ui = tools.radio.getValue("page-ui-type-radio");
		if (tools.storage.get("page.ui.type") !== ui) {
			tools.storage.set("page.ui.type", ui);
			window.onbeforeunload = null;
			window.location.href = window.location.href;
		}
	}, false);

	tools.config.bindSimpleSwitch($("page-close-ask-switch"), "page.close.ask", "kvm--", true, function(value) {
		window.onbeforeunload = (value ? function(ev) {
			let text = "Are you sure you want to close PiKVM session?";
			if (ev) {
				ev.returnValue = text;
			}
			return text;
		} : null);
	});

	// Send expired sessions to this UI's sign-in page instead of the stock one
	let currentOpen = tools.currentOpen;
	tools.currentOpen = (url) => currentOpen(url === "login" ? "share/ui/login/?next=ui/kvm/" : url);

	initWindowManager();
	tools.el.setOnClick($("open-log-button"), () => tools.windowOpen("api/log?seek=3600&follow=1"));
	tools.config.bindSimpleSwitch($("page-full-tab-stream-switch"), "page.full_tab_stream", "kvm--", false);

	wm.showWindow($("stream-window"));
	// The stock UI pops the mouse window up on phones; here it's a dock you open from the bottom bar

	new Session();

	initHostOs();
	initTheme();
	initPanel();
	initTopBar();
	initStatus();
	initHub();
	initPower();
	initText();
	macros.init(uiTheme.api, Boolean(hub.UNIT));
	initMirrors();
	initTerminal();
	initSliders();
	initLinks();
	initVersionCheck();
	initUpdateCheck();
	initPhone();
	initAbout();

	if (location.hash === "#settings") {
		setMode("settings");
		history.replaceState(null, "", location.pathname);
	}
}


/* ---------- Host computer: Windows / Mac / Linux ------------------------------
 * Picks which shortcuts show (the .os-only items in the page) and how the on-screen keyboards
 * label and order their modifier keys. Saved for the whole PiKVM through the theme service
 * when it's there, and in this browser either way. */
const HOST_OS = {
	win: {meta: "Win", alt: "Alt", mac: false, hint: "Hold Shift, Ctrl, Alt or Win to latch it."},
	mac: {meta: "Cmd", alt: "Opt", mac: true, hint: "Hold Shift, Ctrl, Opt or Cmd to latch it."},
	linux: {meta: "Super", alt: "Alt", mac: false, hint: "Hold Shift, Ctrl, Alt or Super to latch it."},
};

function initHostOs() {
	for (let radio of document.querySelectorAll("input[name=ui-host-os]")) {
		radio.addEventListener("change", function() {
			if (radio.checked) {
				applyHostOs(radio.value, true);
			}
		});
	}
	applyHostOs(document.documentElement.dataset.hostOs || "win", false);
}

function setKeyLabel(key, text) {
	let label = key.querySelector(".label");
	if (!label) {
		return;
	}
	// kvmd's keys are "<b>&bull;</b><br>Win": keep the latch dot, change the word
	let words = [...label.childNodes].filter((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
	if (words.length) {
		words[words.length - 1].textContent = text + " ";
	} else {
		label.textContent = text;
	}
	if (key.closest("#keyboard-phone")) {
		key.classList.toggle("sm", text.length > 3);
	}
}

/* Put key `first` before key `second` (or after, if !firstFirst); both keep their handlers */
function orderKeys(root, first, second, firstFirst) {
	let a = root.querySelector(`[data-keypad-code="${first}"]`);
	let b = root.querySelector(`[data-keypad-code="${second}"]`);
	if (!a || !b || a.parentNode !== b.parentNode) {
		return;
	}
	let aFirst = !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
	if (firstFirst && !aFirst) {
		b.before(a);
	} else if (!firstFirst && aFirst) {
		a.before(b);
	}
}

function applyHostOs(os, save) {
	if (!HOST_OS[os]) {
		os = "win";
	}
	let spec = HOST_OS[os];
	let changed = (document.documentElement.dataset.hostOs !== os);
	document.documentElement.dataset.hostOs = os;
	try {
		localStorage.setItem("ui.hostOs", os);
	} catch { /* private mode */ }
	let radio = $("ui-host-os-" + os);
	if (radio) {
		radio.checked = true;
	}
	for (let id of ["keyboard-desktop", "keyboard-mobile", "keyboard-phone"]) {
		let root = $(id);
		if (!root) {
			continue;
		}
		for (let [code, text] of [["MetaLeft", spec.meta], ["MetaRight", spec.meta], ["AltLeft", spec.alt], ["AltRight", spec.alt]]) {
			for (let key of root.querySelectorAll(`[data-keypad-code="${code}"]`)) {
				setKeyLabel(key, text);
			}
		}
		// Windows and Linux: Ctrl Win Alt ... Alt Win. Mac: control option command ... command option.
		orderKeys(root, "MetaLeft", "AltLeft", !spec.mac);
		orderKeys(root, "AltRight", "MetaRight", !spec.mac);
	}
	let hint = document.querySelector("#keyboard-phone .kp-hint");
	if (hint) {
		hint.textContent = "Blue key flips the top row. " + spec.hint;
	}
	if (save && __themes.service && __themes.writable) {
		uiTheme.api("POST", "settings", {"host_os": os}).then(setThemeState).catch(function(ex) {
			console.warn("Couldn't save the host system on the PiKVM:", ex.message);
		});
	}
	return changed;
}


/* ---------- Themes: color + layout, built-in + uploaded --------------------- */
const __themes = {
	list: [], layouts: [], active: "blue", activeLayout: "standard",
	service: false, writable: false, reason: "", openNew: false,
	community: {colors: [], layout: []}, communityNote: "",
	surprised: new Set(), // The looks "Surprise me" already gave
};
const STANDARD_LAYOUT = {id: "standard", name: "Standard", builtin: true};

// The two theme dropdowns share one implementation
const MENUS = {
	colors: {dd: "ui-theme-dd", btn: "ui-theme-dd-btn", list: "ui-theme-list", swatch: "ui-theme-dd-swatch", name: "ui-theme-dd-name", meta: "ui-theme-dd-meta"},
	layout: {dd: "ui-layout-dd", btn: "ui-layout-dd-btn", list: "ui-layout-list", swatch: null, name: "ui-layout-dd-name", meta: "ui-layout-dd-meta"},
};

function initTheme() {
	initThemeDropdown("colors");
	initThemeDropdown("layout");
	document.addEventListener("pointerdown", function(ev) {
		for (let kind of Object.keys(MENUS)) {
			if (themeMenuOpen(kind) && !$(MENUS[kind].dd).contains(ev.target) && !ev.target.closest("div.modal")) {
				closeThemeMenu(kind, false);
			}
		}
	}, true);
	$("ui-open-new-switch").addEventListener("change", onOpenNewChange);
	$("ui-theme-upload-button").addEventListener("click", () => $("ui-theme-upload").click());
	$("ui-theme-upload").addEventListener("change", onThemeUpload);
	$("ui-theme-surprise").addEventListener("click", surpriseTheme);
	$("ui-theme-template").addEventListener("click", () => uiTheme.downloadText("my-colors.css", uiTheme.makeColorTemplate("My colors")));
	$("ui-layout-template").addEventListener("click", () => uiTheme.downloadText("my-layout.css", uiTheme.makeLayoutTemplate()));
	__themes.active = uiTheme.cachedId();
	renderThemes();
	refreshThemes();
}

async function refreshThemes() {
	try {
		let state = await uiTheme.api("GET", "state");
		setThemeState(state);
		applyActiveThemes(state);
	} catch {
		// No theme service: built-in color themes only, remembered in this browser
		__themes.service = false;
		__themes.writable = false;
		__themes.layouts = [];
		__themes.activeLayout = "standard";
		if (!uiTheme.BUILTINS.some((t) => t.id === __themes.active)) {
			__themes.active = "blue";
		}
		applyActiveThemes(null);
		renderThemes();
	}
}

function setThemeState(state) {
	__themes.service = true;
	__themes.list = state.themes || [];
	__themes.layouts = state.layouts || [];
	__themes.active = state.active || "blue";
	__themes.activeLayout = state.active_layout || "standard";
	__themes.writable = !!state.writable;
	__themes.reason = state.reason || "";
	__themes.openNew = !!state.open_new_ui;
	renderThemes();
	if (state.host_os) {
		applyHostOs(state.host_os, false); // The PiKVM's setting wins over this browser's
	}
}

/* Colors from __themes; the layout from a state that carries its CSS (null = standard) */
function applyActiveThemes(state) {
	uiTheme.apply(themeItems("colors").find((t) => t.id === __themes.active) || uiTheme.BUILTINS[0]);
	let css = (state && state.active_layout !== "standard" ? state.active_layout_css : "");
	uiTheme.applyLayout(css ? {id: state.active_layout, css: css} : null);
}

function themeItems(kind) {
	return (kind === "colors" ? [...uiTheme.BUILTINS, ...__themes.list] : [STANDARD_LAYOUT, ...__themes.layouts]);
}

function activeOf(kind) {
	return (kind === "colors" ? __themes.active : __themes.activeLayout);
}

function themeIcon(name, cls) {
	let svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
	svg.setAttribute("class", "ic" + (cls ? " " + cls : ""));
	let use = document.createElementNS("http://www.w3.org/2000/svg", "use");
	use.setAttribute("href", "#i-" + name);
	svg.append(use);
	return svg;
}

function themeButton(icon, title, cls, handler) {
	let btn = document.createElement("button");
	btn.className = "icon " + cls;
	btn.title = title;
	btn.setAttribute("aria-label", title);
	btn.append(themeIcon(icon, "sm"));
	btn.addEventListener("click", handler);
	return btn;
}

function themeMenuOpen(kind) {
	return !$(MENUS[kind].list).classList.contains("hidden");
}

function openThemeMenu(kind, focusActive) {
	for (let other of Object.keys(MENUS)) {
		if (other !== kind && themeMenuOpen(other)) {
			closeThemeMenu(other, false);
		}
	}
	let menu = $(MENUS[kind].list);
	menu.classList.remove("hidden");
	$(MENUS[kind].btn).setAttribute("aria-expanded", "true");
	let active = menu.querySelector(".theme-card.active") || menu.querySelector(".theme-card");
	if (active) {
		menu.scrollTop = Math.max(0, active.offsetTop - menu.clientHeight / 2 + active.offsetHeight / 2);
	}
	menu.scrollIntoView({block: "nearest", behavior: "smooth"});
	if (focusActive && active) {
		active.querySelector(".tc-main").focus();
	}
	loadCommunityThemes(kind);
}

/* The themes in the project's repo that aren't here yet, and newer versions of the ones that are */
async function fetchCommunityThemes() {
	try {
		__themes.community = await uiTheme.communityThemes();
		__themes.communityNote = "";
	} catch {
		__themes.communityNote = "Couldn't get the community themes from GitHub.";
	}
	renderThemes();
}

async function loadCommunityThemes(kind) {
	if (!__themes.service || !__themes.writable) {
		return; // Nowhere to put them
	}
	await fetchCommunityThemes();
	if (themeMenuOpen(kind)) {
		$(MENUS[kind].list).scrollIntoView({block: "nearest", behavior: "smooth"}); // It just got longer
	}
}

function closeThemeMenu(kind, focusButton) {
	$(MENUS[kind].list).classList.add("hidden");
	$(MENUS[kind].btn).setAttribute("aria-expanded", "false");
	if (focusButton) {
		$(MENUS[kind].btn).focus();
	}
}

function initThemeDropdown(kind) {
	let m = MENUS[kind];
	let menu = $(m.list);
	// detail === 0 means the click came from the keyboard (Enter/Space): then move focus into the menu
	$(m.btn).addEventListener("click", (ev) => (themeMenuOpen(kind) ? closeThemeMenu(kind, false) : openThemeMenu(kind, ev.detail === 0)));
	$(m.dd).addEventListener("keydown", function(ev) {
		if (ev.key === "Escape" && themeMenuOpen(kind)) {
			ev.preventDefault();
			ev.stopPropagation();
			closeThemeMenu(kind, true);
		} else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
			ev.preventDefault();
			if (!themeMenuOpen(kind)) {
				openThemeMenu(kind, true);
				return;
			}
			let rows = [...menu.querySelectorAll(".tc-main")];
			let index = rows.indexOf(document.activeElement);
			index = (index < 0 ? 0 : (index + (ev.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length);
			rows[index].focus();
		}
	});
}

function themeMeta(theme) {
	return (theme.builtin ? "Built in" : [
		(theme.author ? "by " + theme.author : "Uploaded"),
		(theme.version ? "v" + theme.version : ""),
	].filter(Boolean).join(" · "));
}

function fillSwatch(el, kind, theme) {
	el.replaceChildren();
	if (kind === "layout") {
		el.append(themeIcon("layout", "sm"));
		return;
	}
	for (let color of uiTheme.swatchOf(theme)) {
		let chip = document.createElement("i");
		chip.style.background = color;
		el.append(chip);
	}
}

function renderThemeMenu(kind) {
	let m = MENUS[kind];
	let list = $(m.list);
	let focusedId = (list.contains(document.activeElement) ? document.activeElement.closest(".theme-card").dataset.id : null);
	let scrolled = list.scrollTop;
	list.replaceChildren();
	let installed = themeItems(kind);
	let community = (__themes.writable ? __themes.community[kind] : []);
	let more = community.filter((theme) => !installed.some((t) => t.id === theme.id));
	let addGroup = function(text) {
		let group = document.createElement("div");
		group.className = "theme-dd-group";
		group.setAttribute("role", "presentation");
		group.textContent = text;
		list.append(group);
	};
	for (let theme of [...installed, ...more]) {
		let here = !more.includes(theme);
		let active = (here && theme.id === activeOf(kind));
		let newer = (here && !theme.builtin && community.find((t) => t.id === theme.id && isNewer(t.version, theme.version || "0")));
		if (theme === more[0]) {
			addGroup("Community themes: pick one to add it");
		}
		let card = document.createElement("div");
		card.className = "theme-card" + (active ? " active" : "");
		card.dataset.id = theme.id;

		let main = document.createElement("button");
		main.className = "tc-main";
		main.setAttribute("role", "option");
		main.setAttribute("aria-selected", String(active));
		main.title = theme.description || "";
		let swatch = document.createElement("span");
		swatch.className = "tc-swatch" + (kind === "layout" ? " tc-layout" : "");
		fillSwatch(swatch, kind, theme);
		let text = document.createElement("span");
		text.className = "tc-text";
		let name = document.createElement("span");
		name.className = "tc-name";
		name.textContent = theme.name;
		let meta = document.createElement("span");
		meta.className = "tc-meta";
		meta.textContent = (newer ? `Version ${newer.version} is out` : themeMeta(theme));
		text.append(name, meta);
		main.append(swatch, text, (here ? themeIcon("check", "tc-check") : themeIcon("download", "sm tc-get")));
		main.addEventListener("click", () => (here ? selectTheme(kind, theme.id) : addCommunityTheme(kind, theme)));
		card.append(main);

		if (here && !theme.builtin) {
			if (newer) {
				card.append(themeButton("refresh", `Update ${theme.name} to v${newer.version}`, "tc-up", () => addCommunityTheme(kind, newer, true)));
			}
			card.append(themeButton("download", `Download ${theme.name}`, "tc-dl", () => downloadTheme(kind, theme)));
			if (__themes.writable) {
				card.append(themeButton("trash", `Delete ${theme.name}`, "tc-del", () => deleteTheme(kind, theme)));
			}
		}
		list.append(card);
	}
	if (__themes.communityNote) {
		addGroup(__themes.communityNote);
	}
	list.scrollTop = scrolled;

	let current = themeItems(kind).find((t) => t.id === activeOf(kind)) || themeItems(kind)[0];
	if (m.swatch) {
		fillSwatch($(m.swatch), kind, current);
	}
	$(m.name).textContent = current.name;
	$(m.meta).textContent = themeMeta(current);
	if (focusedId) {
		let row = list.querySelector(`.theme-card[data-id="${CSS.escape(focusedId)}"] .tc-main`);
		if (row) {
			row.focus();
		}
	}
}

function renderThemes() {
	renderThemeMenu("colors");
	renderThemeMenu("layout");
	$("ui-layout-dd-btn").disabled = !__themes.service;
	$("ui-theme-upload-button").disabled = !(__themes.service && __themes.writable);
	$("ui-theme-surprise").disabled = !(__themes.service && __themes.writable);
	let note;
	if (!__themes.service) {
		note = "The theme service isn't installed or isn't running, so only the built-in color themes are available and your pick is saved in this browser only.";
	} else if (!__themes.writable) {
		note = `Uploads are off: ${__themes.reason} Your pick is saved in this browser only.`;
	} else {
		note = `Your picks apply to every browser that opens this ${hub.UNIT ? "hub, on all its machines" : "PiKVM"}. The lists also have the community themes from GitHub. To make your own, start from a template and upload it.`;
	}
	$("ui-theme-note").textContent = note;
	renderOpenNew();
}

/* ---------- "Open this interface by default" ------------------------------- */
function renderOpenNew() {
	let sw = $("ui-open-new-switch");
	let usable = (__themes.service && __themes.writable);
	sw.disabled = !usable;
	sw.checked = (usable && !!__themes.openNew);
	let note = $("ui-open-new-note");
	if (!__themes.service) {
		note.textContent = "Needs the theme service, which install.sh sets up.";
	} else if (!__themes.writable) {
		note.textContent = `Unavailable: ${__themes.reason}`; // Text from the service: never as HTML
	} else if (__themes.openNew) {
		note.innerHTML = "The classic interface is always at <code>/kvm/</code>, and adding <code>?classic=1</code> to the address skips the redirect once.";
	} else {
		note.innerHTML = "The classic interface opens by default. This one is at <code>/ui/</code>.";
	}
}

async function onOpenNewChange() {
	let sw = $("ui-open-new-switch");
	let want = sw.checked;
	let err = $("ui-open-new-error");
	err.classList.add("hidden");
	sw.disabled = true;
	try {
		setThemeState(await uiTheme.api("POST", "settings", {"open_new_ui": want}));
	} catch (ex) {
		err.textContent = `Couldn't change it: ${ex.message}`;
		err.classList.remove("hidden");
		renderOpenNew(); // Puts the switch back the way the PiKVM has it
	}
}

/* ---------- Theme actions ---------------------------------------------------- */
function showThemeError(msg) {
	let el = $("ui-theme-error");
	el.textContent = msg;
	el.classList.remove("hidden");
}

function hideThemeError() {
	$("ui-theme-error").classList.add("hidden");
}

async function selectTheme(kind, id) {
	let theme = themeItems(kind).find((t) => t.id === id);
	if (!theme) {
		return;
	}
	hideThemeError();
	closeThemeMenu(kind, $(MENUS[kind].list).contains(document.activeElement));
	if (kind === "colors") {
		__themes.active = id;
		uiTheme.apply(theme); // Right away; the PiKVM catches up below
		renderThemes();
		if (__themes.service && __themes.writable) {
			try {
				setThemeState(await uiTheme.api("POST", "select", {"id": id}));
			} catch (ex) {
				showThemeError(`Couldn't save the theme on the PiKVM (${ex.message}). It's applied in this browser for now.`);
			}
		}
	} else {
		if (!__themes.service) {
			return;
		}
		__themes.activeLayout = id;
		renderThemes();
		try {
			let state = await uiTheme.api("POST", "select-layout", {"id": id});
			setThemeState(state);
			applyActiveThemes(state);
		} catch (ex) {
			showThemeError(`Couldn't switch the layout: ${ex.message}`);
			refreshThemes();
		}
	}
}

/* Adds a theme from the project's repo and switches to it, or updates the copy that's here */
/* Every look "Surprise me" can pick: [colors, layout], both from the lists in the menus.
   Colors always come with the layout made for them. Colors without one get a layout that suits any colors. */
function themeLooks() {
	let all = function(kind) {
		let mine = themeItems(kind);
		return [...mine, ...__themes.community[kind].filter((theme) => !mine.some((t) => t.id === theme.id))];
	};
	let [colors, layouts] = [all("colors"), all("layout")];
	let known = __themes.community.layout; // Empty if GitHub can't be reached. Then there's no telling which layouts suit any colors
	let neutral = layouts.filter((layout) => layout.builtin || (known.length && !known.find((t) => t.id === layout.id)?.pair && !colors.some((t) => t.id === layout.id)));
	return colors.flatMap(function(theme) {
		let pair = (__themes.community.colors.find((t) => t.id === theme.id)?.pair || theme.id);
		let layout = layouts.find((t) => t.id === pair);
		return (layout ? [[theme, layout]] : neutral.map((other) => [theme, other]));
	});
}

async function surpriseTheme() {
	let button = $("ui-theme-surprise");
	if (button.ariaBusy === "true") {
		return;
	}
	button.ariaBusy = "true"; // Not disabled, that would take the keyboard's focus away
	hideThemeError();
	await fetchCommunityThemes(); // Without internet, it picks from the ones already here
	let key = (look) => look.map((theme) => theme.id).join("/");
	let current = `${__themes.active}/${__themes.activeLayout}`;
	let looks = themeLooks().filter((look) => key(look) !== current);
	__themes.surprised.add(current);
	let fresh = looks.filter((look) => !__themes.surprised.has(key(look)));
	if (!fresh.length) {
		__themes.surprised = new Set([current]); // Seen them all, start over
		fresh = looks;
	}
	// Each color theme has the same chance, however many layouts it can come with
	let names = [...new Set(fresh.map(([colors]) => colors.id))];
	let any = (list) => list[Math.floor(Math.random() * list.length)];
	let name = any(names);
	let look = any(fresh.filter(([colors]) => colors.id === name));
	try {
		let missing = look.filter((theme) => theme.file); // Only the ones from GitHub have a file
		for (let css of await Promise.all(missing.map(uiTheme.communityCss))) {
			setThemeState(await uiTheme.api("POST", "upload", css, "text/css"));
		}
		await uiTheme.api("POST", "select", {"id": look[0].id});
		let state = await uiTheme.api("POST", "select-layout", {"id": look[1].id});
		setThemeState(state);
		applyActiveThemes(state); // Both at once, so the old layout never shows with the new colors
	} catch (ex) {
		showThemeError(`Couldn't switch to ${look[0].name}: ${ex.message}`);
		await refreshThemes();
	}
	button.ariaBusy = "false";
}

async function addCommunityTheme(kind, theme, update=false) {
	hideThemeError();
	let card = $(MENUS[kind].list).querySelector(`.theme-card[data-id="${CSS.escape(theme.id)}"]`);
	card.classList.add("busy");
	try {
		let css = await uiTheme.communityCss(theme);
		let result = await uiTheme.api("POST", "upload" + (update ? "?replace=1" : ""), css, "text/css");
		setThemeState(result);
		if (update) {
			applyActiveThemes(result);
		} else {
			await selectTheme(kind, result.saved);
		}
	} catch (ex) {
		card.classList.remove("busy");
		showThemeError(`Couldn't ${update ? "update" : "add"} ${theme.name}: ${ex.message}`);
	}
}

async function downloadTheme(kind, theme) {
	hideThemeError();
	try {
		let resp = await fetch(uiTheme.API + (kind === "colors" ? "themes/" : "layouts/") + encodeURIComponent(theme.id), {cache: "no-store", credentials: "same-origin"});
		if (!resp.ok) {
			throw new Error(`error ${resp.status}`);
		}
		uiTheme.downloadText(theme.id + (kind === "colors" ? ".css" : "-layout.css"), await resp.text());
	} catch (ex) {
		showThemeError(`Couldn't download the theme (${ex.message})`);
	}
}

async function deleteTheme(kind, theme) {
	let what = (kind === "colors" ? "color theme" : "layout theme");
	let msg = `Delete the ${what} <b>${tools.escape(theme.name)}</b>?<br>It's removed for every browser that uses this PiKVM.`;
	if (!(await wm.confirm(msg))) {
		return;
	}
	hideThemeError();
	try {
		let state = await uiTheme.api("DELETE", (kind === "colors" ? "themes/" : "layouts/") + encodeURIComponent(theme.id));
		setThemeState(state);
		applyActiveThemes(state);
	} catch (ex) {
		showThemeError(`Couldn't delete the theme: ${ex.message}`);
	}
}

async function onThemeUpload() {
	let input = $("ui-theme-upload");
	let file = input.files[0];
	input.value = "";
	if (!file) {
		return;
	}
	hideThemeError();
	let picked;
	try {
		picked = await uiTheme.readThemeFile(file);
	} catch (ex) {
		showThemeError(`${file.name}: ${ex.message}`);
		return;
	}
	try {
		let result;
		try {
			result = await uiTheme.api("POST", "upload", picked.body, picked.contentType);
		} catch (ex) {
			if (ex.status !== 409 || /Too many/.test(ex.message)) {
				throw ex;
			}
			if (!(await wm.confirm(`${tools.escape(ex.message)}.<br>Replace it with the one you picked?`))) {
				return;
			}
			result = await uiTheme.api("POST", "upload?replace=1", picked.body, picked.contentType);
		}
		setThemeState(result);
		await selectTheme(result.kind === "layout" ? "layout" : "colors", result.saved); // Uploading almost always means "show me"
	} catch (ex) {
		showThemeError(`${file.name}: ${ex.message}`);
	}
}


/* ---------- Panel: modes, tabs, sub-views, collapse ------------------------ */
let __mode = "tools";
let __showTerminal = () => {};
let __showConsole = () => {};

function setMode(mode) {
	let panel = $("panel");
	if (mode !== "terminal" && document.body.classList.contains("mode-terminal")) {
		// Settings/power/account can sit beside the terminal; tools can't
		if (mode === "tools") {
			mode = "terminal";
		}
	}
	__mode = mode;
	panel.dataset.mode = mode;
	panel.classList.remove("confirming");
	document.body.classList.remove("panel-collapsed");
	$("tb-settings").classList.toggle("on", mode === "settings");
	$("atx-dropdown").classList.toggle("on", mode === "power");
	$("tb-account").classList.toggle("on", mode === "account");
}

function toggleMode(mode) {
	if (__mode === mode && !document.body.classList.contains("panel-collapsed")) {
		setMode("tools");
	} else {
		setMode(mode);
	}
}

function setCollapsed(collapsed) {
	document.body.classList.toggle("panel-collapsed", collapsed);
	store.set("ui.panel.collapsed", collapsed ? "1" : "0");
	window.dispatchEvent(new Event("resize")); // Let kvmd re-fit the stream
}

function showTab(group, tab) {
	let mode_el = document.querySelector(`.pmode[data-mode="${group}"]`);
	for (let el of mode_el.querySelectorAll(".tabs .tab")) {
		el.classList.toggle("active", el.dataset.tab === tab);
	}
	for (let el of mode_el.querySelectorAll(".pbody[data-tab], .foot[data-tab]")) {
		el.classList.toggle("hidden", el.dataset.tab !== tab);
	}
	store.set(`ui.tab.${group}`, tab);
}

function initPanel() {
	for (let nav of $$$("nav.tabs")) {
		let group = nav.dataset.group;
		for (let el of nav.querySelectorAll(".tab")) {
			el.addEventListener("click", () => showTab(group, el.dataset.tab));
		}
		let saved = store.get(`ui.tab.${group}`, null);
		let saved_el = (saved ? nav.querySelector(`.tab[data-tab="${saved}"]`) : null);
		if (saved_el && !saved_el.classList.contains("feature-disabled")) {
			showTab(group, saved);
		}
	}

	// Drive tab can vanish if the drive feature is off
	watch($("msd-dropdown"), function() {
		if ($("msd-dropdown").classList.contains("feature-disabled") && $("msd-dropdown").classList.contains("active")) {
			showTab("tools", "keys");
		}
	}, {attributes: true});

	for (let el of $$$("[data-goto]")) {
		el.addEventListener("click", function() {
			let body = el.closest(".pbody");
			for (let view of body.querySelectorAll(".pview")) {
				view.classList.toggle("active", view.dataset.view === el.dataset.goto);
			}
			body.scrollTop = 0;
		});
	}
	for (let el of $$$("[data-back]")) {
		el.addEventListener("click", function() {
			let body = el.closest(".pbody");
			for (let view of body.querySelectorAll(".pview")) {
				view.classList.toggle("active", view.dataset.view === "main");
			}
		});
	}
	for (let el of $$$("[data-collapse]")) {
		el.addEventListener("click", () => setCollapsed(true));
	}
	for (let el of $$$("[data-close-mode]")) {
		el.addEventListener("click", () => setMode("tools"));
	}

	let collapsed = (store.get("ui.panel.collapsed", "0") === "1" || $("page-full-tab-stream-switch").checked);
	if (window.matchMedia("(max-width: 1020px)").matches && !window.matchMedia("(max-width: 720px)").matches) {
		collapsed = true; // Laptop-narrow: open on demand
	}
	document.body.classList.toggle("panel-collapsed", collapsed);
}


/* ---------- Top bar ------------------------------------------------------- */
function clickFullscreen() {
	let el = document.querySelector("#stream-window [data-wm-window-set-full-screen]");
	if (el) {
		el.click();
	}
}

function initTopBar() {
	$("tb-settings").addEventListener("click", () => toggleMode("settings"));
	$("atx-dropdown").addEventListener("click", () => toggleMode("power"));
	$("tb-account").addEventListener("click", () => toggleMode("account"));
	if (!hub.UNIT) { // On a hub it's the machine switcher
		$("tb-host").addEventListener("click", () => toggleMode("account"));
	}
	$("ui-acct-settings").addEventListener("click", () => setMode("settings"));
	$("tb-tools").addEventListener("click", () => { setCollapsed(false); setMode("tools"); });

	$("tb-fullscreen").addEventListener("click", clickFullscreen);
	$("ui-preview-fullscreen").addEventListener("click", clickFullscreen);
	$("ui-fs-exit").addEventListener("click", function(ev) {
		ev.stopPropagation();
		if (document.fullscreenElement) {
			document.exitFullscreen();
		}
	});
	// The exit button is only for touch: with a mouse, the browser has its own at the top edge, and
	// ours would cover the remote screen. It shows for a moment when full screen starts, and after
	// a tap at the top edge.
	let hide = null;
	let peek = function() {
		$("ui-fs-exit").classList.add("peek");
		clearTimeout(hide);
		hide = setTimeout(() => $("ui-fs-exit").classList.remove("peek"), 3000);
	};
	document.addEventListener("fullscreenchange", function() {
		$("ui-fs-exit").classList.remove("peek");
		if (document.fullscreenElement && window.matchMedia("(hover: none)").matches) {
			peek();
		}
	});
	document.addEventListener("pointerdown", function(ev) {
		if (document.fullscreenElement && ev.pointerType === "touch" && ev.clientY < 60) {
			peek();
		}
	}, true);

	// Show/hide stream (hidden stream = no video bandwidth)
	let sw = $("ui-show-stream-switch");
	sw.addEventListener("change", function() {
		if (sw.checked) {
			wm.showWindow($("stream-window"));
		} else {
			wm.closeWindow($("stream-window"));
		}
	});
	$("stage-show-stream").addEventListener("click", () => wm.showWindow($("stream-window")));
	watch($("stream-window"), () => {
		sw.checked = tools.hidden.isVisible($("stream-window"));
	}, {attributes: true, attributeFilter: ["class"]});
}


/* ---------- Status: connection, host name, stream info -------------------- */
function initStatus() {
	watch($("link-led"), function() {
		let cls = $("link-led").className;
		let dot = $("tb-dot");
		let text = "Disconnected";
		dot.className = "dot bad";
		if (cls.includes("green")) {
			text = "Connected";
			dot.className = "dot ok";
		} else if (cls.includes("yellow")) {
			text = "Connecting";
			dot.className = "dot warn";
		}
		$("tb-status-text").innerText = text;
	}, {attributes: true, attributeFilter: ["class"]});

	watch($("kvmd-node-host"), function() {
		let host = hubName || $("kvmd-node-host").innerText.trim() || "PiKVM";
		$("ui-power-host").innerText = host;
		$("ui-acct-host").innerText = host;
		document.title = `${host} | PiKVM Console`;
		if (host !== "PiKVM" && !hub.UNIT) {
			store.set("ui.host", host);
		}
	});

	// kvmd writes e.g. "Direct H.264 - 1920x1080 / 25 dyn.fps" into the stream window header
	let grab = document.querySelector("#stream-window-header .window-grab");
	watch(grab, function() {
		let text = grab.innerText || "";
		let parts = text.split(" - ");
		let mode = parts[0] || "";
		let rest = parts.slice(1).join(" - ");
		let res = rest.match(/(\d+)\s*x\s*(\d+)/);
		let fps = rest.match(/([\d.]+)\s*(?:dyn\.)?\s*fps/i);
		$("tb-mode").innerText = mode;
		if (res) {
			$("tb-res").innerText = `${res[1]} \u00d7 ${res[2]}`;
			$("tb-fps").innerText = (fps ? `${fps[1]} fps` : "");
		} else {
			$("tb-res").innerText = (rest || "No signal").replace(/\s*\/\s*$/, "");
			$("tb-fps").innerText = "";
		}
		$("ui-ms-res").innerText = $("tb-res").innerText;
		$("ui-ms-fps").innerText = $("tb-fps").innerText;
		document.querySelector(".tb-stream .sep.f").classList.toggle("hidden", !$("tb-fps").innerText);
		document.querySelector(".tb-stream .sep.m").classList.toggle("hidden", !mode);
		$("tb-res").parentElement.title = text;
	});
}


/* ---------- On a multi-PiKVM hub (hub.js) ---------------------------------- */
let hubName = "";

function initHub() {
	if (!hub.UNIT) {
		return;
	}
	// The hub's name for this machine replaces the PiKVM's host name. kvmd keeps writing that one
	// into #kvmd-node-host, so it stays in the page, hidden.
	let label = document.createElement("span");
	label.id = "ui-hub-name";
	label.textContent = $("kvmd-node-host").innerText;
	$("kvmd-node-host").after(label);
	$("kvmd-node-host").classList.add("hidden");
	hub.initSwitcher($("tb-host"), function(name) {
		hubName = name;
		label.textContent = name;
		$("ui-power-host").innerText = name;
		$("ui-acct-host").innerText = name;
		document.title = `${name} | PiKVM Console`;
	});

	let logo = document.querySelector("#topbar .tb-logo");
	logo.href = hub.ROOT + "ui/";
	logo.title = "All machines";
	logo.addEventListener("click", () => { window.onbeforeunload = null; });
	$("ui-acct-home").dataset.href = hub.ROOT + "ui/";
	$("ui-acct-home").querySelector(".grow").textContent = "All machines";
	$("ui-default-interface").classList.add("hidden"); // The hub always opens this interface
}


/* ---------- Host power with in-panel confirmation -------------------------- */
const CONFIRMS = {
	"short": {
		title: "Press power button?",
		text: "PiKVM will briefly press the power button. The operating system decides how to respond.",
		ok: "Press button", icon: "power", danger: false,
	},
	"reset": {
		title: "Reset host?",
		text: "PiKVM will press the reset button. The host will restart immediately. Unsaved work may be lost.",
		ok: "Reset host", icon: "rotate", danger: true,
	},
	"long": {
		title: "Force power off?",
		text: "PiKVM will hold the power button until the host switches off. Unsaved work may be lost.",
		ok: "Force power off", icon: "power-off", danger: true,
	},
};

function initPower() {
	// We confirm in the panel ourselves, so the stock modal confirm stays off
	$("atx-ask-switch").checked = false;

	let confirm_sw = $("ui-atx-confirm-switch");
	confirm_sw.checked = (store.get("ui.atx.confirm", "1") === "1");
	confirm_sw.addEventListener("change", () => store.set("ui.atx.confirm", confirm_sw.checked ? "1" : "0"));

	let pending = null;
	let bypass = false;
	let intercept = function(ev) {
		let btn = ev.target.closest("[data-ui-confirm]");
		if (!btn || bypass || btn.disabled) {
			return;
		}
		$("atx-ask-switch").checked = false;
		if (!confirm_sw.checked) {
			return;
		}
		ev.stopPropagation();
		ev.preventDefault();
		let c = CONFIRMS[btn.dataset.uiConfirm];
		pending = btn;
		$("ui-confirm-title").innerText = c.title;
		$("ui-confirm-text").innerText = c.text;
		$("ui-confirm-ok").innerText = c.ok;
		$("ui-confirm-ic").innerHTML = `<svg class="ic lg"><use href="#i-${c.icon}"/></svg>`;
		$("ui-confirm-view").classList.toggle("danger", c.danger);
		$("panel").classList.add("confirming");
	};
	// Stock buttons fire on click and, on touch screens, on touchend: catch both first
	$("panel").addEventListener("click", intercept, true);
	$("panel").addEventListener("touchend", intercept, true);

	$("ui-confirm-cancel").addEventListener("click", function() {
		pending = null;
		$("panel").classList.remove("confirming");
	});
	$("ui-confirm-ok").addEventListener("click", function() {
		$("panel").classList.remove("confirming");
		if (pending) {
			bypass = true;
			pending.click();
			bypass = false;
			pending = null;
		}
	});

	watch($("atx-power-led"), function() {
		let cls = $("atx-power-led").className;
		let el = $("ui-power-state");
		let state = "Off";
		el.className = "state off";
		if (cls.includes("yellow")) {
			state = "Busy";
			el.className = "state busy";
		} else if (cls.includes("green")) {
			state = "On";
			el.className = "state";
		}
		el.querySelector("span").innerText = state;
		el.querySelector(".dot").className = `dot ${state === "On" ? "ok" : (state === "Busy" ? "warn" : "")}`;
	}, {attributes: true, attributeFilter: ["class"]});

	watch($("atx-hdd-led"), function() {
		$("ui-power-hdd").innerText = ($("atx-hdd-led").className.includes("red") ? "Active" : "Idle");
	}, {attributes: true, attributeFilter: ["class"]});
}


/* ---------- Text tools: send/read toggle, OCR result box ------------------ */
function initText() {
	for (let el of $$$("input[name=ui-text-mode]")) {
		el.addEventListener("change", function() {
			let read = (el.value === "read" && el.checked);
			$("ui-text-send").classList.toggle("hidden", read);
			$("ui-text-read").classList.toggle("hidden", !read);
		});
	}

	// OCR results go to the clipboard in stock kvmd; also show them in the panel
	let original = clipboard.setText;
	let from_ocr = false;
	clipboard.setText = function(text) {
		if (from_ocr || !$("stream-ocr-button").disabled) {
			return original.call(clipboard, text);
		}
		$("ui-ocr-result").value = text;
		$("ui-ocr-copy").disabled = !text;
		return original.call(clipboard, text);
	};
	$("ui-ocr-copy").addEventListener("click", function() {
		from_ocr = true;
		try {
			clipboard.setText($("ui-ocr-result").value);
		} finally {
			from_ocr = false;
		}
	});
}


/* ---------- Footer mirrors: keyboard layout and mouse mode ---------------- */
function initMirrors() {
	// Host keymap: copy the stock selector's options and keep both in step
	let src = $("hid-pak-keymap-selector");
	let mirror = $("ui-keymap-mirror");
	let syncKeymap = function() {
		let values = Array.from(src.options).map((o) => o.value);
		if (Array.from(mirror.options).map((o) => o.value).join() !== values.join()) {
			mirror.innerHTML = "";
			for (let o of src.options) {
				mirror.add(new Option(o.text.toUpperCase().replace(/^EN-/, ""), o.value));
			}
		}
		mirror.value = src.value;
		mirror.disabled = src.disabled;
	};
	watch(src, syncKeymap);
	src.addEventListener("change", syncKeymap);
	mirror.addEventListener("change", function() {
		src.value = mirror.value;
		src.dispatchEvent(new Event("change"));
	});

	// Mouse mode: kvmd builds radios in #hid-outputs-mouse-box
	let box = $("hid-outputs-mouse-box");
	let mm = $("ui-mouse-mirror");
	let syncMouse = function() {
		let radios = Array.from(box.querySelectorAll("input[type=radio]"));
		let sig = radios.map((r) => r.value).join();
		if (mm.dataset.sig !== sig) {
			mm.innerHTML = "";
			for (let r of radios) {
				let label = box.querySelector(`label[for="${r.id}"]`);
				mm.add(new Option(label ? label.innerText.trim() : r.value, r.value));
			}
			mm.dataset.sig = sig;
		}
		let checked = radios.find((r) => r.checked);
		if (checked) {
			mm.value = checked.value;
		}
		mm.closest(".row").classList.toggle("hidden", radios.length === 0);
		mm.disabled = radios.every((r) => r.disabled);
	};
	watch(box, syncMouse);
	box.addEventListener("change", syncMouse);
	mm.addEventListener("change", function() {
		let r = box.querySelector(`input[type=radio][value="${CSS.escape(mm.value)}"]`);
		if (r) {
			r.click();
		}
	});
	setInterval(syncMouse, 1500); // Radios can change without DOM mutations
}


/* ---------- Terminal tab ----------------------------------------------- */
// The terminal lives in a tab next to the console. Switching tabs only hides
// it, so the shell session stays alive; "End session" actually closes it.
function initTerminal() {
	let preview_timer = null;
	let zoom = parseInt(store.get("ui.term.zoom", "100"));
	let open = false;

	let refreshPreview = function() {
		$("ui-preview-img").src = `${ROOT_PREFIX}api/streamer/snapshot?allow_offline=1&preview=1&preview_max_width=640&preview_quality=70&_=${Date.now()}`;
	};

	let getTerm = function() {
		try {
			return $("webterm-iframe").contentWindow.term || null;
		} catch {
			return null;
		}
	};

	let focusTerm = function() {
		let term = getTerm();
		try {
			$("webterm-iframe").focus();
			if (term && term.focus) {
				term.focus();
			}
		} catch { /* not ready yet */ }
	};

	let applyZoom = function() {
		$("ui-term-zoom").innerText = `${zoom}%`;
		let term = getTerm();
		if (term && term.options) {
			term.options.fontSize = Math.round(13 * zoom / 100);
			try {
				$("webterm-iframe").contentWindow.dispatchEvent(new Event("resize"));
			} catch { /* cross-origin */ }
		}
	};

	let setTabs = function(terminal) {
		$("tb-tab-console").classList.toggle("active", !terminal);
		$("system-tool-webterm").classList.toggle("active", terminal);
		$("tb-tab-console").setAttribute("aria-selected", String(!terminal));
		$("system-tool-webterm").setAttribute("aria-selected", String(terminal));
	};

	let showTerminal = function() {
		if ($("system-tool-webterm").classList.contains("feature-disabled")) {
			return;
		}
		if (!open) {
			wm.showWindow($("webterm-window")); // Loads the shell (kvmd's show_hook)
			open = true;
			document.body.classList.add("term-open");
			setTimeout(applyZoom, 1500);
		}
		document.body.classList.add("mode-terminal");
		setTabs(true);
		setMode("terminal");
		refreshPreview();
		clearInterval(preview_timer);
		preview_timer = setInterval(refreshPreview, 3000);
		setTimeout(focusTerm, 50);
	};

	let showConsole = function() {
		document.body.classList.remove("mode-terminal");
		setTabs(false);
		clearInterval(preview_timer);
		preview_timer = null;
		if (__mode === "terminal") {
			setMode("tools");
		}
		$("stream-window").focus(); // Keyboard goes back to the remote host
		if (location.hash === "#terminal") {
			history.replaceState(null, "", location.pathname);
		}
	};

	let endSession = function() {
		showConsole();
		if (open) {
			wm.closeWindow($("webterm-window")); // kvmd's close_hook unloads the shell
			open = false;
			document.body.classList.remove("term-open");
		}
	};

	__showTerminal = showTerminal;
	__showConsole = showConsole;
	$("system-tool-webterm").addEventListener("click", showTerminal);
	$("ui-open-terminal").addEventListener("click", showTerminal);
	$("tb-tab-console").addEventListener("click", showConsole);
	$("ui-return-console").addEventListener("click", showConsole);
	$("ui-term-end").addEventListener("click", endSession);
	$("ui-preview-img").addEventListener("error", function() {
		$("ui-preview-img").removeAttribute("src");
	});

	// Alt+1 / Alt+2 switch tabs (outside the stream, where keys go to the host)
	window.addEventListener("keydown", function(ev) {
		if (ev.altKey && !ev.ctrlKey && !ev.metaKey && (ev.code === "Digit1" || ev.code === "Digit2")) {
			if (document.activeElement && document.activeElement.closest("#stream-window")) {
				return;
			}
			ev.preventDefault();
			(ev.code === "Digit1" ? showConsole : showTerminal)();
		}
	});

	$("ui-term-zoom-in").addEventListener("click", () => { zoom = Math.min(zoom + 10, 200); store.set("ui.term.zoom", zoom); applyZoom(); });
	$("ui-term-zoom-out").addEventListener("click", () => { zoom = Math.max(zoom - 10, 50); store.set("ui.term.zoom", zoom); applyZoom(); });
	$("webterm-iframe").addEventListener("load", function() {
		setTimeout(applyZoom, 300);
		try {
			// Let Alt+1 work from inside the terminal too
			$("webterm-iframe").contentWindow.addEventListener("keydown", function(ev) {
				if (ev.altKey && ev.code === "Digit1" && !ev.ctrlKey && !ev.metaKey) {
					ev.preventDefault();
					ev.stopPropagation();
					showConsole();
				}
			}, true);
		} catch { /* cross-origin */ }
	});

	$("ui-term-paste").addEventListener("click", function() {
		let term = getTerm();
		if (!navigator.clipboard || !navigator.clipboard.readText) {
			wm.info("Your browser only allows clipboard access over HTTPS.<br>Use Ctrl+Shift+V inside the terminal instead.");
			return;
		}
		navigator.clipboard.readText().then(function(text) {
			if (term && term.paste) {
				term.paste(text);
				term.focus();
			} else {
				wm.info("Paste with Ctrl+Shift+V inside the terminal.");
			}
		}, () => wm.info("Clipboard access was blocked. Paste with Ctrl+Shift+V inside the terminal."));
	});

	// Deep link from the home page: /ui/kvm/#terminal
	if (location.hash === "#terminal") {
		let tries = 0;
		let waiter = setInterval(function() {
			tries += 1;
			if (!$("system-tool-webterm").classList.contains("feature-disabled") && $("webterm-window").show_hook) {
				clearInterval(waiter);
				showTerminal();
			} else if (tries > 40) {
				clearInterval(waiter);
			}
		}, 250);
	}
}


/* ---------- Range sliders: paint the filled part --------------------------- */
function initSliders() {
	let paint = function(el) {
		let min = parseFloat(el.min || 0);
		let max = parseFloat(el.max || 100);
		let p = (max > min ? (parseFloat(el.value) - min) / (max - min) * 100 : 0);
		el.style.setProperty("--p", `${Math.max(0, Math.min(100, p))}%`);
	};
	let all = Array.from($$$("input[type=range]"));
	for (let el of all) {
		el.addEventListener("input", () => paint(el));
		el.addEventListener("change", () => paint(el));
		paint(el);
	}
	setInterval(() => all.forEach(paint), 1000); // kvmd sets values without events

	// Add units to the bare numbers kvmd writes next to some sliders
	for (let [id, unit] of [["stream-desired-fps-value", "fps"], ["stream-h264-bitrate-value", "kbps"]]) {
		let el = $(id);
		watch(el, function() {
			let text = el.innerText.trim();
			if (/^[\d,.]+$/.test(text)) {
				el.innerText = `${Number(text).toLocaleString()} ${unit}`;
			}
		});
	}
}


/* ---------- Warn when kvmd has moved on since this UI was built ---------- */
function initVersionCheck() {
	let el = $("kvmd-version-kvmd");
	let done = false;
	watch(el, function() {
		let ver = el.innerText.trim();
		if (done || !ver || ver === BUILT_FOR_KVMD || store.get("ui.version.ack", "") === ver) {
			return;
		}
		done = true;
		let toast = document.createElement("div");
		toast.className = "toast";
		toast.innerHTML = `<svg class="ic"><use href="#i-alert"/></svg>
			<span>This console was built for kvmd <b>${BUILT_FOR_KVMD}</b> and PiKVM is running <b>${tools.escape(ver)}</b>.
			If something doesn't work, use the <a href="../../kvm/">classic interface</a>.</span>
			<button class="ghost icon" title="Dismiss"><svg class="ic sm"><use href="#i-x"/></svg></button>`;
		toast.querySelector("button").addEventListener("click", function() {
			store.set("ui.version.ack", ver);
			toast.remove();
		});
		document.body.appendChild(toast);
	});
}


/* ---------- Is there a newer release of this interface? -----------------------
 * The browser asks GitHub, at most once a day and only while the switch is on. The PiKVM itself
 * never does. Updating stays a command, because it needs root. */
const LATEST_URL = "https://api.github.com/repos/kdw623/pikvm-console-ui/releases/latest";
const UPDATE_EVERY = 24 * 60 * 60 * 1000;

function isNewer(a, b) {
	let pa = a.split(".").map(Number);
	let pb = b.split(".").map(Number);
	for (let i = 0; i < Math.max(pa.length, pb.length); ++i) {
		if ((pa[i] || 0) !== (pb[i] || 0)) {
			return (pa[i] || 0) > (pb[i] || 0);
		}
	}
	return false;
}

function initUpdateCheck() {
	let button = $("ui-update-check");
	if (hub.UNIT) { // The hub brings its own copy of this interface and its own update command
		for (let id of ["ui-update-check", "ui-update-status", "ui-update-auto-row"]) {
			$(id).classList.add("hidden");
		}
		return;
	}

	let current = $("ui-version").textContent.trim();
	let show = function(latest) {
		let newer = isNewer(latest, current);
		$("ui-update-latest").textContent = latest;
		$("ui-update-box").classList.toggle("hidden", !newer);
		$("ui-update-status").textContent = (newer ? "Update available." : "You're up to date.");
		document.documentElement.classList.toggle("has-update", newer);
	};
	let check = async function(manual) {
		button.disabled = true;
		if (manual) {
			$("ui-update-status").textContent = "Checking...";
		}
		store.set("ui.update.checked", String(Date.now())); // Also after a failure: retry tomorrow
		try {
			let resp = await fetch(LATEST_URL, {cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(10000)});
			let latest = (resp.ok ? String((await resp.json()).tag_name).replace(/^v/, "") : "");
			if (!/^\d+(\.\d+)*$/.test(latest)) {
				throw new Error("Bad answer");
			}
			store.set("ui.update.latest", latest);
			show(latest);
		} catch {
			if (manual) {
				$("ui-update-status").textContent = "Couldn't reach GitHub.";
			}
		} finally {
			button.disabled = false;
		}
	};

	let auto = $("ui-update-auto-switch");
	auto.checked = (store.get("ui.update.auto", "1") === "1");
	auto.addEventListener("change", function() {
		store.set("ui.update.auto", auto.checked ? "1" : "0");
		if (auto.checked) {
			check(false);
		}
	});
	button.addEventListener("click", () => check(true));
	$("ui-update-copy").addEventListener("click", () => clipboard.setText("pikvm-console-ui update"));

	let known = store.get("ui.update.latest", "");
	if (known && isNewer(known, current)) {
		show(known);
	}
	let age = Date.now() - Number(store.get("ui.update.checked", "0"));
	if (auto.checked && !(age >= 0 && age < UPDATE_EVERY)) {
		check(false);
	}
}


/* ---------- Phone layout: strip under the video, keyboard/mouse docks ---- */
function initKeyPages() {
	// Top row of the phone keyboard: the page key flips between key pages (no swiping).
	const pg = document.getElementById("ui-kp-pg");
	if (!pg) return;
	const pages = [...document.querySelectorAll("#keyboard-phone .kp-page")];
	const name = pg.querySelector(".kp-pg-name");
	const dots = [...pg.querySelectorAll(".kp-pg-dots i")];
	let cur = 0;
	const show = (i) => {
		cur = (i + pages.length) % pages.length;
		pages.forEach((p, j) => p.classList.toggle("on", j === cur));
		dots.forEach((d, j) => d.classList.toggle("on", j === cur));
		name.textContent = pages[(cur + 1) % pages.length].dataset.name;
	};
	pg.onmousedown = pg.ontouchstart = (ev) => {
		ev.preventDefault();
		show(cur + 1);
		pg.classList.add("press");
		setTimeout(() => pg.classList.remove("press"), 120);
	};
	show(0);
}

function initPhone() {
	initKeyPages();
	let phone = window.matchMedia("(max-width: 720px)");

	// Strip under the video
	$("ui-ms-shot").addEventListener("click", () => $("stream-screenshot-button").click());
	$("ui-ms-full").addEventListener("click", clickFullscreen);
	$("ui-ms-term").addEventListener("click", function() {
		if (document.body.classList.contains("mode-terminal")) {
			__showConsole();
		} else {
			__showTerminal();
		}
	});
	let syncTermButton = function() {
		let term = document.body.classList.contains("mode-terminal");
		$("ui-ms-term").innerHTML = `<svg class="ic"><use href="#i-${term ? "monitor" : "terminal"}"/></svg>`;
		$("ui-ms-term").title = (term ? "Back to the console" : "Terminal");
		$("ui-ms-term").classList.toggle("hidden", $("system-tool-webterm").classList.contains("feature-disabled"));
	};
	watch(document.body, syncTermButton, {attributes: true, attributeFilter: ["class"]});
	watch($("system-tool-webterm"), syncTermButton, {attributes: true, attributeFilter: ["class"]});

	// Keyboard / Mouse docks
	let kw = $("keyboard-window"); // Stock full keyboard
	let mw = $("mouse-window");    // Stock mouse buttons
	let dock = $("ui-kbd-dock");   // Our phone keyboard
	let visible = (el) => (el === dock ? !dock.classList.contains("hidden") : tools.hidden.isVisible(el));

	$("ui-mb-kbd").addEventListener("click", function() {
		if (visible(dock) || visible(kw)) {
			dock.classList.add("hidden");
			if (visible(kw)) {
				wm.closeWindow(kw);
			}
			$("ui-kbd-live").blur();
		} else {
			dock.classList.remove("hidden");
		}
		docks();
	});
	$("ui-kbd-full").addEventListener("click", function() {
		dock.classList.add("hidden");
		wm.showWindow(kw);
		docks();
	});
	$("ui-mb-mouse").addEventListener("click", function() {
		if (visible(mw)) {
			wm.closeWindow(mw);
		} else {
			wm.showWindow(mw);
		}
	});

	let docks = function() {
		let d = visible(dock);
		let k = visible(kw);
		let m = visible(mw);
		$("ui-mb-kbd").classList.toggle("on", d || k);
		$("ui-mb-mouse").classList.toggle("on", m);
		document.body.classList.toggle("mouse-open", m);
		document.body.classList.toggle("kbd-dock-open", d || k);
		requestAnimationFrame(function() {
			let mh = (m && phone.matches ? mw.offsetHeight : 0);
			let kh = (phone.matches ? (d ? dock.offsetHeight : 0) + (k ? kw.offsetHeight : 0) : 0);
			document.body.style.setProperty("--mouse-h", `${mh}px`);
			document.body.style.setProperty("--dock-h", `${mh + kh}px`);
		});
	};
	watch(kw, docks, {attributes: true, attributeFilter: ["class"]});
	watch(mw, docks, {attributes: true, attributeFilter: ["class"]});
	window.addEventListener("resize", docks);
	phone.addEventListener("change", docks);

	initLiveTyping();
}


/* ---------- Phone keyboard: type with the phone's own keyboard ------------ */
// Each character goes to the host through kvmd's paste API, in order, as you type.
// Backspace and Enter are sent as real key presses.
function initLiveTyping() {
	let input = $("ui-kbd-live");
	let queue = [];
	let busy = false;

	let pump = function() {
		if (busy || queue.length === 0) {
			return;
		}
		busy = true;
		let item = queue.shift();
		if (item.key) {
			$(item.key).click(); // kvmd's shortcut handler sends the key press
			setTimeout(() => { busy = false; pump(); }, 60);
			return;
		}
		// Merge consecutive text so fast typing becomes one request
		let text = item.text;
		while (queue.length && queue[0].text !== undefined) {
			text += queue.shift().text;
		}
		let keymap = $("hid-pak-keymap-selector").value || "en-us";
		tools.httpPost("api/hid/print", {"limit": 0, "keymap": keymap, "delay": 0}, function(http) {
			if (http.status !== 200) {
				wm.error("Typing error", http.responseText);
			}
			busy = false;
			pump();
		}, text, "text/plain");
	};

	input.addEventListener("beforeinput", function(ev) {
		let t = ev.inputType;
		if (t === "insertText" || t === "insertReplacementText" || t === "insertFromPaste") {
			let text = ev.data || (ev.dataTransfer ? ev.dataTransfer.getData("text/plain") : "");
			if (text) {
				queue.push({"text": text});
			}
		} else if (t === "deleteContentBackward") {
			queue.push({"key": "ui-kd-bksp"});
		} else if (t === "insertLineBreak" || t === "insertParagraph") {
			queue.push({"key": "ui-kd-enter"});
		} else {
			return; // Let composition (IME) input through
		}
		ev.preventDefault();
		pump();
	});
	input.addEventListener("keydown", function(ev) {
		if (ev.key === "Enter") {
			ev.preventDefault();
			queue.push({"key": "ui-kd-enter"});
			pump();
		}
	});
	// Finished IME compositions arrive as plain input events
	input.addEventListener("compositionend", function(ev) {
		if (ev.data) {
			queue.push({"text": ev.data});
			pump();
		}
		input.value = "";
	});
}


/* ---------- About dialog: backdrop, Esc and click-outside to close ------- */
function initAbout() {
	let win = $("about-window");
	let backdrop = $("ui-backdrop");
	let close = () => wm.closeWindow(win);
	watch(win, function() {
		let open = tools.hidden.isVisible(win);
		backdrop.classList.toggle("hidden", !open);
		if (open) {
			requestAnimationFrame(() => { $("about").scrollTop = 0; });
		}
	}, {attributes: true, attributeFilter: ["class"]});
	backdrop.addEventListener("click", close);
	document.addEventListener("keydown", function(ev) {
		if (ev.key === "Escape" && tools.hidden.isVisible(win)) {
			ev.preventDefault();
			close();
		}
	});
}


/* ---------- Links and sign out --------------------------------------------- */
function initLinks() {
	for (let el of $$$("[data-href]")) {
		el.addEventListener("click", function() {
			let href = el.dataset.href;
			if (/^https?:/.test(href)) {
				window.open(href, "_blank", "noopener");
			} else {
				window.location.href = href;
			}
		});
	}
	$("ui-signout").addEventListener("click", function() {
		tools.httpPost("api/auth/logout", null, function(http) {
			if ([200, 401, 403].includes(http.status)) {
				window.onbeforeunload = null;
				tools.currentOpen("share/ui/login/");
			} else {
				wm.error("Sign out failed", http.responseText);
			}
		});
	});
}
