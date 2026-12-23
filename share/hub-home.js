/* PiKVM Console Hub - all machines. Author: Kristopher Warnock. */
"use strict";

const V = new URL(import.meta.url).search; // The page's ?v=, so a CDN can't serve stale copies after an update
const uiTheme = await import(new URL("./theme.js" + V, import.meta.url).href);
const {ROOT, api, consoleUrl, describe} = await import(new URL("./hub.js" + V, import.meta.url).href);

const $ = (id) => document.getElementById(id);
const POLL = 5000;
const STARTING = 8000; // How long a PiKVM may take to start its video before "No signal" is the truth

let cards = new Map(); // id -> {unit, el, live, ws, ...}
let editing = null;    // id of the machine in the open dialog, null = a new one
let asked = new URLSearchParams(location.search).get("signin");


export function main() {
	uiTheme.syncActive();
	history.replaceState(null, "", location.pathname);
	$("signout").addEventListener("click", signOut);
	$("add").addEventListener("click", () => openEdit(null));
	$("empty-add").addEventListener("click", () => openEdit(null));
	$("edit-form").addEventListener("submit", save);
	$("edit-remove").addEventListener("click", remove);
	$("code-form").addEventListener("submit", sendCode);
	$("signins").addEventListener("click", openSignIns);
	$("signout-all").addEventListener("click", signOutAll);
	for (let el of document.querySelectorAll("dialog [data-close]")) {
		el.addEventListener("click", () => el.closest("dialog").close());
	}
	document.addEventListener("visibilitychange", function() {
		if (document.hidden) {
			cards.forEach(disconnect);
		} else {
			poll();
		}
	});
	window.addEventListener("pagehide", () => cards.forEach(disconnect));
	poll();
	setInterval(poll, POLL);
}


/* ---------- Machines ------------------------------------------------------ */
let polling = false;

async function poll() {
	if (document.hidden || polling) {
		return;
	}
	polling = true;
	try {
		let state = await api("GET", "hub/state");
		$("hub-status").classList.add("hidden");
		$("hub-version").textContent = `Hub ${state.version}`;
		show(state.units);
		lastFailure = state.last_failure;
		$("signins-dot").classList.toggle("hidden", !(lastFailure > seen()));
	} catch (ex) {
		if (ex.status === 401) {
			location.href = `${ROOT}share/ui/login/`;
			return;
		}
		$("hub-status").classList.remove("hidden");
	} finally {
		polling = false;
	}
}

function show(units) {
	let grid = $("grid");
	for (let [id, card] of cards) {
		if (!units.some((unit) => unit.id === id)) {
			disconnect(card);
			card.el.remove();
			cards.delete(id);
			rememberLight(id, false);
		}
	}
	units.forEach(function(unit, i) {
		let card = cards.get(unit.id) || makeCard(unit);
		card.unit = unit;
		if (grid.children[i] !== card.el) {
			grid.insertBefore(card.el, grid.children[i] || null);
		}
		if (unit.online && unit.signed_in) {
			connect(card);
			refreshShot(card);
		} else {
			disconnect(card);
			card.img.removeAttribute("src");
		}
		paint(card);
	});
	$("empty").classList.toggle("hidden", units.length > 0);

	if (asked && cards.has(asked)) { // A machine's console sent us here because it needs a login
		openProblem(cards.get(asked).unit);
	}
	asked = null;
}

function makeCard(unit) {
	let el = $("card").content.firstElementChild.cloneNode(true);
	let card = {
		unit: unit, el: el, live: {}, ws: null,
		img: el.querySelector("img"),
		text: el.querySelector(".shot-text"),
		dot: el.querySelector(".dot"),
		status: el.querySelector(".machine-status"),
	};
	for (let link of el.querySelectorAll(".shot, .machine-name")) {
		link.href = consoleUrl(unit.id);
		link.addEventListener("click", function(ev) {
			if (card.unit.online && !card.unit.signed_in) {
				ev.preventDefault();
				openProblem(card.unit);
			}
		});
	}
	el.querySelector(".machine-terminal").href = consoleUrl(unit.id) + "#terminal";
	el.querySelector(".machine-edit").addEventListener("click", () => openEdit(card.unit));
	cards.set(unit.id, card);
	return card;
}

function paint(card) {
	let {unit, live} = card;
	let [color, text] = describe(unit, live);
	card.dot.className = `dot ${color}`;
	card.status.textContent = text;
	card.el.querySelector(".machine-name").textContent = unit.name;
	card.el.querySelector(".shot").title = `Open ${unit.name}`;
	card.el.querySelector(".machine-terminal").classList.toggle("hidden", !(unit.terminal && unit.signed_in && unit.online));
	card.el.classList.toggle("off", unit.online === false);
	if (!unit.online || !unit.signed_in) {
		card.text.textContent = (unit.online && unit.problem === "code" ? "Enter a code to connect" : text);
	} else if (!card.started) {
		card.text.textContent = "Starting video";
	} else if (live.video === false) {
		card.text.textContent = "No signal";
		card.img.removeAttribute("src");
	} else {
		card.text.textContent = "No preview";
	}
}

/* A PiKVM without a wire to the computer's power light says "off" all the time. So "off" only counts
 * for machines whose light this browser has seen on before. */
const LIGHTS = "hub.lights";

function lights() {
	try {
		let ids = JSON.parse(localStorage.getItem(LIGHTS));
		return (Array.isArray(ids) ? ids : []);
	} catch {
		return []; // Private mode
	}
}

function rememberLight(id, works) {
	let ids = lights();
	if (ids.includes(id) !== works) {
		try {
			localStorage.setItem(LIGHTS, JSON.stringify(works ? [...ids, id] : ids.filter((other) => other !== id)));
		} catch { /* private mode */ }
	}
}

/* Each PiKVM's own WebSocket, open only while this page is on screen. It brings the power and
 * video state as they change, and while it's open the PiKVM keeps its video running, which is
 * what makes previews possible for machines nobody is using. */
function connect(card) {
	if (card.ws) {
		return;
	}
	let ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${ROOT}u/${card.unit.id}/api/ws?stream=1`);
	let ping = null;
	card.ws = ws;
	card.started = false;
	let starting = setTimeout(function() {
		card.started = true;
		paint(card);
	}, STARTING);
	ws.onopen = function() {
		ping = setInterval(() => ws.send(new Uint8Array([0])), 5000);
		setTimeout(() => refreshShot(card), 1500); // The video needs a moment to start
	};
	ws.onmessage = function(ev) {
		if (typeof ev.data !== "string") {
			return;
		}
		let {event_type: type, event} = JSON.parse(ev.data);
		if (type === "atx") {
			if (event.enabled !== undefined) {
				card.atx = event.enabled;
			}
			if (event.leds) {
				card.led = event.leds.power;
			}
			if (card.atx && card.led) {
				rememberLight(card.unit.id, true);
			}
			card.live.power = (card.atx && (card.led || lights().includes(card.unit.id)) ? card.led : undefined);
			paint(card);
		} else if (type === "streamer" && event.streamer !== undefined) {
			let source = event.streamer && event.streamer.source;
			let before = card.live.video;
			card.live.video = (source ? source.online : undefined);
			if (card.live.video) {
				card.started = true;
				if (!before) { // The picture is there, no need to wait for the next poll
					card.again = card.loading; // One that's still loading may be from before
					refreshShot(card);
				}
			}
			paint(card);
		}
	};
	ws.onclose = function() {
		clearInterval(ping);
		clearTimeout(starting);
		if (card.ws === ws) {
			card.ws = null; // The next poll opens a new one if the machine is still there
			card.live = {};
		}
	};
}

function disconnect(card) {
	if (card.ws) {
		let ws = card.ws;
		card.ws = null;
		card.live = {};
		ws.close();
	}
}

function refreshShot(card) {
	if (card.loading || !card.ws || card.live.video === false) {
		return;
	}
	card.loading = true;
	let probe = new Image();
	let done = function() {
		card.loading = false;
		if (card.again) {
			card.again = false;
			refreshShot(card);
		}
	};
	probe.onload = function() {
		if (card.ws && card.live.video !== false) {
			card.img.src = probe.src;
		}
		done();
	};
	probe.onerror = done;
	probe.src = `${ROOT}u/${card.unit.id}/api/streamer/snapshot?allow_offline=1&preview=1&preview_max_width=640&preview_quality=75&_=${Date.now()}`;
}


/* ---------- Dialogs ------------------------------------------------------- */
function showError(id, text) {
	$(id).textContent = text;
	$(id).classList.toggle("hidden", !text);
}

function openProblem(unit) {
	if (unit.problem === "code") {
		editing = unit.id;
		$("code-title").textContent = `Sign in to ${unit.name}`;
		$("c-code").value = "";
		showError("code-error", "");
		$("code").showModal();
		$("c-code").focus();
	} else if (unit.problem === "password") {
		openEdit(unit);
		showError("edit-error", "This PiKVM no longer accepts the saved login. Enter its current password.");
		$("f-passwd").focus();
	}
}

function openEdit(unit) {
	editing = (unit ? unit.id : null);
	$("edit-title").textContent = (unit ? `Edit ${unit.name}` : "Add machine");
	$("edit-save").textContent = (unit ? "Save" : "Add machine");
	$("edit-remove").classList.toggle("hidden", !unit);
	$("edit-remove").lastChild.textContent = "Remove";
	$("f-url").value = (unit ? unit.url.replace(/^https:\/\//, "") : "");
	$("f-name").value = (unit ? unit.name : "");
	$("f-user").value = (unit ? unit.user : "admin");
	$("f-passwd").value = "";
	$("f-passwd").required = !unit;
	$("f-passwd").placeholder = (unit ? "Unchanged" : "");
	$("f-code").value = "";
	showError("edit-error", "");
	$("edit").showModal();
	$(unit ? "f-name" : "f-url").focus();
}

async function submit(dialog, button, error, action) {
	let label = button.textContent;
	button.disabled = true;
	button.textContent = "Checking";
	showError(error, "");
	try {
		await action();
		$(dialog).close();
		poll();
	} catch (ex) {
		showError(error, ex.message);
	} finally {
		button.disabled = false;
		button.textContent = label;
	}
}

function save(ev) {
	ev.preventDefault();
	submit("edit", $("edit-save"), "edit-error", () => api("POST", "hub/units" + (editing ? `/${editing}` : ""), {
		url: $("f-url").value, name: $("f-name").value, user: $("f-user").value, passwd: $("f-passwd").value, code: $("f-code").value,
	}));
}

function sendCode(ev) {
	ev.preventDefault();
	submit("code", $("code-save"), "code-error", () => api("POST", `hub/units/${editing}/signin`, {code: $("c-code").value}));
}

async function remove() {
	let label = $("edit-remove").lastChild;
	if (label.textContent !== "Click again to remove") { // Two clicks instead of a second dialog
		label.textContent = "Click again to remove";
		return;
	}
	try {
		await api("DELETE", `hub/units/${editing}`);
		$("edit").close();
		poll();
	} catch (ex) {
		showError("edit-error", ex.message);
	}
}

/* ---------- Sign-ins ------------------------------------------------------ */
const SEEN = "hub.signins.seen"; // When you last looked, so the dot only means something new
const RESULTS = {
	ok: ["ok", "Signed in"],
	user: ["", "Wrong username"],
	password: ["warn", "Wrong password"],
	code: ["bad", "Right password, wrong code"],
	blocked: ["warn", "Blocked, too many tries"],
};
let lastFailure = 0;

function seen() {
	try {
		return Number(localStorage.getItem(SEEN)) || 0;
	} catch {
		return Infinity; // Private mode: no dot, rather than one that never goes away
	}
}

function when(seconds) {
	let date = new Date(seconds * 1000);
	let time = date.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
	let days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86400000);
	return (days === 0 ? time : (days === 1 ? "Yesterday" : date.toLocaleDateString([], {month: "short", day: "numeric"})) + `, ${time}`);
}

function span(cls, text) {
	let el = document.createElement("span");
	el.className = cls;
	el.textContent = text;
	return el;
}

async function openSignIns() {
	showError("signins-error", "");
	showError("signins-warn", "");
	$("signout-all").lastChild.textContent = "Sign out everywhere";
	$("signins-now").textContent = "";
	$("signins-list").replaceChildren();
	if (!$("signins-box").open) {
		$("signins-box").showModal();
	}
	let result;
	try {
		result = await api("GET", "hub/signins");
	} catch (ex) {
		showError("signins-error", ex.message);
		return;
	}
	$("signins-now").textContent = (result.sessions === 1 ? "1 browser is signed in" : `${result.sessions} browsers are signed in`);
	let country = (typeof Intl.DisplayNames === "function" ? new Intl.DisplayNames([], {type: "region"}) : null);
	$("signins-list").replaceChildren(...result.signins.map(function(line) {
		let [color, text] = RESULTS[line.result] || ["", line.result];
		let row = document.createElement("div");
		row.className = "signin";
		let dot = document.createElement("i");
		dot.className = `dot ${color}`;
		let main = document.createElement("div");
		main.className = "signin-main";
		main.append(span("signin-what", text + (line.count > 1 ? `, ${line.count} times` : "")),
			span("signin-who", [line.browser, line.addr, (line.country && country ? country.of(line.country) : line.country), (line.tunnel ? "Cloudflare" : "")].filter(Boolean).join(" \u00b7 ")));
		row.append(dot, main, span("signin-when", when(line.time)));
		return row;
	}));
	if (!result.signins.length) {
		$("signins-list").append(span("muted", "Nothing yet. Every sign-in from now on shows up here, and every failed try."));
	}
	let before = seen();
	if (result.signins.some((line) => line.result === "code" && line.time > Math.max(before, Date.now() / 1000 - 7 * 86400))) {
		showError("signins-warn", "Someone had the right password but the wrong code. If that wasn't you, change the hub's password: run pikvm-hub passwd in its container.");
	}
	try {
		localStorage.setItem(SEEN, String(result.signins.reduce((max, line) => Math.max(max, line.time), before === Infinity ? 0 : before)));
	} catch { /* private mode */ }
	$("signins-dot").classList.add("hidden");
}

async function signOutAll() {
	let label = $("signout-all").lastChild;
	if (label.textContent !== "Click again to sign out") {
		label.textContent = "Click again to sign out";
		return;
	}
	try {
		await api("POST", "hub/signout-all");
	} catch (ex) {
		showError("signins-error", ex.message);
		return;
	}
	cards.forEach(disconnect);
	label.textContent = "Signing out";
	setTimeout(() => { location.href = `${ROOT}share/ui/login/`; }, 2500); // The web server restarts, to cut open connections
}


async function signOut() {
	try {
		await api("POST", "auth/logout");
	} catch { /* already signed out */ }
	location.href = `${ROOT}share/ui/login/`;
}
