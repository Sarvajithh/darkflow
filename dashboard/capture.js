// The capture page: the dashboard's 3D twin with nothing but the story on screen, for recording.
// It reuses city3d.js (only stepping the camera back a little), so the city, riders and truck are
// exactly what the dashboard shows.

import { Twin, plan, fmt } from "./city3d.js";

const $ = id => document.getElementById(id);
const get = p => fetch(p).then(r => (r.ok ? r.json() : null)).catch(() => null);
const inr = x => "₹" + Math.round(x).toLocaleString("en-IN");
const hm = s => { const [h, m] = s.split(":").map(Number); return h * 60 + m; };
const FOG_COLOR = { none: "#eef1f6", shallow: "#DCD8F8", moderate: "#AFA9EC", dense: "#6a4ce2", very_dense: "#3C3489" };

const q = new URLSearchParams(location.search);
const FROM = hm(q.get("from") || "03:00");
const TO = hm(q.get("to") || "12:00");
const SPEED = +(q.get("speed") || 18);  // clock minutes per real second: 03:00 to 12:00 takes 30 s

const picks = await get("data/replays/index.json");
if (!picks?.length) throw new Error("No replays in data/replays/: publish a backtest or copy the data first");
const pick = q.has("pick") ? picks[+q.get("pick")] : picks.find(p => p.label.startsWith("Fog morning")) || picks[0];
const day = await get(`data/${pick.file}`);

// Same seed as the dashboard, so it is the same drawn city.
const seed = [...(pick.store_id + pick.date)].reduce((a, ch) => a * 31 + ch.charCodeAt(0) | 0, 7);
const twins = { without: new Twin($("stage-without")), with: new Twin($("stage-with")) };
twins.without.load(plan(day, "without", seed));
twins.with.load(plan(day, "with", seed));
// Step the camera back a little so the hub, where the truck starts, is in frame.
twins.without.zoom = twins.with.zoom = +(q.get("zoom") || 1.18);

const date = new Date(day.date + "T00:00:00").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
$("where").innerHTML = `<b>${day.city}, one dark store</b>${pick.store_id} · ${date} · real airport fog`;
$("strip").innerHTML = day.fog.map(b => `<div style="background:${FOG_COLOR[b] || FOG_COLOR.none}"></div>`).join("") +
  '<span class="now" id="now"></span><span class="hrs"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></span>';
$("end-saved").textContent = inr(day.savings.total);
$("end-row").innerHTML =
  `<div><b>${inr(day.without.cash_lost)}</b>lost without</div>` +
  `<div><b>${inr(day.with.cash_lost)}</b>lost with Darkflow</div>` +
  `<div><b>${Math.round(day.orders_kept.total)}</b>orders kept</div>`;

function label(side, s) {
  if (!s) return;
  const t = s.truck, stale = t.drop > 0, el = $(`truck-${side}`);
  el.textContent = T < s.dep ? `${t.option} truck leaves the hub at ${t.depart}` :
    T < s.arr ? `${t.option} truck on the road${day.fog[Math.min(23, Math.floor(T / 60))] === "none" ? "" : ", in fog"}…` :
    `truck in at ${t.arrive} · ${stale ? `stale stock, fresh sales −${Math.round(t.drop * 100)}%` : "fresh stock"}`;
  el.style.color = T >= s.arr ? (stale ? "var(--red)" : "#00977a") : "";
  $(`stat-${side}`).textContent = `orders ${Math.round(s.orders)} · late ${Math.round(s.late)} · out of stock ${Math.round(s.oos)}`;
}

let T = FROM, playing = false, angle = 0.7, last = null;

// Draws the city at clock time T. Everything on screen follows from T and the camera angle.
function show() {
  $("clock").textContent = fmt(T);
  const band = day.fog[Math.min(23, Math.floor(T / 60))];
  $("fog").textContent = band === "none" ? "clear" : `${band.replace("_", " ")} fog`;
  $("now").style.left = `calc(${(T / 1440) * 100}% - 1px)`;
  label("without", twins.without.draw(T, angle));
  label("with", twins.with.draw(T, angle));
}

if (q.has("render")) {
  // Frame-by-frame rendering for a video file (scripts/render_replay.py): the script sets the
  // clock and the end card's opacity for each frame, so no frame depends on how fast the
  // machine is. The camera turns with the clock exactly as it does when playing live.
  $("hint").remove();
  const end = $("end"); end.style.transition = "none";
  window.renderFrame = (t, endOpacity = 0) => {
    T = Math.max(FROM, Math.min(TO, t));
    angle = 0.7 + ((T - FROM) / SPEED) * 0.04;
    end.style.opacity = endOpacity;
    show();
    return { clock: fmt(T) };
  };
  window.renderInfo = { from: FROM, to: TO, speed: SPEED };
  window.renderReady = true;
} else {
  function frame(now) {
    // Up to half a second per frame, so the clock keeps real time even when frames are slow.
    const dt = Math.min(0.5, (now - (last ?? now)) / 1000); last = now;
    if (playing) {
      T = Math.min(TO, T + dt * SPEED);
      angle += dt * 0.04;  // slow turn only while playing, so a paused frame stays still
      if (T >= TO) { playing = false; $("end").classList.add("on"); }
    }
    show();
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  addEventListener("keydown", e => {
    if (e.code === "Space") {
      e.preventDefault();
      if (T >= TO) { T = FROM; $("end").classList.remove("on"); }
      playing = !playing;
    } else if (e.key === "r" || e.key === "R") {
      T = FROM; playing = false; angle = 0.7; $("end").classList.remove("on");
    }
  });
  setTimeout(() => { $("hint").style.opacity = 0; }, 4000);
}
addEventListener("resize", () => { twins.without.resize(); twins.with.resize(); });
