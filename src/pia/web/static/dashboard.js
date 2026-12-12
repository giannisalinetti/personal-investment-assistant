(function () {
  const root = document.getElementById("dashboard-root");
  const refreshLabel = document.getElementById("last-refresh");
  const btnRefresh = document.getElementById("btn-refresh-monitor");
  const runStatus = document.getElementById("monitor-run-status");
  if (!root) return;

  let expandedTicker = null;

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function authHeaders() {
    return window.piaAuthHeaders?.() || {};
  }

  function tokenQuery() {
    return window.piaTokenQuery?.() || "";
  }

  function formatNumber(value, digits) {
    if (value == null || value === "" || Number.isNaN(Number(value))) return "—";
    return Number(value).toFixed(digits);
  }

  function formatPct(value) {
    if (value == null || value === "" || Number.isNaN(Number(value))) return "—";
    const n = Number(value);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(1)}%`;
  }

  function formatAsOf(value) {
    if (!value) return "—";
    try {
      const d = new Date(value);
      if (Number.isNaN(d.getTime())) return escapeHtml(String(value));
      return escapeHtml(d.toLocaleString());
    } catch (_) {
      return escapeHtml(String(value));
    }
  }

  function item(label, value) {
    return `<div class="detail-item"><span class="label">${label}</span>${value}</div>`;
  }

  function chartSlot(row) {
    return `<div class="price-chart" data-ticker="${escapeHtml(row.ticker)}"></div>`;
  }

  function renderDetail(row) {
    if (row.status === "nodata") {
      return `<div class="signal-detail"><p class="warn">${escapeHtml(row.reasons)}</p>
        <p class="muted">Yahoo Finance symbols for European listings usually need an exchange suffix (e.g. ASML.AS, VWCE.DE).</p></div>`;
    }
    if (row.status === "pending") {
      return `<div class="signal-detail">${chartSlot(row)}<p class="muted">${escapeHtml(row.reasons)}</p></div>`;
    }
    const d = row.detail || {};
    const t = d.technical || {};
    const a = d.analysts;
    const headlines = d.headlines || [];

    let grid = item("Name", escapeHtml(row.name || row.ticker));
    grid += item("Price", escapeHtml(row.price));
    if (row.stop) grid += item("Stop", escapeHtml(row.stop));
    if (a) grid += item("Analysts", `${a.buy} Buy / ${a.hold} Hold / ${a.sell} Sell`);
    grid += item("RSI 14", formatNumber(t.rsi, 1));
    grid += item("EMA 50 / 200", `${formatNumber(t.ema50, 2)} / ${formatNumber(t.ema200, 2)}`);
    grid += item("1m return", formatPct(t.return_1m_pct));
    const shortHistory = t.sessions != null && t.sessions < 250;
    grid += item(shortHistory ? "From high since listing" : "From 1y high", formatPct(t.pct_from_high));
    if (shortHistory) grid += item("History", `${t.sessions} sessions (recent listing)`);
    grid += item("Volatility", formatPct(t.vol_ann_pct));

    let headlinesHtml = `<p class="muted">No recent headlines.</p>`;
    if (headlines.length) {
      headlinesHtml = `<ul class="headlines">`;
      for (const h of headlines) {
        const title = escapeHtml(h.title || "");
        const body = h.link
          ? `<a href="${escapeHtml(h.link)}" target="_blank" rel="noopener noreferrer">${title}</a>`
          : title;
        headlinesHtml += `<li>${body}<div class="muted">${escapeHtml(h.source || "")} · ${formatAsOf(h.published)}</div></li>`;
      }
      headlinesHtml += `</ul>`;
    }

    return `<div class="signal-detail">
      ${chartSlot(row)}
      <div class="detail-grid">${grid}</div>
      ${row.risk ? `<p><strong>Risk:</strong> ${escapeHtml(row.risk)}</p>` : ""}
      <div>
        <div class="label muted section-label">Headlines</div>
        ${headlinesHtml}
      </div>
    </div>`;
  }

  // ---- Hero, summary tiles, asset-class tabs and instrument cards ----

  const CLASS_PARAM = "class";
  const ACTION_ORDER = ["BUY", "SELL", "TRIM", "HOLD"];
  const CONF_LEVEL = { Low: 1, Med: 2, High: 3 };
  const nativeFocusgroup = Object.hasOwn(HTMLElement.prototype, "focusGroup");
  let selectedClass = new URLSearchParams(window.location.search).get(CLASS_PARAM);
  let sparks = null; // ticker -> {c: [...], sessions, chg_pct}; null until loaded

  function signedPct(value, digits = 0) {
    const n = Number(value);
    const sign = n > 0 ? "+" : n < 0 ? "−" : "";
    return `${sign}${Math.abs(n).toFixed(digits)}%`;
  }

  function ageText(hours) {
    if (hours == null) return "";
    if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min ago`;
    if (hours < 48) return `${Math.round(hours)} h ago`;
    return `${Math.round(hours / 24)} days ago`;
  }

  function allRows(data) {
    return (data.sections || []).flatMap((s) => s.rows || []);
  }

  function renderHero(data) {
    const eyebrow = document.getElementById("hero-eyebrow");
    const title = document.getElementById("hero-title");
    const sub = document.getElementById("hero-sub");
    if (!data.available) {
      if (title) title.textContent = "No Monitor results yet";
      return;
    }
    const counts = data.action_counts || {};
    const parts = ACTION_ORDER.filter((a) => counts[a]).map(
      (a) => `<span class="count-${a.toLowerCase()}">${counts[a]} ${a}</span>`
    );
    if (title) title.innerHTML = parts.length ? parts.join(" · ") : "No calls yet";
    if (eyebrow) {
      const bits = ["Monitor", data.last_run_label, data.run_type].filter(Boolean);
      if (data.skipped) bits.push("skipped: markets closed");
      eyebrow.textContent = bits.join(" · ");
    }
    if (sub) {
      sub.textContent = `Model ${data.model || "—"} · ${data.notified ? "Telegram notified" : "not notified"} ·`;
    }
  }

  function renderTiles(data) {
    const counts = data.watchlist_counts || {};
    const rows = allRows(data).filter((r) => !r.status);
    const actionable = rows.filter((r) => r.action && r.action !== "HOLD");
    const named = actionable.slice(0, 3).map((r) => r.ticker);
    const more = actionable.length - named.length;
    const best = rows
      .filter((r) => r.upside_pct != null)
      .reduce((a, b) => (a && a.upside_pct >= b.upside_pct ? a : b), null);
    const stale = Boolean(data.stale_warning);

    return `<section class="tiles" aria-label="Summary">
      <div class="tile">
        <span class="label">Watchlist</span>
        <span class="value">${data.watchlist_count ?? 0}</span>
        <span class="hint">${counts.stock || 0} stocks · ${counts.etf || 0} ETFs · ${counts.etc || 0} ETCs</span>
      </div>
      <div class="tile${actionable.length ? " good" : ""}">
        <span class="label">Actionable calls</span>
        <span class="value">${actionable.length}</span>
        <span class="hint">${
          actionable.length
            ? escapeHtml(named.join(", ") + (more > 0 ? ` and ${more} more` : ""))
            : "Everything is HOLD"
        }</span>
      </div>
      <div class="tile">
        <span class="label">Biggest analyst upside</span>
        <span class="value">${best ? signedPct(best.upside_pct) : "—"}</span>
        <span class="hint">${
          best
            ? escapeHtml(`${best.ticker} · ${best.price_now} → ${best.target_label} · ${best.action} (${best.confidence})`)
            : "No analyst targets"
        }</span>
      </div>
      <div class="tile${stale ? " warn-tile" : ""}">
        <span class="label">Freshness</span>
        <span class="value small">${escapeHtml(data.last_run_label || "—")}</span>
        <span class="hint">${escapeHtml(stale ? data.stale_warning : ageText(data.state_age_hours))}</span>
      </div>
    </section>`;
  }

  function sparkHtml(row) {
    if (sparks === null) return `<div class="spark-skeleton" aria-hidden="true"></div>`;
    const s = sparks[row.ticker];
    if (!s || !s.c || s.c.length < 2) return "";
    const values = s.c.filter((v) => v != null);
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    const span = hi - lo || 1;
    const W = 300;
    const H = 56;
    const pts = s.c.map((v, i) => [
      ((i * W) / (s.c.length - 1)).toFixed(1),
      v == null ? null : (4 + (H - 8) * (1 - (v - lo) / span)).toFixed(1),
    ]).filter((p) => p[1] != null);
    const line = "M" + pts.map((p) => p.join(" ")).join(" L");
    const area = `${line} L${W} ${H} L0 ${H} Z`;
    const dir = s.chg_pct < 0 ? "down" : "up";
    const period = s.sessions < 60 ? `Since listing · ${s.sessions} sessions` : "Last 3 months";
    const label = `${row.ticker} close, ${period.toLowerCase()}, ${dir} ${Math.abs(s.chg_pct)}%`;
    return `<figure class="spark ${dir}">
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(label)}">
        <path class="area" d="${area}"/>
        <path class="line" d="${line}" vector-effect="non-scaling-stroke"/>
      </svg>
      <figcaption><span>${period}</span><span class="chg">${signedPct(s.chg_pct, 1)}</span></figcaption>
    </figure>`;
  }

  function cardHtml(row) {
    const ticker = String(row.ticker || "").toUpperCase();
    const open = expandedTicker === ticker;
    const action = String(row.action || "").toLowerCase();
    let pill;
    if (row.status === "nodata") pill = `<span class="pill pill-na">NO DATA</span>`;
    else if (row.status === "pending") pill = `<span class="pill pill-pending">PENDING</span>`;
    else pill = `<span class="pill pill-${action}">${escapeHtml(row.action)}</span>`;
    const was = row.was ? `<span class="was">was ${escapeHtml(row.was)}</span>` : "";

    let body;
    if (row.status) {
      body = `<p class="status-note">${escapeHtml(row.reasons)}</p>`;
    } else {
      const up = row.upside_pct;
      const target =
        row.target_label != null
          ? `<span class="target">target ${escapeHtml(row.target_label)}${
              up != null ? ` <span class="${up < 0 ? "down" : "up"}">${signedPct(up)}</span>` : ""
            }</span>`
          : "";
      const bar =
        up != null
          ? `<div class="upside" aria-hidden="true"><span class="${up < 0 ? "neg" : ""}" style="inline-size: ${Math.max(2, Math.min(100, Math.abs(up)))}%"></span></div>`
          : "";
      const level = CONF_LEVEL[row.confidence] || 0;
      const meter = [1, 2, 3].map((n) => `<span class="${n <= level ? "on" : ""}"></span>`).join("");
      const chips = (row.reasons_list || []).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
      body = `${sparkHtml(row)}
        <div class="price-block">
          <div class="price-row"><span class="now">${escapeHtml(row.price_now || row.price)}</span>${target}</div>
          ${bar}
        </div>
        <div class="conf"><span class="label">Confidence</span><span class="meter" aria-hidden="true">${meter}</span><strong>${escapeHtml(row.confidence || "—")}</strong></div>
        ${chips ? `<ul class="chips" aria-label="Reasons">${chips}</ul>` : ""}`;
    }

    return `<article class="card act-${action}${open ? " is-open" : ""}" data-ticker="${escapeHtml(ticker)}">
      <header class="card-head">
        <div><h3>${escapeHtml(ticker)}</h3><span class="name">${escapeHtml(row.name || ticker)}</span></div>
        <div class="badges">${pill}${was}</div>
      </header>
      ${body}
      ${open ? renderDetail(row) : ""}
      <footer class="card-foot">
        <button type="button" class="link-btn" data-toggle="${escapeHtml(ticker)}" aria-expanded="${open}">
          ${open ? "Hide details" : "Chart and details"}
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>
        </button>
      </footer>
    </article>`;
  }

  function currentClass(data) {
    const sections = data.sections || [];
    if (sections.some((s) => s.asset_class === selectedClass)) return selectedClass;
    return (sections.find((s) => (s.rows || []).length) || sections[0] || {}).asset_class;
  }

  function renderTabs(data) {
    const sections = data.sections || [];
    const active = currentClass(data);
    const tabs = sections
      .map((s) => {
        const on = s.asset_class === active;
        const roving = nativeFocusgroup ? "" : ` tabindex="${on ? 0 : -1}"`;
        return `<button type="button" role="tab" id="tab-${s.asset_class}" data-class="${s.asset_class}" aria-selected="${on}"${
          on ? " focusgroupstart" : ""
        }${roving}>${escapeHtml(s.label)}<span class="count">${s.watchlist_count}</span></button>`;
      })
      .join("");
    const panels = sections
      .map((s) => {
        const on = s.asset_class === active;
        const rows = s.rows || [];
        const inner = rows.length
          ? `<div class="cards">${rows.map(cardHtml).join("")}</div>`
          : `<p class="muted empty-class">Nothing on the watchlist for this class.</p>`;
        return `<div role="tabpanel" id="panel-${s.asset_class}" data-class="${s.asset_class}" aria-labelledby="tab-${s.asset_class}"${
          on ? "" : ' hidden="until-found"'
        }>${inner}</div>`;
      })
      .join("");
    return `<section aria-label="Calls by asset class">
      <div class="tabs-bar">
        <div class="tablist" role="tablist" focusgroup="tablist nomemory" aria-label="Asset class">${tabs}</div>
        <p class="note">Sorted by action, then conviction</p>
      </div>
      ${panels}
    </section>`;
  }

  function render(data) {
    renderHero(data);
    if (!data.available) {
      root.innerHTML = `<p class="warn">${escapeHtml(data.message)}</p>`;
      return;
    }
    let html = "";
    if (data.stale_warning) html += `<p class="warn">${escapeHtml(data.stale_warning)}</p>`;
    html += renderTiles(data);
    html += renderTabs(data);
    if (data.errors && data.errors.length) {
      html += `<section><h2>Errors</h2><ul class="errors">${data.errors
        .map((e) => `<li>${escapeHtml(e)}</li>`)
        .join("")}</ul></section>`;
    }
    root.innerHTML = html;
    root.querySelectorAll('[role="tabpanel"][hidden]').forEach((panel) => {
      // Find-in-page revealed a hidden class: select its tab.
      panel.addEventListener("beforematch", () => selectClass(panel.dataset.class));
    });
    mountChart(data);
  }

  function rerender() {
    if (root._lastData) render(root._lastData);
  }

  function selectClass(assetClass, { focus = false } = {}) {
    selectedClass = assetClass;
    const url = new URL(window.location.href);
    url.searchParams.set(CLASS_PARAM, assetClass);
    history.replaceState(null, "", url);
    rerender();
    if (focus) root.querySelector(`#tab-${assetClass}`)?.focus();
  }

  function mountChart(data) {
    const host = root.querySelector(".price-chart");
    if (!host || !window.piaPriceChart) return;
    const ticker = host.getAttribute("data-ticker");
    const row = allRows(data).find((r) => r.ticker === ticker);
    window.piaPriceChart.mount(host, ticker, (row && row.levels) || {});
  }

  root.addEventListener("click", function (event) {
    const tab = event.target.closest('[role="tab"]');
    if (tab && root.contains(tab)) {
      if (tab.getAttribute("aria-selected") !== "true") selectClass(tab.dataset.class, { focus: true });
      return;
    }
    const toggle = event.target.closest("[data-toggle]");
    if (!toggle || !root.contains(toggle)) return;
    const ticker = toggle.getAttribute("data-toggle");
    expandedTicker = expandedTicker === ticker ? null : ticker;
    rerender();
    root.querySelector(`[data-toggle="${CSS.escape(ticker)}"]`)?.focus();
  });

  // Arrow keys move between tabs where focusgroup is not native (selection by activation).
  root.addEventListener("keydown", function (event) {
    if (nativeFocusgroup) return;
    const tab = event.target.closest('[role="tab"]');
    if (!tab) return;
    const tabs = [...tab.parentElement.querySelectorAll('[role="tab"]')];
    const i = tabs.indexOf(tab);
    const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = tabs[(next + tabs.length) % tabs.length];
    tabs.forEach((t) => t.setAttribute("tabindex", t === target ? "0" : "-1"));
    target.focus();
  });

  async function loadSparks() {
    try {
      const res = await fetch("/api/sparklines" + tokenQuery(), { headers: authHeaders() });
      sparks = res.ok ? await res.json() : {};
    } catch (_) {
      sparks = {};
    }
    rerender();
  }

  async function refresh() {
    try {
      const res = await fetch("/api/state" + tokenQuery(), {
        headers: authHeaders(),
      });
      if (!res.ok) return;
      const text = await res.text();
      // Re-render only on change so an open chart is not torn down every poll.
      if (text !== root._lastText) {
        root._lastText = text;
        root._lastData = JSON.parse(text);
        render(root._lastData);
      }
      if (refreshLabel) {
        refreshLabel.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      }
    } catch (_) {
      /* ignore polling errors */
    }
  }

  async function runMonitor() {
    if (!btnRefresh) return;
    btnRefresh.disabled = true;
    if (runStatus) runStatus.textContent = "Running Monitor… (may take a minute)";
    try {
      const res = await fetch("/api/monitor/run" + tokenQuery(), {
        method: "POST",
        headers: {
          ...authHeaders(),
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ run_type: "manual" }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 409) {
        if (runStatus) runStatus.textContent = "Already running — try again shortly.";
      } else if (!res.ok || data.status === "error") {
        if (runStatus) {
          runStatus.textContent =
            data.message || data.last_error || `Monitor failed (HTTP ${res.status})`;
        }
      } else {
        if (runStatus) runStatus.textContent = "Monitor finished.";
        await refresh();
        loadSparks();
      }
    } catch (err) {
      if (runStatus) runStatus.textContent = "Monitor request failed.";
    } finally {
      btnRefresh.disabled = false;
    }
  }

  if (btnRefresh) {
    btnRefresh.addEventListener("click", runMonitor);
  }

  // Server-rendered payload first, then poll the API.
  try {
    const initial = root.getAttribute("data-initial");
    if (initial) {
      root._lastData = JSON.parse(initial);
      render(root._lastData);
    }
  } catch (_) {
    /* ignore */
  }

  refresh();
  loadSparks();
  setInterval(refresh, 10000);
})();
