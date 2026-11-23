"use strict";
// Pointhop search page. Everything the page shows is rendered from `state`
// by render(); click and change handling is delegated, so re-rendering never
// needs to rebind anything.

// ---------------------------------------------------------------- helpers

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = n => "$" + Math.round(n).toLocaleString();
const num = n => Math.round(n).toLocaleString();
const plural = (n, word) => `${n} ${word}${n > 1 ? "s" : ""}`;
const today = () => new Date().toISOString().slice(0, 10);

const fmtTime = iso => iso.slice(11, 16);
const fmtDay = iso => new Date(iso.slice(0, 10) + "T12:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
const hourOf = iso => +iso.slice(11, 13) + +iso.slice(14, 16) / 60;
function hm(min) { const h = Math.floor(min / 60), m = min % 60; return (h ? h + "h " : "") + (m ? m + "m" : ""); }
function ago(iso) {
  const h = (Date.now() - new Date(iso).getTime()) / 36e5;
  if (!isFinite(h)) return "";
  return "checked " + (h < 1 ? "under 1h" : h < 48 ? Math.round(h) + "h" : Math.round(h / 24) + " days") + " ago";
}

// localStorage can be missing or full (private windows); the page works without it.
const saved = {
  get(key) { try { return JSON.parse(localStorage.getItem(key)); } catch (e) { return null; } },
  set(key, val) { try { localStorage.setItem(key, JSON.stringify(val)); } catch (e) { /* not saved */ } },
};

async function postJSON(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || data.message || "Request failed");
  return data;
}

// ---------------------------------------------------------------- state

const PAGE_SIZE = 40;
const FILTER_DEFAULT = { sort: "value", depFrom: 0, depTo: 24, arrFrom: 0, arrTo: 24, maxLay: "any" };
const KEYS = { form: "pointhop-form", filter: "pointhop-filter", bonuses: "pointhop-bonuses" };

const state = {
  meta: null,           // programs, card currencies, airports: from /api/meta
  form: null,           // the form as sent with the last search
  result: null,         // the last search result
  tab: "all",           // payment-type tab
  day: "all",           // flexible dates: the departure day shown
  shown: PAGE_SIZE,     // how many trips are listed
  filter: { ...FILTER_DEFAULT },
  refreshMsg: "",
  // Round trips
  dir: "out",           // which direction the list shows: "out" or "back"
  pick: null,           // { out, back }: keys of the chosen trips
  pairs: {},            // priced pairs from /api/pair, by pairKey (null while pricing)
};

const progName = k => state.meta.programs[k]?.name ?? k;
const progShort = k => state.meta.programs[k]?.short ?? k;
const curName = k => state.meta.programs[k]?.name ?? state.meta.transfers[k]?.name ?? k;
const cardShort = k => state.meta.transfers[k]?.short ?? k;

// ---------------------------------------------------------------- trips

const kindOf = t => (t.payment_type === "points" ? (t.self_transfers ? "points2" : "points1") : t.payment_type);
const longestLayover = t => Math.max(0, ...t.layovers.map(l => l.minutes));
const routeOf = t => [t.tickets[0].segments[0].origin, ...t.tickets.map(x => x.segments.at(-1).destination)].join(" → ");
const milesText = miles => Object.entries(miles).map(([p, m]) => num(m) + " " + progShort(p) + " " + (state.meta.programs[p]?.unit ?? "miles"));

// A trip's identity across searches (so a refresh keeps your round-trip choices).
const keys = new WeakMap();
function tripKey(t) {
  if (!keys.has(t)) keys.set(t, t.tickets.map(o => o.segments.map(s => s.flight_no + "@" + s.depart).join("+") + "|" + (o.program || "cash")).join(" / "));
  return keys.get(t);
}
const pairKey = (a, b) => tripKey(a) + "||" + tripKey(b);

const isRoundTrip = () => Boolean(state.result?.return);
const dirData = () => (state.dir === "back" && isRoundTrip() ? state.result.return : state.result);
const tabTrips = k => (k === "all" ? dirData().trips : dirData().trips.filter(t => kindOf(t) === k));
function pickedTrip(dir) {
  const key = state.pick?.[dir];
  if (!key || !isRoundTrip()) return null;
  return (dir === "back" ? state.result.return.trips : state.result.trips).find(t => tripKey(t) === key) || null;
}
function bestPairKeys() {
  const bp = state.result.best_pair;
  return bp ? { out: tripKey(state.result.trips[bp.out]), back: tripKey(state.result.return.trips[bp.back]) } : null;
}

const SORTS = {
  value: ["Best value", t => t.effective_usd],
  cash: ["Least cash", t => t.cash_usd],
  points: ["Fewest points", t => Object.values(t.miles_by_program).reduce((a, b) => a + b, 0)],
  ppv: ["Best value per point", t => (t.points_value ? -t.points_value.cpp : Infinity)],
  depart: ["Earliest departure", t => t.depart],
  departLate: ["Latest departure", t => -Date.parse(t.depart)],
  arrive: ["Earliest arrival", t => t.arrive],
  duration: ["Shortest trip", t => t.travel_minutes],
  layover: ["Shortest layover", t => longestLayover(t)],
};

function passes(t, { anyDay = false } = {}) {
  const f = state.filter;
  if (!anyDay && state.day !== "all" && t.depart.slice(0, 10) !== state.day) return false;
  const dep = hourOf(t.depart), arr = hourOf(t.arrive);
  if (dep < f.depFrom || dep >= f.depTo) return false;
  if (arr < f.arrFrom || arr >= f.arrTo) return false;
  if (f.maxLay === "noovernight") return !t.layovers.some(l => l.overnight);
  return f.maxLay === "any" || longestLayover(t) <= +f.maxLay * 60;
}

function sorted(list) {
  const key = (SORTS[state.filter.sort] ?? SORTS.value)[1];
  return [...list].sort((a, b) => {
    const x = key(a), y = key(b);
    return (x < y ? -1 : x > y ? 1 : 0) || a.effective_usd - b.effective_usd;
  });
}

// ---------------------------------------------------------------- settings panel

function bonusState() { return { off: [], custom: [], ...(saved.get(KEYS.bonuses) || {}) }; }
function allBonuses() {
  const st = bonusState(), now = today();
  return [...state.meta.default_bonuses, ...st.custom].map(b => ({ ...b, on: !st.off.includes(b.id), expired: b.ends && b.ends < now }));
}
const activeBonuses = () => allBonuses().filter(b => b.on && !b.expired);

function updateBonuses(change) {
  const st = bonusState();
  change(st);
  saved.set(KEYS.bonuses, st);
  renderBonuses();
  updatePlaceholders();
}

function renderBonuses() {
  const list = allBonuses().filter(b => !b.expired);
  $("#bonuses").innerHTML = list.length ? list.map(b => `<div class="brow ${b.on ? "" : "off"}">
      <input type="checkbox" data-bonus="${esc(b.id)}" ${b.on ? "checked" : ""}>
      <span><b>${esc(cardShort(b.card))} → ${esc(progShort(b.program))}</b> +${b.bonus}%${b.ends ? " · until " + fmtDay(b.ends + "T00:00") : ""}</span>
      ${String(b.id).startsWith("my-") ? `<button type="button" class="bdel" data-bdel="${esc(b.id)}">Remove</button>` : ""}</div>`).join("")
    : `<p class="hint">No bonuses running right now.</p>`;
}

function setUpBonusForm() {
  const cardSel = $("#nb-card"), progSel = $("#nb-prog");
  cardSel.innerHTML = Object.keys(state.meta.transfers).map(k => `<option value="${k}">${esc(cardShort(k))}</option>`).join("");
  const fillProgs = () => {
    progSel.innerHTML = Object.keys(state.meta.transfers[cardSel.value].partners)
      .map(p => `<option value="${p}">${esc(progShort(p))}</option>`).join("");
  };
  cardSel.onchange = fillProgs;
  fillProgs();
  $("#nb-add").onclick = () => {
    const pct = +$("#nb-pct").value;
    if (!(pct > 0)) { $("#nb-pct").focus(); return; }
    const bonus = { id: "my-" + Date.now(), card: cardSel.value, program: progSel.value, bonus: pct, ends: $("#nb-ends").value || null };
    $("#nb-pct").value = "";
    $("#nb-ends").value = "";
    updateBonuses(st => st.custom.push(bonus));
  };
  $("#bonuses").addEventListener("change", e => {
    const id = e.target.dataset.bonus;
    if (id) updateBonuses(st => { st.off = e.target.checked ? st.off.filter(i => i !== id) : [...new Set([...st.off, id])]; });
  });
  $("#bonuses").addEventListener("click", e => {
    const id = e.target.dataset.bdel;
    if (id) updateBonuses(st => { st.custom = st.custom.filter(b => b.id !== id); });
  });
}

function renderPrograms() {
  const { programs, transfers } = state.meta;
  const mine = ["united", "delta", "virgin", "flyingblue"];
  const reachable = new Set([...mine, ...Object.values(transfers).flatMap(c => Object.keys(c.partners))]);
  const rank = k => (mine.includes(k) ? 0 : reachable.has(k) ? 1 : 2);
  const ordered = Object.entries(programs).sort(([a, pa], [b, pb]) => rank(a) - rank(b) || pa.name.localeCompare(pb.name));
  const head = cls => `<div class="prow head ${cls}"><span>Program</span><span>¢ value</span><span>Balance</span><span>Show</span></div>`;
  const rows = ordered.map(([k, p]) => `<div class="prow ${rank(k) === 2 ? "extra" : ""}" data-row="${k}">
      <span class="pname" title="${esc(p.name)}">${esc(p.name)}${rank(k) === 2 ? " <small>· no card transfers</small>" : ""}</span>
      <input data-cpp="${k}" type="number" step="0.05" min="0" placeholder="${p.default_cpp}" aria-label="${esc(p.short)} value in cents">
      <input data-bal="${k}" type="number" min="0" step="1000" placeholder="—" aria-label="${esc(p.short)} balance">
      <span class="show"><input data-show="${k}" type="checkbox" checked aria-label="Show ${esc(p.short)}"></span></div>`);
  $("#programs").innerHTML = head("") + head("second") + rows.join("");

  const extra = ordered.filter(([k]) => rank(k) === 2).length;
  const more = $("#moreprog");
  const label = () => {
    more.textContent = $("#programs").classList.contains("all") ? "Show fewer programs" : `Show ${extra} more programs (no Chase or Capital One transfers)`;
  };
  more.onclick = () => { $("#programs").classList.toggle("all"); label(); };
  label();

  $("#cards").innerHTML = Object.entries(transfers).map(([k, c]) => {
    const odd = Object.entries(c.partners).filter(([, r]) => r !== 1).map(([p, r]) => `${progShort(p)} ${Math.round(r * 1000)}`);
    const note = odd.length ? `1,000 → ${odd.join(", ")}; others 1:1` : "all partners 1:1";
    return `<div class="card-row" title="${esc(note)}"><span class="pname">${esc(c.name)}</span>
      <label class="sm">¢ value <input data-cpp="${k}" type="number" step="0.05" min="0" placeholder="${c.default_cpp}"></label>
      <label class="sm">Balance <input data-bal="${k}" type="number" min="0" step="1000" placeholder="—"></label></div>`;
  }).join("");
}

function showProgram(el) { el.closest(".prow").classList.toggle("off", !el.checked); }

/** Cents per mile a program costs you: the cheapest card transfer into it (after bonuses). */
function estimatedCpp(program) {
  const cardValue = k => +($(`[data-cpp="${k}"]`)?.value || state.meta.transfers[k].default_cpp);
  const bonuses = activeBonuses();
  let best = null;
  for (const [k, c] of Object.entries(state.meta.transfers)) {
    const base = c.partners[program];
    if (!base) continue;
    const bonus = Math.max(0, ...bonuses.filter(b => b.card === k && b.program === program).map(b => +b.bonus));
    const rate = cardValue(k) / (base * (1 + bonus / 100));
    if (best == null || rate < best) best = rate;
  }
  return best ?? state.meta.programs[program]?.default_cpp ?? 1.2;
}

function yourCpp(program) {
  const el = $(`[data-cpp="${program}"]`);
  return el?.value ? +el.value : estimatedCpp(program);
}

function updatePlaceholders() {
  for (const el of $$(".prow [data-cpp]")) el.placeholder = (+estimatedCpp(el.dataset.cpp).toFixed(2)).toString();
}

function summarize() {
  const bal = $$("[data-bal]").filter(el => +el.value > 0).length;
  const off = $$("[data-show]").filter(el => !el.checked).length;
  const bits = [];
  if (bal) bits.push(`${plural(bal, "balance")} entered`);
  if (off) bits.push(`${plural(off, "program")} hidden`);
  $("#setsum").textContent = bits.length ? "· " + bits.join(" · ") : "";
}

// ---------------------------------------------------------------- the search form

function restoreForm() {
  const form = saved.get(KEYS.form) || {};
  const inMonth = new Date();
  inMonth.setDate(inMonth.getDate() + 30);
  form.date = form.date && form.date >= today() ? form.date : inMonth.toISOString().slice(0, 10);
  for (const el of $$("input[name], select[name]")) if (form[el.name] != null) el.value = form[el.name];
  for (const el of $$("[data-cpp]")) el.value = form.cpp?.[el.dataset.cpp] ?? "";
  for (const el of $$("[data-bal]")) el.value = form.balances?.[el.dataset.bal] ?? "";
  const hidden = form.hide_programs ?? state.meta.hidden_by_default;
  for (const el of $$("[data-show]")) {
    el.checked = !hidden.includes(el.dataset.show);
    showProgram(el);
  }
  state.filter = { ...FILTER_DEFAULT, ...(saved.get(KEYS.filter) || {}) };
}

/** Keep the return date on or after the departure date; × clears it (one way). */
function setUpReturnDate() {
  const depart = $("[name=date]"), ret = $("[name=return_date]");
  const sync = () => {
    ret.min = depart.value;
    if (ret.value && depart.value && ret.value < depart.value) ret.value = "";
    $("#noreturn").hidden = !ret.value;
  };
  depart.addEventListener("change", sync);
  ret.addEventListener("input", sync);
  $("#noreturn").onclick = () => { ret.value = ""; sync(); };
  sync();
}

function readForm() {
  const f = {};
  for (const el of $$("input[name], select[name]")) f[el.name] = el.value;
  f.hubs = (f.hubs || "").split(/[ ,]+/).filter(Boolean);
  f.cpp = {};
  f.balances = {};
  for (const el of $$("[data-cpp]")) if (el.value) f.cpp[el.dataset.cpp] = el.value;
  for (const el of $$("[data-bal]")) if (el.value) f.balances[el.dataset.bal] = el.value;
  f.bonuses = activeBonuses().map(({ card, program, bonus, ends }) => ({ card, program, bonus, ends }));
  f.hide_programs = $$("[data-show]").filter(el => !el.checked).map(el => el.dataset.show);
  return f;
}

async function runSearch(quiet) {
  const f = readForm();
  state.form = f;
  saved.set(KEYS.form, { ...f, hubs: f.hubs.join(", ") });
  const go = $("#go");
  go.disabled = true;
  go.textContent = "Searching…";
  if (!quiet) $("#out").innerHTML = `<div class="empty">Searching direct tickets and connection cities${f.return_date ? " in both directions (about twice as long as one way)" : ""}…</div>`;
  try {
    const result = await postJSON("/api/search", f);
    const before = state.result && state.pick;
    state.result = result;
    if (isRoundTrip()) {
      // Keep the trips you chose if they're still there (after a refresh); otherwise start from the best pair.
      const best = bestPairKeys();
      const has = (list, k) => list.some(t => tripKey(t) === k);
      state.pick = {
        out: before && has(result.trips, before.out) ? before.out : best?.out ?? null,
        back: before && has(result.return.trips, before.back) ? before.back : best?.back ?? null,
      };
      if (best) state.pairs[best.out + "||" + best.back] = result.best_pair;
    } else {
      state.pick = null;
      state.dir = "out";
    }
    render();
  } catch (err) {
    $("#out").innerHTML = `<div class="error">${esc(err.message)}</div>`;
  } finally {
    go.disabled = false;
    go.textContent = "Search";
  }
}

async function refreshPoints() {
  const visible = sorted(tabTrips(state.tab).filter(t => passes(t))).slice(0, state.shown);
  const ids = [...new Set(visible.flatMap(t => t.tickets).filter(o => o.program && o.ref).map(o => o.ref))].slice(0, 25);
  if (!ids.length) return;
  const btn = $("#refresh");
  btn.disabled = true;
  btn.textContent = `Asking seats.aero to recheck ${ids.length} prices… (up to a minute)`;
  try {
    const res = await postJSON("/api/refresh", { ids });
    state.refreshMsg = res.message || "";
    if (res.ok) await runSearch(true); else render();
  } catch (err) {
    state.refreshMsg = "Refresh failed: " + err.message;
    render();
  }
}

async function pricePair() {
  const a = pickedTrip("out"), b = pickedTrip("back");
  if (!a || !b) return;
  const key = pairKey(a, b);
  if (key in state.pairs) return;
  state.pairs[key] = null;
  try {
    state.pairs[key] = await postJSON("/api/pair", { out: a, back: b, form: state.form });
    if (pickedTrip("out") === a && pickedTrip("back") === b) render();
  } catch (e) {
    delete state.pairs[key];   // try again on the next render
  }
}

// ---------------------------------------------------------------- results

function render() {
  const d = dirData();
  const tabs = [["all", "All trips"], ["points1", "Points, one ticket"], ["points2", "Points + points"], ["mixed", "Cash + points"], ["cash", "Cash only"]];
  const tabHtml = tabs.map(([k, label]) => {
    const list = tabTrips(k).filter(t => passes(t));
    const sub = list.length ? "from " + money(Math.min(...list.map(t => t.effective_usd))) : "none found";
    return `<button class="tab ${state.tab === k ? "on" : ""}" data-tab="${k}">${label}<small>${sub}</small></button>`;
  }).join("");
  const all = tabTrips(state.tab);
  const trips = sorted(all.filter(t => passes(t)));
  const hiddenByFilter = all.length - trips.length;
  const notes = [`${num(d.total_found)} combinations from ${d.routes_checked.length} routes`, `${d.requests} searches`];
  if (d.errors.length) notes.push(`some searches failed (details below)`);

  $("#out").innerHTML = `${roundTripHtml()}<div class="tabs">${tabHtml}</div>
    ${dayStrip()}
    ${filterBar()}
    <div class="meta">${esc(notes.join(" · "))}. Prices count points at your value per point.${hiddenByFilter ? ` ${hiddenByFilter} trips hidden by filters.` : ""}</div>
    ${d.errors.length ? `<div class="meta" style="color:var(--warn)">${d.errors.map(esc).join("<br>")}</div>` : ""}
    ${(d.notes || []).length ? `<div class="meta">${d.notes.map(esc).join("<br>")}</div>` : ""}
    ${refreshBar(trips)}
    ${trips.length ? trips.slice(0, state.shown).map(tripHtml).join("") : `<div class="empty">${hiddenByFilter ? "No trips match these filters. Try widening the times or layover." : emptyMessage()}</div>`}
    ${trips.length > state.shown ? `<button type="button" class="tab" id="moreres" style="width:100%;text-align:center">Show more (${trips.length - state.shown} left)</button>` : ""}`;
  pricePair();
}

function dayStrip() {
  if (!state.form || +state.form.flex_days === 0) return "";
  const byDay = {};
  for (const t of tabTrips(state.tab).filter(t => passes(t, { anyDay: true }))) {
    const d = t.depart.slice(0, 10);
    byDay[d] = Math.min(byDay[d] ?? Infinity, t.effective_usd);
  }
  const days = Object.keys(byDay).sort();
  if (!days.length) return "";
  const low = Math.min(...Object.values(byDay));
  const chosen = state.dir === "back" ? state.form.return_date : state.form.date;
  const btn = (d, label, price) => `<button type="button" class="day ${state.day === d ? "on" : ""} ${price === low ? "low" : ""}" data-day="${d}">${label}<b>${price == null ? "Any" : money(price)}</b></button>`;
  return `<div class="days">${btn("all", "All dates", null)}${days.map(d =>
    btn(d, new Date(d + "T12:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" }) + (d === chosen ? " •" : ""), byDay[d])).join("")}</div>`;
}

function hourOptions(selected, isEnd) {
  const out = [];
  for (let h = isEnd ? 1 : 0; h <= (isEnd ? 24 : 23); h++) {
    out.push(`<option value="${h}" ${h === selected ? "selected" : ""}>${h === 24 ? "24:00" : String(h).padStart(2, "0") + ":00"}</option>`);
  }
  return out.join("");
}

function filterBar() {
  const f = state.filter;
  const sortOpts = Object.entries(SORTS).map(([k, [label]]) => `<option value="${k}" ${f.sort === k ? "selected" : ""}>${label}</option>`).join("");
  const lay = [["any", "Any"], ["3", "Up to 3h"], ["5", "Up to 5h"], ["8", "Up to 8h"], ["12", "Up to 12h"], ["noovernight", "No overnight"]]
    .map(([v, l]) => `<option value="${v}" ${String(f.maxLay) === v ? "selected" : ""}>${l}</option>`).join("");
  const changed = JSON.stringify(f) !== JSON.stringify(FILTER_DEFAULT);
  return `<div class="filters">
    <label>Sort by <select data-f="sort">${sortOpts}</select></label>
    <label>Departs <span class="pair"><select data-f="depFrom">${hourOptions(f.depFrom)}</select>to<select data-f="depTo">${hourOptions(f.depTo, true)}</select></span></label>
    <label>Arrives <span class="pair"><select data-f="arrFrom">${hourOptions(f.arrFrom)}</select>to<select data-f="arrTo">${hourOptions(f.arrTo, true)}</select></span></label>
    <label>Layover <select data-f="maxLay">${lay}</select></label>
    ${changed ? `<button type="button" class="linkbtn" id="resetf" style="padding-bottom:6px">Reset</button>` : ""}
  </div>`;
}

function emptyMessage() {
  const oneTicket = state.form && String(state.form.max_tickets) === "1";
  if (state.tab === "mixed" && oneTicket)
    return "Cash + points trips need at least two tickets: one paid in cash, one in points. Set <b>Separate tickets</b> to <b>Up to 1 self-transfer</b> and search again.";
  if (state.tab === "points2" && oneTicket)
    return "Points + points trips are two award tickets joined together (for example 25k to London, then 25k London → New York). Set <b>Separate tickets</b> to <b>Up to 1 self-transfer</b> and search again.";
  return "No trips of this kind. Try more self-transfers, a different date, or other connection cities.";
}

function refreshBar(trips) {
  const awards = trips.flatMap(t => t.tickets).filter(o => o.program && o.ref);
  const msg = state.refreshMsg ? `<span class="meta" style="margin:0">${esc(state.refreshMsg)}</span>` : "";
  if (!awards.length) return msg ? `<div style="margin-bottom:10px">${msg}</div>` : "";
  return `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
    <button class="tab" id="refresh" style="padding:6px 12px">↻ Refresh points prices on this tab</button>${msg}</div>`;
}

function roundTripHtml() {
  if (!isRoundTrip()) return "";
  const { result, form } = state;
  const from = list => list.length ? "from " + money(Math.min(...list.map(t => t.effective_usd))) : "none found";
  const o = form.origin.toUpperCase(), dst = form.destination.toUpperCase();
  const dirs = `<div class="dirs">
    <button class="dir ${state.dir === "out" ? "on" : ""}" data-dir="out"><b>Outbound · ${esc(o)} → ${esc(dst)}</b><small>${fmtDay(form.date + "T00:00")} · ${from(result.trips)}</small></button>
    <button class="dir ${state.dir === "back" ? "on" : ""}" data-dir="back"><b>Return · ${esc(dst)} → ${esc(o)}</b><small>${fmtDay(form.return_date + "T00:00")} · ${from(result.return.trips)}</small></button>
  </div>`;

  const a = pickedTrip("out"), b = pickedTrip("back");
  const leg = (dir, t, label) => `<div><span class="lbl">${label}</span>${t
    ? `${money(t.effective_usd)} · ${fmtDay(t.depart)} ${fmtTime(t.depart)} · ${esc(routeOf(t))} ${state.dir !== dir ? `<button type="button" data-goto="${dir}">change</button>` : ""}`
    : `none chosen ${state.dir !== dir ? `<button type="button" data-goto="${dir}">choose</button>` : "· pick one below"}`}</div>`;
  let head, extra = "";
  if (a && b) {
    const p = state.pairs[pairKey(a, b)];
    const parts = [];
    if (p) {
      if (p.cash_usd) parts.push(money(p.cash_usd) + " cash");
      parts.push(...milesText(p.miles_by_program));
      parts.push(p.nights >= 1 ? `${plural(p.nights, "night")} there` : `${hm(Math.max(0, Math.round(p.hours_there * 60))) || "0m"} there`);
    }
    head = `<span class="price">${money(a.effective_usd + b.effective_usd)}</span><b>Round trip</b>
      ${p && p.affordable === false ? `<span class="badge b-short">Not enough points for both</span>` : ""}
      <span class="breakdown">${esc(parts.join(" · ") || "pricing…")}</span>`;
    if (p && !p.fits) extra += `<div class="clash">This return leaves before, or too soon after, the outbound lands. Choose a later return or an earlier outbound.</div>`;
    if (p) extra += fundHtml(p, "both directions");
    const best = bestPairKeys();
    if (best && (best.out !== tripKey(a) || best.back !== tripKey(b)))
      extra += `<div class="fund"><button type="button" class="linkbtn" id="bestpair" style="padding:0">Go back to the best combination (${money(result.best_pair.effective_usd)})</button></div>`;
  } else {
    head = `<b>Round trip</b><span class="breakdown">${result.trips.length && result.return.trips.length ? "Choose an outbound and a return trip." : "No trips found in one direction; try other dates or more self-transfers."}</span>`;
  }
  return `<div class="rt"><div class="rt-head">${head}</div>
    <div class="rt-legs">${leg("out", a, "Outbound")}${leg("back", b, "Return")}</div>${extra}
    <div class="fund">Booked as separate one-way tickets. A round-trip cash ticket on one airline is sometimes cheaper, so check the airline too.</div>
  </div>${dirs}`;
}

function fundHtml(t, what) {
  const forWhat = what ? " for " + what : "";
  if (t.affordable === false)
    return `<div class="fund" style="color:var(--warn)">Not enough points${forWhat}: short ${Object.entries(t.shortfall).map(([p, n]) => num(n) + " " + esc(progName(p))).join(", ")}</div>`;
  if (!t.funding_plan.length) return "";
  const steps = t.funding_plan.map(s => s.use === s.into
    ? `use ${num(s.points)} ${esc(progName(s.into))}`
    : `transfer ${num(s.points)} ${esc(curName(s.use))} → ${esc(progName(s.into))}${s.bonus ? ` <span class="bonus">(+${s.bonus}% bonus: you get ${num(s.receives)})</span>` : ""}`);
  return `<div class="fund">How to pay${forWhat}: ` + steps.join("; ") + `</div>`;
}

function ticketValue(o) {
  if (o.cash_equiv == null) return "";
  const mine = yourCpp(o.program), got = o.cpp_achieved;
  const color = got >= mine * 1.25 ? "var(--accent)" : got < mine * 0.9 ? "var(--warn)" : "var(--ink)";
  const tip = got < mine * 0.9 ? " · pay cash for this one" : "";
  return `<br>cash ${money(o.cash_equiv)}${o.cash_equiv_same_flight ? " for this flight" : " (cheapest nonstop that day)"} · <b style="color:${color}">${got.toFixed(1)}¢/pt${tip}</b>`;
}

function pointsValueHtml(t) {
  const v = t.points_value;
  if (!v) return "";
  const ratio = v.your_cpp ? v.cpp / v.your_cpp : 1;
  const [cls, verdict] = ratio >= 1.25 ? ["great", "Great use of points"] : ratio >= 0.9 ? ["fair", "Fair use of points"] : ["poor", "Poor use of points: paying cash is the better deal"];
  const saving = v.savings >= 0 ? `about ${money(v.savings)} better than your valuation` : `about ${money(-v.savings)} worse than your valuation`;
  const partial = v.complete ? "" : " (some points tickets had no cash price to compare)";
  return `<div class="pv ${cls}"><b>${verdict}.</b> These points tickets cost ${money(v.cash_for_points_tickets)} in cash, so your points are worth <b>${v.cpp.toFixed(1)}¢</b> each here, vs the ${v.your_cpp.toFixed(1)}¢ you value them at: ${saving}${partial}.</div>`;
}

function ticketHtml(o) {
  const details = [`+ ${money(o.cash_usd)} taxes`];
  if (o.seats_left) details.push(o.seats_left + " left");
  if (o.source.startsWith("Sample")) details.push(`<b style="color:var(--cash)">sample price</b>`);
  if (o.updated_at) details.push(ago(o.updated_at));
  if (o.bonus) details.push(`<span class="bonus">+${o.bonus.pct}% ${esc(cardShort(o.bonus.card))} transfer bonus</span>`);
  const pay = o.program
    ? `${num(o.miles)} ${esc(progShort(o.program))}<span>${details.join(" · ")}${ticketValue(o)}</span>`
    : `${money(o.cash_usd)} cash<span>${esc(o.source)}</span>`;
  const segs = o.segments.map(s => `<div class="seg"><code>${esc(s.flight_no)}</code>${esc(s.origin)} ${fmtTime(s.depart)} → ${esc(s.destination)} ${fmtTime(s.arrive)} <span style="color:var(--muted)">· ${fmtDay(s.depart)}</span></div>`).join("");
  // Some sources give one segment for a ticket with stops; say how many there are.
  const unlisted = o.stops - (o.segments.length - 1);
  const stopNote = unlisted > 0 ? `<div class="seg" style="color:var(--muted)">${plural(o.stops, "stop")} on this ticket</div>` : "";
  return `<div class="ticket"><div class="pay">${pay}</div><div>${segs}${stopNote}</div><a href="${esc(o.booking_url)}" target="_blank" rel="noopener">Book ↗</a></div>`;
}

function layoverHtml(l) {
  const warnings = l.warnings.slice(1).map(w => `<div class="w">${esc(w)}</div>`).join("");
  return `<div class="lay"><b>${hm(l.minutes)} in ${esc(l.airport)}</b>${l.overnight ? " · overnight" : ""} · separate tickets, re-check bags${warnings}</div>`;
}

function tripHtml(t) {
  const parts = [];
  if (t.cash_usd) parts.push(money(t.cash_usd) + (t.payment_type === "points" ? " taxes" : " cash"));
  parts.push(...milesText(t.miles_by_program));
  const badge = { points1: "Points", points2: "Points + points", cash: "Cash", mixed: "Cash + points" }[kindOf(t)];
  const tickets = t.self_transfers ? plural(t.self_transfers, "self-transfer") : "one ticket";
  const body = t.tickets.map((o, i) => ticketHtml(o) + (t.layovers[i] ? layoverHtml(t.layovers[i]) : "")).join("");

  let pick = "", clash = "", chosen = false;
  if (isRoundTrip()) {
    chosen = state.pick?.[state.dir] === tripKey(t);
    pick = `<button type="button" class="pick ${chosen ? "on" : ""}" data-pick="${dirData().trips.indexOf(t)}">${chosen ? "✓ Chosen" : state.dir === "out" ? "Choose outbound" : "Choose return"}</button>`;
    const other = pickedTrip(state.dir === "out" ? "back" : "out");
    if (other && (state.dir === "out" ? t.arrive > other.depart : t.depart < other.arrive))
      clash = `<div class="clash">${state.dir === "out" ? "Lands after your chosen return leaves." : "Leaves before your chosen outbound lands."}</div>`;
  }

  return `<div class="trip ${chosen ? "chosen" : ""}">
    <div class="trip-head">
      <span class="price">${money(t.effective_usd)}</span>
      <span class="badge b-${t.payment_type}">${badge}</span>
      ${state.form && +state.form.flex_days ? `<span class="datechip">${fmtDay(t.depart)}</span>` : ""}
      ${t.affordable === false ? `<span class="badge b-short">Not enough points</span>` : ""}
      <span class="breakdown">${esc(parts.join(" + "))} · ${hm(t.travel_minutes)} · ${tickets}</span>
      <span class="route">${esc(routeOf(t))}</span>${pick}
    </div>
    <div class="tickets">${body}</div>${pointsValueHtml(t)}${fundHtml(t)}${clash}
  </div>`;
}

// ---------------------------------------------------------------- events

function showDirection(dir) {
  Object.assign(state, { dir, tab: "all", day: "all", shown: PAGE_SIZE });
  render();
}

// Buttons inside the results, by the attribute or id that marks them.
const RESULT_CLICKS = {
  "[data-tab]": el => { Object.assign(state, { tab: el.dataset.tab, shown: PAGE_SIZE }); render(); },
  "[data-day]": el => { Object.assign(state, { day: el.dataset.day, shown: PAGE_SIZE }); render(); },
  "[data-dir]": el => showDirection(el.dataset.dir),
  "[data-goto]": el => showDirection(el.dataset.goto),
  "[data-pick]": el => { state.pick[state.dir] = tripKey(dirData().trips[+el.dataset.pick]); render(); },
  "#bestpair": () => { state.pick = bestPairKeys(); render(); },
  "#resetf": () => { state.filter = { ...FILTER_DEFAULT }; saved.set(KEYS.filter, state.filter); render(); },
  "#moreres": () => { state.shown += PAGE_SIZE; render(); },
  "#refresh": () => refreshPoints(),
};

function setUpEvents() {
  $("#form").addEventListener("submit", e => {
    e.preventDefault();
    Object.assign(state, { refreshMsg: "", day: "all", shown: PAGE_SIZE, dir: "out", pick: null });
    runSearch(false);
  });

  $("#out").addEventListener("click", e => {
    for (const [selector, handle] of Object.entries(RESULT_CLICKS)) {
      const el = e.target.closest(selector);
      if (el && !el.disabled) return handle(el);
    }
  });
  $("#out").addEventListener("change", e => {
    const k = e.target.dataset.f;
    if (!k) return;
    state.filter[k] = ["depFrom", "depTo", "arrFrom", "arrTo"].includes(k) ? +e.target.value : e.target.value;
    saved.set(KEYS.filter, state.filter);
    state.shown = PAGE_SIZE;
    render();
  });

  for (const el of $$("[data-cpp]")) el.addEventListener("input", updatePlaceholders);
  for (const el of $$("[data-bal]")) el.addEventListener("input", summarize);
  for (const el of $$("[data-show]")) el.addEventListener("change", () => { showProgram(el); summarize(); });
}

async function init() {
  try {
    const r = await fetch("/api/meta");
    if (!r.ok) throw new Error(r.statusText);
    state.meta = await r.json();
  } catch (err) {
    $("#src").textContent = "Couldn't reach Pointhop";
    $("#out").innerHTML = `<div class="error">Pointhop isn't answering (${esc(err.message)}). Check that it's running, then reload.</div>`;
    return;
  }
  $("#src").textContent = "Data: " + state.meta.providers.join(", ");
  $("#airports").innerHTML = Object.entries(state.meta.airports).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  renderPrograms();
  renderBonuses();
  setUpBonusForm();
  restoreForm();
  setUpReturnDate();
  setUpEvents();
  updatePlaceholders();
  summarize();
}

init();
