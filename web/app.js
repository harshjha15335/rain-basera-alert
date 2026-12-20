// Rain Basera Alert operations app. Three views (Overview, Shelters, Incidents) over one feed:
// /api/status, polled every 10 s. Every value is written with textContent: nothing from the API
// is ever parsed as HTML.
"use strict";

const POLL_MS = 10000;
const API = "/api/status";
const VIEWS = ["overview", "shelters", "incidents"];

// IMD plains thresholds (src/rb_shared/imd_rule.py), drawn on the overview gauge.
const GAUGE_MAX_C = 12;
const SEVERE_C = 2;
const COLD_WAVE_C = 4;
const GATE_C = 10;

const LEVEL_TEXT = {
  NORMAL: { text: "No cold wave", tone: "quiet" },
  COLD_WAVE: { text: "Cold wave", tone: "warm" },
  SEVERE: { text: "Severe cold wave", tone: "warm" },
  UNKNOWN: { text: "Level unknown", tone: "amber" },
};

// Status pill: the words carry the meaning; colour only repeats it.
const STATUS = {
  OPEN: { text: "Opened", tone: "quiet" },
  DISPATCHING: { text: "Dispatching", tone: "dusk" },
  AWAITING_ACK: { text: "Waiting for a volunteer", tone: "dusk" },
  ACKED: { text: "Claimed", tone: "dusk", who: true },
  AWAITING_DELIVERY: { text: "On the way", tone: "dusk", who: true },
  DELIVERED: { text: "Delivered", tone: "sage", who: true },
  DELIVERY_OVERDUE: { text: "Delivery overdue", tone: "warm", who: true },
  ESCALATED_UNCLAIMED: { text: "Escalated", tone: "warm" },
};
const ACTIVE = new Set(["OPEN", "DISPATCHING", "AWAITING_ACK", "ACKED", "AWAITING_DELIVERY", "DELIVERY_OVERDUE"]);

const BRIEF_TEXT = {
  BEDROCK: { text: "Bedrock Nova Lite", fallback: false },
  TEMPLATE: { text: "Template fallback", fallback: true },
  STATIC_SFN: { text: "Static fallback", fallback: true },
};

const SOURCE = {
  SEED: { text: "Seed", icon: "S" },
  BUTTON: { text: "Button", icon: "B" },
  VOICE: { text: "Voice", icon: "V" },
};
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const state = { data: null, lastOk: null, view: "overview", incident: null, filter: "all" };

// ---------- DOM helpers (createElement + textContent only) ----------

function el(tag, opts, children) {
  const node = document.createElement(tag);
  if (opts) {
    if (opts.cls) node.className = opts.cls;
    if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
    if (opts.lang) node.lang = opts.lang;
    if (opts.title) node.title = opts.title;
    if (opts.label) node.setAttribute("aria-label", opts.label);
    if (opts.key) node.dataset.key = opts.key;
    if (opts.attrs) for (const [k, v] of Object.entries(opts.attrs)) node.setAttribute(k, v);
  }
  for (const child of children || []) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

// Icons live as inline SVG in <template> tags in index.html; cloning them needs no markup strings.
function icon(id, cls) {
  const tpl = document.getElementById("ico-" + id);
  const svg = tpl.content.firstElementChild.cloneNode(true);
  svg.setAttribute("class", "ico" + (cls ? " " + cls : ""));
  return svg;
}

// Empty state copy is built from the reading, so it never claims more than the data shows.
function quietState(w) {
  let sub;
  if (!w || w.tmin_tonight_c === null || w.tmin_tonight_c === undefined) {
    sub = "No temperature reading yet. Nothing trips without one.";
  } else if (w.imd_level === "NORMAL") {
    sub = "Tonight's minimum is " + fmtTemp(w.tmin_tonight_c) + ", not a cold-wave night. Checked every 30 min.";
  } else {
    sub = "Cold-wave night, but no zone is full. Checked every 30 min.";
  }
  return el("div", { cls: "quiet" }, [
    icon("shield", "quiet-ico"),
    el("strong", { text: "All quiet tonight" }),
    el("span", { text: sub }),
  ]);
}

// replaceChildren() would write null as the text "null"; skip empty slots instead.
function put(node, ...kids) {
  node.replaceChildren(...kids.filter((k) => k !== null && k !== undefined && k !== false));
}

function dot(cls) {
  return el("span", { cls: "dot" + (cls ? " " + cls : ""), attrs: { "aria-hidden": "true" } });
}

function tag(text, tone) {
  return el("span", { cls: "tag" + (tone ? " tag-" + tone : "") }, [text]);
}

function pill(text, tone) {
  return el("span", { cls: "pill pill-" + tone }, [dot(), text]);
}

function button(text, cls, onClick, key) {
  const b = el("button", { cls: cls, text: text, key: key, attrs: { type: "button" } });
  b.addEventListener("click", onClick);
  return b;
}

// ---------- Formatting ----------

function fmtTemp(v) {
  return v === null || v === undefined ? "–" : Number(v).toFixed(1) + "°C";
}

function fmtSigned(v) {
  if (v === null || v === undefined) return "–";
  const n = Number(v);
  return (n > 0 ? "+" : n < 0 ? "−" : "") + Math.abs(n).toFixed(1) + "°C";
}

function fmtTime(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "–";
  return d.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", day: "numeric", month: "short",
  }) + " IST";
}

function fmtClock(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "–";
  return d.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" });
}

// "2026-12-19" -> "19 Dec 2026", read as a calendar date (no timezone shift).
function fmtDate(ymd, withYear) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(ymd || "");
  if (!m) return ymd || "–";
  return Number(m[3]) + " " + MONTHS[Number(m[2]) - 1] + (withYear === false ? "" : " " + m[1]);
}

function ago(iso, now) {
  if (!iso) return "never reported";
  const mins = Math.round((now - new Date(iso)) / 60000);
  if (isNaN(mins)) return "–";
  if (mins < 1) return "just now";
  if (mins < 60) return mins + " min ago";
  return Math.floor(mins / 60) + " h ago";
}

// "DL-CENTRAL" -> "Central". The API gives Hindi zone names only; the English label is the id.
function zoneEn(zoneId) {
  return String(zoneId || "").replace(/^DL-/, "").split("-")
    .map((w) => w.charAt(0) + w.slice(1).toLowerCase()).join(" ");
}

// ---------- Data rules ----------

// The server sends stale flags; the client re-checks so a board left open still ages reports.
function isStale(shelter, now, hours) {
  if (shelter.stale) return true;
  if (shelter.free_beds === null || !shelter.reported_at) return true;
  return now - new Date(shelter.reported_at) > hours * 3600 * 1000;
}

function shelterInfo(s, now, hours) {
  const stale = isStale(s, now, hours);
  const known = s.free_beds !== null && s.free_beds !== undefined;
  return { stale: stale, known: known, full: !stale && known && s.free_beds === 0 };
}

// A stale report counts as unknown, never as zero and never as its last value.
function zoneInfo(z, now, hours) {
  let free = 0;
  let unknown = 0;
  for (const s of z.shelters) {
    if (shelterInfo(s, now, hours).stale) unknown += 1;
    else free += s.free_beds;
  }
  return { free: free, unknown: unknown, capacity: z.total_capacity };
}

function statusText(i) {
  const st = STATUS[i.status] || { text: i.status, tone: "quiet" };
  if (st.who && i.acked_by) return st.text === "Claimed" ? "Claimed by " + i.acked_by : st.text + " · " + i.acked_by;
  return st.text;
}

function statusPill(i) {
  return pill(statusText(i), (STATUS[i.status] || { tone: "quiet" }).tone);
}

// The API lists incidents newest night first. The spotlight is the newest active one, else the newest.
function spotlight(incidents) {
  return incidents.find((i) => ACTIVE.has(i.status)) || incidents[0] || null;
}

function fillBar(pct, extraCls, label) {
  const fill = el("span", { cls: "bar-fill" });
  fill.style.width = Math.max(0, Math.min(100, pct)).toFixed(1) + "%";
  return el("div", { cls: "bar" + (extraCls ? " " + extraCls : ""), label: label, attrs: { role: "img" } }, [fill]);
}

// ---------- Overview: KPI bento ----------

function renderKpiTemp(w) {
  const box = document.getElementById("kpi-temp");
  // Surface tint follows the level: warm for a cold wave, sage when normal, amber when unknown or stale.
  const noData = !w || w.stale || w.tmin_tonight_c === null || w.tmin_tonight_c === undefined || w.imd_level === "UNKNOWN";
  box.classList.toggle("is-unknown", noData);
  box.classList.toggle("is-cold", !noData && (w.imd_level === "COLD_WAVE" || w.imd_level === "SEVERE"));
  box.classList.toggle("is-calm", !noData && w.imd_level === "NORMAL");
  if (!w) {
    put(box,
      el("p", { cls: "kpi-label", text: "Tonight's min" }),
      el("p", { cls: "temp-big no-reading", text: "no reading" }),
      el("p", { cls: "kpi-meta", text: "Nothing trips without one" }),
    );
    return;
  }
  const level = LEVEL_TEXT[w.imd_level] || { text: w.imd_level, tone: "quiet" };

  // A LIVE tag only next to an actual reading: a missing value is not live data.
  const noReading = w.tmin_tonight_c === null;
  const temp = noReading
    ? el("p", { cls: "temp-big no-reading", text: "no reading" })
    : el("p", { cls: "temp-big", label: "Minimum tonight " + fmtTemp(w.tmin_tonight_c) }, [
      Number(w.tmin_tonight_c).toFixed(1),
      el("span", { cls: "unit", text: "°C" }),
    ]);

  put(box,
    el("p", { cls: "kpi-label" }, [
      el("span", { text: "Tonight's min" }),
      noReading ? null : tag("LIVE", "sage"),
      w.stale ? tag("STALE · never trips", "amber") : null,
    ]),
    el("div", { cls: "temp-row" }, [temp, el("span", { cls: "temp-tags" }, [pill(level.text, level.tone)])]),
    el("p", { cls: "kpi-meta", text: "Open-Meteo · " + fmtClock(w.fetched_at) }),
  );
}

function gauge(t, normal) {
  const tipNormal = normal === null || normal === undefined ? "" : " · normal " + fmtTemp(normal);
  const pct = (v) => ((Math.max(0, Math.min(GAUGE_MAX_C, v)) / GAUGE_MAX_C) * 100).toFixed(1) + "%";
  const track = el("div", { cls: "gauge-track" });
  track.style.setProperty("--g-sev", pct(SEVERE_C));
  track.style.setProperty("--g-cw", pct(COLD_WAVE_C));
  track.style.setProperty("--g-gate", pct(GATE_C));
  const ticks = [[SEVERE_C, "2°"], [COLD_WAVE_C, "4°"], [GATE_C, "10°"]].map(([v, text]) => {
    const tick = el("span", { cls: "gauge-tick" }, [el("span", { cls: "gauge-tick-label", text: text })]);
    tick.style.left = pct(v);
    return tick;
  });
  const marker = el("span", { cls: "gauge-marker", title: "Tonight " + fmtTemp(t) + tipNormal });
  marker.style.left = pct(t);
  return el("div", {
    cls: "gauge",
    label: "Tonight " + fmtTemp(t) + " against IMD thresholds: severe at 2°C, cold wave at 4°C, checked at 10°C or below",
    attrs: { role: "img" },
  }, [track, ...ticks, marker]);
}

function renderKpiDeparture(w) {
  const box = document.getElementById("kpi-dep");
  const dep = w ? w.departure_c : null;
  const hasDep = dep !== null && dep !== undefined;
  const hasT = w && w.tmin_tonight_c !== null && w.tmin_tonight_c !== undefined;
  put(box,
    el("p", { cls: "kpi-label" }, [el("span", { text: "Departure" }), tag("DERIVED", "dusk")]),
    el("p", { cls: "kpi-value" + (hasDep && dep < 0 ? " dusk" : hasDep ? "" : " muted") }, [
      fmtSigned(dep),
      el("small", { text: " normal " + fmtTemp(w ? w.normal_c : null) }),
    ]),
    hasT ? gauge(w.tmin_tonight_c, w.normal_c) : null,
  );
}

function renderKpiBeds(zones, now, hours) {
  const box = document.getElementById("kpi-beds");
  let free = 0;
  let capacity = 0;
  let unknown = 0;
  for (const z of zones) {
    const info = zoneInfo(z, now, hours);
    free += info.free;
    capacity += info.capacity;
    unknown += info.unknown;
  }
  put(box,
    el("p", { cls: "kpi-label" }, [el("span", { text: "Beds free" }), tag("SIMULATED", "quiet")]),
    el("p", { cls: "kpi-value inline" + (unknown === 0 && free === 0 ? " warm" : "") }, [
      String(free),
      el("small", { text: " / " + capacity }),
    ]),
    unknown
      ? el("p", { cls: "kpi-meta amber", text: "+ " + unknown + " STALE (unknown)" })
      : null,
  );
}

function renderKpiDispatch(incidents) {
  const box = document.getElementById("kpi-dispatch");
  const active = incidents.filter((i) => ACTIVE.has(i.status));
  const top = spotlight(incidents);
  put(box,
    el("p", { cls: "kpi-label", text: "Active dispatch" }),
    el("p", { cls: "kpi-value" + (active.length ? " warm" : "") }, [
      String(active.length),
      el("small", { text: " active" }),
    ]),
    top
      ? el("p", { cls: "kpi-meta" }, [statusPill(top)])
      : null,
    incidents.length
      ? button("Triage →", "pill-btn", () => openIncident(top ? top.incident_id : null), "open-triage")
      : null,
  );
}

// ---------- Overview: zones and spotlight ----------

function zoneStatus(info) {
  if (info.unknown) return pill("Beds unknown", "amber");
  if (info.free === 0) return pill("Full", "warm");
  return pill(info.free + " free", "sage");
}

function renderOverviewZones(zones, now, hours) {
  const box = document.getElementById("ov-zones");
  if (!zones.length) {
    put(box, el("p", { cls: "empty", text: "No zones configured." }));
    return;
  }
  put(box, ...zones.map((z) => {
    const info = zoneInfo(z, now, hours);
    const full = !info.unknown && info.free === 0;
    const taken = info.capacity ? ((info.capacity - info.free) / info.capacity) * 100 : 0;
    return el("article", { cls: "zone-card" + (info.unknown ? " is-stale" : full ? " is-full" : "") }, [
      el("div", { cls: "zone-card-head" }, [
        el("h3", { cls: "zone-name" }, [
          el("span", { text: z.zone_name_hi, lang: "hi" }),
          el("span", { cls: "zone-en", text: zoneEn(z.zone_id), title: z.zone_id }),
        ]),
        zoneStatus(info),
      ]),
      el("p", { cls: "zone-summary" }, [
        el("span", null, [el("strong", { text: String(info.free) }), " / " + info.capacity + " free"]),
      ]),
      fillBar(info.unknown ? 0 : taken, "", info.unknown ? "Beds unknown: a report is stale"
        : (info.capacity - info.free) + " of " + info.capacity + " beds taken"),
      el("ul", { cls: "mini-rows" }, z.shelters.map((s) => {
        const si = shelterInfo(s, now, hours);
        const src = SOURCE[s.report_source] || { text: s.report_source };
        return el("li", { cls: "mini-row" + (si.stale ? " is-stale" : si.full ? " is-full" : "") }, [
          el("span", { cls: "mini-name" }, [
            s.name,
            el("span", { cls: "meta", text: src.text + " · " + ago(s.reported_at, now) }),
          ]),
          el("span", { cls: "mini-count" }, [
            si.stale ? tag("STALE", "amber") : null,
            el("span", { cls: "bed-pill" }, [
              si.known ? String(s.free_beds) : "–",
              el("span", { cls: "of", text: "/" + s.capacity }),
            ]),
          ]),
        ]);
      })),
    ]);
  }));
}

// Timeline from the fields the API has. It never names earlier volunteers or why they did not
// claim (timeout, decline or undeliverable): the status feed does not record that.
function timelineSteps(i) {
  const a = Number(i.attempt) || 0;
  const tried = (n) => (n === 1 ? "Volunteer 1 · no claim" : "Volunteers 1–" + n + " · no claim");
  const steps = [{ label: "Tripped", time: i.created_at, cls: "done" }];
  const claimedBy = "Claimed" + (i.acked_by ? " by " + i.acked_by : "");
  switch (i.status) {
    case "OPEN":
    case "DISPATCHING":
      steps.push({ label: "Notifying volunteer", cls: "current" }, { label: "Claimed", cls: "pending" },
        { label: "Delivered", cls: "pending" });
      break;
    case "AWAITING_ACK":
      if (a > 0) steps.push({ label: tried(a), cls: "fail" });
      steps.push({ label: "Volunteer " + (a + 1) + " · waiting", cls: "current" }, { label: "Delivered", cls: "pending" });
      break;
    case "ACKED":
      if (a > 0) steps.push({ label: tried(a), cls: "fail" });
      steps.push({ label: claimedBy, time: i.acked_at, cls: "current" }, { label: "Delivered", cls: "pending" });
      break;
    case "AWAITING_DELIVERY":
      if (a > 0) steps.push({ label: tried(a), cls: "fail" });
      steps.push({ label: claimedBy, time: i.acked_at, cls: "done" }, { label: "On the way", cls: "current" });
      break;
    case "DELIVERED":
      if (a > 0) steps.push({ label: tried(a), cls: "fail" });
      steps.push({ label: claimedBy, time: i.acked_at, cls: "done" },
        { label: "Delivered", time: i.delivered_at, cls: "done" });
      break;
    case "DELIVERY_OVERDUE":
      if (a > 0) steps.push({ label: tried(a), cls: "fail" });
      steps.push({ label: claimedBy, time: i.acked_at, cls: "done" }, { label: "Delivery overdue", cls: "warn" });
      break;
    case "ESCALATED_UNCLAIMED":
      steps.push({ label: tried(a + 1), cls: "fail" }, { label: "Coordinator alerted", time: i.updated_at, cls: "warn" });
      break;
    default:
      steps.push({ label: i.status, cls: "current" });
  }
  return steps;
}

function timeline(i) {
  const steps = timelineSteps(i);
  const marks = { done: "✓", fail: "✕", warn: "!", current: "", pending: "" };
  const list = el("ol", { cls: "timeline", label: "Dispatch timeline" }, steps.map((s) => el("li", { cls: "step " + s.cls }, [
    el("span", { cls: "step-dot", text: marks[s.cls], attrs: { "aria-hidden": "true" } }),
    el("span", { cls: "step-label", text: s.label }),
    s.time ? el("span", { cls: "step-time", text: fmtClock(s.time) }) : null,
  ])));
  const note = steps.some((s) => s.cls === "fail")
    ? el("p", { cls: "timeline-note", text: "No claim: timeout, decline or undeliverable." })
    : null;
  return [list, note];
}

function incidentBody(i, zoneNames, detailed) {
  const zoneName = zoneNames[i.zone_id];
  const brief = BRIEF_TEXT[i.brief_source];
  const level = LEVEL_TEXT[i.imd_level] || { text: i.imd_level };
  return [
    el("div", { cls: "inc-top" }, [
      el("div", null, [
        zoneName
          ? el("h3", { cls: "inc-title", text: zoneName, lang: "hi" })
          : el("h3", { cls: "inc-title", text: i.zone_id }),
        el("p", { cls: "inc-sub" }, [
          i.demo_mode ? tag("DEMO", "amber") : null,
          el("span", { text: "Night of " + fmtDate(i.night_date, false), title: i.incident_id }),
        ]),
      ]),
      statusPill(i),
    ]),
    detailed
      ? el("ul", { cls: "facts" }, [
        ["Level", level.text],
        ["Min", fmtTemp(i.tmin_c)],
      ].map(([k, v]) => el("li", null, [el("span", { cls: "k", text: k }), el("span", { text: v })])))
      : null,
    ...timeline(i),
    i.brief_text
      ? el("figure", { cls: "brief" }, [
        el("figcaption", { cls: "brief-head", title: "Sent on Telegram; Polly voices it when audio succeeds" }, [
          icon("speaker"), el("span", { text: "Telegram brief · Hindi" }),
        ]),
        el("blockquote", { text: i.brief_text, lang: "hi" }),
      ])
      : null,
    el("p", { cls: "attrib" }, [
      brief
        ? el("span", { cls: brief.fallback ? "fallback" : "", text: brief.text })
        : el("span", { text: "No brief yet" }),
      el("span", { text: fmtClock(i.updated_at) }),
    ]),
  ];
}

function renderSpotlight(incidents, zoneNames, weather) {
  const box = document.getElementById("ov-spotlight");
  const top = spotlight(incidents);
  if (!top) {
    put(box, quietState(weather));
    return;
  }
  put(box,
    ...incidentBody(top, zoneNames, false),
    el("p", { cls: "spot-actions" }, [
      button("All incidents (" + incidents.length + ") →", "btn btn-primary", () => openIncident(top.incident_id), "view-all"),
    ]),
  );
}

// ---------- Shelters view ----------

function renderShelters(zones, now, hours) {
  const all = [];
  for (const z of zones) for (const s of z.shelters) all.push({ s: s, z: z, info: shelterInfo(s, now, hours) });
  const staleCount = all.filter((x) => x.info.stale).length;

  const filters = [{ id: "all", label: "All zones", n: all.length }]
    .concat(zones.map((z) => ({ id: "zone:" + z.zone_id, label: z.zone_name_hi, en: zoneEn(z.zone_id), n: z.shelters.length })))
    .concat([{ id: "stale", label: "Stale only", n: staleCount }]);
  if (!filters.some((f) => f.id === state.filter)) state.filter = "all";

  put(document.getElementById("shelter-filters"), ...filters.map((f) => {
    const b = el("button", {
      cls: "filter",
      key: "filter-" + f.id,
      attrs: { type: "button", "aria-pressed": String(state.filter === f.id) },
    }, [
      f.en ? el("span", { text: f.label, lang: "hi" }) : f.label,
      el("span", { cls: "n", text: String(f.n) }),
    ]);
    b.addEventListener("click", () => {
      state.filter = f.id;
      renderAll();
    });
    return b;
  }));

  const shown = all.filter((x) => state.filter === "all"
    || (state.filter === "stale" && x.info.stale)
    || state.filter === "zone:" + x.z.zone_id);

  const grid = document.getElementById("shelter-grid");
  if (!shown.length) {
    put(grid, el("p", { cls: "empty", text: state.filter === "stale"
      ? "No stale reports"
      : "No shelters" }));
    return;
  }
  put(grid, ...shown.map(({ s, z, info }) => {
    const src = SOURCE[s.report_source] || { text: s.report_source, icon: "?" };
    const taken = info.known && s.capacity ? ((s.capacity - s.free_beds) / s.capacity) * 100 : 0;
    return el("article", { cls: "shelter-card" + (info.stale ? " is-stale" : info.full ? " is-full" : "") }, [
      el("div", { cls: "shelter-card-head" }, [
        el("h3", { cls: "shelter-name" }, [
          s.name,
          el("span", { cls: "shelter-zone", text: z.zone_name_hi, lang: "hi" }),
        ]),
      ]),
      info.known
        ? el("p", { cls: "shelter-big" }, [String(s.free_beds), el("span", { cls: "of", text: " / " + s.capacity + " free" })])
        : el("p", { cls: "shelter-big unknown", text: "No report" }),
      fillBar(taken, info.stale ? "bar-stale" : "", info.known
        ? (s.capacity - s.free_beds) + " of " + s.capacity + " beds taken" + (info.stale ? " (stale)" : "")
        : "No bed report"),
      el("div", { cls: "shelter-foot" }, [
        el("span", { cls: "src-icon", text: src.icon, attrs: { "aria-hidden": "true" } }),
        el("span", { text: src.text + " · " + ago(s.reported_at, now) }),
        info.stale ? tag("STALE > " + hours + " h", "amber") : null,
      ]),
    ]);
  }));
}

// ---------- Incidents view (master-detail) ----------

function renderIncidents(incidents, zoneNames, weather) {
  const list = document.getElementById("inc-list");
  const detail = document.getElementById("inc-detail");
  if (!incidents.length) {
    put(list, quietState(weather));
    put(detail);
    return;
  }
  if (!incidents.some((i) => i.incident_id === state.incident)) {
    state.incident = (spotlight(incidents) || incidents[0]).incident_id;
  }

  put(list, ...incidents.map((i) => {
    const current = i.incident_id === state.incident;
    const zoneName = zoneNames[i.zone_id];
    const item = el("button", {
      cls: "inc-item",
      key: "inc-" + i.incident_id,
      attrs: { type: "button", role: "listitem", "aria-current": String(current) },
    }, [
      zoneName
        ? el("span", { cls: "inc-item-title", text: zoneName, lang: "hi" })
        : el("span", { cls: "inc-item-title", text: i.zone_id }),
      statusPill(i),
      el("span", { cls: "inc-item-sub", text: (i.demo_mode ? "DEMO · " : "") + fmtDate(i.night_date, false), title: i.incident_id }),
    ]);
    item.addEventListener("click", () => {
      state.incident = i.incident_id;
      state.drawDetail = true;
      renderAll();
      if (window.matchMedia("(max-width: 767px)").matches) detail.scrollIntoView({ block: "start" });
    });
    return item;
  }));

  const sel = incidents.find((i) => i.incident_id === state.incident);
  const card = el("article", { cls: "inc-detail-card" + (state.drawDetail ? " draw" : "") }, incidentBody(sel, zoneNames, true));
  state.drawDetail = false;
  put(detail, card);
}

// ---------- Views and routing ----------

function route() {
  const v = (location.hash || "").replace(/^#/, "");
  state.view = VIEWS.includes(v) ? v : "overview";
  for (const panel of document.querySelectorAll("[data-view-panel]")) {
    panel.hidden = panel.dataset.viewPanel !== state.view;
  }
  for (const link of document.querySelectorAll("[data-view]")) {
    if (link.dataset.view === state.view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }  moveIndicator();
}

function moveIndicator() {
  const bar = document.querySelector(".tab-indicator");
  const tab = document.querySelector('.tab[aria-current="page"]');
  if (!bar || !tab || !tab.offsetWidth) return;
  bar.style.width = tab.offsetWidth + "px";
  bar.style.transform = "translateX(" + tab.offsetLeft + "px)";
}

function openIncident(id) {
  if (id) state.incident = id;
  if (location.hash === "#incidents") renderAll();
  else location.hash = "#incidents";
  window.scrollTo(0, 0);
}

// ---------- Page ----------

function renderAll() {
  const data = state.data;
  if (!data) return;
  // Re-rendering replaces nodes; keep keyboard focus on the same control.
  const focusKey = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.key : null;

  const now = Date.now();
  const hours = data.stale_after_hours || 6;
  const zones = data.zones || [];
  const incidents = data.incidents || [];
  const zoneNames = {};
  for (const z of zones) zoneNames[z.zone_id] = z.zone_name_hi;

  document.getElementById("demo-ribbon").hidden = !data.demo_mode;
  document.getElementById("kill-ribbon").hidden = !data.kill_switch;
  for (const n of document.querySelectorAll("[data-stale-hours]")) n.textContent = String(hours);
  const activeCount = incidents.filter((i) => ACTIVE.has(i.status)).length;
  for (const n of document.querySelectorAll("[data-count]")) n.textContent = activeCount ? String(activeCount) : "";

  renderKpiTemp(data.weather);
  renderKpiDeparture(data.weather);
  renderKpiBeds(zones, now, hours);
  renderKpiDispatch(incidents);
  renderOverviewZones(zones, now, hours);
  renderSpotlight(incidents, zoneNames, data.weather);
  renderShelters(zones, now, hours);
  renderIncidents(incidents, zoneNames, data.weather);
  moveIndicator();

  if (focusKey) {
    for (const node of document.querySelectorAll("[data-key]")) {
      if (node.dataset.key === focusKey) {
        node.focus({ preventScroll: true });
        break;
      }
    }
  }
}

function setConn(text, title, offline) {
  const conn = document.getElementById("conn");
  conn.textContent = text;
  conn.parentElement.title = title;
  conn.parentElement.classList.toggle("offline", offline);
  document.getElementById("conn-dot").className = "dot " + (offline ? "dot-amber" : "dot-live");
}

function showUnreachable() {
  const msg = () => el("p", { cls: "empty" }, [
    el("strong", { text: "Status API not answering" }),
  ]);
  document.getElementById("kpi-temp").classList.add("is-unknown");
  put(document.getElementById("kpi-temp"),
    el("p", { cls: "kpi-label", text: "Tonight's min" }),
    el("p", { cls: "temp-big no-reading", text: "no reading" }),
  );
  for (const id of ["kpi-dep", "kpi-beds", "kpi-dispatch", "inc-detail"]) put(document.getElementById(id));
  for (const id of ["ov-zones", "ov-spotlight", "shelter-grid", "inc-list"]) put(document.getElementById(id), msg());
}

async function poll() {
  try {
    const resp = await fetch(API, { cache: "no-store", headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    state.data = data;
    const first = !state.lastOk;
    state.lastOk = new Date();
    // Load-in motion plays once: the 10 s refresh rebuilds nodes and must not replay it.
    if (first) {
      document.body.classList.add("intro");
      setTimeout(() => document.body.classList.remove("intro"), 1600);
    }
    renderAll();
    setConn(fmtClock(data.generated_at), "Updated " + fmtTime(data.generated_at) + " · refreshes every 10 s", false);
  } catch (err) {
    if (!state.lastOk) showUnreachable();
    setConn("Offline", "Cannot reach /api/status (" + err.message + ")", true);
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

// ---------- Data sources drawer ----------

function setupDrawer() {
  const dlg = document.getElementById("sources");
  const open = () => (typeof dlg.showModal === "function" ? dlg.showModal() : dlg.setAttribute("open", ""));
  const close = () => (typeof dlg.close === "function" ? dlg.close() : dlg.removeAttribute("open"));
  document.getElementById("sources-open").addEventListener("click", open);
  for (const b of document.querySelectorAll("[data-open-sources]")) b.addEventListener("click", open);
  for (const b of document.querySelectorAll("[data-close-sources]")) b.addEventListener("click", close);
  // A click on the backdrop lands on the dialog itself, outside its box.
  dlg.addEventListener("click", (e) => {
    if (e.target !== dlg) return;
    const r = dlg.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
  });
}

window.addEventListener("hashchange", () => {
  route();
  const panel = document.querySelector("[data-view-panel]:not([hidden])");
  if (panel) {
    panel.classList.remove("enter");
    void panel.offsetWidth;
    panel.classList.add("enter");
  }
  window.scrollTo(0, 0);
});
window.addEventListener("resize", moveIndicator);
if (document.fonts && document.fonts.ready) document.fonts.ready.then(moveIndicator);
setupDrawer();
route();
poll();
