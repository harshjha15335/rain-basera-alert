// Rain Basera Alert status board. Polls /api/status every 10 s.
// Every value is written with textContent: nothing from the API is ever parsed as HTML.
"use strict";

const POLL_MS = 10000;
const API = "/api/status";

const STATUS_TEXT = {
  OPEN: "OPEN",
  DISPATCHING: "DISPATCHING",
  AWAITING_ACK: "WAITING FOR VOLUNTEER",
  ACKED: "ACKED",
  AWAITING_DELIVERY: "ON THE WAY",
  DELIVERED: "DELIVERED",
  DELIVERY_OVERDUE: "DELIVERY OVERDUE",
  ESCALATED_UNCLAIMED: "UNCLAIMED · COORDINATOR ALERTED",
};
const BRIEF_TEXT = {
  BEDROCK: "Brief: BEDROCK (Nova Lite)",
  TEMPLATE: "Brief: TEMPLATE (fallback)",
  STATIC_SFN: "Brief: STATIC (fallback)",
};

let lastOk = null;

function el(tag, opts, children) {
  const node = document.createElement(tag);
  if (opts) {
    if (opts.cls) node.className = opts.cls;
    if (opts.text !== undefined && opts.text !== null) node.textContent = String(opts.text);
    if (opts.lang) node.lang = opts.lang;
    if (opts.title) node.title = opts.title;
  }
  for (const child of children || []) if (child) node.appendChild(child);
  return node;
}

function badge(text, cls) {
  return el("span", { cls: "badge " + cls, text: text });
}

function fmtTemp(v) {
  return v === null || v === undefined ? "–" : Number(v).toFixed(1) + "°C";
}

function fmtSigned(v) {
  if (v === null || v === undefined) return "–";
  const n = Number(v);
  return (n > 0 ? "+" : "") + n.toFixed(1) + "°C";
}

function fmtTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  if (isNaN(d)) return "–";
  return d.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", day: "numeric", month: "short",
  }) + " IST";
}

function ago(iso, now) {
  if (!iso) return "never";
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

function renderWeather(w) {
  const box = document.getElementById("weather");
  box.replaceChildren(el("h2", { text: "Tonight", }));
  box.firstChild.id = "weather-h";
  if (!w) {
    box.appendChild(el("p", { cls: "empty", text: "No weather reading yet. Nothing can trip without one." }));
    return;
  }
  const head = el("p", { cls: "meta" }, [
    badge(w.imd_level === "COLD_WAVE" ? "COLD WAVE" : w.imd_level, "level level-" + w.imd_level),
    w.stale ? document.createTextNode(" ") : null,
    w.stale ? badge("STALE · never trips", "badge-stale") : null,
  ]);
  const temps = el("div", { cls: "temps" }, [
    el("div", null, [
      // A LIVE badge only next to an actual reading: a missing value is not live data.
      w.tmin_tonight_c === null
        ? el("span", { cls: "temp-label", text: "Min tonight" })
        : el("span", { cls: "temp-label" }, [document.createTextNode("Min tonight "), badge("LIVE", "badge-live")]),
      el("span", { cls: w.tmin_tonight_c === null ? "temp-small" : "temp-main",
        text: w.tmin_tonight_c === null ? "no reading" : fmtTemp(w.tmin_tonight_c) }),
    ]),
    el("div", null, [
      el("span", { cls: "temp-label" }, [document.createTextNode("Normal "), badge("DERIVED", "badge-derived")]),
      el("span", { cls: "temp-small", text: fmtTemp(w.normal_c) }),
    ]),
    el("div", null, [
      el("span", { cls: "temp-label", text: "Departure" }),
      el("span", { cls: "temp-small", text: fmtSigned(w.departure_c) }),
    ]),
  ]);
  box.append(
    head,
    temps,
    el("p", { cls: "meta", text: "Morning of " + w.target_date + " · " + w.source + " · fetched " + fmtTime(w.fetched_at) }),
    el("p", { cls: "meta", text: w.disclaimer }),
  );
}

function renderZones(zones, now, hours) {
  const box = document.getElementById("zones");
  if (!zones.length) {
    box.replaceChildren(el("p", { cls: "empty", text: "No zones configured." }));
    return;
  }
  box.replaceChildren(...zones.map((z) => {
    let total;
    if (z.total_free_beds === null) {
      total = el("span", { cls: "zone-total unknown", text: "beds unknown (stale)" });
    } else {
      total = el("span", {
        cls: "zone-total" + (z.total_free_beds === 0 ? " full" : ""),
        text: z.total_free_beds === 0 ? "FULL · 0 / " + z.total_capacity : z.total_free_beds + " / " + z.total_capacity + " free",
      });
    }
    const items = z.shelters.map((s) => {
      const stale = isStale(s, now, hours);
      const beds = s.free_beds === null ? "no report" : s.free_beds + " / " + s.capacity;
      return el("li", { cls: stale ? "is-stale" : "" }, [
        el("span", { cls: "sh-name", text: s.name }),
        el("span", { cls: "sh-beds", text: beds }),
        el("span", { cls: "sh-meta" }, [
          badge("SIMULATED", "badge-sim"),
          stale ? badge("STALE > " + hours + " h", "badge-stale") : null,
          el("span", { text: s.report_source + " · " + ago(s.reported_at, now) }),
        ]),
      ]);
    });
    return el("article", { cls: "card zone" }, [
      el("div", { cls: "zone-head" }, [
        el("span", { cls: "zone-name", text: z.zone_name_hi, lang: "hi", title: z.zone_id }),
        total,
      ]),
      el("p", { cls: "meta", text: z.zone_id }),
      el("ul", { cls: "shelters" }, items),
    ]);
  }));
}

function renderIncidents(incidents) {
  const box = document.getElementById("incidents");
  if (!incidents.length) {
    box.replaceChildren(el("p", { cls: "empty", text: "No incidents." }));
    return;
  }
  box.replaceChildren(...incidents.map((i) => {
    const fallback = i.brief_source && i.brief_source !== "BEDROCK";
    const facts = [
      "Night " + i.night_date,
      i.imd_level + " · " + fmtTemp(i.tmin_c),
      "Volunteer attempt " + (i.attempt + 1),
      i.acked_by ? "Claimed by " + i.acked_by + " at " + fmtTime(i.acked_at) : null,
      i.delivered_at ? "Delivered " + fmtTime(i.delivered_at) : null,
      "Updated " + fmtTime(i.updated_at),
    ].filter(Boolean);
    return el("article", { cls: "card incident" }, [
      el("div", { cls: "inc-head" }, [
        el("span", { cls: "inc-id", text: i.incident_id }),
        el("span", null, [
          i.demo_mode ? badge("DEMO", "badge-stale") : null,
          document.createTextNode(" "),
          badge(STATUS_TEXT[i.status] || i.status, "status status-" + i.status),
        ]),
      ]),
      el("ul", { cls: "facts" }, facts.map((f) => el("li", { text: f }))),
      i.brief_source ? el("p", { cls: "meta" }, [badge(BRIEF_TEXT[i.brief_source] || i.brief_source, fallback ? "badge-fallback" : "badge-live")]) : null,
      i.brief_text ? el("p", { cls: "brief", text: i.brief_text, lang: "hi" }) : null,
    ]);
  }));
}

function render(data) {
  const now = Date.now();
  const hours = data.stale_after_hours || 6;
  document.getElementById("demo-ribbon").hidden = !data.demo_mode;
  document.getElementById("kill-ribbon").hidden = !data.kill_switch;
  renderWeather(data.weather);
  renderZones(data.zones || [], now, hours);
  renderIncidents(data.incidents || []);
}

function setConn(text, offline) {
  const c = document.getElementById("conn");
  c.textContent = text;
  c.classList.toggle("offline", Boolean(offline));
}

async function poll() {
  try {
    const resp = await fetch(API, { cache: "no-store", headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const data = await resp.json();
    render(data);
    lastOk = new Date();
    setConn("Updated " + fmtTime(data.generated_at) + " · refreshes every 10 s", false);
  } catch (err) {
    const since = lastOk ? " · showing data from " + fmtTime(lastOk.toISOString()) : "";
    setConn("Cannot reach /api/status (" + err.message + ")" + since, true);
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

poll();
