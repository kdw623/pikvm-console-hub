/* PiKVM Console Hub - shared by the hub's own page and the console's machine switcher.
 * Author: Kristopher Warnock.
 *
 * On a hub every PiKVM lives under /u/<machine>/, so the address tells the console where it is.
 * On a PiKVM by itself UNIT is null and nothing here runs. */
"use strict";

const PLACE = /^(.*\/)u\/([a-z0-9-]+)\/ui\//.exec(location.pathname);
export const UNIT = (PLACE ? PLACE[2] : null);
export const ROOT = (PLACE ? PLACE[1] : new URL("../", location.href).pathname); // The hub's page is <root>ui/

export const consoleUrl = (id) => `${ROOT}u/${id}/ui/kvm/`;


/* Resolves with "result"; rejects with an Error whose .status is the HTTP status (0 = no answer) */
export async function api(method, path, body) {
	let opts = {method: method, cache: "no-store", credentials: "same-origin", headers: {"X-Hub": "1"}};
	if (body !== undefined) {
		opts.headers["Content-Type"] = "application/json";
		opts.body = JSON.stringify(body);
	}
	let resp = null;
	let data = null;
	try {
		resp = await fetch(`${ROOT}api/${path}`, opts);
		data = await resp.json();
	} catch { /* offline, or an nginx error page */ }
	if (!data || !data.ok) {
		let err = new Error((data && data.result && data.result.error) || "Can't reach the hub");
		err.status = (resp ? resp.status : 0);
		throw err;
	}
	return data.result;
}


/* One line about a machine: [dot color, text]. `live` is what its own WebSocket says, if there's one. */
export function describe(unit, live) {
	if (unit.online === null) {
		return ["", "Checking"];
	}
	if (!unit.online) {
		return ["bad", "Offline"];
	}
	if (unit.problem === "code") {
		return ["warn", "Needs a 2FA code"];
	}
	if (unit.problem === "password" || !unit.signed_in) {
		return ["warn", "Password refused"];
	}
	// Without a wire to the power light, a PiKVM always reports "off". A live picture says otherwise.
	if (live && live.power === false && !live.video) {
		return ["", "Powered off"];
	}
	return ["ok", (live && live.power ? "Powered on" : "Online")];
}


/* ---------- The machine switcher in the console's top bar ------------------ */
export function initSwitcher(button, setName) {
	let menu = document.createElement("div");
	menu.id = "hub-menu";
	menu.className = "hub-menu hidden";
	menu.setAttribute("role", "menu");
	document.body.appendChild(menu);
	button.title = "Switch machine";
	button.setAttribute("aria-haspopup", "menu");
	button.setAttribute("aria-expanded", "false");

	let units = null;

	let item = function(href, icon, text, note) {
		let el = document.createElement("a");
		el.href = href;
		el.setAttribute("role", "menuitem");
		el.append(icon);
		let label = document.createElement("span");
		label.className = "grow";
		label.textContent = text;
		el.append(label);
		if (note) {
			let small = document.createElement("span");
			small.className = "muted small";
			small.textContent = note;
			el.append(small);
		}
		el.addEventListener("click", function(ev) {
			if (!ev.ctrlKey && !ev.metaKey && !ev.shiftKey) {
				window.onbeforeunload = null; // Switching isn't closing: skip "Confirm before closing"
			}
		});
		return el;
	};

	let render = function() {
		let focused = [...menu.children].indexOf(document.activeElement);
		menu.replaceChildren();
		for (let unit of units || []) {
			let [color, text] = describe(unit);
			let dot = document.createElement("i");
			dot.className = `dot ${color}`;
			let ready = (unit.online && unit.signed_in);
			let el = item((unit.problem && !ready ? `${ROOT}ui/?signin=${unit.id}` : consoleUrl(unit.id)), dot, unit.name, (ready ? "" : text));
			if (unit.id === UNIT) {
				el.classList.add("on");
				el.setAttribute("aria-current", "page");
			}
			menu.append(el);
		}
		let icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
		icon.setAttribute("class", "ic sm");
		icon.innerHTML = "<use href=\"#i-grid\"/>";
		let all = item(`${ROOT}ui/`, icon, "All machines");
		all.classList.add("all");
		menu.append(all);
		if (focused >= 0) {
			menu.children[Math.min(focused, menu.children.length - 1)].focus();
		}
	};

	let load = async function() {
		try {
			units = (await api("GET", "hub/state")).units;
		} catch {
			return; // The session's own code handles a lost login or a dead hub
		}
		let me = units.find((unit) => unit.id === UNIT);
		if (me) {
			setName(me.name);
		}
		render();
	};

	let toggle = function(open) {
		menu.classList.toggle("hidden", !open);
		button.classList.toggle("on", open);
		button.setAttribute("aria-expanded", String(open));
		if (open) {
			let box = button.getBoundingClientRect();
			menu.style.top = `${box.bottom + 8}px`;
			menu.style.left = `${Math.max(8, Math.min(box.left, innerWidth - menu.offsetWidth - 8))}px`;
			(menu.querySelector(".on") || menu.firstElementChild).focus();
			load();
		}
	};

	button.addEventListener("click", () => toggle(menu.classList.contains("hidden")));
	document.addEventListener("pointerdown", function(ev) {
		if (!menu.contains(ev.target) && !button.contains(ev.target)) {
			toggle(false);
		}
	}, true);
	// Keys pressed in the menu stay in the menu instead of going to the remote computer
	for (let type of ["keydown", "keyup"]) {
		menu.addEventListener(type, function(ev) {
			ev.stopPropagation();
			if (type === "keyup") {
				return;
			}
			let items = [...menu.children];
			let at = items.indexOf(document.activeElement);
			let step = {ArrowDown: 1, ArrowUp: -1}[ev.key];
			if (step) {
				ev.preventDefault();
				items[(at + step + items.length) % items.length].focus();
			} else if (ev.key === "Escape") {
				ev.preventDefault();
				toggle(false);
				button.focus();
			} else if (ev.key === "Tab") {
				toggle(false);
			}
		});
	}
	render();
	load();
}
