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

  function renderRows(rows) {
    let html = `<table class="signals-table"><thead>
      <tr><th></th><th>Instrument</th><th>Action</th><th>Conf.</th><th>Price</th><th>Why</th></tr></thead><tbody>`;
    if (!rows || rows.length === 0) {
      html += `<tr><td colspan="6" class="muted">Nothing on the watchlist for this class.</td></tr>`;
    }
    for (const r of rows || []) {
      const ticker = String(r.ticker || "").toUpperCase();
      const expanded = expandedTicker === ticker;
      const was = r.was ? ` <span class="muted">(was ${escapeHtml(r.was)})</span>` : "";
      const pill = r.status
        ? r.status === "nodata"
          ? `<span class="pill pill-na">NO DATA</span>`
          : `<span class="pill pill-hold">PENDING</span>`
        : `<span class="pill pill-${String(r.action).toLowerCase()}">${escapeHtml(r.action)}</span>${was}`;
      const emoji = r.status === "nodata" ? "⚠️" : r.emoji || "";
      html += `<tr class="signal-row" data-ticker="${escapeHtml(ticker)}" aria-expanded="${expanded}" tabindex="0" role="button">
        <td>${emoji}</td>
        <td><div class="ticker-cell">
          <span class="ticker-symbol">${escapeHtml(ticker)}</span>
          <span class="ticker-name">${escapeHtml(r.name || ticker)}</span>
        </div></td>
        <td class="nowrap">${pill}</td>
        <td>${escapeHtml(r.confidence || "—")}</td>
        <td class="nowrap">${escapeHtml(r.price || "—")}</td>
        <td class="rationale-preview">${escapeHtml(r.reasons || "")}</td>
      </tr>`;
      if (expanded) {
        html += `<tr class="signal-detail-row"><td colspan="6">${renderDetail(r)}</td></tr>`;
      }
    }
    return html + `</tbody></table>`;
  }

  function render(data) {
    if (!data.available) {
      root.innerHTML = `<p class="warn">${escapeHtml(data.message)}</p>`;
      return;
    }
    const counts = data.watchlist_counts || {};
    let html = "";
    if (data.stale_warning) {
      html += `<p class="warn">${escapeHtml(data.stale_warning)}</p>`;
    }
    html += `<dl class="meta-grid">
      <dt>Last run</dt><dd>${escapeHtml(data.last_run)}</dd>
      <dt>Actions</dt><dd>${data.actions} of ${data.watchlist_count}
        (stocks ${counts.stock || 0}, ETFs ${counts.etf || 0}, ETCs ${counts.etc || 0})
        · ${data.notified ? "notified" : "not notified"}</dd>
      <dt>Model</dt><dd>${escapeHtml(data.model)}</dd>
    </dl>`;
    for (const section of data.sections || []) {
      html += `<h2>${escapeHtml(section.label)} <span class="muted">(${section.watchlist_count} on watchlist)</span></h2>`;
      html += renderRows(section.rows);
    }
    if (data.errors && data.errors.length) {
      html += `<h2>Errors</h2><ul class="errors">`;
      for (const e of data.errors) html += `<li>${escapeHtml(e)}</li>`;
      html += `</ul>`;
    }
    html += `<p class="muted">TRIM / SELL apply if you hold the position. Not financial advice.</p>`;
    root.innerHTML = html;
    mountChart(data);
  }

  function mountChart(data) {
    const host = root.querySelector(".price-chart");
    if (!host || !window.piaPriceChart) return;
    const ticker = host.getAttribute("data-ticker");
    let levels = {};
    for (const section of data.sections || []) {
      const row = (section.rows || []).find((r) => r.ticker === ticker);
      if (row) levels = row.levels || {};
    }
    window.piaPriceChart.mount(host, ticker, levels);
  }

  root.addEventListener("click", function (event) {
    if (event.target.closest(".signal-detail-row")) return;
    const row = event.target.closest("tr.signal-row");
    if (!row || !root.contains(row)) return;
    const ticker = row.getAttribute("data-ticker");
    if (!ticker) return;
    expandedTicker = expandedTicker === ticker ? null : ticker;
    // Re-render from last payload if present
    if (root._lastData) render(root._lastData);
  });

  root.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest("tr.signal-row");
    if (!row || !root.contains(row)) return;
    event.preventDefault();
    row.click();
  });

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
        refreshLabel.textContent = new Date().toLocaleTimeString();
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

  // Prefer API payload; keep SSR until first fetch fills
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
  setInterval(refresh, 10000);
})();
