let payload = null;
let historyPayload = { summary: {}, rows: [] };
let alertFilter = "all";
let historyFilter = "all";

const fmt = new Intl.NumberFormat("en-GB");
const fmtMoney = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 4 });

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#039;");
}

function ageText(iso) {
  if (!iso) return "—";
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  return `${Math.floor(seconds / 3600)}h ago`;
}

function metric(label, value, sub = "") {
  return `<article class="metric"><div class="label">${escapeHtml(label)}</div><div class="value">${escapeHtml(value)}</div><div class="sub">${escapeHtml(sub)}</div></article>`;
}

function smallMetric(label, value, sub = "") {
  return `<article class="rate-metric"><div class="label">${escapeHtml(label)}</div><div class="rate-value">${escapeHtml(value)}</div><div class="sub">${escapeHtml(sub)}</div></article>`;
}

function pct(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const n = Number(value);
  return `${n >= 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function renderMetrics() {
  const r = payload.runtime || {};
  const today = r.trade_date;
  const todayAlerts = (payload.alerts || []).filter(a => !today || a.trade_date === today);
  const pre = todayAlerts.filter(a => a.scan_type === "preopen").length;
  const mid = todayAlerts.filter(a => a.scan_type === "midday").length;
  document.getElementById("metrics").innerHTML = [
    metric("Worker", r.worker_status || "unknown", ageText(r.heartbeat_at)),
    metric("Data feed", (r.feed || payload.configuration.feed || "—").toUpperCase(), "REST-only · no WebSocket"),
    metric("Universe", fmt.format(r.universe_count || 0), "Alpaca-tradeable symbols"),
    metric("REST coverage", fmt.format(r.symbols_observed || 0), `${fmt.format(r.rest_batches_completed || 0)} batches complete`),
    metric("Pre-open matches", fmt.format(pre), today || "today"),
    metric("17:00 matches", fmt.format(mid), today || "today"),
    metric("Outcome reviews", fmt.format(r.outcome_reviews_completed || 0), `${fmt.format(r.outcome_reviews_pending || 0)} pending`),
    metric("Review failures", fmt.format(r.outcome_reviews_failed || 0), "individually resumable"),
  ].join("");

  const banner = document.getElementById("criticalBanner");
  if (r.worker_status === "blocked_subscription") {
    banner.className = "banner danger";
    banner.textContent = `Scanner blocked: ${r.last_error || "The configured market-data subscription is unavailable."}`;
  } else if (r.last_error) {
    banner.className = "banner";
    banner.textContent = `Latest worker diagnostic: ${r.last_error}`;
  } else {
    banner.className = "banner hidden";
  }
}

function renderRateMetrics() {
  const d = (payload.runtime || {}).alpaca_rate_diagnostics || {};
  const market = d.market_data || {};
  const trading = d.trading_api || {};
  const plan = d.plan || payload.configuration.alpaca_plan || "unknown";
  document.getElementById("ratePlan").textContent = `${String(plan).replaceAll("_", " ")} · ${(d.feed || payload.configuration.feed || "—").toUpperCase()}`;
  document.getElementById("rateMetrics").innerHTML = [
    smallMetric("Market-data budget", `${fmt.format(market.requests_in_window || 0)} / ${fmt.format(market.configured_rpm || payload.configuration.market_data_rpm || 0)}`, "requests in rolling minute"),
    smallMetric("Server remaining", market.server_remaining ?? "—", market.server_reset ? `reset ${market.server_reset}` : "header not reported"),
    smallMetric("429 responses", fmt.format(d.http_429_responses || 0), `${fmt.format(market.throttle_events || 0)} total throttle waits`),
    smallMetric("Throttle wait", `${Number(market.throttle_wait_seconds || 0).toFixed(1)}s`, market.last_throttled_at ? ageText(market.last_throttled_at) : "none"),
    smallMetric("WebSocket", "Not used", "SIP REST-only mode"),
    smallMetric("Detail concurrency", fmt.format(d.effective_detail_concurrency || payload.configuration.effective_detail_concurrency || 0), "exact trades and quotes"),
    smallMetric("Batch concurrency", fmt.format(payload.configuration.effective_batch_concurrency || 0), `${fmt.format(payload.configuration.rest_symbol_batch_size || 0)} symbols per batch`),
    smallMetric("Trading API budget", `${fmt.format(trading.requests_in_window || 0)} / ${fmt.format(trading.configured_rpm || payload.configuration.trading_api_rpm || 0)}`, "assets and calendar calls"),
  ].join("");
}

function renderAlerts() {
  const r = payload.runtime || {};
  let rows = payload.alerts || [];
  if (r.trade_date) rows = rows.filter(row => row.trade_date === r.trade_date);
  if (alertFilter !== "all") rows = rows.filter(row => row.scan_type === alertFilter);
  const body = document.getElementById("alertsBody");
  const empty = document.getElementById("alertsEmpty");
  if (!rows.length) {
    body.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  body.innerHTML = rows.map(row => {
    const value = row.scan_type === "midday" ? `${Number(row.signal_value).toFixed(2)}%` : Number(row.signal_value).toFixed(3);
    const flags = (row.quality_flags || []).length ? row.quality_flags.join(", ") : "clean";
    return `<tr>
      <td>${escapeHtml(row.rank || "—")}</td>
      <td class="symbol">${escapeHtml(row.symbol)}</td>
      <td><span class="signal-badge ${escapeHtml(row.scan_type)}">${row.scan_type === "midday" ? "17:00" : "pre-open"}</span></td>
      <td>${escapeHtml(value)}</td>
      <td>${row.price ? escapeHtml(fmtMoney.format(row.price)) : "—"}</td>
      <td class="muted">${escapeHtml(flags)}</td>
    </tr>`;
  }).join("");
}

function filteredHistoryRows() {
  let rows = historyPayload.rows || [];
  if (historyFilter !== "all") rows = rows.filter(row => row.scan_type === historyFilter);
  return rows;
}

function renderHistory() {
  const rows = filteredHistoryRows();
  const completed = rows.filter(row => row.status === "completed");
  const hit = completed.filter(row => row.hit_50pct_threshold).length;
  const closeValues = completed.map(row => Number(row.return_to_close_pct)).filter(Number.isFinite);
  const maxValues = completed.map(row => Number(row.max_gain_pct)).filter(Number.isFinite);
  const average = values => values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
  document.getElementById("historySummary").innerHTML = [
    smallMetric("Alerts recorded", fmt.format(rows.length), `${fmt.format(completed.length)} reviewed`),
    smallMetric("Reached +50%", fmt.format(hit), completed.length ? `${(hit / completed.length * 100).toFixed(1)}% of reviewed` : "—"),
    smallMetric("Average close return", pct(average(closeValues)), "from recorded alert price"),
    smallMetric("Average max gain", pct(average(maxValues)), "after the alert"),
    smallMetric("Pending review", fmt.format(rows.filter(row => ["pending", "running"].includes(row.status)).length), "runs after market close"),
    smallMetric("Failed review", fmt.format(rows.filter(row => row.status === "failed").length), "retryable without rescanning"),
  ].join("");

  const body = document.getElementById("historyBody");
  const empty = document.getElementById("historyEmpty");
  if (!rows.length) {
    body.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  body.innerHTML = rows.slice(0, 500).map(row => `<tr>
    <td>${escapeHtml(row.trade_date)}</td>
    <td class="symbol">${escapeHtml(row.symbol)}</td>
    <td><span class="signal-badge ${escapeHtml(row.scan_type)}">${row.scan_type === "midday" ? "17:00" : "pre-open"}</span></td>
    <td><span class="status ${escapeHtml(row.status)}">${escapeHtml(row.status)}</span></td>
    <td class="${Number(row.return_5m_pct) >= 0 ? "positive" : "negative"}">${pct(row.return_5m_pct)}</td>
    <td class="${Number(row.return_30m_pct) >= 0 ? "positive" : "negative"}">${pct(row.return_30m_pct)}</td>
    <td class="${Number(row.return_60m_pct) >= 0 ? "positive" : "negative"}">${pct(row.return_60m_pct)}</td>
    <td class="${Number(row.return_to_close_pct) >= 0 ? "positive" : "negative"}">${pct(row.return_to_close_pct)}</td>
    <td class="positive">${pct(row.max_gain_pct)}</td>
    <td class="negative">${pct(row.max_drawdown_pct)}</td>
    <td>${row.status === "completed" ? (row.hit_50pct_threshold ? "Yes" : "No") : "—"}</td>
  </tr>`).join("");
}

function renderJobs() {
  const container = document.getElementById("jobs");
  const jobs = payload.jobs || [];
  if (!jobs.length) {
    container.innerHTML = '<div class="empty">No live scans have run yet.</div>';
    return;
  }
  container.innerHTML = jobs.map(job => {
    const total = Number(job.candidate_count || job.universe_count || 0);
    const done = Number(job.processed_count || 0);
    const pctDone = job.status === "completed" ? 100 : (total ? Math.min(100, done / total * 100) : 0);
    const retry = ["failed", "cancelled"].includes(job.status)
      ? `<button class="button secondary retry" data-job="${escapeHtml(job.id)}">Retry and resume</button>` : "";
    return `<article class="job">
      <div class="job-top">
        <div><div class="job-name">${job.scan_type === "midday" ? "17:00 return scan" : "Pre-open exact scan"}</div><div class="muted">${escapeHtml(job.trade_date)} · ${escapeHtml(job.stage)}</div></div>
        <span class="status ${escapeHtml(job.status)}">${escapeHtml(job.status)}</span>
      </div>
      <div class="job-meta">
        <span>${fmt.format(done)} processed</span>
        <span>${fmt.format(job.signal_count || 0)} matches</span>
        <span>${fmt.format(job.retry_count || 0)} retries</span>
        <span>${ageText(job.heartbeat_at || job.created_at)}</span>
      </div>
      <div class="progress"><div style="width:${pctDone}%"></div></div>
      ${job.last_error ? `<div class="job-error">${escapeHtml(job.last_error)}</div>` : ""}
      ${retry}
    </article>`;
  }).join("");
  document.querySelectorAll(".retry").forEach(button => button.addEventListener("click", () => retryJob(button.dataset.job, button)));
}

async function load() {
  const button = document.getElementById("refreshButton");
  button.disabled = true;
  try {
    const [statusResponse, historyResponse] = await Promise.all([
      fetch("/api/status", { cache: "no-store" }),
      fetch("/api/history", { cache: "no-store" }),
    ]);
    if (!statusResponse.ok) throw new Error(await statusResponse.text());
    if (!historyResponse.ok) throw new Error(await historyResponse.text());
    payload = await statusResponse.json();
    historyPayload = await historyResponse.json();
    renderMetrics(); renderRateMetrics(); renderAlerts(); renderHistory(); renderJobs();
  } catch (error) {
    const banner = document.getElementById("criticalBanner");
    banner.className = "banner danger";
    banner.textContent = `Dashboard refresh failed: ${error.message}`;
  } finally {
    button.disabled = false;
  }
}

async function post(url, body) {
  const options = { method: "POST" };
  if (body) options.body = body;
  const response = await fetch(url, options);
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

async function retryJob(id, button) {
  button.disabled = true;
  try { await post(`/api/jobs/${id}/retry`); await load(); }
  catch (error) { alert(error.message); button.disabled = false; }
}

document.getElementById("refreshButton").addEventListener("click", load);
document.getElementById("cancelAllButton").addEventListener("click", async event => {
  if (!confirm("Cancel every queued or running scan and outcome-review task? Completed alerts and performance records remain.")) return;
  event.currentTarget.disabled = true;
  try {
    const result = await post("/api/cancel-all");
    alert(`Cancelled ${result.scan_jobs} scan job(s) and ${result.outcome_reviews} outcome review(s).`);
    await load();
  } catch (error) { alert(error.message); }
  finally { event.currentTarget.disabled = false; }
});
document.querySelectorAll(".alert-tab").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll(".alert-tab").forEach(x => x.classList.remove("active"));
  button.classList.add("active"); alertFilter = button.dataset.filter; renderAlerts();
}));
document.querySelectorAll(".history-tab").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll(".history-tab").forEach(x => x.classList.remove("active"));
  button.classList.add("active"); historyFilter = button.dataset.historyFilter; renderHistory();
}));
document.querySelectorAll(".manual-scan").forEach(button => button.addEventListener("click", async () => {
  if (!confirm("Reconstruct today\'s frozen cutoff from SIP REST data?")) return;
  button.disabled = true;
  const form = new FormData(); form.append("scan_type", button.dataset.type);
  try { await post("/api/manual-scan", form); await load(); }
  catch (error) { alert(error.message); }
  finally { button.disabled = false; }
}));

load();
setInterval(load, 30000);
