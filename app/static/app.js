let payload = null;
let historyPayload = { summary: {}, rows: [] };
let alertFilter = "all";
let historyFilter = "all";

const fmt = new Intl.NumberFormat("en-GB");
const moneyGBP = new Intl.NumberFormat("en-GB", { style: "currency", currency: "GBP", maximumFractionDigits: 2 });

function escapeHtml(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#039;");
}
function ageText(iso) {
  if (!iso) return "—";
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  return `${Math.floor(seconds / 3600)}h ago`;
}
function pct(value, digits = 1, probability = false) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const n = Number(value) * (probability ? 100 : 1);
  return `${!probability && n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}
function metric(label, value, sub = "") {
  return `<article class="metric"><div class="label">${escapeHtml(label)}</div><div class="value">${escapeHtml(value)}</div><div class="sub">${escapeHtml(sub)}</div></article>`;
}
function smallMetric(label, value, sub = "") {
  return `<article class="rate-metric"><div class="label">${escapeHtml(label)}</div><div class="rate-value">${escapeHtml(value)}</div><div class="sub">${escapeHtml(sub)}</div></article>`;
}
function statusBadge(value) { return `<span class="status ${escapeHtml(value)}">${escapeHtml(value)}</span>`; }
function decisionBadge(value) { return `<span class="status decision-${escapeHtml(value)}">${escapeHtml(value || "research")}</span>`; }

function renderMetrics() {
  const r = payload.runtime || {};
  const today = r.trade_date;
  const rows = (payload.alerts || []).filter(a => !today || a.trade_date === today);
  const trade = rows.filter(a => a.decision === "trade");
  const capital = trade.reduce((sum, row) => sum + Number(row.position_size_gbp || 0), 0);
  const expected = trade.reduce((sum, row) => sum + Number(row.expected_profit_gbp || 0), 0);
  document.getElementById("metrics").innerHTML = [
    metric("Worker", r.worker_status || "unknown", ageText(r.heartbeat_at)),
    metric("Universe", fmt.format(r.universe_count || 0), "Alpaca-tradeable symbols"),
    metric("Trigger candidates", fmt.format(rows.length), today || "today"),
    metric("Trade-grade", fmt.format(trade.length), "no daily cap"),
    metric("Capital required", moneyGBP.format(capital), "£100 default per stock"),
    metric("Expected basket P&L", moneyGBP.format(expected), "sum of model EVs"),
  ].join("");
  const banner = document.getElementById("criticalBanner");
  if (r.last_error) {
    banner.className = "banner danger";
    banner.textContent = `Latest worker diagnostic: ${r.last_error}`;
  } else if ((r.model_training_dates || 0) < (payload.configuration.minimum_distinct_dates || 10)) {
    banner.className = "banner";
    banner.textContent = "Model still calibrating: candidates can appear as Watch/Research, but trade-grade alerts remain locked until the evidence-depth gates are met.";
  } else banner.className = "banner hidden";
}

function renderModelMetrics() {
  const r = payload.runtime || {};
  const c = payload.configuration || {};
  const requests = payload.calibration_requests || [];
  const latest = requests[0] || {};
  document.getElementById("modelMetrics").innerHTML = [
    smallMetric("Model", r.model_version || c.model_version || "—", r.calibration_status || "not started"),
    smallMetric("Training observations", fmt.format(r.model_training_observations || 0), `minimum effective ${c.minimum_effective_samples || 30}`),
    smallMetric("Distinct dates", fmt.format(r.model_training_dates || 0), `minimum ${c.minimum_distinct_dates || 10}`),
    smallMetric("Probability gate", pct(c.minimum_probability, 0, true), `lower bound ${pct(c.minimum_probability_lower_bound, 0, true)}`),
    smallMetric("Expected-return gate", pct(c.minimum_expected_net_return_pct), `target net ${pct(c.target_net_return_pct)}`),
    smallMetric("Downside gate", pct(c.maximum_probability_loss_5pct, 0, true), "maximum P(loss ≥5%)"),
    smallMetric("Latest calibration", latest.status || "none", latest.jobs_created ? `${latest.jobs_created} scan jobs queued` : ageText(latest.created_at)),
  ].join("");
}

function filteredAlerts() {
  const r = payload.runtime || {};
  const today = r.trade_date;
  return (payload.alerts || []).filter(row => {
    if (today && row.trade_date !== today) return false;
    if (alertFilter === "all") return true;
    if (alertFilter === "trade") return row.decision === "trade";
    if (alertFilter === "watch") return row.decision !== "trade";
    return row.scan_type === alertFilter;
  });
}
function renderAlerts() {
  const rows = filteredAlerts();
  document.getElementById("alertsBody").innerHTML = rows.map(row => {
    const reasons = (row.decision_reasons || []).join(", ") || "—";
    return `<tr>
      <td>${escapeHtml(row.rank || "—")}</td>
      <td><span class="symbol">${escapeHtml(row.symbol)}</span><div class="tiny">${escapeHtml(row.confidence_grade || "unavailable")}</div></td>
      <td>${decisionBadge(row.decision)}</td>
      <td><span class="signal-badge ${escapeHtml(row.scan_type)}">${row.scan_type === "preopen" ? "14:00" : "17:00"}</span><div class="tiny">${pct(row.signal_value, 2)}</div></td>
      <td class="${Number(row.predicted_success_probability || 0) >= .65 ? "positive" : ""}">${pct(row.predicted_success_probability, 1, true)}</td>
      <td>${pct(row.probability_lower_bound, 1, true)}</td>
      <td class="${Number(row.expected_net_return_pct || 0) >= 0 ? "positive" : "negative"}">${pct(row.expected_net_return_pct, 2)}</td>
      <td><div>P(loss≥5%): ${pct(row.probability_loss_5pct, 1, true)}</div><div class="tiny">n≈${Number(row.effective_sample_size || 0).toFixed(1)} · ${escapeHtml(reasons)}</div></td>
      <td>${row.expected_profit_gbp === null || row.expected_profit_gbp === undefined ? "—" : moneyGBP.format(row.expected_profit_gbp)}</td>
    </tr>`;
  }).join("");
  document.getElementById("alertsEmpty").classList.toggle("hidden", rows.length > 0);
}

function filteredHistory() {
  return (historyPayload.rows || []).filter(row => {
    if (historyFilter === "all") return true;
    if (historyFilter === "trade") return row.decision === "trade";
    return row.scan_type === historyFilter;
  });
}
function renderHistory() {
  const s = historyPayload.summary || {};
  document.getElementById("historySummary").innerHTML = [
    smallMetric("Completed", fmt.format(s.completed || 0), `${fmt.format(s.failed || 0)} failed`),
    smallMetric("Model-eligible", fmt.format(s.model_eligible || 0), "earlier observations"),
    smallMetric("Target-hit rate", pct(s.target_success_rate_pct), `${fmt.format(s.target_success_count || 0)} hits`),
    smallMetric("Average net return", pct(s.average_net_return_pct, 2), "target-or-close rule"),
    smallMetric("Trade-grade reviewed", fmt.format(s.trade_grade_completed || 0), "out-of-sample live flags"),
    smallMetric("Trade-grade avg net", pct(s.trade_grade_average_net_return_pct, 2), `positive ${pct(s.trade_grade_positive_rate_pct)}`),
  ].join("");
  const rows = filteredHistory();
  document.getElementById("historyBody").innerHTML = rows.map(row => `<tr>
    <td>${escapeHtml(row.trade_date)}</td><td class="symbol">${escapeHtml(row.symbol)}</td>
    <td>${decisionBadge(row.decision)}</td><td>${pct(row.predicted_success_probability, 1, true)}</td>
    <td>${row.entry_price ? `$${Number(row.entry_price).toFixed(4)}` : "—"}<div class="tiny">${escapeHtml(row.entry_source || "")}</div></td>
    <td>${row.target_hit === true ? '<span class="positive">Yes</span>' : row.target_hit === false ? 'No' : '—'}</td>
    <td class="${Number(row.net_return_pct || 0) >= 0 ? "positive" : "negative"}">${pct(row.net_return_pct, 2)}</td>
    <td>${pct(row.max_gain_pct, 2)}</td><td>${pct(row.max_drawdown_pct, 2)}</td>
    <td>${escapeHtml(row.simulated_exit_reason || "—")}</td>
    <td>${row.eligible_for_model === false ? "No" : row.eligible_for_model === true ? "Yes" : "Legacy"}</td>
  </tr>`).join("");
  document.getElementById("historyEmpty").classList.toggle("hidden", rows.length > 0);
}

function renderJobs() {
  const jobs = payload.jobs || [];
  const calibrations = payload.calibration_requests || [];
  const blocks = [];
  for (const row of calibrations) blocks.push(`<article class="job"><div class="job-top"><div class="job-name">Calibration · ${row.lookback_days} days</div>${statusBadge(row.status)}</div><div class="job-meta"><span>${escapeHtml(row.stage)}</span><span>${fmt.format(row.jobs_created || 0)} scan jobs</span><span>${ageText(row.heartbeat_at || row.created_at)}</span></div>${row.last_error ? `<div class="job-error">${escapeHtml(row.last_error)}</div>` : ""}</article>`);
  for (const row of jobs) {
    const total = Number(row.candidate_count || row.universe_count || 0);
    const current = Number(row.processed_count || 0);
    const width = total > 0 ? Math.min(100, current / total * 100) : 0;
    blocks.push(`<article class="job"><div class="job-top"><div class="job-name">${escapeHtml(row.trade_date)} · ${row.scan_type === "preopen" ? "14:00" : "17:00"}</div>${statusBadge(row.status)}</div><div class="job-meta"><span>${escapeHtml(row.stage)}</span><span>${fmt.format(current)} / ${fmt.format(total)}</span><span>${fmt.format(row.signal_count || 0)} trigger matches</span><span>${escapeHtml(row.source || "")}</span></div><div class="progress"><div style="width:${width}%"></div></div>${row.last_error ? `<div class="job-error">${escapeHtml(row.last_error)}</div>` : ""}${["failed","cancelled"].includes(row.status) ? `<button class="button secondary retry" onclick="retryJob('${row.id}', this)">Retry and resume</button>` : ""}</article>`);
  }
  document.getElementById("jobs").innerHTML = blocks.join("") || '<div class="empty">No jobs yet.</div>';
}

async function load() {
  const button = document.getElementById("refreshButton"); button.disabled = true;
  try {
    const [status, history] = await Promise.all([fetch("/api/status"), fetch("/api/history")]);
    if (!status.ok || !history.ok) throw new Error("API request failed");
    payload = await status.json(); historyPayload = await history.json();
    renderMetrics(); renderModelMetrics(); renderAlerts(); renderHistory(); renderJobs();
  } catch (error) {
    const banner = document.getElementById("criticalBanner"); banner.className = "banner danger"; banner.textContent = `Dashboard refresh failed: ${error.message}`;
  } finally { button.disabled = false; }
}
async function post(url, body) { const options = { method: "POST" }; if (body) options.body = body; const response = await fetch(url, options); if (!response.ok) throw new Error(await response.text()); return response.json(); }
async function retryJob(id, button) { button.disabled = true; try { await post(`/api/jobs/${id}/retry`); await load(); } catch (error) { alert(error.message); button.disabled = false; } }
window.retryJob = retryJob;

document.getElementById("refreshButton").addEventListener("click", load);
document.getElementById("calibrationButton").addEventListener("click", async event => {
  if (!confirm("Queue a resumable 30-calendar-day historical calibration? Current-day live scans remain prioritised.")) return;
  event.currentTarget.disabled = true; const form = new FormData(); form.append("lookback_days", "30");
  try { await post("/api/calibration/queue", form); await load(); } catch (error) { alert(error.message); } finally { event.currentTarget.disabled = false; }
});
document.getElementById("cancelAllButton").addEventListener("click", async event => {
  if (!confirm("Cancel every queued/running scan, outcome review and calibration request? Completed results remain.")) return;
  event.currentTarget.disabled = true; try { const result = await post("/api/cancel-all"); alert(`Cancelled ${result.cancelled} task(s).`); await load(); } catch (error) { alert(error.message); } finally { event.currentTarget.disabled = false; }
});
document.querySelectorAll(".alert-tab").forEach(button => button.addEventListener("click", () => { document.querySelectorAll(".alert-tab").forEach(x => x.classList.remove("active")); button.classList.add("active"); alertFilter = button.dataset.filter; renderAlerts(); }));
document.querySelectorAll(".history-tab").forEach(button => button.addEventListener("click", () => { document.querySelectorAll(".history-tab").forEach(x => x.classList.remove("active")); button.classList.add("active"); historyFilter = button.dataset.historyFilter; renderHistory(); }));
document.querySelectorAll(".manual-scan").forEach(button => button.addEventListener("click", async () => { if (!confirm("Reconstruct today's frozen cutoff from SIP REST data?")) return; button.disabled = true; const form = new FormData(); form.append("scan_type", button.dataset.type); try { await post("/api/manual-scan", form); await load(); } catch (error) { alert(error.message); } finally { button.disabled = false; } }));
load(); setInterval(load, 30000);
