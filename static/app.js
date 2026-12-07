// Dos AI front end: polls the API and renders the office, journal, results and history.
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const STATUS_TH = { queued: "รอคิว", running: "กำลังทำงาน", done: "เสร็จแล้ว", error: "ล้มเหลว" };
  const KIND_TH = { image: "สร้างภาพ", assign: "สั่งงานสมอง" };
  const ROUTE_TH = { simple: "โจทย์ง่าย", complex: "โจทย์ซับซ้อน", image: "โจทย์ภาพ" };
  const SOURCE_TH = { reviewer: "จาก Reviewer", "user-up": "คุณให้ 👍", "user-down": "คุณให้ปรับ" };
  const PROPOSAL_TH = { pending: "รอการอนุมัติ", approved: "ใช้แล้ว", rejected: "ไม่ใช้" };
  const MODES = {
    assign: {
      label: "ให้ Dos AI ช่วยอะไรดี?",
      placeholder: "เช่น ช่วยหาข้อมูลเรื่อง ... แล้วเขียนตัวอย่างโค้ดสั้น ๆ",
      hint: "เฝ้าระวัง → คิด → ความจำ/ค้นเว็บ → ลงมือทำ → ตรวจทาน (โจทย์ง่ายเรียกโมเดลครั้งเดียว ซับซ้อนไม่เกิน 3 ครั้ง)",
    },
    image: {
      label: "อธิบายภาพที่ต้องการ",
      placeholder: "เช่น ไก่การ์ตูนน่ารัก ยืนในฟาร์มตอนเช้า สีสดใส",
      hint: "คิดภาพและเขียนพรอมป์ในครั้งเดียว → สมองน้อยสร้างภาพด้วย ComfyUI",
    },
    report: {
      label: "",
      placeholder: "",
      hint: "ดูขั้นตอนและผลของงานที่ผ่านมา เลือกได้จากรายการ \"งานก่อนหน้า\" ด้านล่าง",
    },
  };

  let mode = "assign";
  let state = null;          // last /api/state snapshot
  let selectedAgent = "manager";
  let selectedJobId = null;
  let currentJob = null;     // full job shown in the result card
  let lastJobKey = "";
  let jobTimer = null;
  const statusById = new Map();  // job id -> last status seen, to spot the moment a job finishes
  let models = null;         // { models: [...], error } from /api/models
  let modelError = "";       // last failed attempt to change an agent's model
  let downOpen = null;       // job id whose "what to change" box is open
  let rateMsg = "";          // message under the rating buttons

  const promptEl = $("#prompt");

  // ---------- helpers ----------
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
  const formatTime = (iso) => (iso ? iso.replace("T", " ").slice(0, 16) : "");
  const agentById = (id) => state?.agents.find((a) => a.id === id);
  // หน้า /team แสดงชื่อหน้าที่ของสมอง (brain_name) แทนชื่อ agent เดิม
  const agentName = (id) => agentById(id)?.brain_name ?? agentById(id)?.name ?? "สมอง";
  const agentColor = (id) => agentById(id)?.color ?? "#9a9a9a";

  async function api(path, options = {}) {
    const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
    if (!res.ok) {
      let msg = res.statusText;
      try {
        const data = await res.json();
        msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      } catch (_) { /* keep statusText */ }
      throw new Error(msg);
    }
    return res.json();
  }

  // ---------- office scene & agent panel ----------
  function renderOffice() {
    if (!state) return;
    for (const agent of state.agents) {
      const desk = document.querySelector(`.desk[data-agent="${agent.id}"]`);
      if (!desk) continue;
      desk.classList.toggle("is-working", agent.status === "working");
      desk.classList.toggle("is-delivered", agent.status === "delivered");
      desk.classList.toggle("is-error", agent.status === "error");
      desk.classList.toggle("is-selected", agent.id === selectedAgent);
      desk.querySelector(".st").textContent = agent.status_text;
      desk.title = agent.task ? `${agentName(agent.id)}: ${agent.task}` : (agent.brain_role || agent.role);
    }
    // the brain view (brain.js) reads the same state, so both views always agree
    document.dispatchEvent(new CustomEvent("dosai:state", { detail: { state, selected: selectedAgent } }));
  }

  function renderAgent() {
    const agent = agentById(selectedAgent);
    if (!agent) return;
    $("#ag-avatar").style.setProperty("--c", agent.color);
    $("#ag-avatar").dataset.agent = agent.id;
    $("#ag-avatar").classList.toggle("is-working", agent.status === "working");
    $("#ag-name").textContent = agentName(agent.id);
    $("#ag-label").textContent = agent.brain_label || agent.label;
    const doms = (state.brain?.domains || []).map((d) => ({ safety: "จป.", envi: "สิ่งแวดล้อม" }[d] || d));
    const extra = agent.id === "researcher" && doms.length ? ` · ความรู้ที่ใช้ล่าสุด: ${doms.join(" + ")}` : "";
    $("#ag-role").textContent = (agent.brain_role || agent.role) + extra;
    const statusEl = $("#ag-status");
    statusEl.textContent = agent.status_text;
    statusEl.classList.toggle("is-bad", agent.status === "error");
    $("#ag-task").textContent = agent.task || "ยังไม่มีงานในส่วนนี้";
    renderModelPick(agent);
    const lastStep = currentJob?.steps?.filter((s) => s.agent === agent.id).pop();
    $("#ag-last").textContent = lastStep
      ? `${lastStep.action}\n${(lastStep.output || "").slice(0, 400)}`.trim()
      : "ยังไม่มีผลจากส่วนนี้";
  }

  // ---------- cursor spotlight: each panel lights up where the pointer is ----------
  document.addEventListener("pointermove", (e) => {
    const panel = e.target.closest ? e.target.closest(".panel") : null;
    if (!panel) return;
    const r = panel.getBoundingClientRect();
    panel.style.setProperty("--spot-x", `${e.clientX - r.left}px`);
    panel.style.setProperty("--spot-y", `${e.clientY - r.top}px`);
  }, { passive: true });

  // ---------- confetti: pixel squares in the agents' colours when a job finishes ----------
  function celebrate() {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const colors = state?.agents.map((a) => a.color) ?? ["#22d3ee"];
    const rnd = (min, max) => min + Math.random() * (max - min);
    const layer = document.createElement("div");
    layer.className = "confetti";
    layer.setAttribute("aria-hidden", "true");
    layer.innerHTML = Array.from({ length: 90 }, () => {
      const c = colors[Math.floor(Math.random() * colors.length)];
      return `<i style="--x:${rnd(0, 100).toFixed(1)}vw;--dx:${rnd(-140, 140).toFixed(0)}px;--c:${esc(c)};` +
        `--s:${rnd(6, 11).toFixed(0)}px;--t:${rnd(1.8, 3).toFixed(2)}s;--d:${rnd(0, 0.4).toFixed(2)}s;` +
        `--r:${rnd(360, 900).toFixed(0)}deg"></i>`;
    }).join("");
    document.body.appendChild(layer);
    setTimeout(() => layer.remove(), 3600);
  }

  $("#office").addEventListener("click", (e) => {
    const desk = e.target.closest(".desk");
    if (!desk) return;
    selectedAgent = desk.dataset.agent;
    renderOffice();
    renderAgent();
  });

  // ---------- text model per agent ----------
  function renderModelPick(agent) {
    const sel = $("#ag-model");
    const note = $("#ag-model-note");
    if (!sel || !state || !agent) return;
    // สมองเดียวใช้โมเดลเดียว: ตั้งค่าได้ที่ส่วน "คิด/วางแผน" และใช้กับทุกส่วน
    const pickBox = sel.closest(".model-pick");
    if (pickBox) pickBox.hidden = agent.id !== "manager";
    if (agent.id !== "manager") return;
    const names = models?.models ?? [];
    const extra = agent.custom_model && !names.includes(agent.model) ? [agent.model] : [];
    const all = [...names, ...extra];
    const key = JSON.stringify([all, state.default_model]);
    if (sel.dataset.key !== key) {
      sel.dataset.key = key;
      sel.innerHTML = [
        `<option value="">ค่าเริ่มต้น · ${esc(state.default_model)}</option>`,
        ...all.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`),
      ].join("");
    }
    // do not overwrite the choice while the user has the list open
    if (document.activeElement !== sel) sel.value = agent.custom_model ? agent.model : "";
    const problem = modelError || models?.error || "";
    note.textContent = problem || (agent.custom_model
      ? `สมองใช้ ${agent.model} ในทุกส่วน (ตั้งค่าเอง)`
      : "ใช้ค่าเริ่มต้นของระบบ เลือกโมเดลอื่นได้จากรายการด้านบน");
    note.classList.toggle("is-bad", Boolean(problem));
  }

  async function loadModels() {
    try {
      models = await api("/api/models");
    } catch (err) {
      models = { models: [], error: err.message };
    }
    if (state) renderModelPick(agentById(selectedAgent));
  }

  $("#ag-model").addEventListener("change", async (e) => {
    try {
      await api(`/api/agents/${selectedAgent}/model`, {
        method: "PUT",
        body: JSON.stringify({ model: e.target.value }),
      });
      modelError = "";
      await loadState();
    } catch (err) {
      modelError = `ตั้งค่าไม่สำเร็จ: ${err.message}`;
      if (state) renderModelPick(agentById(selectedAgent));
    }
  });

  // ---------- journal & activity bar ----------
  function renderJournal() {
    const list = $("#journal");
    if (!state.journal.length) {
      list.innerHTML = '<li class="muted">ยังไม่มีความเคลื่อนไหว</li>';
      return;
    }
    list.innerHTML = state.journal.slice(0, 80).map((ev) => `
      <li class="ev${ev.kind === "error" ? " is-error" : ""}" style="--c:${esc(agentColor(ev.agent))}">
        <span class="dot"></span>
        <div>
          <div class="who">${esc(agentName(ev.agent))} · ${esc(ev.action)}</div>
          ${ev.detail ? `<div class="detail">${esc(ev.detail)}</div>` : ""}
        </div>
        <time>${esc(ev.time)}</time>
      </li>`).join("");
  }

  function renderActivity() {
    const ev = state.journal[0];
    $("#activity-text").textContent = ev
      ? `${agentName(ev.agent)} · ${ev.action}${ev.detail ? " — " + ev.detail : ""}`
      : "ยังไม่มีกิจกรรม";
    $("#activity-count").textContent = `${state.journal.length} events`;
  }

  // ---------- history ----------
  function renderHistory() {
    const list = $("#history");
    if (!state.jobs.length) {
      list.innerHTML = '<li class="muted">ยังไม่มีงานที่บันทึกไว้</li>';
      return;
    }
    list.innerHTML = state.jobs.map((j) => `
      <li>
        <button type="button" class="hist${j.id === selectedJobId ? " is-active" : ""}" data-id="${esc(j.id)}">
          <span class="title">${esc(j.prompt)}</span>
          <span class="muted small">${esc(KIND_TH[j.kind] || j.kind)} · ${esc(formatTime(j.created_at))} · ${esc(STATUS_TH[j.status] || j.status)}</span>
        </button>
      </li>`).join("");
  }

  $("#history").addEventListener("click", (e) => {
    const btn = e.target.closest(".hist");
    if (btn) selectJob(btn.dataset.id);
  });

  // ---------- job result ----------
  function selectJob(id) {
    selectedJobId = id;
    lastJobKey = "";
    downOpen = null;
    rateMsg = "";
    watchJob(id);
    renderHistory();
  }

  function watchJob(id) {
    clearInterval(jobTimer);
    const tick = async () => {
      try {
        const job = await api(`/api/jobs/${id}`);
        if (selectedJobId === id) renderJob(job);
        if (job.status === "done" || job.status === "error") clearInterval(jobTimer);
      } catch (err) {
        clearInterval(jobTimer);
        if (selectedJobId === id) showResultError(err.message);
      }
    };
    tick();
    jobTimer = setInterval(tick, 1500);
  }

  function renderJob(job) {
    const prevStatus = statusById.get(job.id);
    statusById.set(job.id, job.status);
    if (prevStatus && prevStatus !== "done" && job.status === "done") celebrate();
    currentJob = job;
    updateResultButtons();
    const key = JSON.stringify(job) + mode;
    if (key !== lastJobKey) {
      lastJobKey = key;
      const box = $("#result");
      const prev = box.querySelector("details");
      const wasOpen = prev ? prev.open : mode === "report";
      const chipClass = job.status === "error" ? "chip is-bad" : "chip";
      let html = `
        <div class="meta">
          <span class="${chipClass}">${esc(STATUS_TH[job.status] || job.status)}</span>
          <span class="muted">${esc(KIND_TH[job.kind] || job.kind)} · ${esc(formatTime(job.created_at))}${job.route ? " · " + esc(ROUTE_TH[job.route] || job.route) : ""}${job.calls ? ` · เรียกโมเดล ${esc(job.calls)} ครั้ง` : ""}</span>
        </div>
        <p class="prompt-echo"><b>โจทย์:</b> ${esc(job.prompt)}</p>`;
      if (job.status === "queued") html += '<p class="muted">รอคิวอยู่ ระบบจะเริ่มเมื่องานก่อนหน้าเสร็จ</p>';
      if (job.status === "running") html += '<p class="muted">สมองกำลังทำงาน...</p>';
      if (job.image) html += `<img class="result-img" src="${esc(job.image)}" alt="ภาพที่สมองสร้าง">`;
      if (job.error) html += `<div class="error">${esc(job.error)}</div>`;
      if (job.result) html += `<pre class="result-text">${esc(job.result)}</pre>`;
      if (job.status === "done") html += ratingHtml(job);
      if (job.steps.length) {
        const items = job.steps.map((s) => `
          <li>
            <div class="who">${esc(agentName(s.agent))} · ${esc(s.action)}</div>
            ${s.output ? `<pre>${esc(s.output)}</pre>` : ""}
          </li>`).join("");
        html += `<details><summary>ดูขั้นตอนการทำงาน (${job.steps.length})</summary><ol class="steps">${items}</ol></details>`;
      }
      box.innerHTML = html;
      const details = box.querySelector("details");
      if (details) details.open = wasOpen;
    }
    renderAgent();
  }

  function showResultError(message) {
    lastJobKey = "";
    currentJob = null;
    updateResultButtons();
    $("#result").innerHTML = `<div class="error">${esc(message)}</div>`;
  }

  function updateResultButtons() {
    const job = currentJob;
    $("#copy-btn").disabled = !(job && job.result);
    const save = $("#save-btn");
    const canSave = Boolean(job && (job.result || job.error));
    save.classList.toggle("disabled", !canSave);
    save.setAttribute("aria-disabled", String(!canSave));
    save.href = canSave ? `/api/jobs/${job.id}/txt` : "#";
  }

  function flash(btn, text) {
    const original = btn.dataset.label || btn.textContent;
    btn.dataset.label = original;
    btn.textContent = text;
    setTimeout(() => { btn.textContent = original; }, 1500);
  }

  $("#copy-btn").addEventListener("click", async (e) => {
    const text = currentJob?.result;
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch (_) {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    flash(e.currentTarget, "คัดลอกแล้ว");
  });

  // ---------- request form ----------
  function setMode(next) {
    mode = next;
    $$(".tab").forEach((t) => t.classList.toggle("is-active", t.dataset.mode === next));
    const cfg = MODES[next];
    $("#mode-hint").textContent = cfg.hint;
    $("#prompt-label").textContent = cfg.label;
    promptEl.placeholder = cfg.placeholder;
    $("#job-form").hidden = next === "report";
    if (next === "report" && !selectedJobId && state?.jobs.length) selectJob(state.jobs[0].id);
    updateCounter();
  }

  function updateCounter() {
    $("#counter").textContent =
      `${promptEl.value.length.toLocaleString("en-US")}/4,000 · Ctrl + Enter เพื่อส่ง`;
  }

  function updateSubmit() {
    const busy = state.jobs.some((j) => j.status === "queued" || j.status === "running");
    $("#busy-chip").hidden = !busy;
    const btn = $("#submit");
    btn.disabled = busy;
    btn.textContent = busy ? "กำลังทำงาน..." : "ส่งงาน";
  }

  $$(".tab").forEach((t) => t.addEventListener("click", () => setMode(t.dataset.mode)));
  promptEl.addEventListener("input", updateCounter);
  promptEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      $("#job-form").requestSubmit();
    }
  });

  $("#job-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const prompt = promptEl.value.trim();
    if (!prompt || mode === "report") return;
    try {
      const job = await api("/api/jobs", {
        method: "POST",
        body: JSON.stringify({ kind: mode, prompt }),
      });
      promptEl.value = "";
      updateCounter();
      selectJob(job.id);
      await loadState();
    } catch (err) {
      showResultError(`ส่งงานไม่สำเร็จ: ${err.message}`);
    }
  });

  // ---------- rating a finished job ----------
  function ratingHtml(job) {
    if (job.rating) {
      return `<div class="rate"><span class="muted">ให้คะแนนแล้ว: ${job.rating === "up" ? "👍 ดี" : "👎 ควรปรับ"}</span></div>`;
    }
    const noteBox = downOpen === job.id ? `
      <div class="rate-note">
        <textarea id="down-note" maxlength="300" placeholder="ควรปรับอะไร เช่น ให้สั้นลงและมีตัวอย่างโค้ด"></textarea>
        <button type="button" class="btn-primary" data-rate-save>บันทึกเป็นบทเรียน</button>
      </div>` : "";
    return `
      <div class="rate">
        <span class="muted">ผลงานนี้ดีไหม?</span>
        <button type="button" class="btn-ghost" data-rate="up">👍 ดี</button>
        <button type="button" class="btn-ghost" data-rate="down">👎 ควรปรับ</button>
        ${rateMsg ? `<span class="rate-msg">${esc(rateMsg)}</span>` : ""}
        ${noteBox}
      </div>`;
  }

  // Re-draw the result card but keep what the user has typed in the note box.
  function redrawResult() {
    const typed = $("#down-note")?.value;
    lastJobKey = "";
    if (currentJob) renderJob(currentJob);
    if (typed !== undefined && $("#down-note")) $("#down-note").value = typed;
  }

  async function rate(rating, note) {
    if (!currentJob) return;
    try {
      const job = await api(`/api/jobs/${currentJob.id}/rating`, {
        method: "POST",
        body: JSON.stringify({ rating, note }),
      });
      downOpen = null;
      rateMsg = "";
      renderJob(job);
      await loadState();  // the new lesson shows up right away
    } catch (err) {
      rateMsg = `บันทึกไม่สำเร็จ: ${err.message}`;
      redrawResult();
    }
  }

  $("#result").addEventListener("click", (e) => {
    const up = e.target.closest("[data-rate]");
    const save = e.target.closest("[data-rate-save]");
    if (up) {
      if (up.dataset.rate === "up") {
        rate("up", "");
        return;
      }
      downOpen = currentJob.id;
      rateMsg = "";
      redrawResult();
      $("#down-note")?.focus();
      return;
    }
    if (save) {
      const note = ($("#down-note")?.value || "").trim();
      if (!note) {
        rateMsg = "พิมพ์สั้น ๆ ก่อนว่าควรปรับอะไร";
        redrawResult();
        $("#down-note")?.focus();
        return;
      }
      rate("down", note);
    }
  });

  // ---------- team lessons & developer proposals ----------
  function renderLessons() {
    const list = $("#lessons");
    if (!state.lessons.length) {
      list.innerHTML = '<li class="muted">ยังไม่มีบทเรียน สมองจะจำจากงานที่เสร็จและจากคะแนนของคุณ</li>';
      return;
    }
    list.innerHTML = state.lessons.map((l) => `
      <li class="item">
        <p class="item-text">${esc(l.text)}</p>
        <div class="item-foot">
          <span class="muted small">${esc(SOURCE_TH[l.source] || l.source)} · ${esc(formatTime(l.created_at))}</span>
          <button type="button" class="link-btn" data-del-lesson="${esc(l.id)}">ลบ</button>
        </div>
      </li>`).join("");
  }

  function renderProposals() {
    const review = state.review || { status: "idle", error: "" };
    const busy = review.status === "queued" || review.status === "running";
    $("#review-btn").disabled = busy || !state.lessons.length;
    const notes = {
      queued: "รอให้งานก่อนหน้าเสร็จ แล้วสมองจะเริ่มทบทวน",
      running: "สมองกำลังทบทวนบทเรียน...",
      error: `ทบทวนไม่สำเร็จ: ${review.error}`,
      done: "เสนอแล้ว ข้อเสนอที่ยังไม่อนุมัติจะยังไม่ถูกใช้",
    };
    $("#review-note").textContent = notes[review.status]
      || (state.lessons.length ? "" : "ยังไม่มีบทเรียนให้ทบทวน");

    const list = $("#proposals");
    if (!state.proposals.length) {
      list.innerHTML = '<li class="muted">ยังไม่มีข้อเสนอ กดปุ่มด้านบนเพื่อให้สมองทบทวนบทเรียน</li>';
      return;
    }
    list.innerHTML = state.proposals.map((p) => {
      const actions = p.status === "pending"
        ? `<button type="button" class="btn-ghost" data-decide="approved" data-id="${esc(p.id)}">อนุมัติ</button>
           <button type="button" class="link-btn" data-decide="rejected" data-id="${esc(p.id)}">ไม่ใช้</button>`
        : `<button type="button" class="link-btn" data-del-proposal="${esc(p.id)}">ลบ</button>`;
      return `
      <li class="item is-${esc(p.status)}">
        <p class="item-text"><b>${esc(agentName(p.agent))}</b> · ${esc(p.note)}</p>
        <div class="item-foot">
          <span class="muted small">${esc(PROPOSAL_TH[p.status] || p.status)}</span>
          <span class="item-actions">${actions}</span>
        </div>
      </li>`;
    }).join("");
  }

  $("#review-btn").addEventListener("click", async () => {
    try {
      await api("/api/review", { method: "POST" });
    } catch (err) {
      $("#review-note").textContent = err.message;
    }
    await loadState();
  });

  $("#lessons").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-del-lesson]");
    if (!btn) return;
    try {
      await api(`/api/lessons/${btn.dataset.delLesson}`, { method: "DELETE" });
    } catch (err) {
      $("#review-note").textContent = err.message;
    }
    await loadState();
  });

  $("#proposals").addEventListener("click", async (e) => {
    const decide = e.target.closest("[data-decide]");
    const del = e.target.closest("[data-del-proposal]");
    if (!decide && !del) return;
    try {
      if (decide) {
        await api(`/api/proposals/${decide.dataset.id}`, {
          method: "PUT",
          body: JSON.stringify({ status: decide.dataset.decide }),
        });
      } else {
        await api(`/api/proposals/${del.dataset.delProposal}`, { method: "DELETE" });
      }
    } catch (err) {
      $("#review-note").textContent = err.message;
    }
    await loadState();
  });

  // ---------- status polling ----------
  function setChip(sel, ok, text, error) {
    const el = $(sel);
    el.textContent = `${text} · ${ok ? "พร้อม" : "ยังไม่พร้อม"}`;
    el.classList.toggle("is-bad", !ok);
    el.title = error || "";
  }

  async function loadHealth() {
    try {
      const h = await api("/api/health");
      setChip("#chip-llm", h.llm.ok, `โมเดลข้อความ: ${h.llm.model}`, h.llm.error);
      setChip("#chip-img", h.image.ok, `ComfyUI: ${h.image.ckpt}`, h.image.error);
      document.dispatchEvent(new CustomEvent("dosai:health", { detail: h }));
      $("#model-line").textContent = [
        h.llm.ok ? "โมเดลข้อความพร้อมใช้งาน" : (h.llm.error || "โมเดลข้อความยังไม่พร้อม"),
        h.image.ok ? "ComfyUI พร้อม" : (h.image.error || "ComfyUI ยังไม่พร้อม"),
        "ประมวลผลในเครื่อง",
      ].join(" · ");
    } catch (err) {
      setChip("#chip-llm", false, "โมเดลข้อความ", err.message);
      setChip("#chip-img", false, "ComfyUI", err.message);
    }
  }

  async function loadState() {
    try {
      state = await api("/api/state");
    } catch (err) {
      $("#activity-text").textContent = `เชื่อมต่อเซิร์ฟเวอร์ไม่ได้: ${err.message}`;
      return;
    }
    renderOffice();
    renderAgent();
    renderJournal();
    renderActivity();
    renderHistory();
    renderLessons();
    renderProposals();
    updateSubmit();
    if (!selectedJobId && state.jobs.length) selectJob(state.jobs[0].id);
  }

  $("#reload-btn").addEventListener("click", loadState);

  setMode("assign");
  loadHealth();
  loadState();
  setInterval(loadState, 1500);
  setInterval(loadHealth, 15000);
  loadModels();
  setInterval(loadModels, 15000);
})();
