/* PiKVM Console UI - saved macros. Author: Kristopher Warnock. License: GPLv3. */
"use strict";

/*
 * kvmd's own recorder (js/kvm/recorder.js) records, checks and plays. It keeps the recording to
 * itself, so this file goes through the two doors it has, "Export script" and "Import script":
 *   - Saving presses Export and catches the file before the browser downloads it.
 *   - Playing hands the saved events to Import as if they were a picked file, then presses Play.
 * The theme service (/ui-themes/macros) keeps the saved ones on the PiKVM, or on the hub.
 */

import {tools, $} from "../js/tools.js";
import {wm} from "../js/wm.js";

const MAX_BYTES = 2 * 1024 * 1024;

let api = null;
let list = [];
let ready = false;      // The service is there and can save
let unsaved = false;    // The recorder holds something you recorded and didn't save
let fromList = false;   // What it holds is already in the list, so there's nothing to save
let playing = null;     // id of the saved macro in the recorder while it plays
let busy = false;


export function init(themeApi, onHub) {
	api = themeApi;
	$("ui-macro-save").addEventListener("submit", save);
	$("ui-macro-note").dataset.where = (onHub ? "the hub, for all machines" : "this PiKVM");
	document.querySelector(".tab[data-tab=\"macros\"]").addEventListener("click", refresh); // Another browser may have saved one

	let state = "gray";
	new MutationObserver(function() {
		let now = /red|yellow|gray/.exec($("hid-recorder-led").className)[0];
		if (now === "red") {
			unsaved = true;
			fromList = false;
		}
		if (now !== "yellow" && state === "yellow") {
			playing = null;
		}
		state = now;
		render();
	}).observe($("hid-recorder-led"), {attributes: true, attributeFilter: ["class"]});
	for (let id of ["hid-recorder-play", "hid-recorder-record", "hid-recorder-download"]) {
		new MutationObserver(render).observe($(id), {attributes: true, attributeFilter: ["disabled"]});
	}
	$("hid-recorder-new-script-file").addEventListener("change", () => { fromList = false; }); // You picked a file yourself
	$("hid-recorder-clear").addEventListener("click", function() {
		unsaved = false;
		showError("");
	});
	refresh();
}


/* ---------- The list ------------------------------------------------------- */
async function refresh() {
	try {
		show(await api("GET", "macros"));
	} catch {
		list = [];
		ready = false; // No theme service, or one from before 0.9: recording works, saving doesn't
		render();
	}
}

function show(result) {
	list = result.macros || [];
	ready = Boolean(result.writable);
	render();
}

function describe(macro) {
	let secs = Math.round(macro.millis / 1000);
	let time = (secs < 60 ? `${secs} sec` : `${Math.floor(secs / 60)} min ${secs % 60} sec`);
	return time + (macro.power ? ", uses the power buttons" : "");
}

function render() {
	let recording = $("hid-recorder-led").className.includes("red");
	let running = $("hid-recorder-led").className.includes("yellow");
	let has = !$("hid-recorder-download").disabled; // Something's in the recorder, and it's idle
	let connected = !$("hid-recorder-record").disabled || recording || running;

	$("ui-macro-label").classList.toggle("hidden", !list.length);
	$("ui-macro-rec-label").classList.toggle("hidden", !list.length);
	$("ui-macro-list").classList.toggle("hidden", !list.length);
	$("ui-macro-save").classList.toggle("hidden", !(ready && has && !fromList));
	$("ui-macro-note").textContent = (ready
		? `Saved macros are kept on ${$("ui-macro-note").dataset.where}. They hold every key you press, so don't record passwords.`
		: "A recording is gone when you close this page, unless you export it.");

	let focused = (document.activeElement ? document.activeElement.dataset.macro : null);
	$("ui-macro-list").replaceChildren(...list.map(function(macro) {
		let on = (running && playing === macro.id);
		let row = document.createElement("div");
		row.className = "macro" + (on ? " playing" : "");

		let main = button("macro-main", (on ? "stop" : "play"), `${on ? "Stop" : "Play"} ${macro.name}`, () => (on ? $("hid-recorder-stop").click() : play(macro)));
		main.dataset.macro = `play ${macro.id}`;
		main.disabled = busy || !(on || (connected && !recording && !running));
		let text = document.createElement("span");
		text.className = "tc-text";
		for (let [cls, value] of [["tc-name", macro.name], ["tc-meta", describe(macro)]]) {
			let el = document.createElement("span");
			el.className = cls;
			el.textContent = value;
			text.append(el);
		}
		main.append(text);

		let load = button("icon", "file-down", `Export ${macro.name}`, () => download(macro));
		load.dataset.macro = `export ${macro.id}`;
		let del = button("icon macro-del", "trash", `Delete ${macro.name}`, () => remove(macro));
		del.dataset.macro = `delete ${macro.id}`;
		del.disabled = busy || on || !ready;
		row.append(main, load, del);
		return row;
	}));
	if (focused) { // The rows are new elements, so give the focus back
		let el = $("ui-macro-list").querySelector(`[data-macro="${CSS.escape(focused)}"]`);
		if (el && !el.disabled) {
			el.focus();
		}
	}
}

function button(cls, icon, title, handler) {
	let el = document.createElement("button");
	el.type = "button";
	el.className = cls;
	el.title = title;
	el.setAttribute("aria-label", title);
	el.innerHTML = `<svg class="ic"><use href="#i-${icon}"/></svg>`;
	el.addEventListener("click", handler);
	return el;
}

function showError(text) {
	$("ui-macro-error").textContent = text;
	$("ui-macro-error").classList.toggle("hidden", !text);
}


/* ---------- In and out of kvmd's recorder ----------------------------------- */
async function readRecorder() {
	let blob = null;
	let createObjectURL = URL.createObjectURL;
	let click = HTMLAnchorElement.prototype.click;
	URL.createObjectURL = function(obj) {
		blob = obj;
		return "about:blank";
	};
	HTMLAnchorElement.prototype.click = () => {};
	try {
		$("hid-recorder-download").onclick({preventDefault: () => {}}); // Runs to the end before it returns
	} finally {
		URL.createObjectURL = createObjectURL;
		HTMLAnchorElement.prototype.click = click;
	}
	let events = JSON.parse(await blob.text());
	for (let ev of events) {
		delete ev.event.finish; // Playing adds it, for that one time
	}
	return events;
}

function fillRecorder(events) {
	for (let ev of events) {
		if (ev.event_type === "gpio_switch" && ev.event.to === undefined) {
			ev.event.to = ev.event.state; // kvmd 4.246 records "state" but plays "to"
		}
	}
	let input = $("hid-recorder-new-script-file");
	let files = new DataTransfer();
	files.items.add(new File([JSON.stringify(events)], "macro.json", {type: "application/json"}));
	input.files = files.files;
	input.onchange();
	return new Promise(function(resolve, reject) { // It empties the input when it has read the file
		let tries = 0;
		let timer = setInterval(function() {
			if (!input.files.length) {
				clearInterval(timer);
				if (Number($("hid-recorder-events-count").textContent) === events.length) {
					resolve();
				} else {
					reject(new Error("PiKVM's recorder didn't accept it"));
				}
			} else if (++tries > 200) {
				clearInterval(timer);
				reject(new Error("PiKVM's recorder didn't answer"));
			}
		}, 25);
	});
}


/* ---------- Actions --------------------------------------------------------- */
async function guarded(action, problem) {
	if (busy) {
		return;
	}
	busy = true;
	showError("");
	render();
	try {
		await action();
	} catch (ex) {
		showError(`${problem}: ${ex.message}`);
	} finally {
		busy = false;
		render();
	}
}

function save(ev) {
	ev.preventDefault();
	let name = $("ui-macro-name").value.trim();
	if (!name) {
		showError("Give the macro a name first.");
		$("ui-macro-name").focus();
		return;
	}
	guarded(async function() {
		let body = JSON.stringify({name: name, events: await readRecorder()});
		if (new Blob([body]).size > MAX_BYTES) {
			throw new Error("the recording is too long (max 2 MB). Mouse movement takes the most room");
		}
		let result;
		try {
			result = await api("POST", "macros/save", body);
		} catch (ex) {
			if (ex.status !== 409 || /Too many/.test(ex.message)) {
				throw ex;
			}
			if (!(await wm.confirm(`${tools.escape(ex.message)}.<br>Replace it with this recording?`))) {
				return;
			}
			result = await api("POST", "macros/save?replace=1", body);
		}
		unsaved = false;
		fromList = true;
		$("ui-macro-name").value = "";
		show(result);
	}, "Couldn't save the macro");
}

function play(macro) {
	guarded(async function() {
		if (unsaved && Number($("hid-recorder-events-count").textContent) && !(await wm.confirm("You have a recording that isn't saved.<br>Playing a saved macro replaces it. Go on?"))) {
			return;
		}
		await fillRecorder((await api("GET", `macros/${encodeURIComponent(macro.id)}`)).events);
		unsaved = false;
		fromList = true;
		playing = macro.id;
		$("hid-recorder-play").click();
	}, `Couldn't play "${macro.name}"`);
}

function download(macro) {
	guarded(async function() {
		let {events} = await api("GET", `macros/${encodeURIComponent(macro.id)}`);
		let url = URL.createObjectURL(new Blob([JSON.stringify(events, null, 4)], {type: "application/json"}));
		let a = document.createElement("a");
		a.href = url;
		a.download = `${macro.id}.json`;
		a.click();
		setTimeout(() => URL.revokeObjectURL(url), 2000);
	}, `Couldn't export "${macro.name}"`);
}

function remove(macro) {
	guarded(async function() {
		if (await wm.confirm(`Delete the macro <b>${tools.escape(macro.name)}</b>?<br>It's removed for every browser.`)) {
			show(await api("DELETE", `macros/${encodeURIComponent(macro.id)}`));
		}
	}, `Couldn't delete "${macro.name}"`);
}
