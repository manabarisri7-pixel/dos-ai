// Dos AI · สมองเดียวของ Dos AI (หน้า /team)
// อ่านข้อมูลชุดเดียวกับออฟฟิศ (event "dosai:state" จาก app.js) ไม่เรียก backend เพิ่ม และไม่ใช้ไฟล์ภายนอก
// - SVG: สมองด้านข้าง แบ่งส่วนให้ AI แต่ละตัว
// - canvas: จุดเซลล์ประสาทพื้นหลัง ประกายไฟ และพัลส์ที่วิ่งตามเส้นใยประสาทเมื่อมีการส่งต่องาน
// - หยุดวาดเมื่อซ่อนแท็บ สลับกลับไปออฟฟิศ หรือเลื่อนพ้นจอ และเคารพ prefers-reduced-motion
(() => {
  "use strict";

  const host = document.getElementById("brain-view");
  const office = document.getElementById("office");
  if (!host || !office) return;

  const NS = "http://www.w3.org/2000/svg";
  const STORE_KEY = "dosai.teamView.v2";   // v2: สมองเป็นมุมมองเริ่มต้น
  const W = 1000, H = 460;                       // พิกัดเวที (viewBox)
  const BRAIN_TF = { x: 205, y: 18, s: 0.84, ox: 70, oy: 30 };  // พิกัดสมอง -> พิกัดเวที
  const toStage = ([x, y]) => [BRAIN_TF.x + (x - BRAIN_TF.ox) * BRAIN_TF.s, BRAIN_TF.y + (y - BRAIN_TF.oy) * BRAIN_TF.s];
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

  // ---------- ส่วนของสมอง ↔ AI ----------
  // แต่ละส่วนของสมอง = หนึ่งหน้าที่ (id เดิมของ agent ใช้ต่อ เพื่อให้ state/journal และออฟฟิศเข้ากันได้)
  const AGENTS = {
    manager:    { name: "คิด/วางแผน",  region: "กลีบหน้า",                 fn: "วางแผน",         color: "#fbbf24", anchor: [215, 170], chip: ["L", 92] },
    researcher: { name: "ความจำ",       region: "กลีบขมับ",                 fn: "จำและค้นหา",     color: "#60a5fa", anchor: [385, 322], chip: ["L", 234] },
    security:   { name: "เฝ้าระวัง",    region: "ก้านสมอง",                 fn: "กรองโจทย์",      color: "#fb923c", anchor: [452, 436], chip: ["L", 376] },
    developer:  { name: "ลงมือทำ",      region: "กลีบข้าง/มอเตอร์",         fn: "เขียนและทำ",     color: "#34d399", anchor: [480, 140], chip: ["R", 80] },
    reviewer:   { name: "ตรวจทาน",      region: "กลีบท้ายทอย",              fn: "เช็กความถูกต้อง", color: "#a78bfa", anchor: [650, 200], chip: ["R", 220] },
    artist:     { name: "สร้างภาพ",     region: "สมองน้อย",                 fn: "วาดภาพ",         color: "#f472b6", anchor: [622, 354], chip: ["R", 360] },
  };
  const ORDER = ["manager", "researcher", "security", "developer", "reviewer", "artist"];

  // ---------- เส้นทางประสาท (ตามลำดับงานของทีม) ----------
  const EDGES = [
    { id: "sm", a: "security",   b: "manager",    c1: [440, 330], c2: [240, 330] },
    { id: "mr", a: "manager",    b: "researcher", c1: [230, 260], c2: [300, 310] },
    { id: "md", a: "manager",    b: "developer",  c1: [290, 70],  c2: [400, 70] },
    { id: "rd", a: "researcher", b: "developer",  c1: [370, 230], c2: [500, 230] },
    { id: "rv", a: "researcher", b: "reviewer",   c1: [480, 350], c2: [600, 300] },
    { id: "dv", a: "developer",  b: "reviewer",   c1: [540, 100], c2: [640, 110] },
    { id: "vm", a: "reviewer",   b: "manager",    c1: [560, 235], c2: [320, 235] },
    { id: "ma", a: "manager",    b: "artist",     c1: [300, 340], c2: [480, 352] },
  ];
  const edgeBetween = (p, q) => EDGES.find((e) => (e.a === p && e.b === q) || (e.a === q && e.b === p));

  // ---------- รูปทรง (พิกัดสมอง) ----------
  const CEREBRUM =
    "M80 235 C70 160 140 80 250 55 C340 35 450 38 540 62 C640 88 715 150 722 235 " +
    "C726 280 690 305 640 312 C600 318 570 330 530 345 C490 368 420 380 350 378 " +
    "C290 376 245 365 228 340 C222 325 215 318 195 316 C140 312 85 290 80 235 Z";
  const CEREBELLUM =
    "M535 333 C570 318 640 310 700 306 C737 320 737 373 692 396 C640 416 570 406 540 383 C525 368 522 346 535 333 Z";
  const BRAINSTEM =
    "M405 356 C415 410 425 448 430 490 C446 499 470 499 481 490 C478 446 488 410 502 354 Z";
  const CENTRAL = "M395 30 C388 110 362 190 348 262";
  const SYLVIAN = "M215 345 C260 305 300 270 348 262 C410 262 500 266 565 252";
  const PARIETO = "M575 30 C588 130 578 215 565 252 C555 290 545 330 535 400";
  const LOBES = {
    manager:    "M0 0 L395 0 L395 30 C388 110 362 190 348 262 C300 270 260 305 215 345 L0 345 Z",
    developer:  "M395 0 L395 30 C388 110 362 190 348 262 C410 262 500 266 565 252 C578 215 588 130 575 30 L575 0 Z",
    researcher: "M215 345 C260 305 300 270 348 262 C410 262 500 266 565 252 C555 290 545 330 535 400 L215 420 Z",
    reviewer:   "M575 0 L575 30 C588 130 578 215 565 252 C555 290 545 330 535 400 L800 400 L800 0 Z",
  };

  // ตัวสุ่มคงที่ ให้ลายสมองเหมือนเดิมทุกครั้ง
  function rng(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // ร่องสมอง (gyri): เส้นหยักเป็นแถบ คลิปด้วยรูปสมอง
  function gyriPath() {
    const rnd = rng(86000);
    let d = "";
    for (let y0 = 44; y0 <= 392; y0 += 15) {
      const a1 = 5 + rnd() * 5, f1 = 0.035 + rnd() * 0.02, p1 = rnd() * 6.28;
      const a2 = 2.5 + rnd() * 3, f2 = 0.1 + rnd() * 0.05, p2 = rnd() * 6.28;
      for (let x = 60; x <= 745; x += 7) {
        const y = y0 + a1 * Math.sin(x * f1 + p1 + y0 * 0.05) + a2 * Math.sin(x * f2 + p2);
        d += `${x === 60 ? "M" : "L"}${x} ${y.toFixed(1)}`;
      }
    }
    return d;
  }
  function stripesPath() {                       // ริ้วของสมองน้อย โค้งตามรูปร่าง
    let d = "";
    for (let i = 0; i < 9; i++) {
      const y = 310 + i * 10.5;
      d += `M520 ${y} Q640 ${y - 16 + i * 1.5} 745 ${y - 4}`;
    }
    return d;
  }

  const el = (name, attrs = {}, parent) => {
    const n = document.createElementNS(NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  };
  const bez = (e) => {
    const p0 = AGENTS[e.a].anchor, p3 = AGENTS[e.b].anchor;
    return { p0, c1: e.c1, c2: e.c2, p3 };
  };
  const bezPoint = ({ p0, c1, c2, p3 }, t) => {
    const u = 1 - t;
    const k0 = u * u * u, k1 = 3 * u * u * t, k2 = 3 * u * t * t, k3 = t * t * t;
    return [k0 * p0[0] + k1 * c1[0] + k2 * c2[0] + k3 * p3[0], k0 * p0[1] + k1 * c1[1] + k2 * c2[1] + k3 * p3[1]];
  };

  // ---------- สร้าง DOM ----------
  const svg = el("svg", { class: "brain-svg", viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "xMidYMid meet", role: "group", "aria-label": "สมองของ Dos AI" });
  const defs = el("defs", {}, svg);
  el("path", { d: CEREBRUM }, el("clipPath", { id: "b-clip-cb" }, defs));
  el("path", { d: CEREBELLUM }, el("clipPath", { id: "b-clip-cl" }, defs));
  const g = el("g", { transform: `translate(${BRAIN_TF.x} ${BRAIN_TF.y}) scale(${BRAIN_TF.s}) translate(${-BRAIN_TF.ox} ${-BRAIN_TF.oy})` }, svg);

  // เงาของสมองและก้านสมอง
  el("path", { d: CEREBRUM, class: "b-outline-glow" }, g);
  el("path", { d: CEREBELLUM, class: "b-outline-glow" }, g);
  el("path", { d: BRAINSTEM, class: "b-outline-glow" }, g);

  const regionEls = {};
  const mkRegion = (id, shapeD, clip) => {
    const rg = el("g", { class: "b-region", "data-agent": id, tabindex: "0", role: "button", style: `--c:${AGENTS[id].color}` }, g);
    const inner = clip ? el("g", { "clip-path": `url(#${clip})` }, rg) : rg;
    el("path", { d: shapeD, class: "fill" }, inner);
    el("path", { d: shapeD, class: "halo" }, inner);
    el("path", { d: shapeD, class: "edge" }, inner);
    regionEls[id] = rg;
    return rg;
  };

  // วางลำดับ: ก้านสมอง -> สมองน้อย -> ซีรีบรัม (ทับด้านบน)
  el("path", { d: BRAINSTEM, class: "b-base" }, g);
  el("path", { d: BRAINSTEM, class: "b-outline", "pointer-events": "none" }, g);
  mkRegion("security", BRAINSTEM, null);
  el("path", { d: CEREBELLUM, class: "b-base" }, g);
  el("path", { d: CEREBELLUM, class: "b-outline", "pointer-events": "none" }, g);
  const stripes = el("path", { d: stripesPath(), class: "b-stripes", "clip-path": "url(#b-clip-cl)" }, g);
  stripes.setAttribute("pointer-events", "none");
  mkRegion("artist", CEREBELLUM, "b-clip-cl");
  el("path", { d: CEREBRUM, class: "b-base" }, g);
  const gy = el("path", { d: gyriPath(), class: "b-gyri", "clip-path": "url(#b-clip-cb)" }, g);
  gy.setAttribute("pointer-events", "none");
  for (const id of ["manager", "developer", "researcher", "reviewer"]) mkRegion(id, LOBES[id], "b-clip-cb");
  // ร่องหลักที่แบ่งกลีบ
  const sul = el("g", { "clip-path": "url(#b-clip-cb)", "pointer-events": "none" }, g);
  for (const d of [CENTRAL, SYLVIAN, PARIETO]) { el("path", { d, class: "b-sulcus-dark" }, sul); el("path", { d, class: "b-sulcus-lite" }, sul); }
  el("path", { d: CEREBRUM, class: "b-outline", "pointer-events": "none" }, g);

  // เส้นใยประสาทและจุดเชื่อม
  const axonEls = {};
  const axG = el("g", { "pointer-events": "none" }, g);
  for (const e of EDGES) {
    const b = bez(e);
    axonEls[e.id] = el("path", { class: "b-axon", d: `M${b.p0} C${b.c1} ${b.c2} ${b.p3}` }, axG);
  }
  for (const id of ORDER) { const [x, y] = AGENTS[id].anchor; el("circle", { class: "b-node", cx: x, cy: y, r: 4 }, axG); }

  // เส้นนำจากป้ายชื่อไปยังส่วนของสมอง (พิกัดเวที)
  const leaderEls = {};
  const leaders = el("g", { "pointer-events": "none" }, svg);
  for (const id of ORDER) {
    const [side, y] = AGENTS[id].chip;
    const [ax, ay] = toStage(AGENTS[id].anchor);
    const x0 = side === "L" ? 0.205 * W : 0.795 * W;
    leaderEls[id] = el("line", { class: "b-leader", x1: x0, y1: y, x2: ax, y2: ay }, leaders);
  }

  const canvas = document.createElement("canvas");
  canvas.className = "brain-canvas";
  canvas.setAttribute("aria-hidden", "true");

  const stage = document.createElement("div");
  stage.className = "brain-stage";
  stage.append(svg, canvas);

  const chips = document.createElement("div");
  chips.className = "brain-chips";
  const chipEls = {};
  for (const id of ORDER) {
    const a = AGENTS[id];
    const b = document.createElement("button");
    b.type = "button";
    b.className = "b-chip";
    b.dataset.agent = id;
    b.style.setProperty("--c", a.color);
    const [side, y] = a.chip;
    b.style.top = `${(y / H) * 100}%`;
    b.style[side === "L" ? "left" : "right"] = "0.5%";
    b.innerHTML = `<span class="nm"><i></i>${a.name}</span><span class="rg">${a.region} · <span class="fn">${a.fn}</span></span><span class="ex" hidden></span><span class="st">พร้อมรับงาน</span>`;
    chips.appendChild(b);
    chipEls[id] = b;
  }

  const caption = document.createElement("p");
  caption.className = "brain-caption";
  caption.innerHTML = "สมองคนมีเซลล์ประสาท ~8.6 หมื่นล้านเซลล์ — ภาพนี้จำลองแบบย่อ" +
    '<span class="one">สมองเดียว ใช้โมเดลเดียวกันทุกส่วน · โจทย์ง่ายเรียกโมเดลครั้งเดียว</span>';
  host.append(stage, chips, caption);

  // ---------- สถานะ ----------
  let imageDisabled = false;
  let selected = "manager";
  let agentsNow = {};
  let brainNow = {};
  let lastJournalId = null;
  let lastDoneAgent = null, lastDoneAt = 0;
  const pulses = [];       // พัลส์ที่กำลังวิ่ง
  const pending = [];      // พัลส์ที่รอคิว (ยิงเว้นจังหวะ)
  let lastAmbient = 0;

  const ROUTE_TH = { simple: "โจทย์ง่าย · ตอบตรง", complex: "โจทย์ซับซ้อน · หลายขั้น", image: "โจทย์ภาพ" };
  const DOMAIN_TH = { safety: "จป.", envi: "สิ่งแวดล้อม" };

  // ข้อความเสริมใต้ป้าย: โหมดของโจทย์ ความจำที่ใช้ และจำนวนครั้งที่เรียกโมเดล (มาจาก state.brain)
  function brainInfo(id, br) {
    const doms = (br.domains || []).map((d) => DOMAIN_TH[d] || d);
    if (id === "manager" && br.route) return ROUTE_TH[br.route] || "";
    if (id === "researcher") return [doms.length ? `ความรู้: ${doms.join(" + ")}` : "", br.web ? "ค้นเว็บ" : ""].filter(Boolean).join(" · ");
    if (id === "developer" && br.calls) return `เรียกโมเดล ${br.calls} ครั้ง`;
    if (id === "reviewer" && br.done && br.route && br.route !== "image" && !br.review) return "ข้าม (ไม่จำเป็น)";
    return "";
  }

  function applyState(state, sel) {
    selected = sel || selected;
    const br = state.brain || {};
    brainNow = br;
    agentsNow = {};
    for (const a of state.agents) agentsNow[a.id] = a;
    for (const id of ORDER) {
      const a = agentsNow[id];
      const off = id === "artist" && imageDisabled;
      const status = a ? a.status : "idle";
      const rg = regionEls[id], chip = chipEls[id];
      for (const [node, on] of [[rg, true], [chip, true]]) {
        node.classList.toggle("is-working", on && !off && status === "working");
        node.classList.toggle("is-delivered", on && !off && status === "delivered");
        node.classList.toggle("is-error", on && !off && status === "error");
        node.classList.toggle("is-off", on && off);
        node.classList.toggle("is-selected", on && id === selected);
      }
      leaderEls[id].classList.toggle("is-sel", id === selected);
      const text = off ? "ปิดใช้งาน" : (a ? a.status_text : "พร้อมรับงาน");
      chip.querySelector(".st").textContent = text;
      const doms = (br.domains || []).map((d) => DOMAIN_TH[d] || d);
      chip.querySelector(".nm").lastChild.textContent = id === "researcher" && doms.length ? `${AGENTS[id].name} · ${doms.join(" + ")}` : AGENTS[id].name;
      const info = off ? "" : brainInfo(id, br);
      const ex = chip.querySelector(".ex");
      ex.textContent = info;
      ex.hidden = !info;
      const tip = a && a.task ? `${AGENTS[id].name}: ${a.task}` : `${AGENTS[id].name}: ${a ? (a.brain_role || a.role) : ""}`;
      chip.title = tip;
      rg.setAttribute("aria-label", `${AGENTS[id].name} ${AGENTS[id].region} ${AGENTS[id].fn} ${text}`);
      rg.setAttribute("aria-pressed", String(id === selected));
      rg.querySelector("title")?.remove();
      el("title", {}, rg).textContent = tip;
    }
    // เส้นใยประสาทที่ปลายใดปลายหนึ่งกำลังทำงานจะสว่างขึ้น
    for (const e of EDGES) {
      const lit = ["a", "b"].some((k) => agentsNow[e[k]]?.status === "working" && !(e[k] === "artist" && imageDisabled));
      axonEls[e.id].classList.toggle("is-lit", lit);
    }
    readJournal(state.journal || []);
    if (!animating) drawStatic();
  }

  // ส่งต่องาน: ดูจาก journal ชุดเดียวกับแถบ LIVE (เก่า -> ใหม่)
  function readJournal(journal) {
    if (!journal.length) { if (lastJournalId === null) lastJournalId = 0; return; }
    const newest = journal[0].id;
    if (lastJournalId === null || newest < lastJournalId) { lastJournalId = newest; return; }  // โหลดครั้งแรก/รีสตาร์ต: ไม่เล่นย้อนหลัง
    const fresh = journal.filter((ev) => ev.id > lastJournalId).reverse();
    lastJournalId = newest;
    for (const ev of fresh) {
      if (!AGENTS[ev.agent]) continue;
      if (ev.kind === "done") {
        lastDoneAgent = ev.agent; lastDoneAt = Date.now();
      } else if (ev.kind === "start") {
        const from = lastDoneAgent && Date.now() - lastDoneAt < 60000 ? lastDoneAgent : null;
        if (from && from !== ev.agent && edgeBetween(from, ev.agent)) queuePulse(from, ev.agent);
        else if (ev.agent !== "manager" && edgeBetween("manager", ev.agent) && !from) queuePulse("manager", ev.agent);
      }
    }
  }
  function queuePulse(from, to, ambient) {
    if (reduced.matches) { flash(to); return; }       // ไม่เคลื่อนไหว: ใช้แสงนิ่งแทน
    if (pending.length > 8) return;
    pending.push({ from, to, ambient: !!ambient, at: performance.now() + (ambient ? 0 : pending.length * 260) });
    if (!animating) ensureLoop();
  }
  function flash(id) {
    const rg = regionEls[id];
    if (!rg) return;
    rg.classList.remove("is-hit");
    void rg.getBoundingClientRect();
    rg.classList.add("is-hit");
    setTimeout(() => rg.classList.remove("is-hit"), 750);
  }

  document.addEventListener("dosai:state", (e) => { if (e.detail && e.detail.state) applyState(e.detail.state, e.detail.selected); });
  document.addEventListener("dosai:health", (e) => {
    const d = !!(e.detail && e.detail.image && e.detail.image.disabled);
    if (d !== imageDisabled) {
      imageDisabled = d;
      if (Object.keys(agentsNow).length) applyState({ agents: Object.values(agentsNow), journal: [], brain: brainNow }, selected);
    }
  });

  // คลิก = เลือก AI ตัวนั้น เหมือนคลิกโต๊ะในออฟฟิศ (ส่งต่อให้ handler เดิมของออฟฟิศ)
  function pick(id) {
    const desk = document.querySelector(`.desk[data-agent="${id}"]`);
    if (desk) desk.click();
    selected = id;
    for (const k of ORDER) {
      regionEls[k].classList.toggle("is-selected", k === id);
      chipEls[k].classList.toggle("is-selected", k === id);
      leaderEls[k].classList.toggle("is-sel", k === id);
    }
  }
  host.addEventListener("click", (e) => {
    const t = e.target.closest("[data-agent]");
    if (t && host.contains(t)) pick(t.dataset.agent);
  });
  host.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const t = e.target.closest && e.target.closest(".b-region");
    if (t) { e.preventDefault(); pick(t.dataset.agent); }
  });

  // ---------- canvas: เซลล์ประสาท ประกายไฟ และพัลส์ ----------
  const ctx = canvas.getContext("2d");
  const brainPath = typeof Path2D === "function" ? new Path2D(CEREBRUM) : null;
  let neurons = [];        // {x,y,r,a,c}  พิกัดเวที
  let inside = 0;          // จำนวนเซลล์ที่อยู่ในสมอง (อยู่ต้นอาร์เรย์)
  let layer = null;        // canvas ซ่อนที่วาดจุดทั้งหมดไว้ครั้งเดียว
  let cw = 0, ch = 0, scale = 1;
  const edgePoly = {};     // จุดตัวอย่างของเส้นใย (พิกัดเวที)

  for (const e of EDGES) {
    const b = bez(e);
    edgePoly[e.id] = Array.from({ length: 41 }, (_, i) => toStage(bezPoint(b, i / 40)));
  }

  function buildNeurons() {
    const lowEnd = window.innerWidth < 640 || (navigator.hardwareConcurrency || 4) <= 4;
    const total = lowEnd ? 650 : 1100;
    const rnd = rng(8600000000 % 4294967296);
    const probe = document.createElement("canvas").getContext("2d");
    const cols = ["#22d3ee", "#a78bfa", "#f472b6", "#93c5fd", "#c4b5fd"];
    neurons = [];
    const make = (x, y) => neurons.push({ x, y, r: 0.7 + rnd() * 1.2, a: 0.14 + rnd() * 0.3, c: cols[Math.floor(rnd() * cols.length)] });
    const targetIn = Math.round(total * 0.68);
    let guard = 0;
    while (neurons.length < targetIn && guard++ < 40000 && brainPath) {
      const bx = 70 + rnd() * 670, by = 35 + rnd() * 380;
      const inBrain = probe.isPointInPath(brainPath, bx, by) ||
        (bx > 520 && by > 318 && by < 415) || (bx > 405 && bx < 500 && by > 360 && by < 495);
      if (inBrain) make(...toStage([bx, by]));
    }
    inside = neurons.length;
    while (neurons.length < total) make(rnd() * W, rnd() * H);
  }

  function resize() {
    const r = stage.getBoundingClientRect();
    if (r.width < 2) return;
    const dpr = Math.min(window.devicePixelRatio || 1, window.innerWidth < 640 ? 1.5 : 2);
    cw = Math.round(r.width * dpr); ch = Math.round(r.height * dpr);
    if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
    scale = cw / W;
    layer = document.createElement("canvas");
    layer.width = cw; layer.height = ch;
    const lc = layer.getContext("2d");
    lc.setTransform(scale, 0, 0, scale, 0, 0);
    for (const n of neurons) {
      lc.globalAlpha = n.a;
      lc.fillStyle = n.c;
      lc.beginPath(); lc.arc(n.x, n.y, n.r, 0, 6.2832); lc.fill();
    }
    if (!animating) drawStatic();
  }

  const sparks = [];       // ประกายไฟ {i, j, t0, dur}
  function spawnSpark(now) {
    if (sparks.length >= 22 || !neurons.length) return;
    const i = Math.floor(Math.random() * inside);
    const n = neurons[i];
    let j = -1, best = 1e9;
    for (let k = 0; k < 14; k++) {          // เลือกเซลล์ข้างเคียงจากตัวอย่างสุ่ม
      const m = Math.floor(Math.random() * inside);
      if (m === i) continue;
      const d = (neurons[m].x - n.x) ** 2 + (neurons[m].y - n.y) ** 2;
      if (d < best && d < 80 * 80) { best = d; j = m; }
    }
    sparks.push({ i, j, t0: now, dur: 700 + Math.random() * 500 });
  }


  function drawFrame(now, animate) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, cw, ch);
    if (layer) ctx.drawImage(layer, 0, 0);
    if (!animate) return;
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    // ประกายไฟ
    for (let k = sparks.length - 1; k >= 0; k--) {
      const s = sparks[k], p = (now - s.t0) / s.dur;
      if (p >= 1) { sparks.splice(k, 1); continue; }
      const n = neurons[s.i], fade = 1 - p;
      ctx.fillStyle = "#e0f2fe";
      ctx.globalAlpha = 0.18 * fade;
      ctx.beginPath(); ctx.arc(n.x, n.y, 4 + p * 7, 0, 6.2832); ctx.fill();
      ctx.globalAlpha = 0.95 * fade;
      ctx.beginPath(); ctx.arc(n.x, n.y, 1.6, 0, 6.2832); ctx.fill();
      if (s.j >= 0) {
        const m = neurons[s.j];
        ctx.strokeStyle = "#7dd3fc"; ctx.lineWidth = 0.8; ctx.globalAlpha = 0.5 * fade;
        ctx.beginPath(); ctx.moveTo(n.x, n.y); ctx.lineTo(n.x + (m.x - n.x) * Math.min(1, p * 2.2), n.y + (m.y - n.y) * Math.min(1, p * 2.2)); ctx.stroke();
        if (p > 0.45) { ctx.globalAlpha = 0.8 * fade; ctx.fillStyle = "#bae6fd"; ctx.beginPath(); ctx.arc(m.x, m.y, 1.5, 0, 6.2832); ctx.fill(); }
      }
    }
    // พัลส์ตามเส้นใยประสาท
    for (let k = pulses.length - 1; k >= 0; k--) {
      const pu = pulses[k], p = (now - pu.t0) / pu.dur;
      if (p >= 1) { pulses.splice(k, 1); if (!pu.ambient) flash(pu.to); continue; }
      const poly = pu.poly;
      for (let tr = 0; tr < 7; tr++) {
        const q = Math.max(0, p - tr * 0.03);
        const f = q * (poly.length - 1), i0 = Math.floor(f), i1 = Math.min(poly.length - 1, i0 + 1), u = f - i0;
        const x = poly[i0][0] + (poly[i1][0] - poly[i0][0]) * u, y = poly[i0][1] + (poly[i1][1] - poly[i0][1]) * u;
        const fall = 1 - tr / 7;
        ctx.fillStyle = pu.color;
        ctx.globalAlpha = (pu.ambient ? 0.22 : 0.3) * fall;
        ctx.beginPath(); ctx.arc(x, y, (pu.ambient ? 6 : 9) * fall + 2, 0, 6.2832); ctx.fill();
        ctx.fillStyle = "#ffffff";
        ctx.globalAlpha = (pu.ambient ? 0.7 : 1) * fall;
        ctx.beginPath(); ctx.arc(x, y, (pu.ambient ? 1.8 : 2.8) * fall + 0.5, 0, 6.2832); ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
  }
  function drawStatic() { if (cw) drawFrame(performance.now(), false); }

  // ---------- วงจร animation ----------
  let animating = false, rafId = 0, lastDraw = 0, lastSpark = 0, active = false, onScreen = true;

  function working() { return ORDER.some((id) => agentsNow[id]?.status === "working" && !(id === "artist" && imageDisabled)); }
  function shouldRun() { return active && onScreen && !document.hidden && !reduced.matches; }

  function startPulse(p) {
    const e = edgeBetween(p.from, p.to);
    if (!e) return;
    const poly = e.a === p.from ? edgePoly[e.id] : edgePoly[e.id].slice().reverse();
    pulses.push({ poly, to: p.to, ambient: p.ambient, color: AGENTS[p.from].color, t0: performance.now(), dur: p.ambient ? 1500 : 1100 });
  }

  function tick(now) {
    rafId = 0;
    if (!shouldRun()) { animating = false; return; }
    rafId = requestAnimationFrame(tick);
    if (now - lastDraw < 33) return;       // ~30 fps พอสำหรับเครื่องเก่าและมือถือ
    lastDraw = now;
    const busy = working();
    if (now - lastSpark > (busy ? 110 : 420)) { spawnSpark(now); lastSpark = now; }
    // พัลส์รอคิว
    for (let k = pending.length - 1; k >= 0; k--) if (pending[k].at <= now) { startPulse(pending[k]); pending.splice(k, 1); }
    // พัลส์เบา ๆ ออกจาก AI ที่กำลังทำงาน
    if (busy && now - lastAmbient > 900) {
      lastAmbient = now;
      const ids = ORDER.filter((id) => agentsNow[id]?.status === "working" && !(id === "artist" && imageDisabled));
      const id = ids[Math.floor(Math.random() * ids.length)];
      const opts = EDGES.filter((e) => e.a === id || e.b === id);
      if (opts.length && pulses.length < 10) {
        const e = opts[Math.floor(Math.random() * opts.length)];
        startPulse({ from: id, to: e.a === id ? e.b : e.a, ambient: true });
      }
    }
    drawFrame(now, true);
  }
  function ensureLoop() {
    if (animating && rafId) return;
    if (!shouldRun()) { drawStatic(); return; }
    animating = true;
    rafId = requestAnimationFrame(tick);
  }
  function sync() { if (shouldRun()) ensureLoop(); else { animating = false; if (rafId) cancelAnimationFrame(rafId); rafId = 0; drawStatic(); } }

  document.addEventListener("visibilitychange", sync);
  reduced.addEventListener?.("change", () => { sync(); });
  if ("IntersectionObserver" in window) {
    new IntersectionObserver((entries) => { onScreen = entries[entries.length - 1].isIntersecting; sync(); }).observe(host);
  }
  if ("ResizeObserver" in window) new ResizeObserver(() => { if (active) resize(); }).observe(stage);
  else window.addEventListener("resize", () => { if (active) resize(); });

  // ---------- ปุ่มสลับ ออฟฟิศ / สมอง ----------
  const btns = Array.from(document.querySelectorAll(".vt-btn"));
  const $label = document.getElementById("view-label");
  const $title = document.getElementById("view-title");
  const $hint = document.getElementById("view-hint");
  const TEXT = {
    office: ["OFFICE", "ห้องทำงานของสมอง", "คลิกโต๊ะเพื่อดูรายละเอียด (โต๊ะ = ส่วนของสมอง)"],
    brain: ["ONE BRAIN", "สมองของ Dos AI", "คลิกส่วนของสมองเพื่อดูรายละเอียด"],
  };
  function setView(v, save) {
    const isBrain = v === "brain";
    office.hidden = isBrain;
    host.hidden = !isBrain;
    active = isBrain;
    btns.forEach((b) => { const on = b.dataset.view === v; b.classList.toggle("is-active", on); b.setAttribute("aria-pressed", String(on)); });
    if ($label) { $label.textContent = TEXT[v][0]; $title.textContent = TEXT[v][1]; $hint.textContent = TEXT[v][2]; }
    if (save) { try { localStorage.setItem(STORE_KEY, v); } catch (_) { /* ไม่เป็นไร ใช้ได้ต่อโดยไม่จำค่า */ } }
    if (isBrain) {
      if (!neurons.length) buildNeurons();
      resize();
    }
    sync();
  }
  btns.forEach((b) => b.addEventListener("click", () => setView(b.dataset.view, true)));

  let saved = "brain";
  try { saved = localStorage.getItem(STORE_KEY) === "office" ? "office" : "brain"; } catch (_) { /* ใช้ค่าเริ่มต้น */ }
  setView(saved, false);
})();
