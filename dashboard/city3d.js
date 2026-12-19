// One store-day in a drawn 3D city, without and with Darkflow side by side.
//
// Everything on screen is a pure function of the clock: the store-day's hourly numbers (orders,
// out of stock, late, riders, shared trips, truck times) are turned into a fixed list of orders and
// trips up front, so the speed buttons and the scrubber can jump anywhere. One lit building is about
// three orders; the counters show the real numbers.

import * as THREE from "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js";

const C = { orange: "#f47230", blue: "#257de0", aqua: "#00b894", red: "#ec4647", yellow: "#f2a600" };
const N = 8, P = 14, L = N * P + 90;
const c = k => (k - N / 2) * P;
const V = (x, z) => new THREE.Vector3(x, 0, z);
const DOOR = V(c(4) + P / 2, c(4));
const SLOW = { none: 1, shallow: 1.1, moderate: 1.25, dense: 1.5, very_dense: 1.9 };  // config riders.fog_rider_slowdown
const PER_DOT = 3;
const GLASS = "#9fb3d9", EDGE = "#8a9bbf";

export function rng(a) {
  return () => {
    a |= 0; a = a + 0x6D2B79F5 | 0;
    let t = Math.imul(a ^ a >>> 15, 1 | a);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}
const hm = s => { const [h, m] = s.split(":").map(Number); return h * 60 + m; };
export const fmt = m => `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(Math.floor(m % 60)).padStart(2, "0")}`;

function poly(pts) {
  const segs = []; let tot = 0;
  for (let k = 1; k < pts.length; k++) { const l = pts[k].distanceTo(pts[k - 1]); segs.push(l); tot += l; }
  return {
    pts, tot,
    at(f) {
      let d = Math.max(0, Math.min(1, f)) * tot;
      for (let k = 0; k < segs.length; k++) {
        if (d <= segs[k] || k === segs.length - 1) return pts[k].clone().lerp(pts[k + 1], segs[k] ? d / segs[k] : 0);
        d -= segs[k];
      }
    },
  };
}

// ------------------------------------------------------------------ the city (same for both sides)

function cityPlan() {
  const R = rng(42), parks = [], blds = [], store = [];
  for (let i = 0; i < N; i++) for (let j = 0; j < N; j++) {
    const x0 = c(i) + 2, z0 = c(j) + 2, bw = P - 4;
    if ((i === 1 && j === 5) || (i === 6 && j === 1) || R() < 0.06) {
      parks.push({ x: x0 + bw / 2, z: z0 + bw / 2, bw, trees: [...Array(6)].map(() => [x0 + 1.5 + R() * (bw - 3), z0 + 1.5 + R() * (bw - 3), 0.9 + R() * 0.7]) });
      continue;
    }
    if (i === 4 && j === 4) {
      for (let q = 0; q < 2; q++) store.push({ x: x0 + 2.5 + q * 5, z: z0 + bw - 2.5, w: 4, d: 4, h: 4 + R() * 6, i, j });
      continue;
    }
    const dist = Math.hypot(i - 3.5, j - 3.5), n = R() < 0.5 ? 4 : 2;
    for (let q = 0; q < n; q++) {
      const w = n === 4 ? bw / 2 - 0.6 : bw - 1, d = bw / 2 - 0.6;
      const h = 2 + R() * (dist < 2.5 ? 16 : 9) + (R() < 0.08 ? 10 : 0);
      const x = n === 4 ? (q % 2 ? x0 + bw * 0.75 : x0 + bw * 0.25) : x0 + bw / 2;
      const z = q < (n === 4 ? 2 : 1) ? z0 + bw * 0.25 : z0 + bw * 0.75;
      blds.push({ x, z, w, d, h, i, j });
    }
  }
  return { parks, blds: blds.concat(store) };
}
const PLAN = cityPlan();

// Floor lines every storey and window mullions on each face, as one set of line segments per building.
function facadeLines(b) {
  const pos = [], hw = b.w / 2, hd = b.d / 2, storey = 2.4;
  const seg = (x1, y1, z1, x2, y2, z2) => pos.push(x1, y1, z1, x2, y2, z2);
  for (let y = storey; y < b.h - 0.4; y += storey) {
    seg(-hw, y, -hd, hw, y, -hd); seg(hw, y, -hd, hw, y, hd); seg(hw, y, hd, -hw, y, hd); seg(-hw, y, hd, -hw, y, -hd);
  }
  const bay = 1.6;
  for (let x = -hw + bay; x < hw - 0.3; x += bay) { seg(x, 0, -hd, x, b.h, -hd); seg(x, 0, hd, x, b.h, hd); }
  for (let z = -hd + bay; z < hd - 0.3; z += bay) { seg(-hw, 0, z, -hw, b.h, z); seg(hw, 0, z, hw, b.h, z); }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  return g;
}
const front = b => V(b.x, c(b.j));
const route = (fromZ, b) => [V(c(b.i), fromZ), V(c(b.i), c(b.j)), front(b)];
const TRUCK_PATH = poly([V(c(0) - 40, c(6)), V(c(4), c(6)), V(c(4), c(4)), DOOR]);

// ------------------------------------------------------------------ hourly numbers -> orders and trips

export function plan(day, side, seed) {
  const s = day[side], R = rng(seed), orders = [], trips = [];
  let acc = 0, oosAcc = 0, lateAcc = 0;
  for (let h = 3; h < 24; h++) {
    const want = (s.orders[h] + s.out_of_stock[h]) / PER_DOT;
    acc += want; const n = Math.floor(acc); acc -= n;
    oosAcc += s.out_of_stock[h] / PER_DOT; let oos = Math.min(n, Math.floor(oosAcc)); oosAcc -= oos;
    lateAcc += s.late[h] / PER_DOT; let late = Math.floor(lateAcc); lateAcc -= late;
    const hour = [];
    for (let k = 0; k < n; k++) hour.push({ t: h * 60 + R() * 60, b: PLAN.blds[Math.floor(R() * (PLAN.blds.length - 2))], u: R() });
    hour.sort((a, b) => a.t - b.t);
    // Who runs out first is a coin toss; who is late is whoever waited longest, so the last ones.
    for (const o of hour) {
      if (oos > 0 && o.u < 0.7) { o.kind = "oos"; oos--; } else o.kind = "on";
    }
    const served = hour.filter(o => o.kind === "on");
    for (let k = served.length - 1; k >= 0 && late > 0; k--, late--) served[k].kind = "late";
    const slow = SLOW[day.fog[h]] || 1;
    for (let k = 0; k < served.length; k++) {
      const o = served[k], pair = k + 1 < served.length && R() < s.shared[h];
      const stops = pair ? [o, served[++k]] : [o];
      const wait = o.kind === "late" ? 22 + R() * 25 : 2 + R() * 6;
      let pts = [DOOR, ...route(c(4), stops[0].b)];
      const cuts = [poly(pts).tot];
      if (pair) pts = pts.concat(route(c(stops[0].b.j), stops[1].b));
      const path = poly(pts); cuts.push(path.tot);
      const start = stops[stops.length - 1].t + wait, dur = (24 + (pair ? 8 : 0)) * slow;
      stops.forEach((st, q) => { st.done = start + dur * 0.5 * (cuts[q] / path.tot); });
      trips.push({ start, end: start + dur, path, id: trips.length });
    }
    hour.filter(o => o.kind === "oos").forEach(o => { o.done = o.t; });
    orders.push(...hour);
  }
  // Real numbers for the counters, minute by minute (hourly totals spread evenly over the hour).
  const sums = { orders: s.orders, late: s.late, out_of_stock: s.out_of_stock };
  return { orders, trips, sums, truck: s.truck, riders: s.riders };
}

function upTo(arr, T) {
  let total = 0;
  for (let h = 0; h < 24; h++) {
    const from = h * 60;
    if (T >= from + 60) total += arr[h]; else if (T > from) total += arr[h] * (T - from) / 60;
  }
  return total;
}

// ------------------------------------------------------------------ one side's scene

export class Twin {
  constructor(el) {
    this.el = el;
    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(Math.min(2, devicePixelRatio));
    el.appendChild(this.renderer.domElement);
    const scene = this.scene = new THREE.Scene();
    scene.background = new THREE.Color("#f6f8fc");
    this.cam = new THREE.PerspectiveCamera(38, 1, 1, 900);
    // three.js r155+ uses physical light units, so these look bigger than the usual 0..1.
    scene.add(new THREE.HemisphereLight(0xffffff, 0xe8ede4, 2.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4); sun.position.set(-60, 110, 40); scene.add(sun);
    const lam = col => new THREE.MeshLambertMaterial({ color: col });
    const flat = col => new THREE.MeshBasicMaterial({ color: col });  // ground stays paper-white, unshaded

    const ground = new THREE.Mesh(new THREE.PlaneGeometry(L + 160, L + 160), flat("#ffffff"));
    ground.rotation.x = -Math.PI / 2; scene.add(ground);
    const roadM = flat("#e6eaf2");
    for (let k = 0; k <= N; k++) for (const o of [0, 1]) {
      const r = new THREE.Mesh(new THREE.PlaneGeometry(o ? 4 : L, o ? L : 4), roadM);
      r.rotation.x = -Math.PI / 2; r.position.set(o ? c(k) : 0, 0.03, o ? 0 : c(k)); scene.add(r);
    }
    const ext = new THREE.Mesh(new THREE.PlaneGeometry(60, 4), roadM);
    ext.rotation.x = -Math.PI / 2; ext.position.set(c(0) - L / 2 + 10, 0.03, c(6)); scene.add(ext);
    for (const p of PLAN.parks) {
      const g = new THREE.Mesh(new THREE.BoxGeometry(p.bw, 0.3, p.bw), flat("#dcf2d0")); g.position.set(p.x, 0.15, p.z); scene.add(g);
      for (const [x, z, r] of p.trees) { const t = new THREE.Mesh(new THREE.SphereGeometry(r, 10, 8), lam("#8fd17c")); t.position.set(x, 1.4, z); scene.add(t); }
    }
    this.blds = PLAN.blds.map(b => {
      const g = new THREE.BoxGeometry(b.w, b.h, b.d); g.translate(0, b.h / 2, 0);
      const m = new THREE.MeshLambertMaterial({ color: GLASS, transparent: true, opacity: 0.2, depthWrite: false });
      const mesh = new THREE.Mesh(g, m); mesh.position.set(b.x, 0, b.z);
      const em = new THREE.LineBasicMaterial({ color: EDGE, transparent: true, opacity: 0.55 });
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(g), em); edges.position.copy(mesh.position);
      const dm = new THREE.LineBasicMaterial({ color: EDGE, transparent: true, opacity: 0.22 });
      const detail = new THREE.LineSegments(facadeLines(b), dm); detail.position.copy(mesh.position);
      scene.add(mesh, edges, detail);
      return { m, em, dm, state: "" };
    });
    this.addRooftops(lam);
    this.addStreets(flat);
    this.byPlan = new Map(PLAN.blds.map((b, i) => [b, this.blds[i]]));
    const st = new THREE.Mesh(new THREE.BoxGeometry(6, 3, 4), lam("#1d2230")); st.position.set(c(4) + P / 2, 1.5, c(4) + 4); scene.add(st);
    const sign = new THREE.Mesh(new THREE.BoxGeometry(6.2, 0.8, 0.3), new THREE.MeshBasicMaterial({ color: C.orange }));
    sign.position.set(c(4) + P / 2, 2.6, c(4) + 1.9); scene.add(sign);
    const hub = new THREE.Mesh(new THREE.BoxGeometry(14, 5, 10), lam("#c8ccd4")); hub.position.set(c(0) - 40, 2.5, c(6) + 8); scene.add(hub);
    const route = new THREE.Mesh(this.ribbonGeometry(TRUCK_PATH, 0.9), new THREE.MeshBasicMaterial({ color: C.orange, transparent: true, opacity: 0.18, depthWrite: false }));
    scene.add(route);

    this.truck = new THREE.Group();
    const tb = new THREE.Mesh(new THREE.BoxGeometry(3.4, 2, 1.8), lam(C.orange)); tb.position.y = 1.2;
    const tc = new THREE.Mesh(new THREE.BoxGeometry(1.2, 1.5, 1.8), lam("#c4501a")); tc.position.set(2.2, 0.95, 0);
    this.truck.add(tb, tc); scene.add(this.truck);
    this.riderG = new THREE.BoxGeometry(1.3, 1.1, 0.8); this.riderM = lam(C.blue);
    this.riders = []; this.ribbons = new Map();
    this.resize();
  }

  ribbonGeometry(path, half = 0.4, upTo = 1) {
    const pts = [];
    for (let d = 0; d <= path.tot * upTo; d += 0.6) pts.push(path.at(d / path.tot));
    pts.push(path.at(upTo));
    const pos = [];
    for (let k = 1; k < pts.length; k++) {
      const a = pts[k - 1], b = pts[k], dx = b.x - a.x, dz = b.z - a.z, l = Math.hypot(dx, dz) || 1;
      const nx = -dz / l * half, nz = dx / l * half, y = 0.12;
      pos.push(a.x + nx, y, a.z + nz, a.x - nx, y, a.z - nz, b.x + nx, y, b.z + nz,
               a.x - nx, y, a.z - nz, b.x - nx, y, b.z - nz, b.x + nx, y, b.z + nz);
    }
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    return g;
  }

  load(p) {
    this.p = p;
    for (const r of this.ribbons.values()) { this.scene.remove(r.mesh); r.mesh.geometry.dispose(); }
    this.ribbons.clear();
  }

  resize() {
    const w = this.el.clientWidth, h = this.el.clientHeight;
    this.renderer.setSize(w, h); this.cam.aspect = w / h; this.cam.updateProjectionMatrix();
  }

  light(b, kind) {
    if (b.state === kind) return;
    b.state = kind;
    if (!kind) {
      b.m.color.set(GLASS); b.m.opacity = 0.2; b.em.color.set(EDGE); b.em.opacity = 0.55;
      b.dm.color.set(EDGE); b.dm.opacity = 0.22; return;
    }
    const col = { wait: C.yellow, on: C.aqua, late: C.red, oos: C.red }[kind];
    b.m.color.set(col); b.m.opacity = 0.85; b.em.color.set(col); b.em.opacity = 1;
    b.dm.color.set("#ffffff"); b.dm.opacity = 0.55;  // a lit building shows its windows
  }

  // Black water tanks, AC units and the odd antenna: what North Indian rooftops actually look like.
  addRooftops(lam) {
    const R = rng(7), tankM = lam("#2a2e38"), acM = lam("#c9ced8"), mastM = lam("#8a93a6");
    const tankG = new THREE.CylinderGeometry(0.55, 0.55, 0.9, 12), acG = new THREE.BoxGeometry(0.9, 0.5, 0.7);
    for (const b of PLAN.blds) {
      if (b.w < 3) continue;
      const top = b.h;
      if (R() < 0.6) {
        const t = new THREE.Mesh(tankG, tankM);
        t.position.set(b.x + (R() - 0.5) * (b.w - 1.4), top + 0.45, b.z + (R() - 0.5) * (b.d - 1.4)); this.scene.add(t);
      }
      for (let k = R() < 0.5 ? 2 : 0; k > 0; k--) {
        const a = new THREE.Mesh(acG, acM);
        a.position.set(b.x + (R() - 0.5) * (b.w - 1.2), top + 0.25, b.z + (R() - 0.5) * (b.d - 1.2)); this.scene.add(a);
      }
      if (top > 16 && R() < 0.6) {
        const m = new THREE.Mesh(new THREE.CylinderGeometry(0.08, 0.08, 4, 6), mastM);
        m.position.set(b.x, top + 2, b.z); this.scene.add(m);
      }
    }
  }

  // Lane dashes on every road and a street light at every junction.
  addStreets(flat) {
    const dashM = flat("#ffffff"), poleM = new THREE.MeshLambertMaterial({ color: "#9aa3b5" });
    const lampM = new THREE.MeshBasicMaterial({ color: "#ffd27a" });
    const dashes = [];
    for (let k = 0; k <= N; k++) {
      for (let d = -L / 2 + 2; d < L / 2 - 2; d += 4) {
        if (Math.abs(((d - c(0)) % P + P) % P) < 2.5) continue;  // keep junctions clear
        dashes.push([c(k), d, true], [d, c(k), false]);
      }
    }
    const dashG = new THREE.PlaneGeometry(0.25, 1.6);
    const inst = new THREE.InstancedMesh(dashG, dashM, dashes.length);
    const o = new THREE.Object3D();
    dashes.forEach(([x, z, alongZ], i) => {
      o.position.set(x, 0.05, z); o.rotation.set(-Math.PI / 2, 0, alongZ ? 0 : Math.PI / 2); o.updateMatrix();
      inst.setMatrixAt(i, o.matrix);
    });
    this.scene.add(inst);
    const poleG = new THREE.CylinderGeometry(0.1, 0.1, 3.2, 6), lampG = new THREE.SphereGeometry(0.32, 10, 8);
    for (let i = 0; i <= N; i++) for (let j = 0; j <= N; j++) {
      const x = c(i) + 2.4, z = c(j) + 2.4;
      const pole = new THREE.Mesh(poleG, poleM); pole.position.set(x, 1.6, z);
      const lamp = new THREE.Mesh(lampG, lampM); lamp.position.set(x, 3.3, z);
      this.scene.add(pole, lamp);
    }
  }

  // Draw the scene as it is at minute T. Returns the real counts so far for the status card.
  draw(T, angle) {
    const p = this.p;
    // narrow frames step back so the whole city fits; zoom > 1 steps back further (the capture page)
    const back = Math.max(1, 1.25 / this.cam.aspect) * (this.zoom || 1);
    this.cam.position.set(Math.cos(angle) * 125 * back, 88 * back, Math.sin(angle) * 125 * back); this.cam.lookAt(0, 0, 4);
    if (!p) { this.renderer.render(this.scene, this.cam); return null; }

    const dep = hm(p.truck.depart), arr = hm(p.truck.arrive);
    const f = (T - dep) / Math.max(1, arr - dep), a = TRUCK_PATH.at(f), b = TRUCK_PATH.at(f + 0.01);
    this.truck.position.copy(a); this.truck.rotation.y = Math.atan2(-(b.z - a.z), b.x - a.x);

    const lit = new Map();
    for (const o of p.orders) {
      if (o.t > T) continue;
      const until = o.done + 70;
      if (T < o.done) lit.set(o.b, "wait");
      else if (T < until) lit.set(o.b, o.kind);
    }
    for (const [planned, bd] of this.byPlan) this.light(bd, lit.get(planned) || "");

    let out = 0;
    const active = p.trips.filter(t => T >= t.start && T < t.end + 40);
    const seen = new Set();
    for (const t of active) {
      seen.add(t.id);
      let r = this.ribbons.get(t.id);
      if (!r) {
        const geo = this.ribbonGeometry(t.path);
        const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: C.blue, transparent: true, opacity: 0.9, depthWrite: false, side: THREE.DoubleSide }));
        mesh.renderOrder = 2; this.scene.add(mesh);
        r = { mesh, n: geo.attributes.position.count }; this.ribbons.set(t.id, r);
      }
      const k = (T - t.start) / (t.end - t.start);
      const reach = k >= 0.5 ? 1 : Math.max(0, k * 2);
      r.mesh.geometry.setDrawRange(0, Math.ceil(reach * r.n / 6) * 6);
      r.mesh.material.opacity = T < t.end ? 0.9 : 0.9 * (1 - (T - t.end) / 40);
      if (T < t.end) {
        const rider = this.riders[out] || this.addRider(); out++;
        const along = k < 0.5 ? k * 2 : (1 - k) * 2, q = t.path.at(along), q2 = t.path.at(k < 0.5 ? along + 0.02 : along - 0.02);
        rider.visible = true; rider.position.set(q.x, 0.75, q.z); rider.rotation.y = Math.atan2(-(q2.z - q.z), q2.x - q.x);
      }
    }
    for (let k = out; k < this.riders.length; k++) this.riders[k].visible = false;
    for (const [id, r] of this.ribbons) if (!seen.has(id)) { this.scene.remove(r.mesh); r.mesh.geometry.dispose(); this.ribbons.delete(id); }

    this.renderer.render(this.scene, this.cam);
    const h = Math.min(23, Math.floor(T / 60));
    return {
      orders: upTo(p.sums.orders, T), late: upTo(p.sums.late, T), oos: upTo(p.sums.out_of_stock, T),
      riders: p.riders[h], out, dep, arr, truck: p.truck,
    };
  }

  addRider() {
    const m = new THREE.Mesh(this.riderG, this.riderM); this.scene.add(m); this.riders.push(m); return m;
  }
}
