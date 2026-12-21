/* PiKVM Console UI - device home. Author: Kristopher Warnock. */
"use strict";

import {ROOT_PREFIX} from "../js/vars.js";
import {tools, $} from "../js/tools.js";
const uiTheme = await import(new URL("./theme.js" + new URL(import.meta.url).search, import.meta.url).href);


export function main() {
	uiTheme.syncActive();
	$("signout").addEventListener("click", signOut);
	setAppCommands();
	loadInfo();
	refreshShot();
	setInterval(refreshShot, 5000);
}

function setAppCommands() {
	let url = new URL("kvm/", window.location.href).href;
	$("app-cmds").textContent = [
		"# Linux (Chromium or Chrome)",
		`$(which chromium 2>/dev/null || which google-chrome) --app="${url}"`,
		"",
		"# macOS",
		`/Applications/Google\\ Chrome.app/Contents/MacOS/Google\\ Chrome --app="${url}"`,
		"",
		"# Windows (cmd.exe)",
		`start chrome --app="${url}"`,
	].join("\n");
}

function refreshShot() {
	let img = $("shot");
	let probe = new Image();
	probe.onload = () => { img.src = probe.src; };
	probe.onerror = () => img.removeAttribute("src");
	probe.src = `${ROOT_PREFIX}api/streamer/snapshot?allow_offline=1&preview=1&preview_max_width=960&preview_quality=75&_=${Date.now()}`;
}

function setStatus(ok, text) {
	$("dot").className = `dot ${ok ? "ok" : "bad"}`;
	$("status").innerText = text;
}

function loadInfo() {
	tools.httpGet("api/info", {"legacy": 0, "fields": "auth,node,extras"}, function(http) {
		if (http.status === 200) {
			let info = JSON.parse(http.responseText).result;
			let host = info.node.host;
			$("host").innerText = host;
			document.title = `${host} | PiKVM`;
			try { localStorage.setItem("ui.host", host); } catch { /* ignore */ }
			setStatus(true, "Connected");
			let extras = info.extras || {};
			let webterm = extras.webterm;
			$("card-terminal").classList.toggle("hidden", !(webterm && (webterm.enabled || webterm.started)));
			$("signout").classList.toggle("hidden", !(info.auth && info.auth.enabled));
		} else if (http.status === 401 || http.status === 403) {
			tools.currentOpen("share/ui/login/?next=ui/");
		} else {
			setStatus(false, "Can't reach PiKVM");
			setTimeout(loadInfo, 2000);
		}
	});
}

function signOut() {
	tools.httpPost("api/auth/logout", null, function(http) {
		if ([200, 401, 403].includes(http.status)) {
			tools.currentOpen("share/ui/login/");
		}
	});
}
