/** Price chart for the dashboard detail row: close + EMA 50/200, target/stop lines, notable moves. */
(function () {
  const RANGES = [
    ["1d", "1D"],
    ["1w", "1W"],
    ["1m", "1M"],
    ["3m", "3M"],
    ["6m", "6M"],
    ["1y", "1Y"],
  ];
  const SERIES = [
    { key: "c", label: "Close", cls: "s1" },
    { key: "e50", label: "EMA 50", cls: "s2" },
    { key: "e200", label: "EMA 200", cls: "s3" },
  ];
  const SYMBOLS = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };
  const HEIGHT = 240;
  const PAD = { top: 12, right: 92, bottom: 26, left: 52 };
  const cache = new Map(); // request path -> Promise<payload>
  const selectedRange = new Map(); // ticker -> range key
  const selectedMove = new Map(); // ticker -> move day (YYYY-MM-DD)
  const SNAP_SESSIONS = 2; // crosshair snaps to a move within this many sessions

  function esc(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function money(value, currency, digits) {
    if (value == null) return "—";
    if (digits == null) digits = Math.abs(value) >= 100 ? 0 : 2;
    const amount = Number(value).toLocaleString(undefined, {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    const symbol = SYMBOLS[currency];
    return symbol ? `${symbol}${amount}` : `${amount} ${currency || ""}`.trim();
  }

  function getJson(path, params) {
    const query = new URLSearchParams(params || {});
    const token = new URLSearchParams((window.piaTokenQuery?.() || "").replace(/^\?/, ""));
    for (const [k, v] of token) query.set(k, v);
    const url = query.toString() ? `${path}?${query}` : path;
    if (!cache.has(url)) {
      const promise = fetch(url, { headers: window.piaAuthHeaders?.() || {} }).then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `Unavailable (HTTP ${res.status})`);
        return data;
      });
      promise.catch(() => cache.delete(url)); // allow retry after an error
      cache.set(url, promise);
    }
    return cache.get(url);
  }

  const load = (ticker, range) => getJson(`/api/chart/${encodeURIComponent(ticker)}`, { range });
  const loadMove = (ticker, day) =>
    getJson(`/api/chart/${encodeURIComponent(ticker)}/moves/${encodeURIComponent(day)}`);

  function pct(value) {
    if (value == null) return "—";
    return `${value > 0 ? "+" : ""}${Number(value).toFixed(1)}%`;
  }

  function longDate(iso) {
    return new Date(iso + "T00:00:00").toLocaleDateString(undefined, {
      weekday: "short",
      day: "numeric",
      month: "short",
      year: "numeric",
    });
  }

  function renderMovePanel(panel, ticker, move) {
    panel.hidden = false;
    panel.innerHTML = `<p class="muted">Looking up news around ${esc(longDate(move.d))}…</p>`;
    loadMove(ticker, move.d)
      .then((m) => {
        if (!panel.isConnected || selectedMove.get(ticker) !== move.d) return;
        const tags = [];
        if (m.market) {
          tags.push(`Market (${esc(m.market.name)}) ${pct(m.market.pct)} → ${esc(m.market.label)}`);
        }
        if (m.earnings) tags.push("Earnings news");
        let driver;
        if (m.driver_status === "ok") {
          driver = `<p class="move-driver"><span class="label muted">Likely driver</span> ${esc(m.driver)}</p>`;
        } else if (m.driver_status === "none") {
          driver = `<p class="move-driver muted">No clear catalyst in the news around this date.</p>`;
        } else {
          driver = `<p class="move-driver muted">Summary unavailable (LLM offline) — related headlines below.</p>`;
        }
        const headlines = (m.headlines || [])
          .map((h) => {
            const title = esc(h.title || "");
            const link = h.link
              ? `<a href="${esc(h.link)}" target="_blank" rel="noopener noreferrer">${title}</a>`
              : title;
            const when = h.published ? ` · ${esc(new Date(h.published).toLocaleDateString())}` : "";
            return `<li>${link} <span class="muted">— ${esc(h.source || "")}${when}</span></li>`;
          })
          .join("");
        panel.innerHTML = `<div class="move-head">
            <strong>${esc(longDate(m.day))}</strong>
            <span class="move-pct ${m.pct >= 0 ? "up" : "down"}">${m.pct >= 0 ? "▲" : "▼"} ${pct(m.pct)}</span>
            <button type="button" class="move-close" aria-label="Close">×</button>
          </div>
          ${tags.length ? `<p class="muted move-tags">${tags.join(" · ")}</p>` : ""}
          ${driver}
          ${headlines ? `<ul class="move-headlines">${headlines}</ul>` : `<p class="muted">No headlines found for these sessions.</p>`}
          <p class="muted move-note">News timing correlates with the move; it does not prove the cause.</p>`;
      })
      .catch((err) => {
        if (panel.isConnected) panel.innerHTML = `<p class="muted">${esc(err.message)}</p>`;
      });
  }

  /** ~n "nice" ticks covering [min, max]. */
  function niceTicks(min, max, n) {
    const span = max - min || Math.abs(max) || 1;
    const raw = span / n;
    const mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
    const ticks = [];
    for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) ticks.push(v);
    return ticks;
  }

  function dateLabel(iso, withYear) {
    const d = new Date(iso + "T00:00:00");
    return d.toLocaleDateString(undefined, withYear ? { month: "short", year: "2-digit" } : { day: "numeric", month: "short" });
  }

  function draw(host, payload, levels) {
    const points = payload.points || [];
    if (points.length < 2) {
      host.querySelector(".chart-plot").innerHTML = `<p class="muted">Not enough price history.</p>`;
      return;
    }
    const currency = levels.currency;
    // Intraday moves are cents-level: show 2 decimals in readouts (axis stays rounded).
    const fine = (v) => money(v, currency, payload.intraday ? 2 : undefined);
    const refs = [
      ["Prev close", payload.prev_close],
      ["Target", levels.target],
      ["Stop", levels.stop],
    ].filter(([, v]) => v != null);

    const width = Math.max(320, host.clientWidth || 640);
    const iw = width - PAD.left - PAD.right;
    const ih = HEIGHT - PAD.top - PAD.bottom;

    // Fit the axis to the prices (and prev close), like broker charts. A target or stop
    // far away would squash a 7% day into a sliver; nearby ones are pulled into view,
    // distant ones become an edge note instead.
    const values = [];
    for (const p of points) for (const s of SERIES) if (p[s.key] != null) values.push(p[s.key]);
    if (payload.prev_close != null) values.push(payload.prev_close);
    let lo = Math.min(...values);
    let hi = Math.max(...values);
    const reach = (hi - lo) * 0.25;
    const inView = (v) => v >= lo - reach && v <= hi + reach;
    for (const [, v] of refs) {
      if (inView(v)) {
        lo = Math.min(lo, v);
        hi = Math.max(hi, v);
      }
    }
    const pad = (hi - lo) * 0.06 || hi * 0.02 || 1;
    lo -= pad;
    hi += pad;
    const ticks = niceTicks(lo, hi, 4);

    const x = (i) => PAD.left + (i / (points.length - 1)) * iw;
    const y = (v) => PAD.top + (1 - (v - lo) / (hi - lo)) * ih;

    let svg = "";
    // Grid + y labels
    for (const t of ticks) {
      if (t < lo || t > hi) continue;
      svg += `<line class="grid" x1="${PAD.left}" x2="${PAD.left + iw}" y1="${y(t)}" y2="${y(t)}"/>`;
      // Integer ticks print without decimals ($80, not $80.00) so the axis reads uniformly.
      const label = money(t, currency).replace(/\.00\b/, "");
      svg += `<text class="axis" x="${PAD.left - 8}" y="${y(t)}" text-anchor="end" dominant-baseline="middle">${esc(label)}</text>`;
    }
    // X labels: ~5 evenly spaced dates
    // Intraday: 1D -> times, 1W -> weekdays. Daily: month-year only when the series spans months.
    const long = !payload.intraday && points.length > 70;
    const xLabel = (p) => {
      if (!payload.intraday) return dateLabel(p.d, long);
      if (payload.range === "1d") return p.t.slice(11);
      return new Date(p.d + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric" });
    };
    // 1W: one label where each session opens. Otherwise ~5 evenly spaced labels.
    const xIdx = [];
    if (payload.intraday && payload.range !== "1d") {
      points.forEach((p, i) => {
        if (i === 0 || p.d !== points[i - 1].d) xIdx.push(i);
      });
    } else {
      const xCount = Math.min(5, points.length);
      for (let k = 0; k < xCount; k++) xIdx.push(Math.round((k / (xCount - 1)) * (points.length - 1)));
    }
    xIdx.forEach((i, k) => {
      const anchor = payload.intraday && payload.range !== "1d" ? "start" : k === 0 ? "start" : k === xIdx.length - 1 ? "end" : "middle";
      svg += `<text class="axis" x="${x(i)}" y="${HEIGHT - 6}" text-anchor="${anchor}">${esc(xLabel(points[i]))}</text>`;
    });
    // Reference lines (under the data), labelled with name + value at the right end
    for (const [name, v] of refs) {
      if (v >= lo && v <= hi) {
        svg += `<line class="ref" x1="${PAD.left}" x2="${PAD.left + iw}" y1="${y(v)}" y2="${y(v)}"/>`;
        svg += `<text class="ref-label" x="${PAD.left + iw + 6}" y="${y(v)}" dominant-baseline="middle">${name} ${esc(money(v, currency))}</text>`;
      } else {
        const above = v > hi;
        const ey = above ? PAD.top + 4 : PAD.top + ih - 4;
        svg += `<text class="ref-label" x="${PAD.left + iw + 6}" y="${ey}" dominant-baseline="middle">${above ? "↑" : "↓"} ${name} ${esc(money(v, currency))}</text>`;
      }
    }
    // Series lines, EMAs first so Close sits on top
    for (const s of [...SERIES].reverse()) {
      let d = "";
      let pen = false;
      points.forEach((p, i) => {
        const v = p[s.key];
        if (v == null) {
          pen = false;
          return;
        }
        d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
        pen = true;
      });
      if (d) svg += `<path class="line ${s.cls}" d="${d}"/>`;
    }
    const last = points.length - 1;
    svg += `<circle class="dot s1" cx="${x(last)}" cy="${y(points[last].c)}" r="4"/>`;
    // Notable-move markers: shape carries direction (▲ up, ▼ down), drawn on the close line.
    const moves = payload.moves || [];
    const moveAt = new Map(); // point index -> move
    for (const m of moves) {
      // Last point of the day: on intraday charts the daily move is complete at the close.
      const i = points.map((p) => p.d).lastIndexOf(m.d);
      if (i < 0) continue;
      moveAt.set(i, m);
      const cx = x(i);
      const cy = y(points[i].c);
      const tri = m.pct >= 0
        ? `${cx},${cy - 11} ${cx - 5},${cy - 3} ${cx + 5},${cy - 3}`
        : `${cx},${cy + 11} ${cx - 5},${cy + 3} ${cx + 5},${cy + 3}`;
      svg += `<polygon class="move-marker${selectedMove.get(payload.ticker) === m.d ? " selected" : ""}" points="${tri}"/>`;
    }
    // Crosshair layer
    svg += `<g class="cross" display="none"><line class="cross-line" y1="${PAD.top}" y2="${PAD.top + ih}"/>`;
    for (const s of SERIES) svg += `<circle class="dot ${s.cls}" data-key="${s.key}" r="4"/>`;
    svg += `</g><rect class="hit" x="${PAD.left}" y="${PAD.top}" width="${iw}" height="${ih}"/>`;

    // Legend lists only the series that are drawn (EMAs need 50 / 200 sessions).
    for (const s of SERIES) {
      const drawn = points.some((p) => p[s.key] != null);
      const entry = host.querySelector(`.chart-legend [data-key="${s.key}"]`);
      if (entry) entry.hidden = !drawn;
    }

    // 1D: day change against the previous close, as brokers headline it.
    let summary = "";
    if (payload.range === "1d" && payload.prev_close) {
      const lastClose = points[last].c;
      const change = (lastClose / payload.prev_close - 1) * 100;
      summary = `<div class="chart-summary"><strong>${esc(fine(lastClose))}</strong>
        <span class="move-pct ${change >= 0 ? "up" : "down"}">${change >= 0 ? "▲" : "▼"} ${pct(change)}</span>
        <span class="muted">vs prev close ${esc(fine(payload.prev_close))} · regular session, 1-min bars</span></div>`;
    }

    const plot = host.querySelector(".chart-plot");
    plot.innerHTML = `${summary}<svg viewBox="0 0 ${width} ${HEIGHT}" width="100%" height="${HEIGHT}" tabindex="0" role="img"
        aria-label="${esc(payload.ticker)} daily close with EMA 50 and EMA 200 — arrow keys to inspect, Enter on a marked move for news">${svg}</svg>
      <div class="chart-tip" hidden></div>`;

    const svgEl = plot.querySelector("svg");
    const cross = svgEl.querySelector(".cross");
    const tip = plot.querySelector(".chart-tip");
    let current = null;

    function snap(i) {
      let best = null;
      for (const j of moveAt.keys()) {
        if (Math.abs(j - i) <= SNAP_SESSIONS && (best == null || Math.abs(j - i) < Math.abs(best - i))) best = j;
      }
      return best == null ? i : best;
    }

    function show(i) {
      current = Math.max(0, Math.min(last, i));
      const p = points[current];
      const cx = x(current);
      cross.removeAttribute("display");
      const line = cross.querySelector(".cross-line");
      line.setAttribute("x1", cx);
      line.setAttribute("x2", cx);
      for (const dot of cross.querySelectorAll(".dot")) {
        const v = p[dot.dataset.key];
        dot.setAttribute("display", v == null ? "none" : "inline");
        if (v != null) {
          dot.setAttribute("cx", cx);
          dot.setAttribute("cy", y(v));
        }
      }
      let rows = SERIES.filter((s) => p[s.key] != null || points.some((q) => q[s.key] != null)).map(
        (s) => `<div><span class="swatch ${s.cls}"></span>${s.label}<b>${esc(fine(p[s.key]))}</b></div>`
      ).join("");
      rows += refs.map(([name, v]) => `<div><span class="swatch ref"></span>${name}<b>${esc(fine(v))}</b></div>`).join("");
      const move = moveAt.get(current);
      if (move) rows += `<div class="tip-move">${move.pct >= 0 ? "▲" : "▼"} ${pct(move.pct)} day · click for news</div>`;
      const stamp = new Date(p.d + "T00:00:00").toLocaleDateString() + (p.t ? ` ${p.t.slice(11)}` : "");
      tip.innerHTML = `<div class="tip-date">${esc(stamp)}</div>${rows}`;
      svgEl.style.cursor = move ? "pointer" : "crosshair";
      tip.hidden = false;
      const scale = svgEl.clientWidth / width || 1;
      const px = cx * scale;
      const left = px + 12 + tip.offsetWidth > plot.clientWidth ? px - 12 - tip.offsetWidth : px + 12;
      tip.style.left = `${Math.max(0, left)}px`;
      tip.style.top = `${svgEl.offsetTop + 8}px`;
    }

    function hide() {
      current = null;
      cross.setAttribute("display", "none");
      tip.hidden = true;
    }

    svgEl.addEventListener("pointermove", (ev) => {
      const rect = svgEl.getBoundingClientRect();
      const sx = ((ev.clientX - rect.left) / rect.width) * width;
      show(snap(Math.round(((sx - PAD.left) / iw) * last)));
    });
    svgEl.addEventListener("pointerleave", hide);
    svgEl.addEventListener("blur", hide);
    svgEl.addEventListener("keydown", (ev) => {
      if ((ev.key === "Enter" || ev.key === " ") && current != null && moveAt.has(current)) {
        ev.preventDefault();
        ev.stopPropagation();
        openMove(moveAt.get(current));
        return;
      }
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      ev.preventDefault();
      ev.stopPropagation();
      show(current == null ? last : current + (ev.key === "ArrowRight" ? 1 : -1));
    });
    // Keep row-toggle clicks from firing when interacting with the chart.
    svgEl.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (current != null && moveAt.has(current)) openMove(moveAt.get(current));
    });

    const panel = host.querySelector(".move-panel");
    function openMove(move) {
      selectedMove.set(payload.ticker, move.d);
      for (const chip of host.querySelectorAll(".move-chip")) {
        chip.setAttribute("aria-pressed", String(chip.dataset.day === move.d));
      }
      const order = [...moveAt.entries()];
      svgEl.querySelectorAll(".move-marker").forEach((el, k) => {
        el.classList.toggle("selected", order[k] && order[k][1].d === move.d);
      });
      renderMovePanel(panel, payload.ticker, move);
    }

    const chips = host.querySelector(".move-chips");
    if (moves.length) {
      chips.innerHTML = `<span class="label muted">Notable moves</span>` +
        moves
          .map(
            (m) => `<button type="button" class="move-chip" data-day="${esc(m.d)}"
              aria-pressed="${selectedMove.get(payload.ticker) === m.d}">${esc(dateLabel(m.d, false))}
              <span class="move-pct ${m.pct >= 0 ? "up" : "down"}">${m.pct >= 0 ? "▲" : "▼"} ${pct(m.pct)}</span></button>`
          )
          .join("");
      chips.onclick = (ev) => {
        ev.stopPropagation();
        const chip = ev.target.closest(".move-chip");
        const move = chip && moves.find((m) => m.d === chip.dataset.day);
        if (move) openMove(move);
      };
    } else {
      chips.innerHTML = `<span class="muted">No unusually large daily moves in this range.</span>`;
    }
    panel.onclick = (ev) => {
      ev.stopPropagation();
      if (ev.target.closest(".move-close")) {
        selectedMove.delete(payload.ticker);
        panel.hidden = true;
        panel.innerHTML = "";
        host.querySelectorAll(".move-chip").forEach((c) => c.setAttribute("aria-pressed", "false"));
        svgEl.querySelectorAll(".move-marker").forEach((el) => el.classList.remove("selected"));
      }
    };
    const open = moves.find((m) => m.d === selectedMove.get(payload.ticker));
    if (open) renderMovePanel(panel, payload.ticker, open);

    const columns = SERIES.filter((s) => points.some((p) => p[s.key] != null));
    host.querySelector(".chart-table").innerHTML = `<details><summary>Data table</summary>
      <div class="chart-table-scroll"><table><thead><tr><th>${payload.intraday ? "Time" : "Date"}</th>${columns.map((s) => `<th>${s.label}</th>`).join("")}</tr></thead>
      <tbody>${points
        .slice()
        .reverse()
        .map((p) => `<tr><td>${esc(p.t ? p.t.replace("T", " ") : p.d)}</td>${columns.map((s) => `<td>${esc(fine(p[s.key]))}</td>`).join("")}</tr>`)
        .join("")}</tbody></table></div></details>`;
  }

  /** Render the chart for `ticker` into `host`. `levels` = {currency, target, stop}. */
  function mount(host, ticker, levels) {
    const range = selectedRange.get(ticker) || "6m";
    const buttons = RANGES.map(
      ([key, label]) =>
        `<button type="button" class="seg${key === range ? " active" : ""}" data-range="${key}" aria-pressed="${key === range}">${label}</button>`
    ).join("");
    const legend = SERIES.map((s) => `<span data-key="${s.key}"><span class="swatch ${s.cls}"></span>${s.label}</span>`).join("");
    host.innerHTML = `<div class="chart-controls"><div class="segmented" role="group" aria-label="Chart range">${buttons}</div>
      <div class="chart-legend">${legend}</div></div>
      <div class="chart-plot"><p class="muted">Loading chart…</p></div>
      <div class="move-chips" role="group" aria-label="Notable moves"></div>
      <div class="move-panel" aria-live="polite" hidden></div>
      <div class="chart-table"></div>`;

    host.querySelector(".segmented").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const btn = ev.target.closest("button[data-range]");
      if (!btn) return;
      selectedRange.set(ticker, btn.dataset.range);
      mount(host, ticker, levels);
    });

    load(ticker, range)
      .then((payload) => {
        if (host.isConnected) draw(host, payload, levels || {});
      })
      .catch((err) => {
        if (host.isConnected) host.querySelector(".chart-plot").innerHTML = `<p class="muted">${esc(err.message)}</p>`;
      });
  }

  window.piaPriceChart = { mount };
})();
