"use strict";
/* Solo textContent: ningún nombre de archivo o cámara se interpreta como HTML. */
const $ = (id) => document.getElementById(id);
const make = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const pad = (n) => String(n).padStart(2, "0");
const clock = (s) => `${pad(Math.floor(s / 3600) % 24)}:${pad(Math.floor(s / 60) % 60)}`;
const size = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`;
const longDay = (d) => new Date(`${d}T12:00:00`).toLocaleDateString("es-MX", { weekday: "short", day: "numeric", month: "short" });

let cams = [];
let days = [];
let clips = [];
let request = 0;

async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/api/login") showLogin("La sesión terminó. Vuelve a entrar.");
  if (!response.ok) throw Object.assign(new Error(data.error || "Sin conexión con el servidor"), { status: response.status });
  return data;
}

/* ---------- Sesión ---------- */
function showLogin(message = "") {
  stopLive();
  stopClip();
  $("viewer").hidden = true;
  $("login").hidden = false;
  $("login-error").textContent = message;
}

async function start(info) {
  const state = await api("/api/state");
  $("login").hidden = true;
  $("viewer").hidden = false;
  buildLive(state.cameras);
  const chosen = $("folder").value;
  $("folder").replaceChildren(...state.folders.map((f) => make("option", { value: f.id, textContent: f.name })));
  if (state.folders.some((f) => f.id === chosen)) $("folder").value = chosen;

  const notes = [];
  if (info?.failures) notes.push(`Hubo ${info.failures} intento(s) fallido(s) antes de este acceso.`);
  if (info?.previous) notes.push(`Acceso anterior: ${new Date(info.previous * 1000).toLocaleString("es-MX")}.`);
  if (state.unreadable) notes.push(`${state.unreadable} elemento(s) de la carpeta no se pueden leer.`);
  $("notice").textContent = notes.join(" ");
  $("notice").hidden = !notes.length;
  show("live");
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  button.disabled = true;
  $("login-error").textContent = "";
  try {
    const info = await api("/api/login", { password: $("password").value, code: $("code").value });
    $("password").value = "";
    await start(info);
  } catch (error) {
    $("login-error").textContent = error.message;
  } finally {
    $("code").value = "";
    button.disabled = false;
  }
});

$("logout").addEventListener("click", async () => {
  try {
    await api("/api/logout", {});
    showLogin();
  } catch (error) {
    if (error.status !== 401) {
      $("notice").textContent = "No se pudo cerrar la sesión. Inténtalo de nuevo.";
      $("notice").hidden = false;
    }
  }
});

/* ---------- En vivo ---------- */
function buildLive(list) {
  stopLive();
  cams = list.map(({ id, name }) => {
    const video = make("video", { muted: true, playsInline: true, autoplay: true });
    video.setAttribute("aria-label", `En vivo: ${name}`);
    const status = make("span", { className: "state" });
    const full = make("button", { type: "button", textContent: "Ampliar" });
    full.addEventListener("click", () => (video.requestFullscreen || video.webkitEnterFullscreen)?.call(video));
    const card = make("article", { className: "cam" }, video,
      make("div", { className: "cam-head" }, make("span", { className: "dot" }), make("h2", { textContent: name }), status, full));
    const cam = { id, video, status, card, hls: null, timer: 0, active: false };
    video.addEventListener("playing", () => mark(cam, "on", "En vivo"));
    video.addEventListener("error", () => cam.active && retry(cam));
    return cam;
  });
  $("live").replaceChildren(...cams.map((c) => c.card));
  if (!cams.length) $("live").append(make("p", { textContent: "No hay cámaras configuradas. Ejecuta readonlycam-setup en el servidor." }));
}

function mark(cam, state, text) {
  cam.card.dataset.state = state;
  cam.status.textContent = text;
}

function release(cam) {
  clearTimeout(cam.timer);
  cam.hls?.destroy();
  cam.hls = null;
  cam.video.pause();
  cam.video.removeAttribute("src");
  cam.video.load();
}

function retry(cam) {
  release(cam);
  mark(cam, "off", "Sin señal, reintentando");
  cam.timer = setTimeout(() => cam.active && connect(cam), 5000);
}

function connect(cam) {
  const url = `/media/live/${cam.id}/index.m3u8`;
  mark(cam, "wait", "Conectando");
  if (window.Hls?.isSupported()) {
    cam.hls = new Hls({ enableWorker: false, liveSyncDurationCount: 2, maxBufferLength: 10, backBufferLength: 10 });
    cam.hls.on(Hls.Events.ERROR, (_, data) => {
      if (!data.fatal || !cam.active) return;
      if (data.response?.code === 401) showLogin("La sesión terminó. Vuelve a entrar.");
      else retry(cam);
    });
    cam.hls.loadSource(url);
    cam.hls.attachMedia(cam.video);
  } else {
    cam.video.src = url;
  }
  cam.video.play().catch(() => {});
}

function startLive() {
  for (const cam of cams) if (!cam.active) { cam.active = true; connect(cam); }
}
function stopLive() {
  for (const cam of cams) { cam.active = false; release(cam); }
}

/* ---------- Grabaciones ---------- */
async function loadDay(day = "") {
  const ticket = ++request;
  const folder = $("folder").value;
  stopClip();
  if (!folder) return drawClips("Aún no hay grabaciones en la carpeta.");
  try {
    const data = await api(`/api/recordings?folder=${folder}&day=${day}`);
    if (ticket !== request) return;
    ({ days, clips } = data);
    $("day").replaceChildren(...days.map((d) => make("option", { value: d, textContent: longDay(d) })));
    $("day").value = data.day;
    drawClips("No hay grabaciones este día.");
  } catch (error) {
    if (ticket === request && error.status !== 401) { clips = []; drawClips(error.message); }
  }
}

function drawClips(empty) {
  const at = days.indexOf($("day").value);
  $("older").disabled = at < 0 || at >= days.length - 1;
  $("newer").disabled = at <= 0;
  $("timeline").replaceChildren(...clips.map((c) => {
    const bar = make("i");
    bar.style.left = `${c.start / 864}%`;
    bar.style.width = `${Math.min(86400 - c.start, c.end - c.start) / 864}%`;
    c.bar = bar;
    return bar;
  }));
  $("list").replaceChildren(...clips.map((c) => {
    c.button = make("button", { type: "button", disabled: c.busy },
      make("span", { textContent: `${clock(c.start)} – ${clock(c.end)}` }),
      make("small", { textContent: c.busy ? "Grabando ahora" : size(c.size) }));
    c.button.addEventListener("click", () => play(c));
    return make("li", {}, c.button);
  }));
  if (!clips.length) $("list").append(make("li", { className: "empty", textContent: empty }));
}

function select(clip) {
  for (const c of clips) {
    c.button.setAttribute("aria-current", String(c === clip));
    c.bar.classList.toggle("now", c === clip);
  }
}

function play(clip) {
  select(clip);
  $("player-text").textContent = "";
  $("player").src = `/media/clip/${clip.id}`;
  $("player").play().catch(() => {});
  $("stage").scrollIntoView({ block: "nearest" });
}

function stopClip() {
  $("player").pause();
  $("player").removeAttribute("src");
  $("player").load();
  $("player-text").textContent = "Elige una grabación";
}

$("player").addEventListener("error", async () => {
  if (!$("player").hasAttribute("src")) return;
  $("player-text").textContent = "Este celular no pudo reproducir el archivo. Revisa el formato en la guía.";
  api("/api/state").catch(() => {}); // si la sesión venció, lleva al acceso
});
$("player").addEventListener("ended", () => {
  const next = clips[clips.findIndex((c) => c.button.getAttribute("aria-current") === "true") + 1];
  if (next && !next.busy) play(next);
});
$("timeline").addEventListener("click", (event) => {
  const box = $("timeline").getBoundingClientRect();
  const second = ((event.clientX - box.left) / box.width) * 86400;
  const near = clips.filter((c) => !c.busy)
    .map((c) => [Math.max(c.start - second, second - c.end, 0), c]).sort((a, b) => a[0] - b[0])[0];
  if (near && near[0] < 1800) play(near[1]);
});
$("folder").addEventListener("change", () => loadDay());
$("day").addEventListener("change", () => loadDay($("day").value));
$("older").addEventListener("click", () => loadDay(days[days.indexOf($("day").value) + 1]));
$("newer").addEventListener("click", () => loadDay(days[days.indexOf($("day").value) - 1]));

/* ---------- Secciones ---------- */
function show(name) {
  for (const id of ["live", "clips"]) {
    $(id).hidden = id !== name;
    $(`tab-${id}`).setAttribute("aria-pressed", String(id === name));
  }
  if (name === "live") { stopClip(); startLive(); } else { stopLive(); loadDay(); }
}
$("tab-live").addEventListener("click", () => show("live"));
$("tab-clips").addEventListener("click", () => show("clips"));

/* Al bloquear el celular o cambiar de app se corta el video en vivo. */
document.addEventListener("visibilitychange", () => {
  if ($("viewer").hidden || $("live").hidden) return;
  document.hidden ? stopLive() : startLive();
});

start().catch((error) => showLogin(error.status === 401 ? "" : error.message));
