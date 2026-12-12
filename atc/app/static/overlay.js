// The overlay over the sim (atc/app/overlay.py): the status every second, the last call from ATC from the event
// stream, and the words while push-to-talk is held from /api/live.
"use strict";

const $ = (id) => document.getElementById(id);
const WARNING = /stop immediately|go around|runway incursion/i;  // as in app.js
const WARN_FOR = 30;  // s: a warning edges the last call in orange this long, as the banner in the app
let suggestion = "—";
let hearing = false;
let warnedAt = 0;
let compactClicked = 0;  // ms: until the app has it, the status a moment later may still say the old one

function freq(khz) {
  return khz ? (khz / 1000).toFixed(3) : "---.---";
}

function text(id, value) {
  if ($(id).textContent !== value) $(id).textContent = value;
}

function setFreq(id, value) {
  // In a monospace font the dot is a full character wide and reads like a gap ("121. 705"): narrow it, as in app.js
  if ($(id).textContent === value) return;
  const at = value.lastIndexOf(".");
  const dot = document.createElement("span");
  dot.className = "sep";
  dot.textContent = ".";
  $(id).replaceChildren(value.slice(0, at), dot, value.slice(at + 1));
}

// Light or dark as the app window (O7): the setting comes with the status, "system" follows Windows
const darkScheme = window.matchMedia("(prefers-color-scheme: dark)");
let themeSetting = "system";
try { themeSetting = localStorage.getItem("theme") || "system"; } catch { /* system */ }

function applyTheme(setting) {
  if (setting) themeSetting = setting;
  const dark = themeSetting === "dark" || (themeSetting !== "light" && darkScheme.matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}
darkScheme.addEventListener("change", () => applyTheme());
applyTheme();

function showStatus(s) {
  if (!s) return;
  if (s.ui) { applyTheme(s.ui.theme); $("ov").classList.toggle("free", s.ui.say_hint === false); }
  setFreq("com", freq(s.com1_khz));
  text("tuned", s.tuned || (s.on_frequency === false ? "no station" : ""));
  $("next").hidden = !s.next;
  if (s.next) setFreq("next", "→ " + freq(s.next.khz));
  $("next").title = s.next ? s.next.name : "";
  text("cleared", s.cleared || "-");
  text("squawk", s.squawk || "----");
  text("qnh", (s.airport && s.airport.qnh) ? String(s.airport.qnh) : "----");
  text("runway", s.runway || "--");
  if (Date.now() - compactClicked > 2000) showCompact(Boolean(s.overlay_compact));
  $("ov").classList.toggle("warn", Date.now() / 1000 - warnedAt < WARN_FOR);
  suggestion = s.suggestion ? s.suggestion.text : "—";
  if (!hearing) text("say", suggestion);
}

async function pollStatus() {
  try {
    showStatus(await (await fetch("/api/status")).json());
  } catch { /* the app is closing */ }
  setTimeout(pollStatus, 1000);
}

function showLive(live) {
  // speaking: push-to-talk held; transcribing: let go, the words are being heard once more for ATC
  hearing = live.state !== "idle";
  const speaking = live.state === "speaking";
  $("say-row").classList.toggle("hearing", hearing);
  $("say-key").classList.toggle("tx", speaking);
  text("say-key", speaking ? "Transmitting" : hearing ? "Recognising" : "Say");
  if (!hearing) return text("say", suggestion);
  // The settled words (they no longer change, LocalAgreement in atc/audio/voice.py), the tentative rest in grey
  const words = live.text || "", settled = Math.min(live.settled || 0, words.length);
  const tent = document.createElement("span");
  tent.className = "tent";
  tent.textContent = !words ? (speaking ? "Listening …" : "…") : words.slice(settled) + (speaking ? " …" : "");
  $("say").replaceChildren(words.slice(0, settled), tent);
}

function showCompact(compact) {
  $("ov").classList.toggle("compact", compact);
  $("compact").setAttribute("aria-pressed", String(compact));
  $("compact").textContent = compact ? "+" : "–";
  $("compact").title = compact ? "Show more: the values and the last call from ATC"
    : "Show less: only the frequency and what to say";
  $("compact").setAttribute("aria-label", compact ? "Show more" : "Show less");
}

async function followLive() {
  let v = -1;
  for (;;) {
    try {
      const live = await (await fetch("/api/live?v=" + v)).json();
      v = live.v;
      showLive(live);
    } catch {
      await new Promise((ok) => setTimeout(ok, 2000));
    }
  }
}

async function followEvents() {
  const state = await (await fetch("/api/state")).json();
  const stream = new EventSource("/api/events?from=" + (state.session_from || 0));
  stream.onmessage = (message) => {
    const e = JSON.parse(message.data);
    if (e.kind === "system" && e.text.startsWith("session started")) {
      text("atc", "—");
      text("atc-key", "Last from ATC");
      warnedAt = 0;
    }
    if (e.kind === "atc") {
      const warning = WARNING.test(e.text);
      if (warning) warnedAt = e.time || Date.now() / 1000;
      text("atc", e.text);
      text("atc-key", (e.station || "ATC") + (warning ? ", warning" : ""));
      $("ov").classList.toggle("warn", warning && Date.now() / 1000 - warnedAt < WARN_FOR);
    }
  };
}

function setOverlay(change) {
  return fetch("/api/overlay", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(change) });
}

for (const id of ["close", "compact"]) {
  $(id).addEventListener("mousedown", (e) => e.stopPropagation());  // a click, not a drag of the window
}
$("close").addEventListener("click", () => setOverlay({ visible: false }));
$("compact").addEventListener("click", () => {
  const compact = !$("ov").classList.contains("compact");
  compactClicked = Date.now();
  showCompact(compact);  // at once; the window takes its new height from the app
  setOverlay({ compact });
});

pollStatus();
followLive();
followEvents();
