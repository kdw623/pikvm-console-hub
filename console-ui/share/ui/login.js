/* PiKVM Console UI - sign in. Author: Kristopher Warnock. */
"use strict";

import {tools, $} from "../js/tools.js";
const uiTheme = await import(new URL("./theme.js" + new URL(import.meta.url).search, import.meta.url).href);


export function main() {
	uiTheme.syncActive();
	try {
		$("host").innerText = localStorage.getItem("ui.host") || "";
	} catch { /* ignore */ }

	let expire = tools.storage.get("login.expire", "43200");
	let radio = document.querySelector(`input[name=expire][value="${expire}"]`) || $("expire-43200");
	radio.checked = true;
	for (let el of document.querySelectorAll("input[name=expire]")) {
		el.addEventListener("change", () => tools.storage.set("login.expire", el.value));
	}

	$("reveal").addEventListener("click", function() {
		let el = $("passwd-input");
		el.type = (el.type === "password" ? "text" : "password");
	});
	$("form").addEventListener("submit", login);
	$("user-input").focus();
}

function setBusy(busy) {
	for (let id of ["user-input", "passwd-input", "code-input", "login-button"]) {
		$(id).disabled = busy;
	}
}

function showError(text) {
	$("error").innerText = text;
	$("error").classList.toggle("hidden", !text);
}

function login(ev) {
	ev.preventDefault();
	let user = $("user-input").value;
	if (!user) {
		$("user-input").focus();
		return;
	}
	let passwd = $("passwd-input").value + $("code-input").value;
	let expire = document.querySelector("input[name=expire]:checked").value;
	let body = `user=${encodeURIComponent(user)}&passwd=${encodeURIComponent(passwd)}&expire=${encodeURIComponent(expire)}`;
	showError("");
	setBusy(true);
	tools.httpPost("api/auth/login", null, function(http) {
		if (http.status === 200) {
			let next = new URLSearchParams(window.location.search).get("next") || "ui/";
			if (!/^[a-z0-9/_-]*$/i.test(next)) {
				next = "ui/"; // Only same-site relative paths
			}
			tools.currentOpen(next);
			return;
		}
		setBusy(false);
		if (http.status === 403) {
			showError("Wrong username, password, or two-factor code.");
		} else if (http.status === 429) { // Only the multi-PiKVM hub does this
			showError("Too many failed sign-ins. Wait a few minutes, then try again.");
		} else if (http.status === 400) {
			showError("Those credentials contain characters PiKVM doesn't accept.");
		} else {
			showError(`Sign-in failed (HTTP ${http.status}). Try again.`);
		}
		let el = ($("code-input").value ? $("code-input") : $("passwd-input"));
		el.focus();
		el.select();
	}, body, "application/x-www-form-urlencoded");
}
