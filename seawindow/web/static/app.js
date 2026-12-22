"use strict";

// 화면은 서버가 다 그려서 보낸다. 여기서는 차트, 시간 고르기, 알림, 기준 저장만 맡는다.

const $ = (id) => document.getElementById(id);

function make(tag, attributes = {}, ...children) {
  const isSvg = ["svg", "path", "line", "text", "g", "rect"].includes(tag);
  const node = isSvg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

function toast(message) {
  const box = $("toast");
  box.textContent = message;
  box.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (box.hidden = true), 6000);
}

async function send(method, url, body) {
  const response = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.ok) return;
  const { detail } = await response.json().catch(() => ({}));
  const reason = Array.isArray(detail) ? detail.map((d) => d.msg.replace(/^Value error, /, "")).join(", ") : detail;
  throw new Error(reason || "저장하지 못했어요. 잠시 뒤에 다시 해 보세요.");
}

// --- 시간표: 차트와 시간별 값 ---

const plan = $("data") && JSON.parse($("data").textContent);
let picked = 0;

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function tidyStep(top) {
  return [0.5, 1, 2, 5, 10, 20].find((step) => top / step <= 4) ?? 50;
}

function drawChart(factor) {
  const height = 150;
  const box = { left: 28, right: 4, top: 10, bottom: 22 };
  const count = plan.hours.length;
  const spread = plan.hours.map((_, i) => factor.models.map((m) => m.values[i]).filter((v) => v !== null));
  const highest = Math.max(...spread.flat(), 0);
  const top = Math.max(factor.limit * 1.2, highest * 1.08);
  const svg = make("svg", { role: "img", tabindex: "0", "aria-label": `${factor.name} 예보와 기준 ${factor.limit}${factor.unit}` });

  const render = () => {
    const width = svg.clientWidth || 600;
    const x = (i) => box.left + (i / (count - 1)) * (width - box.left - box.right);
    const y = (v) => box.top + (1 - v / top) * (height - box.top - box.bottom);
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.replaceChildren();

    const step = tidyStep(top);
    for (let v = 0; v <= top; v += step) {
      svg.append(make("line", { class: "grid", x1: box.left, x2: width - box.right, y1: y(v), y2: y(v) }));
      svg.append(make("text", { x: box.left - 8, y: y(v) + 4, "text-anchor": "end" }, String(+v.toFixed(1))));
    }
    plan.hours.forEach((hour, i) => {
      if (hour.clock !== 0 && i !== 0) return;
      if (hour.clock === 0) svg.append(make("line", { class: "grid", x1: x(i), x2: x(i), y1: box.top, y2: height - box.bottom }));
      const next = plan.hours.findIndex((h, j) => j > i && h.clock === 0);
      const room = x(next < 0 ? count - 1 : next) - x(i);
      if (room > 44) svg.append(make("text", { x: x(i) + 4, y: height - 6 }, hour.day));
    });

    // 띠는 가장 약한 예보부터 가장 센 예보까지, 선은 한가운데 예보
    const known = spread.map((v, i) => [i, v]).filter(([, v]) => v.length);
    const edge = (pick) => known.map(([i, v]) => `${x(i).toFixed(1)},${y(pick(v)).toFixed(1)}`);
    if (known.length > 1) {
      const low = edge((v) => Math.min(...v)).reverse();
      const high = edge((v) => Math.max(...v));
      svg.append(make("path", { class: "band", d: `M${high.join("L")}L${low.join("L")}Z` }));
      const over = known.map(([i, v]) => `${x(i).toFixed(1)},${y(Math.max(factor.limit, ...v)).toFixed(1)}`);
      const floor = known.map(([i, v]) => `${x(i).toFixed(1)},${y(Math.max(factor.limit, Math.min(...v))).toFixed(1)}`).reverse();
      svg.append(make("path", { class: "band-over", d: `M${over.join("L")}L${floor.join("L")}Z` }));
    }
    svg.append(make("line", { class: "limit", x1: box.left, x2: width - box.right, y1: y(factor.limit), y2: y(factor.limit) }));
    if (known.length > 1) svg.append(make("path", { class: "middle", d: `M${edge(median).join("L")}` }));
    // 기준 이름은 오른쪽 끝에 적되, 거기서 예보가 기준을 넘어 띠와 겹치면 왼쪽 끝으로 옮긴다
    const wide = Math.ceil(80 / (x(1) - x(0)));
    const crowded = (part) => Math.max(...part.flat(), 0) >= factor.limit * 0.95;
    const onLeft = crowded(spread.slice(-wide)) && !crowded(spread.slice(0, wide));
    const place = onLeft ? { x: box.left + 6, "text-anchor": "start" } : { x: width - box.right, "text-anchor": "end" };
    svg.append(make("text", { class: "limit-name", y: y(factor.limit) - 5, ...place }, `기준 ${factor.limit}${factor.unit}`));
    const cross = make("line", { class: "cross", y1: box.top, y2: height - box.bottom });
    svg.append(cross);
    svg.moveCross = () => {
      cross.setAttribute("x1", x(picked));
      cross.setAttribute("x2", x(picked));
    };
    svg.moveCross();
    svg.indexAt = (clientX) => {
      const place = (clientX - svg.getBoundingClientRect().left - box.left) / (width - box.left - box.right);
      return Math.round(Math.min(1, Math.max(0, place)) * (count - 1));
    };
  };

  svg.addEventListener("pointermove", (event) => pick(svg.indexAt(event.clientX)));
  svg.addEventListener("pointerdown", (event) => pick(svg.indexAt(event.clientX)));
  svg.addEventListener("keydown", (event) => {
    const move = { ArrowLeft: -1, ArrowRight: 1, PageUp: -24, PageDown: 24 }[event.key];
    if (!move) return;
    event.preventDefault();
    pick(picked + move);
  });
  new ResizeObserver(render).observe(svg);
  return { svg, render };
}

function pick(index) {
  picked = Math.min(plan.hours.length - 1, Math.max(0, index));
  document.querySelectorAll(".chart svg").forEach((svg) => svg.moveCross?.());

  // 시간표에서 고른 칸
  const block = [...document.querySelectorAll(".block")].findLast((b) => Number(b.dataset.index) <= picked);
  let frame = document.querySelector(".picked");
  if (!frame) frame = make("div", { class: "picked" });
  frame.style.left = `${(plan.hours[picked].clock / 24) * 100}%`;
  if (block && frame.parentElement !== block.parentElement) block.parentElement.append(frame);

  const hour = plan.hours[picked];
  const head = make("h2", {}, make("span", {}, hour.label), make("span", {}, hour.stateName));
  const names = [...new Set(plan.factors.flatMap((f) => f.models.map((m) => m.name)))];
  const cell = (factor, name) => {
    const value = factor.models.find((m) => m.name === name)?.values[picked];
    if (value === null || value === undefined) return make("td", {}, "");
    return make("td", value >= factor.limit ? { class: "over" } : {}, value.toFixed(1));
  };
  const table = make(
    "table",
    {},
    make("thead", {}, make("tr", {}, make("th", { scope: "col" }, "예보"), ...plan.factors.map((f) => make("th", { scope: "col" }, `${f.name} ${f.unit}`)))),
    make("tbody", {}, ...names.map((name) => make("tr", {}, make("th", { scope: "row" }, name), ...plan.factors.map((f) => cell(f, name))))),
    make("tfoot", {}, make("tr", {}, make("th", { scope: "row" }, "기준"), ...plan.factors.map((f) => make("td", {}, String(f.limit))))),
  );
  $("hour").replaceChildren(head, table);
}

if (plan) {
  const charts = plan.factors.map((factor) => {
    const { svg, render } = drawChart(factor);
    const caption = make("figcaption", {}, make("strong", {}, `${factor.name} ${factor.unit}`), make("span", {}, `띠는 예보 ${factor.models.length}개의 범위, 선은 가운데 값`));
    $("charts").append(make("figure", { class: "chart" }, caption, svg));
    return render;
  });
  charts.forEach((render) => render());
  pick(0);
  $("table").addEventListener("click", (event) => {
    const block = event.target.closest(".block");
    if (!block) return;
    const { left, width } = block.getBoundingClientRect();
    // 키보드로 누르면 좌표가 없으므로 덩어리의 첫 시간을 고른다
    const inside = event.detail ? Math.floor(((event.clientX - left) / width) * Number(block.dataset.span)) : 0;
    pick(Number(block.dataset.index) + Math.max(0, inside));
  });
}

// 첫 수집을 기다리는 동안 스스로 새로 고친다. 인증키를 붙여 넣는 중이면 지워지지 않게 멈춘다
if (document.querySelector("[data-waiting]")) {
  setInterval(() => {
    if (!$("key-form")?.elements.key.value) location.reload();
  }, 4000);
}

// --- 알림 ---

$("watch")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const on = button.getAttribute("aria-checked") !== "true";
  try {
    await send("PUT", "/api/watch", { spot: button.dataset.spot, work: button.dataset.work, on });
    button.setAttribute("aria-checked", String(on));
    if (on) {
      if ("Notification" in window && Notification.permission === "default") await Notification.requestPermission();
      toast("작업 가능 시간이 2시간 넘게 바뀌면 알려 드려요");
    }
  } catch (error) {
    toast(error.message);
  }
});

const allow = $("allow");
if (allow && "Notification" in window && Notification.permission === "default") {
  allow.hidden = false;
  allow.addEventListener("click", async () => {
    if ((await Notification.requestPermission()) === "granted") toast("이 화면을 켜 두면 알림이 와요");
    allow.hidden = Notification.permission !== "default";
  });
}

async function checkAlerts() {
  const key = "seawindow-last-alert";
  let seen = null;
  try {
    seen = localStorage.getItem(key);
  } catch {
    return; // 저장소를 막아 둔 브라우저에서는 같은 알림이 되풀이되므로 띄우지 않는다
  }
  const response = await fetch(`/api/alerts?after=${seen ?? 0}`).catch(() => null);
  if (!response?.ok) return;
  const { newest, alerts } = await response.json();
  localStorage.setItem(key, String(newest));
  if (seen === null) return; // 처음 연 브라우저에 지난 알림을 쏟아내지 않는다
  for (const alert of alerts.reverse()) {
    toast(alert.title);
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(alert.title, { body: alert.body, tag: `seawindow-${alert.id}`, icon: "/static/icon.svg" });
    }
  }
}
// 공개 화면에서는 묻지 않는다. 탭을 열어 둔 사람이 있으면 무료 서버가 잠들지 못한다
if (!("readOnly" in document.body.dataset)) {
  checkAlerts();
  setInterval(checkAlerts, 60_000);
}

// --- 인증키 ---

$("key-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const problem = form.querySelector(".error");
  problem.hidden = true;
  try {
    await send("PUT", "/api/key", { key: form.elements.key.value });
    form.reset();
    toast("저장했어요. 지금 자료를 받고 있어요");
    setTimeout(() => location.reload(), 3000);
  } catch (error) {
    problem.textContent = error.message;
    problem.hidden = false;
  }
});

// --- 작업 기준 ---

for (const form of document.querySelectorAll(".mine form")) {
  const id = form.dataset.work;
  const problem = form.querySelector(".error");
  const attempt = async (task) => {
    problem.hidden = true;
    try {
      await task();
      location.reload();
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
    }
  };
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const values = new FormData(form);
    const size = (name) => (values.get(name) === "" ? null : Number(values.get(name)));
    const body = {
      name: values.get("name"),
      wind: size("wind"),
      gust: size("gust"),
      wave: size("wave"),
      min_hours: size("min_hours"),
      day_only: values.has("day_only"),
    };
    attempt(() => (id ? send("PUT", `/api/works/${id}`, body) : send("POST", "/api/works", body)));
  });
  form.querySelector("[data-delete]")?.addEventListener("click", (event) => {
    // 확인 창을 띄우는 대신 한 번 더 눌러야 지운다
    const button = event.currentTarget;
    if (button.dataset.sure) return attempt(() => send("DELETE", `/api/works/${id}`));
    button.dataset.sure = "yes";
    button.textContent = "한 번 더 누르면 지워요";
  });
}
