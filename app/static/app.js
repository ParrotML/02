"use strict";
const $ = (s) => document.querySelector(s),
  all = (s) => [...document.querySelectorAll(s)],
  esc = (v) =>
    String(v)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;");
const paths = {
  settings:
    "M3 6h6m4 0h8M3 18h11m4 0h3 M9 4h4v4H9z M14 16h4v4h-4z M3 12h2m4 0h12 M5 10h4v4H5z",
  expand: "M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5",
  chart: "M5 4v16m-2-11h4v7H3zM12 2v15m-2-12h4v7h-4zm9 2v15m-2-11h4v7h-4z",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  wallet: "M20 9V5H3v14h17v-5m0-5h-6v5h6z",
  direction: "M3 18l7-8 4 4 7-9m-7 0h7v7",
  pressure: "M2 13h5l3-9 5 16 3-7h4",
  persistence: "M3 7h12l-3-3m3 3-3 3M3 17h17l-3-3m3 3-3 3",
  patterns: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  long: "M12 3a9 9 0 1 0 9 9M12 8a4 4 0 1 0 4 4m-4 0 9-9m-5 0v5h5",
  exit_long: "M12 4H4v16h8m-2-8h11l-4-4m4 4-4 4",
  next: "M9 6l6 6-6 6",
};
const icon = (k) =>
  '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="' +
  paths[k] +
  '"/></svg>';
all("[data-icon]").forEach((i) => (i.innerHTML = icon(i.dataset.icon)));
const names = {
  HL: "Hyperliquid",
  BN: "Binance",
  BY: "Bybit",
  OK: "OKX",
  CB: "Coinbase",
};
const logos = [
  '<path fill="#72edda" d="M1 15Q4 2 10 10T21 9Q27 2 30 14Q32 25 23 23Q16 20 12 23T1 15"/>',
  '<path fill="#f5bf28" d="M16 2 25 11 21 15 16 10 11 15 7 11zM2 16l4-4 4 4-4 4zM30 16l-4-4-4 4 4 4zM16 30l9-9-4-4-5 5-5-5-4 4zM12 16l4-4 4 4-4 4z"/>',
  '<text x="0" y="20" fill="white" font-size="11" font-weight="bold">BYB<tspan fill="#f9ad22">I</tspan>T</text>',
  '<path fill="white" d="M3 3h8v8H3zM21 3h8v8h-8zM12 12h8v8h-8zM3 21h8v8H3zM21 21h8v8h-8z"/>',
  '<circle cx="16" cy="16" r="15" fill="#3569ff"/><path d="M23 14a7 7 0 1 0 0 4" stroke="white" stroke-width="4" fill="none"/>',
];
const fmt = (x, n = 2) =>
    x == null
      ? "—"
      : x.toLocaleString("en-US", {
          minimumFractionDigits: n,
          maximumFractionDigits: n,
        }),
  pct = (x) => (x == null ? "—" : fmt(100 * x, 3) + "%"),
  usd = (x) => (x == null ? "—" : "$" + fmt(x)),
  utc = (t) => new Date(t * 1000).toISOString().slice(0, 19).replace("T", " "),
  pretty = (s) => s.replaceAll("_", " "),
  side = (x) => (x > 0 ? "Long" : x < 0 ? "Short" : "Neutral");
const metrics = (sel, data) =>
  ($(sel).innerHTML = Object.entries(data)
    .map(([k, v]) => "<div><span>" + k + "</span><b>" + esc(v) + "</b></div>")
    .join(""));
const table = (sel, headers, rows, empty = "No records yet") =>
  ($(sel).innerHTML = rows.length
    ? '<div class="scroll"><table><thead><tr>' +
      headers.map((h) => "<th>" + h + "</th>").join("") +
      "</tr></thead><tbody>" +
      rows
        .map(
          (row) =>
            "<tr>" +
            row.map((x) => "<td>" + esc(x ?? "—") + "</td>").join("") +
            "</tr>",
        )
        .join("") +
      "</tbody></table></div>"
    : empty);
let snapshot,
  offset = 0,
  lastSeq,
  chart,
  bars = [],
  candles,
  volume,
  vwap,
  lines = [],
  range = 96,
  ws,
  delay = 1000,
  lastCandle;
async function api(url, body) {
  const r = await fetch(
    url,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  if (r.status === 401) {
    location.assign("/login");
    throw Error("Sign in required");
  }
  const data = await r.json();
  if (!r.ok)
    throw Error(
      Array.isArray(data.detail)
        ? data.detail
            .map((x) => x.loc.slice(1).join(" ") + " " + x.msg)
            .join(", ")
        : data.detail,
    );
  return data;
}
function route() {
  const id = ["#paper", "#feeds"].includes(location.hash)
    ? location.hash
    : "#overview";
  all("main section").forEach((s) => (s.hidden = "#" + s.id !== id));
  all("nav a").forEach((a) => a.classList.toggle("on", a.hash === id));
  if (id === "#paper") historyPage();
  if (id === "#overview") requestAnimationFrame(() => resize());
  window.scrollTo(0, 0);
}
window.onhashchange = route;
function resize() {
  if (chart && $("#plot").clientWidth)
    chart.resize($("#plot").clientWidth, $("#plot").clientHeight);
}
function frame() {
  if (chart && bars.length)
    chart.timeScale().setVisibleLogicalRange({
      from: Math.max(0, bars.length - range),
      to: bars.length + 3,
    });
}
function draw() {
  if (!bars.length) return;
  const init = !chart;
  if (init) {
    if (!window.LightweightCharts) {
      $("#empty").textContent = "Chart library unavailable";
      return;
    }
    $("#empty").hidden = true;
    chart = LightweightCharts.createChart($("#chart"), {
      layout: {
        background: { color: "#10141a" },
        textColor: "#8996aa",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "#1d222b" },
        horzLines: { color: "#1d222b" },
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderVisible: false,
      },
      rightPriceScale: {
        borderVisible: false,
        scaleMargins: { top: 0.09, bottom: 0.24 },
      },
    });
    candles = chart.addCandlestickSeries({
      upColor: "#41d5aa",
      downColor: "#f16e78",
      wickUpColor: "#41d5aa",
      wickDownColor: "#f16e78",
      borderVisible: false,
    });
    volume = chart.addHistogramSeries({
      priceScaleId: "vol",
      priceFormat: { type: "volume" },
      lastValueVisible: false,
      priceLineVisible: false,
    });
    volume
      .priceScale()
      .applyOptions({ scaleMargins: { top: 0.83, bottom: 0 } });
    vwap = chart.addLineSeries({
      color: "#ab97ff",
      lineWidth: 1,
      priceLineVisible: false,
      visible: !$("#vw").classList.contains("off"),
    });
    new ResizeObserver(resize).observe($("#plot"));
    resize();
  }
  candles.setData(bars);
  volume.setData(
    bars.map((b) => ({
      time: b.time,
      value: b.volume,
      color: b.close >= b.open ? "#237364" : "#883f4b",
    })),
  );
  let v = 0,
    p = 0;
  vwap.setData(
    bars.map((b, i) => {
      const val = (x) => (x.volume * (x.high + x.low + x.close)) / 3;
      v += b.volume;
      p += val(b);
      if (i >= 96) {
        v -= bars[i - 96].volume;
        p -= val(bars[i - 96]);
      }
      return v && i >= 95 ? { time: b.time, value: p / v } : { time: b.time };
    }),
  );
  if (init) frame();
}
async function loadChart() {
  bars = await api("/api/candles");
  draw();
}
function annotations(w) {
  if (!chart) return;
  lines.forEach((l) => candles.removePriceLine(l));
  lines = [];
  for (const p of w.lots)
    for (const [title, price, color] of [
      ["Entry", p.entry, "#60dabc"],
      [p.stop === p.initial_stop ? "Stop" : "Trail", p.stop, "#f6bc67"],
      ["Liq.", p.liq, "#fd7782"],
    ])
      lines.push(
        candles.createPriceLine({
          price,
          color,
          lineWidth: 1,
          title: title + " " + p.id.slice(-4),
        }),
      );
  candles.setMarkers(
    w.recent
      .filter((r) => ["entry", "close", "partial"].includes(r.kind))
      .reverse()
      .map((r) => ({
        time: Math.floor(r.time / 900) * 900,
        position: r.side === 1 ? "belowBar" : "aboveBar",
        color: r.kind === "entry" ? "#67e8c6" : "#f9af73",
        shape: r.kind === "entry" ? "circle" : "square",
        text: r.kind,
      })),
  );
}
all(".range button").forEach(
  (b, i) =>
    (b.onclick = () => {
      all(".range button").forEach((x) =>
        x.classList.toggle("active", x === b),
      );
      range = [48, 96, 288, 672][i];
      frame();
    }),
);
$("#expand").onclick = () =>
  document.fullscreenElement
    ? document.exitFullscreen()
    : $(".chartBox").requestFullscreen();
$("#vw").onclick = () => {
  const off = $("#vw").classList.toggle("off");
  vwap?.applyOptions({ visible: !off });
};
const titles = {
  direction: "Direction",
  pressure: "Pressure",
  persistence: "Persistence",
  patterns: "Patterns",
  long: "Entry quality",
  exit_long: "Exit urgency",
};
function cards(x) {
  $("#cards").innerHTML = Object.entries(titles)
    .map(([k, title], i) => {
      const g = x[k],
        v = g.score,
        active = x.patterns.filter((p) => p.state !== "invalidated"),
        pair = i > 3,
        other = pair ? x[k.replace("long", "short")] : null;
      const valid = i === 3 ? !!x.atr : v != null;
      const label = !valid
        ? "Unavailable"
        : !x.ready
          ? "Stale"
          : i !== 3 && g.coverage < x.minimum
            ? "Warming up"
            : i === 3
              ? "Closed bars"
              : "Provisional";
      const value =
        i === 3
          ? valid
            ? active.length + " active"
            : "—"
          : pair
            ? "L " + fmt(v, 0) + "   /   S " + fmt(other.score, 0)
            : fmt(v, 0);
      const desc = [
        valid ? "12h " + g.label + " · 24h " + x.day.label : "12h and 24h bias",
        valid
          ? "Aligned to " + side(Math.sign(x.direction.score))
          : "Requires a directional bias",
        valid ? g.label + " · 4h " + side(x.trend) : "Continuation vs reversal",
        active[0]?.name ||
          (valid ? "No active pattern" : "Waiting for closed bars"),
        "Long and short setup quality",
        "Long and short exit pressure",
      ][i];
      return (
        '<button class="card" data-question="' +
        k +
        '" style="--tone:' +
        ["#65dcba", "#75b7fa", "#b198ff", "#e7b56b", "#69d7df", "#ee8893"][i] +
        '"><div class="flex"><i>' +
        icon(k) +
        "</i><h3>" +
        title +
        '</h3><i class="right">' +
        icon("next") +
        '</i></div><div class="flex"><b>' +
        value +
        '</b><span class="right state">' +
        label +
        '</span></div><div class="desc">' +
        esc(desc) +
        '</div><div class="meter" title="Evidence coverage"><div style="width:' +
        (g.coverage ?? (valid ? 100 : 0)) +
        '%"></div></div></button>'
      );
    })
    .join("");
}
function render(x) {
  snapshot = x;
  const w = x.wallet;
  $("#clock").textContent = utc(x.now).slice(11) + " UTC";
  $("#update").textContent = utc(x.now) + " UTC";
  metrics("#market", {
    "Mid price": usd(x.mid),
    "Mark price": usd(x.mark),
    Oracle: usd(x.oracle),
    "Basis · bps":
      x.oracle && x.mid ? fmt((x.mid / x.oracle - 1) * 10000) : "—",
    "Funding · 1h": pct(x.funding),
    "OI · BTC": fmt(x.oi, 1),
  });
  const alerts = [
    x.error && "Supervisor error · " + x.error,
    w.lots.some((p) => p.uncertain || p.pending) &&
      "Open risk · uncertain exposure or exit pending",
    w.unpriced && "Unpriced funding history · entries blocked",
    w.unsettled && w.unsettled + " pending funding records",
    x.fx.dislocated && "Stablecoin dislocation",
    w.recent.find((r) => r.cap_breach) &&
      "Realized loss exceeded a modeled cap",
  ].filter(Boolean);
  $("#alert").hidden = !alerts.length;
  $("#alert").textContent = alerts.join(" · ");
  let count = 0;
  $("#venues").innerHTML = Object.entries(names)
    .map(([id, name], i) => {
      const keys = Object.entries(x.health).filter(
        ([k]) => k.startsWith(id + ".") && k.endsWith(".pulse"),
      );
      const live = keys.some(([, r]) => r.valid),
        err = keys.some(([, r]) => r.error);
      if (live) count++;
      return (
        '<div class="flex venue"><svg viewBox="0 0 32 32">' +
        logos[i] +
        "</svg>" +
        name +
        '<span class="right dot ' +
        (live && !err ? "good" : err ? "warn" : "") +
        '">' +
        (live
          ? err
            ? "Partial"
            : "Connected"
          : err
            ? "Retrying"
            : "Waiting") +
        "</span></div>"
      );
    })
    .join("");
  $("#count").textContent = count + " / 5 online";
  $("#warm").textContent = x.ready
    ? x.gates.includes("Incomplete windows")
      ? "Warming up · " + x.bars + " bars"
      : x.gates.length
        ? "Entries gated · 15m"
        : "Provisional · 15m"
    : "Target feed unavailable";
  $("#bar").textContent = x.candle
    ? "Vol " + fmt(x.candle.volume) + " BTC · " + fmt(x.candle.close)
    : bars.length
      ? "Historical candles"
      : "No recent candles";
  if (
    x.chart_size !== bars.length &&
    (!x.candle || lastCandle === x.candle.time)
  )
    loadChart();
  if (x.candle) {
    if (lastCandle !== x.candle.time) {
      lastCandle = x.candle.time;
      loadChart();
    } else if (bars.length && bars.at(-1).time === lastCandle) {
      bars[bars.length - 1] = x.candle;
      draw();
    }
  }
  annotations(w);
  cards(x);
  $("#auto").textContent = x.auto ? "Automation enabled" : "Automation off";
  metrics("#account", {
    Equity: usd(w.equity),
    "Free margin": usd(w.free),
    Locked: usd(w.locked),
    "Open risk": usd(w.risk),
    "Realized net": usd(w.realized - w.fees + w.funding),
    Unrealized: usd(w.unrealized),
    Fees: usd(w.fees),
    Funding: usd(w.funding),
    "Drawdown max": pct(w.drawdown),
    "Win rate": pct(w.win_rate),
    "Closed lots": w.count,
    "Net BTC": fmt(w.exposure, 5),
  });
  $("#lots").innerHTML =
    w.lots
      .map(
        (p) =>
          '<article><div class="flex"><h2>' +
          side(p.side) +
          " · " +
          p.leverage +
          "× · " +
          fmt(p.q, 5) +
          ' BTC</h2><button class="right" data-lot="' +
          p.id +
          '" data-action="close">Close</button></div><p class="warn">' +
          esc(p.pending?.reason || "") +
          '</p><div class="metrics" id="lot' +
          p.time +
          '"></div></article>',
      )
      .join("") || "<article>No open lots · " + esc(w.status) + "</article>";
  w.lots.forEach((p) =>
    metrics("#lot" + p.time, {
      Entry: usd(p.entry),
      Stop: usd(p.stop),
      "Est. liquidation": usd(p.liq),
      Margin: usd(p.margin),
      "Exit net": usd(p.executable),
      Risk: usd(p.risk),
    }),
  );
  table(
    "#log",
    ["UTC", "Event", "Reason", "Cash change"],
    w.recent
      .slice(0, 25)
      .map((r) => [utc(r.time), r.kind, r.reason, usd(r.amount)]),
  );
  if (lastSeq !== w.serial && !$("#paper").hidden) historyPage();
  lastSeq = w.serial;
  metrics("#feedMetrics", {
    "USDC/USDT": fmt(x.fx.q, 5),
    "USDT/USD": fmt(x.fx.usd, 5),
    "FX quality": !x.fx.usd ? "Missing" : x.fx.proxy ? "Proxy" : "Observed",
    "15m bars": x.bars,
    "1m samples": x.minutes,
    "BTC leverage": x.meta ? x.meta.leverage + "×" : "—",
  });
  table(
    "#channels",
    ["Channel", "Status", "Age · sec", "Last error"],
    Object.entries(x.health).map(([k, v]) => [
      k,
      v.valid ? "Fresh" : v.age == null ? "Unavailable" : "Stale",
      fmt(v.age, 1),
      v.error,
    ]),
  );
  $("#transport").textContent =
    "Dashboard connected · " +
    (x.auto ? "Paper automation on" : "Paper automation off");
}
async function historyPage() {
  const rows = await api("/api/trades?limit=21&offset=" + offset);
  $("#back").disabled = !offset;
  $("#more").disabled = rows.length <= 20;
  table(
    "#history",
    ["UTC", "Lot", "Event", "Reason", "Price", "BTC", "Net P&L", "Overrun"],
    rows
      .slice(0, 20)
      .map((r) => [
        utc(r.time),
        r.lot,
        r.kind,
        r.reason,
        usd(r.price),
        fmt(r.q, 5),
        usd(r.net),
        usd(r.overrun),
      ]),
  );
}
$("#back").onclick = () => {
  offset = Math.max(0, offset - 20);
  historyPage();
};
$("#more").onclick = () => {
  offset += 20;
  historyPage();
};
function drawer(title, html) {
  $("#title").textContent = title;
  $("#content").innerHTML = html;
  $("dialog").showModal();
}
$("#dismiss").onclick = () => $("dialog").close();
function evidence(k) {
  const x = snapshot;
  const details = (g) =>
    "<h3>" +
    fmt(g.score) +
    " points · " +
    fmt(g.coverage, 1) +
    "% coverage</h3>" +
    g.features
      .map(
        (f) =>
          "<details><summary>" +
          f.key +
          " · " +
          fmt(f.score, 1) +
          " pts</summary>" +
          esc(f.evidence) +
          "<p>" +
          f.lookback +
          " · " +
          f.units +
          " · " +
          (f.valid ? "Valid" : "Missing") +
          "</p><p>Weight " +
          fmt(f.weight, 1) +
          "% → " +
          fmt(f.effective, 1) +
          "% effective</p><pre>" +
          esc(JSON.stringify(f.raw, null, 2)) +
          "</pre></details>",
      )
      .join("");
  const extra = { long: "short", exit_long: "exit_short", direction: "day" }[k];
  drawer(
    titles[k],
    "<p>" +
      utc(x.time) +
      " UTC · " +
      (x.ready ? "Provisional" : "Target unavailable") +
      '</p><p>Heuristic points. Coverage measures available evidence. Positive direction is bullish. Positive persistence supports the 4h trend.</p><p class="warn">' +
      esc(x.gates.join(" · ")) +
      "</p>" +
      (k === "patterns"
        ? x.patterns
            .map(
              (p) =>
                "<h3>" +
                esc(p.name) +
                " · " +
                p.state +
                "</h3><pre>" +
                esc(JSON.stringify(p, null, 2)) +
                "</pre>",
            )
            .join("") || "No detected patterns"
        : (extra
            ? "<h3>" + (k === "direction" ? "12h" : "Long") + "</h3>"
            : "") +
          details(x[k]) +
          (extra
            ? "<h3>" +
              (extra === "day" ? "24h" : "Short") +
              "</h3>" +
              details(x[extra])
            : "") +
          (k === "direction"
            ? "<details><summary>Closed window statistics</summary><pre>" +
              esc(JSON.stringify(x.windows, null, 2)) +
              "</pre></details>"
            : "")),
  );
}
$("#settings").onclick = async () => {
  const c = await api("/api/config");
  const field = (k, v, name = k) =>
    "<label>" +
    pretty(k) +
    '<input name="' +
    name +
    '" ' +
    (typeof v === "boolean"
      ? 'type="checkbox" ' + (v ? "checked" : "")
      : 'type="number" min="0" step="any" required value="' + v + '"') +
    "></label>";
  drawer(
    "Paper settings",
    '<form id="config"><p>Virtual funds only. Rates and limits use fractions (0.1 = 10%). Initial equity applies at reset. Existing lots keep their original policy.</p>' +
      Object.entries(c)
        .filter(([k]) => k !== "weights")
        .map(([k, v]) => field(k, v))
        .join("") +
      "<h3>Feature weights</h3>Each group normalizes to 100." +
      Object.entries(c.weights)
        .map(
          ([g, w]) =>
            "<details><summary>" +
            g +
            "</summary>" +
            Object.entries(w)
              .map(([k, v]) => field(k, v, g + "." + k))
              .join("") +
            "</details>",
        )
        .join("") +
      '<div class="save"><output></output><div class="flex"><button type="button" class="bad" data-action="reset">Reset wallet</button><button class="primary right">Apply settings</button></div></div></form>',
  );
  $("#config").onsubmit = async (e) => {
    e.preventDefault();
    all("#config input").forEach((el) => {
      const [g, k] = el.name.split(".");
      if (k) c.weights[g][k] = el.valueAsNumber;
      else c[g] = el.type === "checkbox" ? el.checked : el.valueAsNumber;
    });
    try {
      await api("/api/config", c);
      $("dialog").close();
      render(await api("/api/snapshot"));
    } catch (e) {
      $("output").textContent = e.message;
    }
  };
};
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const { action, question, lot } = b.dataset;
  if (question) evidence(question);
  if (b.dataset.export) {
    const params = new URLSearchParams();
    if ($("#from").value) params.set("start", $("#from").value);
    if ($("#to").value) params.set("end", $("#to").value);
    location.assign("/api/export/" + b.dataset.export + ".csv?" + params);
  }
  if (!action) return;
  if (
    action === "reset" &&
    prompt(
      "Archive the wallet and any unresolved funding, then disable entries. Close all lots first. Type RESET to confirm.",
    ) !== "RESET"
  )
    return;
  if (
    action.startsWith("close") &&
    !confirm("Request paper " + pretty(action) + " at available depth?")
  )
    return;
  b.disabled = true;
  $("#settings").disabled = true;
  try {
    render(
      await api("/api/actions", {
        action,
        lot,
        confirm: action === "reset" ? "RESET" : null,
      }),
    );
    $("dialog").close();
  } catch (e) {
    alert(e.message);
  } finally {
    b.disabled = false;
    $("#settings").disabled = false;
  }
});
$("#logout").onclick = async () => {
  await api("/logout", {});
  location.assign("/login");
};
function connect() {
  ws = new WebSocket(
    (location.protocol === "https:" ? "wss://" : "ws://") +
      location.host +
      "/ws/dashboard",
  );
  ws.onmessage = (e) => {
    delay = 1000;
    render(JSON.parse(e.data));
  };
  ws.onclose = () => {
    $("#transport").textContent = "Dashboard disconnected";
    $("#alert").hidden = false;
    $("#alert").textContent = "Connection lost · displayed data is stale";
    setTimeout(async () => {
      try {
        await loadChart();
      } finally {
        connect();
      }
    }, delay);
    delay = Math.min(30000, delay * 2);
  };
}
route();
loadChart();
connect();
