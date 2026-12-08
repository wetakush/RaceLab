const $ = (selector) => document.querySelector(selector);
const rawInput = $("#rawRequest");
const countInput = $("#countInput");
const runButton = $("#runButton");
const runLabel = $("#runLabel");
const toast = $("#toast");
let running = false;
let toastTimer;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined && text !== null) element.textContent = String(text);
  return element;
}

function showToast(message) {
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("visible");
  toastTimer = setTimeout(() => toast.classList.remove("visible"), 5000);
}

function updateCount() {
  $("#countValue").textContent = countInput.value;
}

function updateTarget() {
  const raw = rawInput.value.replace(/\r\n/g, "\n");
  const first = raw.split("\n", 1)[0].trim().split(" ");
  const host = raw.match(/^Host:\s*([^\n]+)$/im)?.[1]?.trim();
  if (first.length < 2 || !first[0]) {
    $("#parseInfo").textContent = "Вставьте запрос для автоматического определения цели";
    $("#parseInfo").classList.remove("valid");
    return;
  }
  let target = first[1];
  if (/^https?:\/\//i.test(target)) {
    try {
      const url = new URL(target);
      target = url.host + (url.pathname || "/") + url.search;
    } catch {}
  } else if (host) {
    target = host + (target.startsWith("/") ? target : "/" + target);
  }
  $("#parseInfo").textContent = `${first[0]}  →  ${target}`;
  $("#parseInfo").classList.add("valid");
}

function summaryCard(label, value, className = "") {
  const card = node("div", `summary-card ${className}`);
  card.append(node("span", "", label), node("strong", "", value));
  return card;
}

function renderSummary(data) {
  const values = data.results.map((item) => item.elapsedMs).sort((a, b) => a - b);
  const success = data.results.filter((item) => item.status >= 200 && item.status < 400).length;
  const errors = data.results.length - success;
  const median = values.length % 2 ? values[(values.length - 1) / 2] : (values[values.length / 2 - 1] + values[values.length / 2]) / 2;
  const summary = $("#summary");
  summary.replaceChildren(
    summaryCard("Ответов", data.results.length),
    summaryCard("2xx / 3xx", success, "success"),
    summaryCard("Ошибок", errors, "error"),
    summaryCard("Медиана", `${Math.round(median)} ms`, "time"),
  );
  summary.classList.remove("hidden");
}

function renderTimeline(data) {
  const timeline = $("#timeline");
  timeline.replaceChildren();
  const title = node("div", "timeline-title");
  title.append(node("span", "", "Задержка по запросам"), node("span", "", "0 → max"));
  timeline.append(title);
  const max = Math.max(...data.results.map((item) => item.elapsedMs), 1);
  data.results.forEach((item) => {
    const row = node("div", "timeline-row");
    row.append(node("span", "", `#${item.index}`));
    const track = node("div", "timeline-track");
    const fill = node("div", `timeline-fill${item.error || item.status >= 400 ? " error" : ""}`);
    fill.style.width = `${Math.max(1.5, item.elapsedMs / max * 100)}%`;
    track.append(fill);
    row.append(track, node("span", "", `${item.elapsedMs} ms`));
    timeline.append(row);
  });
  timeline.classList.remove("hidden");
}

function statusClass(status) {
  if (status >= 200 && status < 300) return "";
  if (status >= 300 && status < 400) return "s3";
  if (status >= 400 && status < 500) return "s4";
  if (status >= 500) return "s5";
  return "s0";
}

function renderResponse(item, open) {
  const card = node("details", "response-card");
  card.open = open;
  const summary = node("summary");
  summary.append(
    node("span", "request-number", `#${item.index}`),
    node("span", `status-pill ${statusClass(item.status)}`, item.status || "ERR"),
    node("span", "response-reason", item.reason || "Unknown"),
    node("span", "response-time", `${item.elapsedMs} ms`),
    node("span", "response-bytes", `${item.bytes} B${item.truncated ? "+" : ""}`),
    node("span", "response-chevron", "›"),
  );
  card.append(summary);
  const details = node("div", "response-details");
  details.append(node("div", "detail-label", "Response headers"));
  details.append(node("pre", "detail-block", Object.entries(item.headers).map(([key, value]) => `${key}: ${value}`).join("\n") || "Нет заголовков"));
  details.append(node("div", "detail-label", "Response body"));
  details.append(node("pre", "detail-block", item.body || "Пустой ответ"));
  card.append(details);
  return card;
}

function render(data) {
  $("#emptyState").classList.add("hidden");
  renderSummary(data);
  renderTimeline(data);
  const results = $("#results");
  results.replaceChildren(...data.results.map((item, index) => renderResponse(item, index === 0)));
  $("#resultSubtitle").textContent = `${data.target.method} ${data.target.host}:${data.target.port}${data.target.path}`;
}

async function runRace() {
  if (running) return;
  const rawRequest = rawInput.value.trim();
  if (!rawRequest) {
    showToast("Вставьте raw HTTP запрос из Burp");
    rawInput.focus();
    return;
  }
  running = true;
  runButton.disabled = true;
  runLabel.textContent = "Синхронизация запросов…";
  $("#liveBadge").textContent = "Выполняется";
  $("#liveBadge").className = "live-badge running";
  try {
    const response = await fetch("/api/race", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        rawRequest,
        count: Number(countInput.value),
        timeout: Number($("#timeoutInput").value || 20),
        scheme: $("#schemeInput").value,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    render(data);
    $("#liveBadge").textContent = "Завершено";
    $("#liveBadge").className = "live-badge done";
  } catch (error) {
    showToast(error.message);
    $("#liveBadge").textContent = "Ошибка";
    $("#liveBadge").className = "live-badge";
  } finally {
    running = false;
    runButton.disabled = false;
    runLabel.textContent = "Запустить race";
  }
}

countInput.addEventListener("input", updateCount);
rawInput.addEventListener("input", updateTarget);
runButton.addEventListener("click", runRace);
document.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") runRace();
});
$("#clearButton").addEventListener("click", () => {
  rawInput.value = "";
  updateTarget();
  rawInput.focus();
});
updateCount();
