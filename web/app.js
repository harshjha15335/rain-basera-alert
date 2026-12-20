// Rain Basera Alert status board ("Warm Shelter" design). Polls /api/status every 10 s.
// Every value is written with textContent: nothing from the API is ever parsed as HTML.
"use strict";

const POLL_MS = 10000;
const API = "/api/status";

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
  ESCALATED_UNCLAIMED: { text: "Escalated · coordinator alerted", tone: "warm" },
};

const BRIEF_TEXT = {
  BEDROCK: { text: "Brief: Bedrock Nova Lite", fallback: false },
  TEMPLATE: { text: "Brief: Template fallback", fallback: true },
  STATIC_SFN: { text: "Brief: Static fallback", fallback: true },
};

const SOURCE_TEXT = { SEED: "Seeded", BUTTON: "Button report", VOICE: "Voice report" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

let lastOk = null;

// ---------- DOM helpers (createElement + textContent only) ----------

function el(tag, opts, children) {
  const node = document.createElement(tag);
  if (opts) {
    if (opts.cls) node.className = opts.cls;
    if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
    if (opts.lang) node.lang = opts.lang;
    if (opts.title) node.title = opts.title;
    if (opts.label) node.setAttribute("aria-label", opts.label);
  }
  for (const child of children || []) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function dot(tone) {
  const d = el("span", { cls: "dot" + (tone ? " dot-" + tone : "") });
  d.setAttribute("aria-hidden", "true");
  return d;
}

function tag(text, tone) {
  return el("span", { cls: "tag" + (tone ? " tag-" + tone : "") }, [text]);
}

function pill(text, tone) {
  return el("span", { cls: "pill pill-" + tone }, [dot(), text]);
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
  if (!iso) return "–";
  const d = new Date(iso);
  if (isNaN(d)) return "–";
  return d.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", day: "numeric", month: "short",
  }) + " IST";
}

function fmtClock(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "–";
  return d.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit" }) + " IST";
}

// "2026-12-19" -> "19 Dec 2026", read as a calendar date (no timezone shift).
function fmtDate(ymd) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(ymd || "");
  return m ? Number(m[3]) + " " + MONTHS[Number(m[2]) - 1] + " " + m[1] : ymd || "–";
}

function ago(iso, now) {
  if (!iso) return "never reported";
  const mins = Math.round((now - new Date(iso)) / 60000);
  if (isNaN(mins)) return "–";
  if (mins < 1) return "just now";
  if (mins < 60) return mins + " min ago";
  const h = Math.floor(mins / 60);
  return h + " h " + (mins % 60) + " min ago";
}

// The server sends stale flags; the client re-checks so a board left open still ages reports.
function isStale(shelter, now, hours) {
  if (shelter.stale) return true;
  if (shelter.free_beds === null || !shelter.reported_at) return true;
  return now - new Date(shelter.reported_at) > hours * 3600 * 1000;
}

// ---------- Tonight ----------

function renderWeather(w) {
  const box = document.getElementById("weather");
  const heading = el("h2", { cls: "eyebrow", text: "Tonight" });
  heading.id = "weather-h";
  box.classList.remove("is-calm");
  if (!w) {
    box.replaceChildren(heading, el("p", { cls: "empty" }, [
      el("strong", { text: "No weather reading yet." }),
      "Nothing can trip without one.",
    ]));
    return;
  }

  const level = LEVEL_TEXT[w.imd_level] || { text: w.imd_level, tone: "quiet" };
  if (w.imd_level === "NORMAL") box.classList.add("is-calm");

  // A LIVE tag only next to an actual reading: a missing value is not live data.
  const noReading = w.tmin_tonight_c === null;
  const temp = noReading
    ? el("p", { cls: "hero-temp no-reading", text: "no reading" })
    : el("p", { cls: "hero-temp", label: "Minimum tonight " + fmtTemp(w.tmin_tonight_c) }, [
      Number(w.tmin_tonight_c).toFixed(1),
      el("span", { cls: "unit", text: "°C" }),
    ]);

  const caption = el("p", { cls: "hero-caption" }, [
    pill(level.text, level.tone),
    noReading ? null : tag("LIVE", "sage"),
    w.stale ? tag("STALE · never trips", "amber") : null,
    el("span", { text: noReading ? "Open-Meteo returned no minimum" : "Forecast minimum" }),
  ]);

  const dep = w.departure_c;
  const metrics = el("dl", { cls: "metrics" }, [
    el("div", { cls: "metric" }, [
      el("dt", null, ["Normal", tag("DERIVED", "dusk")]),
      el("dd", { text: fmtTemp(w.normal_c) }),
    ]),
    el("div", { cls: "metric" }, [
      el("dt", { text: dep !== null && dep !== undefined && dep < 0 ? "Departure · below normal" : "Departure" }),
      el("dd", { cls: dep !== null && dep !== undefined && dep < 0 ? "below" : "", text: fmtSigned(dep) }),
    ]),
  ]);

  box.replaceChildren(
    heading,
    el("div", { cls: "hero-body" }, [el("div", { cls: "hero-reading" }, [temp, caption]), metrics]),
    el("div", { cls: "hero-foot" }, [
      el("p", { text: "Night ending the morning of " + fmtDate(w.target_date) + " · " + w.source + " · fetched " + fmtTime(w.fetched_at) }),
      el("p", { text: w.disclaimer }),
    ]),
  );
}

// ---------- Zones ----------

function zoneTotal(z) {
  if (z.total_free_beds === null) {
    return el("div", { cls: "zone-total unknown" }, [
      el("span", { cls: "num", text: "Beds unknown" }),
      el("span", { cls: "lbl", text: "a report is stale" }),
    ]);
  }
  const full = z.total_free_beds === 0;
  return el("div", { cls: "zone-total " + (full ? "full" : "open") }, [
    el("span", { cls: "num", text: full ? "Full" : z.total_free_beds + " free" }),
    el("span", { cls: "lbl", text: (full ? "0" : z.total_free_beds) + " of " + z.total_capacity + " beds free" }),
  ]);
}

function shelterRow(s, now, hours) {
  const stale = isStale(s, now, hours);
  const known = s.free_beds !== null && s.free_beds !== undefined;
  const full = known && s.free_beds === 0;
  const taken = known && s.capacity > 0 ? Math.min(100, Math.max(0, ((s.capacity - s.free_beds) / s.capacity) * 100)) : 0;

  const fill = el("span", { cls: "bar-fill" });
  fill.style.width = taken.toFixed(1) + "%";
  const bar = el("div", {
    cls: "bar",
    label: known ? (s.capacity - s.free_beds) + " of " + s.capacity + " beds taken" : "No bed report",
  }, [fill]);
  bar.setAttribute("role", "img");

  return el("li", { cls: "shelter" + (stale ? " is-stale" : full ? " is-full" : "") }, [
    el("span", { cls: "shelter-name", text: s.name }),
    el("span", { cls: "shelter-count" }, known
      ? [String(s.free_beds), el("span", { cls: "of", text: " / " + s.capacity + " free" })]
      : [el("span", { cls: "of", text: "no report" })]),
    bar,
    el("span", { cls: "shelter-meta" }, [
      stale ? tag("STALE > " + hours + " h", "amber") : null,
      el("span", { text: (SOURCE_TEXT[s.report_source] || s.report_source) + " · " + ago(s.reported_at, now) }),
    ]),
  ]);
}

function renderZones(zones, now, hours) {
  const box = document.getElementById("zones");
  if (!zones.length) {
    box.replaceChildren(el("p", { cls: "empty card", text: "No zones configured." }));
    return;
  }
  box.replaceChildren(...zones.map((z) => el("article", { cls: "card zone" }, [
    el("div", { cls: "zone-head" }, [
      el("div", null, [
        el("h3", { cls: "zone-name", text: z.zone_name_hi, lang: "hi" }),
        el("span", { cls: "zone-id", text: z.zone_id + " · " + z.shelters.length + " shelters" }),
      ]),
      zoneTotal(z),
    ]),
    el("ul", { cls: "shelters" }, z.shelters.map((s) => shelterRow(s, now, hours))),
  ])));
}

// ---------- Incidents ----------

function statusPill(i) {
  const st = STATUS[i.status] || { text: i.status, tone: "quiet" };
  let text = st.text;
  if (st.who && i.acked_by) text = st.text === "Claimed" ? "Claimed by " + i.acked_by : st.text + " · " + i.acked_by;
  return pill(text, st.tone);
}

function renderIncidents(incidents, zoneNames) {
  const box = document.getElementById("incidents");
  if (!incidents.length) {
    box.replaceChildren(el("p", { cls: "empty card" }, [
      el("strong", { text: "No incidents." }),
      "An incident opens only when every shelter in a zone reports 0 free beds on a cold-wave night.",
    ]));
    return;
  }
  box.replaceChildren(...incidents.map((i) => {
    const level = LEVEL_TEXT[i.imd_level] || { text: i.imd_level };
    const brief = BRIEF_TEXT[i.brief_source];
    const facts = [
      ["Level", level.text],
      ["Min", fmtTemp(i.tmin_c)],
      ["Volunteer attempt", String(i.attempt + 1)],
      i.acked_at ? ["Claimed", fmtClock(i.acked_at)] : null,
      i.delivered_at ? ["Delivered", fmtClock(i.delivered_at)] : null,
    ].filter(Boolean);
    const zoneName = zoneNames[i.zone_id];

    return el("article", { cls: "card incident" }, [
      el("div", { cls: "inc-head" }, [
        el("div", null, [
          zoneName
            ? el("h3", { cls: "inc-title", text: zoneName, lang: "hi" })
            : el("h3", { cls: "inc-title", text: i.zone_id }),
          el("p", { cls: "inc-sub" }, [
            i.demo_mode ? tag("DEMO", "amber") : null,
            el("span", { text: i.incident_id + " · night of " + fmtDate(i.night_date) }),
          ]),
        ]),
        statusPill(i),
      ]),
      el("ul", { cls: "facts" }, facts.map(([k, v]) => el("li", null, [el("span", { cls: "k", text: k }), el("span", { text: v })]))),
      i.brief_text ? el("blockquote", { cls: "brief", text: i.brief_text, lang: "hi" }) : null,
      el("p", { cls: "inc-foot" }, [
        brief ? el("span", { cls: brief.fallback ? "fallback" : "", text: brief.text }) : el("span", { text: "Brief: not written yet" }),
        el("span", { text: "Updated " + fmtTime(i.updated_at) }),
      ]),
    ]);
  }));
}

// ---------- Page ----------

function render(data) {
  const now = Date.now();
  const hours = data.stale_after_hours || 6;
  const zones = data.zones || [];
  const zoneNames = {};
  for (const z of zones) zoneNames[z.zone_id] = z.zone_name_hi;

  document.getElementById("demo-ribbon").hidden = !data.demo_mode;
  document.getElementById("kill-ribbon").hidden = !data.kill_switch;
  document.getElementById("stale-hours").textContent = String(hours);
  renderWeather(data.weather);
  renderZones(zones, now, hours);
  renderIncidents(data.incidents || [], zoneNames);
}

function setConn(text, state) {
  const c = document.getElementById("conn");
  c.textContent = text;
  c.parentElement.classList.toggle("offline", state === "offline");
  document.getElementById("conn-dot").className = "dot " + (state === "offline" ? "dot-amber" : "dot-live");
}

function showUnreachable() {
  const msg = () => el("p", { cls: "empty card" }, [
    el("strong", { text: "Waiting for the status API." }),
    "The board retries every 10 seconds.",
  ]);
  const weather = document.getElementById("weather");
  weather.replaceChildren(weather.firstElementChild, el("p", { cls: "empty", text: "No reading: the status API is not answering." }));
  document.getElementById("zones").replaceChildren(msg());
  document.getElementById("incidents").replaceChildren(msg());
}

async function poll() {
  try {
    const resp = await fetch(API, { cache: "no-store", headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    render(data);
    lastOk = new Date();
    setConn("Updated " + fmtClock(data.generated_at) + " · refreshes every 10 s", "ok");
  } catch (err) {
    if (!lastOk) showUnreachable();
    const since = lastOk ? " · showing data from " + fmtClock(lastOk.toISOString()) : "";
    setConn("Cannot reach /api/status (" + err.message + ")" + since, "offline");
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

poll();
