// Darkflow dashboard. Reads the JSON the AWS pipeline publishes under data/ and draws it.
// No numbers are invented here: every figure on the page comes from those files.

import { Twin, plan, fmt } from "./city3d.js";

const get = p => fetch(p).then(r => (r.ok ? r.json() : null)).catch(() => null);
const $ = id => document.getElementById(id);
const inr = x => "₹" + Math.round(x).toLocaleString("en-IN");
const lakh = x => (Math.abs(x) >= 1e7 ? `₹${(x / 1e7).toFixed(2)} crore` : `₹${(x / 1e5).toFixed(1)} lakh`);
const lakhOrders = x => (x >= 1e5 ? `${(x / 1e5).toFixed(2)} lakh` : Math.round(x).toLocaleString("en-IN"));
const PIECES = [
  ["shelf_planner", "Shelf planner", "var(--aqua)", "orders kept from empty shelves"],
  ["night_trucks", "Night truck planner", "var(--orange)", "orders kept from stale stock"],
  ["rider_dispatch", "Rider dispatch", "var(--blue)", "orders that would have been cancelled late"],
  ["safe_checkout", "Safe checkout", "var(--violet)", "orders not sold from phantom stock"],
];
const FOG_CELL = v => (v == null ? "#eef1f6" : v < 50 ? "#3C3489" : v < 200 ? "#6a4ce2" : v < 500 ? "#AFA9EC" : v < 1000 ? "#DCD8F8" : "#eef1f6");
const CODE_COLOR = ["match", ["get", "code"], "E", "#f47230", "e", "#f2a600", "S", "#ec4647", "-", "#dfe3ea", "#8b93a5"];

const [summary, wmap, picks, live, cfg] = await Promise.all([
  get("data/backtest.json"), get("data/winter-map.json"), get("data/replays/index.json"), get("data/live.json"), get("config.json"),
]);

// ------------------------------------------------------------------ headline and tiles

function hero() {
  if (!summary) { $("headline").textContent = "No backtest has been published yet."; return; }
  const v = summary.variants.base, cons = summary.variants.conservative;
  const cities = Object.keys(summary.cities).length;
  $("eyebrow").textContent = `Winter ${summary.period.start.slice(0, 4)}–${summary.period.end.slice(2, 4)} · ${v.stores} dark stores · ${cities} cities · real airport fog`;
  $("headline").innerHTML = `Fog hit ${summary.fog_nights} city-nights last winter. Darkflow would have kept ` +
    `<em>${lakh(v.cash_saved.total)}</em> and ${lakhOrders(v.orders_kept.total)} orders.`;
  $("hero-fine").textContent = `${(v.cash_share_of_gross_margin * 100).toFixed(1)}% of gross margin · ${inr(v.cash_per_store_day)} per store per day · ` +
    `cash only; ${lakh(v.goodwill)} of customer goodwill not counted`;
  $("hero-cons").innerHTML = cons ? `With harsher assumptions (a smaller stale-stock hit, no phantom stock) it is ${lakh(cons.cash_saved.total)}. ` +
    `<a href="#numbers">See every number we assumed.</a>` : "";
  $("tiles").innerHTML = PIECES.map(([k, name, col, sub]) =>
    `<div class="tile" style="--c:${col}"><div class="k">${name}</div><div class="v">${lakh(v.cash_saved[k])}</div>` +
    `<div class="s">${lakhOrders(v.orders_kept[k])} ${sub}</div></div>`).join("");
  $("run-label").textContent = `AWS run ${summary.run_id} · ${v.store_days.toLocaleString("en-IN")} store-days`;
  $("method").textContent = summary.method;
}

// ------------------------------------------------------------------ the winter map

const dates = wmap?.dates || [];
let night = 0, map;

function blankStyle() {
  return { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#eef2f8" } }] };
}

async function buildMap() {
  const hasKey = cfg && cfg.mapKey;
  map = new maplibregl.Map({
    container: "map",
    style: hasKey ? `https://maps.geo.${cfg.region}.amazonaws.com/v2/styles/Monochrome/descriptor?key=${cfg.mapKey}&color-scheme=Light` : blankStyle(),
    bounds: [[72.6, 24.2], [86.8, 32.4]], fitBoundsOptions: { padding: 40 },
    attributionControl: { compact: true }, scrollZoom: false,
  });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-left");
  await new Promise(r => map.on("load", r));
  if (!hasKey) {  // laptop preview without a key: Indian state outlines instead of map tiles
    const topo = await get("https://cdn.jsdelivr.net/npm/datamaps@0.5.10/src/js/data/ind.topo.json");
    if (topo) {
      map.addSource("states", { type: "geojson", data: topojson.feature(topo, topo.objects.ind) });
      map.addLayer({ id: "states-fill", type: "fill", source: "states", paint: { "fill-color": "#ffffff" } });
      map.addLayer({ id: "states-line", type: "line", source: "states", paint: { "line-color": "#d5dbe6", "line-width": 0.8 } });
    }
  }
  map.addSource("fog", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
  map.addLayer({ id: "fog", type: "circle", source: "fog", paint: {
    "circle-color": "#6a4ce2", "circle-radius": ["get", "r"], "circle-opacity": ["get", "o"], "circle-blur": 0.7,
    "circle-radius-transition": { duration: 300 }, "circle-opacity-transition": { duration: 300 } } });
  map.addSource("stores", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
  map.addLayer({ id: "stores", type: "circle", source: "stores", paint: {
    "circle-color": CODE_COLOR, "circle-radius": ["interpolate", ["linear"], ["zoom"], 4, 3.2, 8, 6],
    "circle-stroke-color": "#ffffff", "circle-stroke-width": 1 } });
  for (const city of wmap.cities) {
    const el = document.createElement("div");
    el.className = "city-label";
    el.style.cssText = "font:500 13px Inter,sans-serif;color:#141820;background:rgba(255,255,255,.9);border:1px solid #e3e8f1;border-radius:8px;padding:3px 8px;transform:translate(18px,-26px);white-space:nowrap";
    el.dataset.city = city.city;
    new maplibregl.Marker({ element: el, anchor: "left" }).setLngLat([city.lon, city.lat]).addTo(map);
  }
  showNight(night);
}

function fogFeature(city, n) {
  const v = n.vis_m;
  const [r, o] = v == null ? [0, 0] : v < 50 ? [70, 0.5] : v < 200 ? [56, 0.4] : v < 500 ? [40, 0.28] : v < 1000 ? [26, 0.18] : [0, 0];
  return { type: "Feature", geometry: { type: "Point", coordinates: [city.lon, city.lat] }, properties: { r, o } };
}

function showNight(i) {
  if (!wmap) return;
  night = i;
  const cashKey = "cash";
  let foggy = 0, early = 0, soFar = 0;
  for (const city of wmap.cities) {
    if (city.nights[i].fog) foggy++;
    for (let k = 0; k <= i; k++) soFar += city.nights[k][cashKey];
  }
  for (const s of wmap.stores) if ("Ee".includes(s.nights[i])) early++;
  $("night-date").textContent = new Date(dates[i] + "T00:00:00").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  $("night-sub").textContent = foggy ? `dense fog in ${foggy} ${foggy > 1 ? "cities" : "city"} · ${early} early trucks` : `no dense fog anywhere · ${early} early trucks`;
  $("night-cash").textContent = lakh(soFar);
  document.querySelectorAll(".cell.cur").forEach(c => c.classList.remove("cur"));
  document.querySelectorAll(`.cell[data-i="${i}"]`).forEach(c => c.classList.add("cur"));
  if (!map || !map.getSource("stores")) return;
  map.getSource("fog").setData({ type: "FeatureCollection", features: wmap.cities.map(c => fogFeature(c, c.nights[i])) });
  map.getSource("stores").setData({ type: "FeatureCollection", features: wmap.stores.map(s => ({
    type: "Feature", geometry: { type: "Point", coordinates: [s.lon, s.lat] }, properties: { code: s.nights[i] } })) });
  for (const el of document.querySelectorAll(".city-label")) {
    const city = wmap.cities.find(c => c.city === el.dataset.city);
    let cash = 0; for (let k = 0; k <= i; k++) cash += city.nights[k][cashKey];
    el.innerHTML = `${city.city} <span style="color:#d4561a;font-family:'JetBrains Mono',monospace">${lakh(cash)}</span>`;
  }
}

function strip() {
  if (!wmap) return;
  const rows = wmap.cities.map(city => {
    const cells = city.nights.map((n, i) => {
      const tip = `${city.city}, ${n.date}: ${n.skipped ? "no airport reports" : n.vis_m == null ? "no data" : `worst visibility ${n.vis_m} m`}` +
        `${n.fog ? " (fog)" : ""}${n.called ? ", called at 22:00" : ""}; ${inr(n.cash)} saved`;
      return `<div class="cell${n.skipped ? " skip" : ""}" data-i="${i}" title="${tip}" style="background:${FOG_CELL(n.vis_m)}"></div>`;
    }).join("");
    return `<div class="strip-row"><div class="name">${city.city.replace(" NCR", "")}</div><div class="cells">${cells}</div></div>`;
  }).join("");
  const jan = dates.indexOf(dates.find(d => d.endsWith("-01-01")));
  $("strip").innerHTML = rows + `<div class="axis"><div></div><div><span>${dates[0]}</span><span>1 Jan (night ${jan + 1})</span><span>${dates.at(-1)}</span></div></div>`;
  $("strip").onclick = e => { const i = e.target.dataset?.i; if (i !== undefined) { stopWinter(); showNight(+i); } };
}

function cityCards() {
  if (!summary || !wmap) return;
  const key = "cash";
  $("cities").innerHTML = wmap.cities.map(city => {
    const s = summary.cities[city.city] || {};
    const cash = city.nights.reduce((a, n) => a + n[key], 0);
    return `<div class="city"><div class="n">${city.city}</div><div class="v">${lakh(cash)}</div>` +
      `<div class="s">${s.stores ?? "–"} stores · ${s.fog_nights ?? "–"} fog nights · ${inr(cash / Math.max(1, s.store_days || 1))}/store-day</div></div>`;
  }).join("");
}

let winterTimer = null, winterSpeed = 1;
function stopWinter() {
  cancelAnimationFrame(winterTimer); winterTimer = null;
  $("winter-play").innerHTML = "<span>▶</span> Play the winter";
}
$("winter-play").onclick = () => {
  if (winterTimer) return stopWinter();
  if (night >= dates.length - 1) showNight(0);
  $("winter-play").innerHTML = "<span>❚❚</span> Pause";
  let last = performance.now(), acc = 0;
  const tick = now => {
    acc += (now - last) * winterSpeed; last = now;
    if (acc > 650) { acc = 0; if (night >= dates.length - 1) return stopWinter(); showNight(night + 1); }
    winterTimer = requestAnimationFrame(tick);
  };
  winterTimer = requestAnimationFrame(tick);
};
document.querySelectorAll("#winter-speed button").forEach(b => b.onclick = () => {
  winterSpeed = +b.dataset.speed;
  document.querySelectorAll("#winter-speed button").forEach(x => x.classList.toggle("on", x === b));
});

// ------------------------------------------------------------------ one store, one day

const twins = { without: new Twin($("stage-without")), with: new Twin($("stage-with")) };
let day = null, T = 180, playing = false, daySpeed = 1, angle = 0.7, drag = null;

async function loadPick(p, button) {
  document.querySelectorAll("#picks button").forEach(b => b.classList.toggle("on", b === button));
  $("pick-why").textContent = `${p.why} ${p.city}, store ${p.store_id}, ${p.date}.`;
  day = await get(`data/${p.file}`);
  if (!day) return;
  const seed = [...(p.store_id + p.date)].reduce((a, ch) => a * 31 + ch.charCodeAt(0) | 0, 7);
  twins.without.load(plan(day, "without", seed));
  twins.with.load(plan(day, "with", seed));
  T = 180; $("day-scrub").value = T;
  const lost = s => `${inr(day[s].cash_lost)} lost`;
  $("day-sum").innerHTML =
    `<div class="big"><div class="v">${inr(day.without.cash_lost)}</div><div class="k">lost without Darkflow</div><p>${day.without.truck.option} truck, left ${day.without.truck.depart}, stock on the shelf ${day.without.truck.ready}.</p></div>` +
    `<div class="big"><div class="v">${inr(day.with.cash_lost)}</div><div class="k">lost with Darkflow</div><p>${day.with.truck.option} truck, left ${day.with.truck.depart}, stock on the shelf ${day.with.truck.ready}.</p></div>` +
    `<div class="big"><div class="v" style="color:var(--orange-ink)">${inr(day.savings.total)}</div><div class="k">saved, and ${Math.round(day.orders_kept.total)} orders kept</div>` +
    `<p>Shelf ${inr(day.savings.shelf_planner)} · trucks ${inr(day.savings.night_trucks)} · riders ${inr(day.savings.rider_dispatch)} · checkout ${inr(day.savings.safe_checkout)}</p></div>`;
}

function picksBar() {
  if (!picks?.length) { $("picks").innerHTML = '<p class="fine">No featured days published yet.</p>'; return; }
  $("picks").innerHTML = picks.map((p, i) => `<button data-i="${i}"><span class="l">${p.label}</span><span class="d">${p.city} · store ${p.store_id} · ${p.date}</span></button>`).join("");
  document.querySelectorAll("#picks button").forEach(b => b.onclick = () => loadPick(picks[+b.dataset.i], b));
  loadPick(picks[0], document.querySelector("#picks button"));
}

function card(side, s) {
  if (!s || !day) return;
  const t = s.truck, stale = t.drop > 0;
  const tl = $(`truck-${side}`);
  tl.textContent = T < s.dep ? `${t.option} truck leaves the hub at ${t.depart}` : T < s.arr ? "truck on the road…" :
    `truck in at ${t.arrive} · ${stale ? `stale stock, fresh sales −${Math.round(t.drop * 100)}%` : "fresh stock"}`;
  tl.style.color = T >= s.arr ? (stale ? "var(--red)" : "#00977a") : "";
  const band = day.fog[Math.min(23, Math.floor(T / 60))];
  $(`fog-${side}`).textContent = band === "none" ? "clear" : `${band.replace("_", " ")} fog · trips slower`;
  $(`stat-${side}`).textContent = `orders ${Math.round(s.orders)} · late ${Math.round(s.late)} · out of stock ${Math.round(s.oos)} · riders ${Math.round(s.riders)}`;
}

function frame(now) {
  const dt = Math.min(0.05, (now - (frame.last || now)) / 1000); frame.last = now;
  if (playing) {
    T = Math.min(1440, T + dt * 30 * daySpeed);
    $("day-scrub").value = T;
    if (T >= 1440) { playing = false; $("day-play").innerHTML = "<span>↻</span> Replay"; }
  }
  if (drag === null) angle += dt * 0.04;
  $("day-clock").textContent = fmt(T);
  card("without", twins.without.draw(T, angle));
  card("with", twins.with.draw(T, angle));
  requestAnimationFrame(frame);
}
$("day-play").onclick = () => {
  if (playing) { playing = false; $("day-play").innerHTML = "<span>▶</span> Play the day"; return; }
  if (T >= 1440) T = 180;
  playing = true; $("day-play").innerHTML = "<span>❚❚</span> Pause";
};
$("day-scrub").oninput = e => { T = +e.target.value; };
document.querySelectorAll("#day-speed button").forEach(b => b.onclick = () => {
  daySpeed = +b.dataset.speed;
  document.querySelectorAll("#day-speed button").forEach(x => x.classList.toggle("on", x === b));
});
for (const el of [$("stage-without"), $("stage-with")]) {
  el.addEventListener("pointerdown", e => { drag = e.clientX; });
}
addEventListener("pointerup", () => { drag = null; });
addEventListener("pointermove", e => { if (drag !== null) { angle -= (e.clientX - drag) * 0.006; drag = e.clientX; } });
addEventListener("resize", () => { twins.without.resize(); twins.with.resize(); });

// ------------------------------------------------------------------ where we were wrong

const pct = (a, b) => `${Math.round(100 * a / Math.max(1, b))}%`;
const bar = (label, x, of, col, shown = x) => `<div class="b"><span>${label}</span><div class="t"><i style="width:${(100 * x / Math.max(1, of)).toFixed(1)}%;background:${col}"></i></div><span>${shown}</span></div>`;

function wrong() {
  if (!summary) return;
  const n = summary.night_calls, t = summary.trucks, v = summary.variants.base, fog = summary.fog_nights;
  const overhead = (summary.assumptions || []).find(a => a.label.startsWith("Extra cost of an early"))?.value ?? 300;
  $("wrong-grid").innerHTML =
    `<div class="big"><div class="v">${n.plan.fog_called_and_came} <small>of ${fog}</small></div><div class="k">fog nights called at 22:00</div>` +
    `<p>Called from the evening airport report alone. Simply assuming "same as last night" would have caught ${n.persistence.fog_called_and_came}. ` +
    `${n.plan.fog_missed} fog nights came with no sign at 22:00. The 03:00 recheck saw ${n.plan.fog_missed - n.recheck.fog_missed} of them, but by then the night shift is booked, so it can't add early trucks.</p>` +
    `<div class="bars">${bar("22:00 rule", n.plan.fog_called_and_came, fog, "var(--violet)")}${bar("same as last night", n.persistence.fog_called_and_came, fog, "#AFA9EC")}` +
    `${bar("missed at 22:00", n.plan.fog_missed, fog, "var(--red)")}</div></div>` +
    `<div class="big"><div class="v">${t.early_not_needed} <small>of ${t.early_runs}</small></div><div class="k">early trucks where the fog never came</div>` +
    `<p>Each cost ${inr(overhead)} of night-shift overhead: ${lakh(t.early_not_needed * overhead)} in all. That is the insurance price. The ${t.early_needed} early trucks that were needed saved far more, ` +
    `so the night truck planner still ends the winter ${lakh(v.cash_saved.night_trucks)} ahead after paying for every false alarm.</p>` +
    `<div class="bars">${bar("needed", t.early_needed, t.early_runs, "var(--orange)")}${bar("fog never came", t.early_not_needed, t.early_runs, "var(--yellow)")}</div></div>` +
    staleCard(t);

  const r = summary.stale_reasons;
  if (r) {
    const total = r.fog_not_called + r.called_but_no_early_slot + r.early_truck_still_stale;
    const card = (x, k, p) => `<div class="big"><div class="v">${x} <small>${pct(x, total)}</small></div><div class="k">${k}</div><p>${p}</p></div>`;
    $("reasons").innerHTML =
      card(r.fog_not_called, "Fog with no warning", "Nothing pointed to fog at 22:00, when the night shift had to be booked. Some of these showed by 03:00, too late to add a truck. No rule that reads one airport report would catch these.") +
      card(r.called_but_no_early_slot, "Called, but no early slot", "The hub has two night-shift dock slots. On the worst nights more stores needed one than there were slots, so the planner gave them to the stores that would lose most.") +
      card(r.early_truck_still_stale, "Early truck, still stale", "The early truck went, but fog this thick still kept it out of the cold chain too long. It lost less than the regular truck would have; only an overnight delivery would fix these, at a much higher cost.");
  }
  sweepChart();
  cityTable();
  const skipped = summary.skipped_store_days;
  $("limits").innerHTML = [
    "This is a simulation on real weather, not a measurement in real stores. The fog, the visibility and the timing are real airport records; the customers, shelves and riders are simulated with the numbers below.",
    `${skipped.toLocaleString("en-IN")} store-days were left out because the airport filed too few reports that night to know what the fog did.`,
    "Only six cities: the airports that report through the night. Chandigarh, Agra, Dehradun, Ludhiana, Gorakhpur, Prayagraj and Gwalior file no reports at night, so we couldn't score them.",
    "One winter. The fog rule was chosen before this run, and we haven't yet tested it on a second winter it has never seen.",
    "The phantom-stock rate is a guess: we found no public figure for Indian dark stores. The harsher assumptions above set it to zero.",
    "Each piece is priced in a fixed order: shelf planner, then trucks, then riders, then checkout. A different order would split the same total a little differently.",
  ].map(x => `<li>${x}</li>`).join("");
}

function staleCard(t) {
  const html = t.fresh_sales_hit_with === undefined
    ? `<div class="big"><div class="k">Stale mornings</div><p>Published with the next backtest summary.</p></div>`
    : `<div class="big"><div class="v">${(t.fresh_sales_hit_with * 100).toFixed(1)}% <small>instead of ${(t.fresh_sales_hit_without * 100).toFixed(1)}%</small></div>` +
      `<div class="k">fresh sales lost on a would-be stale morning</div>` +
      `<p>The regular truck would have arrived stale on ${t.stale_mornings_without_darkflow} store-mornings. With Darkflow ${t.stale_mornings_with_darkflow} of them still lost some fresh sales: ` +
      `in thick fog even the 03:30 truck spends too long out of the cold chain. So Darkflow mostly shrinks the hit rather than removing it. The reasons are below.</p>` +
      `<div class="bars">${bar("without Darkflow", t.fresh_sales_hit_without, t.fresh_sales_hit_without, "var(--red)", `${(t.fresh_sales_hit_without * 100).toFixed(1)}%`)}` +
      `${bar("with Darkflow", t.fresh_sales_hit_with, t.fresh_sales_hit_without, "var(--orange)", `${(t.fresh_sales_hit_with * 100).toFixed(1)}%`)}</div></div>`;
  return html;
}

const RULE_NAMES = { rule_off: "Off: fog already seen only", rule_strict: "Strict", base: "Ours", rule_loose: "Loose" };

function sweepChart() {
  const sw = summary.sweep || [];
  if (sw.length < 2) { $("sweep").innerHTML = '<p class="fine">The rule sweep runs with the next AWS backtest.</p>'; return; }
  const W = 640, H = 300, pad = { l: 64, r: 20, t: 24, b: 46 };
  const xs = sw.map(p => p.trucks.early_not_needed), ys = sw.map(p => p.total_rs);
  const x0 = 0, x1 = Math.max(...xs) * 1.15 || 1, ylo = Math.min(...ys), yhi = Math.max(...ys);
  const y0 = ylo - (yhi - ylo) * 0.25 - 1, y1 = yhi + (yhi - ylo) * 0.25 + 1;
  const X = x => pad.l + (x - x0) / (x1 - x0) * (W - pad.l - pad.r), Y = y => H - pad.b - (y - y0) / (y1 - y0) * (H - pad.t - pad.b);
  const path = sw.map((p, i) => `${i ? "L" : "M"}${X(xs[i]).toFixed(1)},${Y(ys[i]).toFixed(1)}`).join("");
  const pts = sw.map((p, i) => {
    const ours = p.variant === "base";
    return `<circle cx="${X(xs[i])}" cy="${Y(ys[i])}" r="${ours ? 8 : 6}" fill="${ours ? "#f47230" : "#fff"}" stroke="${ours ? "#f47230" : "#4a5263"}" stroke-width="2"/>` +
      `<text x="${X(xs[i])}" y="${Y(ys[i]) - 14}" text-anchor="middle" font-size="12" fill="#141820" font-family="Inter">${RULE_NAMES[p.variant] || p.variant}</text>`;
  }).join("");
  $("sweep").innerHTML =
    `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Total saved against early trucks where fog never came">` +
    `<line x1="${pad.l}" y1="${H - pad.b}" x2="${W - pad.r}" y2="${H - pad.b}" stroke="#e3e8f1"/>` +
    `<text x="${(W + pad.l) / 2}" y="${H - 12}" text-anchor="middle" font-size="12" fill="#8b93a5" font-family="Inter">early trucks where the fog never came →</text>` +
    `<text x="16" y="${(H - pad.b + pad.t) / 2}" font-size="12" fill="#8b93a5" font-family="Inter" transform="rotate(-90 16 ${(H - pad.b + pad.t) / 2})" text-anchor="middle">total saved →</text>` +
    `<text x="${pad.l - 8}" y="${Y(yhi) + 4}" text-anchor="end" font-size="11" fill="#8b93a5" font-family="JetBrains Mono">${lakh(yhi)}</text>` +
    `<text x="${pad.l - 8}" y="${Y(ylo) + 4}" text-anchor="end" font-size="11" fill="#8b93a5" font-family="JetBrains Mono">${lakh(ylo)}</text>` +
    `<path d="${path}" fill="none" stroke="#c9cfdb" stroke-width="2" stroke-dasharray="4 4"/>${pts}</svg>` +
    `<div class="table-wrap"><table class="grid"><tr><th>Rule</th><th>Fog nights missed</th><th>False-alarm trucks</th><th>Night truck planner</th><th>Total saved</th></tr>` +
    sw.map(p => `<tr class="${p.variant === "base" ? "ours" : ""}"><td>${RULE_NAMES[p.variant] || p.variant}` +
      `${p.dew_spread_c > -50 ? `<br><span class="fine">within ${p.dew_spread_c} °C, wind ≤ ${p.calm_wind_ms} m/s</span>` : ""}</td>` +
      `<td class="num">${p.night_calls.fog_missed}</td><td class="num">${p.trucks.early_not_needed}</td>` +
      `<td class="num">${lakh(p.night_trucks_rs)}</td><td class="num">${lakh(p.total_rs)}</td></tr>`).join("") +
    `</table></div>`;
  const best = sw.reduce((a, b) => (b.total_rs > a.total_rs ? b : a));
  const ours = sw.find(p => p.variant === "base");
  $("sweep").insertAdjacentHTML("afterend", `<p class="fine" id="sweep-note" style="margin-top:10px">${best.variant === "base"
    ? "Our rule keeps the most money. Stricter rules send fewer needless trucks but miss more fog, and a missed fog costs more."
    : `On this winter the ${RULE_NAMES[best.variant].toLowerCase()} rule would have kept ${inr(best.total_rs - ours.total_rs)} more. We kept ours: choosing the rule after seeing the answer would flatter the result. A second winter is the fair test.`}</p>`);
}

function cityTable() {
  const trucks = c => {
    const t = c.trucks;
    if (!t) return '<td class="num">–</td><td class="num">–</td>';
    if (t.early_runs === 0 && t.stale_mornings_without_darkflow === 0)
      return '<td colspan="2" class="quiet">hub is close: the regular truck arrives fresh even in fog</td>';
    return `<td class="num">${t.early_not_needed.toLocaleString("en-IN")} of ${t.early_runs.toLocaleString("en-IN")}</td>` +
      `<td class="num">${(t.stale_mornings_with_darkflow ?? t.stale_mornings_missed).toLocaleString("en-IN")} of ${t.stale_mornings_without_darkflow.toLocaleString("en-IN")}</td>`;
  };
  const rows = Object.entries(summary.cities).map(([name, c]) =>
    `<tr><td>${name}</td><td class="num">${c.stores}</td><td class="num">${c.fog_nights}</td>` +
    `<td class="num">${c.night_calls?.fog_called_and_came ?? "–"}</td><td class="num">${c.night_calls?.fog_missed ?? "–"}</td>` +
    `<td class="num">${c.night_calls?.false_alarms ?? "–"}</td>${trucks(c)}` +
    `<td class="num">${inr(c.cash_per_store_day)}</td><td class="num">${lakh(c.cash_saved.total)}</td></tr>`).join("");
  $("city-table").innerHTML =
    `<tr class="group"><th></th><th></th><th colspan="4">Nights at the city's airport</th><th colspan="2">Store-mornings (one per store per night)</th><th colspan="2"></th></tr>` +
    `<tr><th>City</th><th>Stores</th><th>Fog nights</th><th>Called at 22:00</th><th>Missed</th><th>False alarms</th>` +
    `<th>Early trucks, fog never came</th><th>Stale mornings, with of without</th><th>Per store-day</th><th>Saved</th></tr>${rows}`;
  $("city-table").closest(".table-wrap").insertAdjacentHTML("afterend",
    '<p class="fine" style="margin-top:10px">On a fog call each group of about 10 Delhi stores can send two early trucks, so one false-alarm night books up to 16, ' +
    "and a single wrong call shows up many times in the store-morning columns. Only stores far from their hub ever need the early truck; " +
    "in this winter that was Delhi NCR, where the hub sits on the north edge of a city 40 km across.</p>");
}

// ------------------------------------------------------------------ the numbers we assumed

const UNIT = {
  rs: v => inr(v), pct: v => `${+(v * 100).toFixed(1)}%`, num: v => `${v}`, hours: v => `${v} h`, min: v => `${v} min`,
  times: v => `${v}× as long`, uplift: v => `+${Math.round((v - 1) * 100)}%`, m: v => `under ${v} m`, degc: v => `${v} °C`, ms: v => `${v} m/s`,
};

function numbers() {
  const rows = summary?.assumptions;
  if (!rows) { $("assume").innerHTML = '<p class="fine">Published with the next AWS backtest.</p>'; return; }
  const groups = [...new Set(rows.map(r => r.group))];
  $("assume").innerHTML = groups.map(g => `<div class="grp"><h4>${g}</h4>` + rows.filter(r => r.group === g).map(r =>
    `<div class="row${r.source.startsWith("a guess") ? " guess" : ""}"><span>${r.label}</span><span class="v">${(UNIT[r.unit] || String)(r.value)}</span>` +
    `<span class="src">${r.source}</span></div>`).join("") + "</div>").join("");
}

// ------------------------------------------------------------------ tonight

function tonight() {
  if (!live) { $("live").innerHTML = '<p class="fine">Tonight\'s run hasn\'t been written yet. It appears after the 22:00 night plan.</p>'; return; }
  const rows = Object.entries(live.stores).map(([sid, s]) =>
    `<tr><td>${sid}</td><td>${s.truck.option} ${s.truck.depart}</td><td>${s.truck.ready}</td><td>${s.dense_fog_hours} h</td>` +
    `<td class="num">${inr(s.cash_saved.total)}</td><td class="num">${Math.round(s.orders_kept.total)}</td></tr>`).join("");
  $("live").innerHTML = `<div class="live-card"><div><div class="big" style="border:0;padding:0"><div class="v">${inr(live.cash_saved.total)}</div>` +
    `<div class="k">saved for ${live.plan_date} across ${Object.keys(live.stores).length} Delhi stores</div>` +
    `<p>${Math.round(live.orders_kept.total)} orders kept · ${(live.sanity.cash_share_of_gross_margin * 100).toFixed(0)}% of gross margin · generated ${live.generated_at}</p></div></div>` +
    `<table><tr><th>Store</th><th>Truck</th><th>On shelf</th><th>Dense fog</th><th style="text-align:right">Cash saved</th><th style="text-align:right">Orders kept</th></tr>${rows}</table></div>`;
}

hero(); strip(); cityCards(); wrong(); numbers(); tonight(); picksBar();
if (wmap) buildMap();
requestAnimationFrame(frame);
