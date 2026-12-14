"use strict";

const $ = (id) => document.getElementById(id);
const screenEl = $("screen");
const overlay = $("overlay");
const urlInput = $("url");
const statusEl = $("status");
const token = new URLSearchParams(location.search).get("token") || "";
const HINT = statusEl.textContent;
let ws;
let stopped = false;

function send(msg) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
}

function showOverlay(text) {
  overlay.textContent = text;
  overlay.hidden = !text;
}

function connect() {
  ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(token)}`);
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.t === "frame") {
      screenEl.src = "data:image/jpeg;base64," + msg.b64;
    } else if (msg.t === "data") {
      document.dispatchEvent(new Event("data-changed"));
    } else if (msg.t === "status") {
      showOverlay(msg.message);
    } else if (msg.t === "page") {
      if (document.activeElement !== urlInput) urlInput.value = msg.url;
      document.title = (msg.title || "Пульт браузера") + " · пульт";
      statusEl.textContent = msg.title || HINT;
    } else if (msg.t === "notice") {
      statusEl.textContent = msg.message;
    } else if (msg.t === "clipboard" && msg.text) {
      navigator.clipboard.writeText(msg.text)
        .then(() => (statusEl.textContent = "Скопировано в ваш буфер обмена"))
        .catch(() => (statusEl.textContent = "Браузер не дал доступ к буферу обмена"));
    } else if (msg.t === "bye") {
      stopped = true;
      showOverlay("Скрытый браузер выключен. Вкладку можно закрыть.");
    }
  };
  ws.onclose = () => {
    if (stopped) return;
    showOverlay("Нет связи с программой. Если вы её перезапустили, откройте новую ссылку из консоли.");
    setTimeout(connect, 2000);
  };
}

// Координаты 0..1 с учётом чёрных полей вокруг картинки.
function point(e, clamp) {
  const box = screenEl.getBoundingClientRect();
  const { naturalWidth: w, naturalHeight: h } = screenEl;
  if (!w || !h) return null;
  const scale = Math.min(box.width / w, box.height / h);
  let x = (e.clientX - box.left - (box.width - w * scale) / 2) / (w * scale);
  let y = (e.clientY - box.top - (box.height - h * scale) / 2) / (h * scale);
  if (clamp) {
    x = Math.min(1, Math.max(0, x));
    y = Math.min(1, Math.max(0, y));
  }
  return x < 0 || x > 1 || y < 0 || y > 1 ? null : { x, y };
}

const BUTTONS = ["left", "middle", "right"];
let pressed = null;
let lastMove = 0;

screenEl.addEventListener("mousedown", (e) => {
  e.preventDefault();
  screenEl.focus();
  const p = point(e);
  if (!p || !BUTTONS[e.button]) return;
  pressed = e.button;
  send({ t: "down", ...p, button: BUTTONS[e.button], count: e.detail });
});

// mouseup и move на window: перетаскивание не «залипает» за краем картинки.
window.addEventListener("mouseup", (e) => {
  if (pressed !== e.button) return;
  pressed = null;
  const p = point(e, true);
  if (p) send({ t: "up", ...p, button: BUTTONS[e.button], count: e.detail });
});

window.addEventListener("mousemove", (e) => {
  if (pressed === null && e.target !== screenEl) return;
  if (performance.now() - lastMove < 30) return;
  lastMove = performance.now();
  const p = point(e, pressed !== null);
  if (p) send({ t: "move", ...p });
});

screenEl.addEventListener("contextmenu", (e) => e.preventDefault());

screenEl.addEventListener("wheel", (e) => {
  e.preventDefault();
  const p = point(e);
  const unit = e.deltaMode === 1 ? 40 : 1;
  if (p) send({ t: "wheel", ...p, dx: e.deltaX * unit, dy: e.deltaY * unit });
}, { passive: false });

screenEl.addEventListener("keydown", (e) => {
  const letter = e.code.startsWith("Key") ? e.code.slice(3).toLowerCase() : "";
  const command = (e.ctrlKey || e.metaKey) && !e.altKey;
  if (command && letter === "v") return; // сработает событие paste
  e.preventDefault();
  if (command && (letter === "c" || letter === "x")) {
    send({ t: "copy", cut: letter === "x" });
    return;
  }
  // AltGr — это обычный набор символа, а не горячая клавиша.
  const altGr = e.getModifierState("AltGraph");
  send({
    t: "key", key: e.key, code: e.code,
    ctrl: !altGr && e.ctrlKey, alt: !altGr && e.altKey, meta: e.metaKey, shift: e.shiftKey,
  });
});

document.addEventListener("paste", (e) => {
  if (document.activeElement !== screenEl) return;
  e.preventDefault();
  send({ t: "type", text: e.clipboardData.getData("text") });
});

$("address").addEventListener("submit", (e) => {
  e.preventDefault();
  let value = urlInput.value.trim();
  if (!value) return;
  if (!/^(https?:\/\/|about:)/i.test(value)) {
    const looksLikeHost = /^(localhost|[^\s\/]+\.[^\s\/]{2,})(:\d+)?(\/\S*)?$/i.test(value);
    value = looksLikeHost
      ? "https://" + value
      : "https://www.google.com/search?q=" + encodeURIComponent(value);
  }
  send({ t: "navigate", url: value });
  screenEl.focus();
});

urlInput.addEventListener("focus", () => urlInput.select());
$("back").onclick = () => send({ t: "back" });
$("forward").onclick = () => send({ t: "forward" });
$("reload").onclick = () => send({ t: "reload" });
$("full").onclick = () =>
  document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
$("off").onclick = () => {
  if (confirm("Закрыть скрытый браузер и завершить программу?")) send({ t: "shutdown" });
};

connect();
