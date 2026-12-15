/* Shared chrome for the deckview pages (index.html + dj.html):
   time formatting, header/connection/offline-banner rendering, optional
   footer rendering (technician view only), the SSE connect loop, and the
   initial /api/state bootstrap. Each page defines its own render(snap) and
   tick() before this script loads. */
"use strict";

function fmtTimer(s) {
  if (s === null || s === undefined || !isFinite(s)) return "--:--:--";
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return String(h).padStart(2, "0") + ":" + String(m).padStart(2, "0") + ":" + String(sec).padStart(2, "0");
}

/* Header connection pill and offline banner — on every page. Stream status,
   last-update and version footer — only on pages that have a <footer>
   (the technician view; the DJ view omits it to save vertical space). */
function renderChrome(snap) {
  const online = snap.device && snap.device.online;
  document.body.classList.toggle("offline", !online);
  const pill = document.getElementById("conn-pill");
  pill.classList.toggle("online", online);
  pill.classList.toggle("offline", !online);
  document.getElementById("conn-text").textContent = online ? "CONNECTED" : "OFFLINE";
  document.getElementById("device-name").textContent = online
    ? ((snap.device.name || "PRIME 2") + " @ " + (snap.device.ip || "")) : "—";

  const status = document.getElementById("stream-status");
  if (status) {
    if (snap.kind === "heartbeat") {
      status.textContent = online ? "live (heartbeat)" : "reconnecting…";
      status.className = online ? "live" : "stale";
    } else {
      status.textContent = "live";
      status.className = "live";
    }
  }
  const lastUpdate = document.getElementById("last-update");
  if (lastUpdate) {
    const t = new Date(snap.server_time * 1000);
    lastUpdate.textContent =
      "last update " + t.toLocaleTimeString("en-GB", { hour12: false });
  }
  const version = document.getElementById("version");
  if (version) {
    // footer: "v<hash> · built YYYY-MM-DD HH:MM UTC" ("vdev" + start time locally)
    const ver = snap.version ? "v" + snap.version : "";
    let built = "";
    if (snap.build_date && snap.build_date !== "unknown") {
      const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(snap.build_date);
      if (m) built = "built " + m[1] + " " + m[2] + " UTC";
    }
    version.textContent = [ver, built].filter(Boolean).join(" \u00B7 ");
  }
}

function connect() {
  const es = new EventSource("/events");
  es.onmessage = (ev) => {
    try { render(JSON.parse(ev.data)); } catch (e) { /* ignore bad frame */ }
  };
  es.onerror = () => {
    const status = document.getElementById("stream-status");
    if (status) {
      status.textContent = "reconnecting…";
      status.className = "stale";
    }
    es.close();
    setTimeout(connect, 1500);
  };
}

// initial paint from /api/state, then the live stream
fetch("/api/state").then(r => r.json()).then(render).catch(() => {}).finally(() => {
  connect();
  if (typeof tick === "function") requestAnimationFrame(tick);
});
