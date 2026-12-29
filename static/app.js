"use strict";

const $ = (id) => document.getElementById(id);
const state = { dataset: null, view: null, ai: null, messages: [], busy: null, sort: { key: "revenue", dir: -1 }, tables: new Set() };
const charts = new Map();

/* ---------- Форматирование ---------- */
const NBSP = "\u00a0";
const nf = (digits) => new Intl.NumberFormat("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const num = (v, d = 0) => (v == null ? "—" : nf(d).format(v).replace("-", "−"));
const rub = (v) => (v == null ? "—" : num(v) + NBSP + "₽");
const pct = (v) => (v == null ? "—" : num(v, 1) + "%");
const signed = (v, format) => (v == null ? "—" : (v > 0 ? "+" : "") + format(v));
function short(v) {
  if (v == null) return "—";
  const a = Math.abs(v);
  if (a >= 1e6) return num(v / 1e6, a >= 1e7 ? 1 : 2) + NBSP + "млн";
  if (a >= 1e4) return num(v / 1e3) + NBSP + "тыс.";
  return num(v);
}
const axisNumber = (v) => {
  const [value, unit] = Math.abs(v) >= 1e6 ? [v / 1e6, NBSP + "млн"] : Math.abs(v) >= 1e4 ? [v / 1e3, NBSP + "тыс."] : [v, ""];
  return value.toLocaleString("ru-RU", { maximumFractionDigits: 2 }).replace("-", "−") + unit;
};
const narrow = () => $("main").clientWidth < 520;
const shortRub = (v) => short(v) + (v == null ? "" : NBSP + "₽");
const day = (iso, year) => new Date(iso + "T00:00").toLocaleDateString("ru-RU", { day: "numeric", month: "short", ...(year && { year: "numeric" }) });
const range = (a, b) => `${day(a)} – ${day(b, true)}`;

/* Все подписи из файла пользователя вставляются только как текст. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c != null));
  return node;
}
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/* ---------- Запросы ---------- */
async function api(path, options) {
  let response;
  try {
    response = await fetch("api/" + path, options);
  } catch {
    throw new Error("Нет связи с сервером. Проверьте, что он запущен.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const error = new Error(typeof body.detail === "string" ? body.detail : "Ошибка сервера. Попробуйте ещё раз.");
    error.status = response.status;
    throw error;
  }
  return response;
}
function showError(text) {
  $("message").textContent = text || "";
  $("message").hidden = !text;
}
const filters = () => ({
  period: $("f-period").value || null,
  marketplace: $("f-marketplace").value || null,
  category: $("f-category").value || null,
});

async function openDataset(request) {
  showError();
  $("main").setAttribute("aria-busy", "true");
  $("upload-btn").disabled = true;
  try {
    const info = await (await request()).json();
    state.dataset = info;
    $("file-info").textContent = `${info.name} · строк: ${num(info.rows)} · товаров: ${num(info.products)} · ${range(info.date_from, info.date_to)}`;
    $("demo-btn").hidden = info.name === "demo_sales.xlsx";
    $("notes").replaceChildren(...info.notes.map((n) => el("p", { textContent: n })));
    $("notes").hidden = !info.notes.length;
    $("f-period").replaceChildren(...info.periods.map((p) => new Option(p.label, p.id, false, p.id === info.default_period)));
    $("f-marketplace").replaceChildren(new Option("Все", ""), ...info.marketplaces.map((m) => new Option(m, m)));
    $("f-category").replaceChildren(new Option("Все", ""), ...info.categories.map((c) => new Option(c, c)));
    clearChat();
    await refresh();
  } catch (error) {
    showError(error.message);
  } finally {
    $("main").setAttribute("aria-busy", "false");
    $("upload-btn").disabled = false;
  }
}
const openDemo = () => openDataset(() => api("demo", { method: "POST" }));
function openFile(file) {
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  openDataset(() => api("upload", { method: "POST", body }));
}

let refreshId = 0;
async function refresh() {
  const id = ++refreshId;
  $("main").setAttribute("aria-busy", "true");
  try {
    const query = new URLSearchParams(Object.entries(filters()).filter(([, v]) => v));
    const view = await (await api(`datasets/${state.dataset.id}/overview?${query}`)).json();
    if (id !== refreshId) return;
    state.view = view;
    showError();
    render();
  } catch (error) {
    if (id === refreshId) showError(error.message);
  } finally {
    if (id === refreshId) $("main").setAttribute("aria-busy", "false");
  }
}

/* ---------- Дашборд ---------- */
function render() {
  const v = state.view;
  const p = v.period;
  $("compare").textContent = p.prev_start && v.prev
    ? `${range(p.start, p.end)}, сравнение с ${range(p.prev_start, p.prev_end)}`
    : `${range(p.start, p.end)}, без сравнения`;
  const empty = !v.kpi.revenue && !v.kpi.units;
  $("empty").hidden = !empty;
  $("content").hidden = empty;
  renderScope();
  if (!state.messages.length) renderWelcome();
  if (empty) return;

  $("headline").hidden = !v.headline;
  if (v.headline) {
    $("headline-text").textContent = v.headline.text;
    const lead = v.headline.tone === "bad" ? "Сильнее всего прибыль снизили: " : "Сильнее всего прибыль подняли: ";
    $("headline-drivers").textContent = v.headline.drivers.length
      ? lead + v.headline.drivers.map((d) => `${d.label.toLowerCase()} (${signed(d.effect, shortRub)})`).join(", ") + "."
      : "";
  }
  renderKpis(v);
  document.querySelectorAll("[data-chart]").forEach(renderCard);
  renderProducts();
}

function renderKpis({ kpi, prev, change }) {
  const delta = (value, format, goodUp = true) => {
    if (value == null) return el("p", { textContent: prev ? "нет базы для сравнения" : "" });
    const tone = Math.abs(value) < 0.05 || goodUp == null ? "" : value > 0 === goodUp ? "up" : "down";
    const arrow = Math.abs(value) < 0.05 ? "" : value > 0 ? "▲ " : "▼ ";
    return el("p", {}, el("span", { className: tone, textContent: arrow + signed(value, format) }), " к прошлому периоду");
  };
  const pp = (a, b) => (prev && a != null && b != null ? a - b : null);
  const points = (x) => num(x, 1) + NBSP + "п.п.";
  const tiles = [
    ["Выручка", shortRub(kpi.revenue), delta(change?.revenue_pct, pct)],
    ["Прибыль", shortRub(kpi.profit), delta(change?.profit_pct, pct)],
    ["Маржинальность", pct(kpi.margin), delta(pp(kpi.margin, prev?.margin), points)],
    ["Доля рекламы в выручке", pct(kpi.ad_share), delta(pp(kpi.ad_share, prev?.ad_share), points, false)],
  ];
  $("kpis").replaceChildren(...tiles.map(([label, value, d]) =>
    el("dl", { className: "kpi", style: "margin:0" }, el("dt", { textContent: label }), el("dd", { textContent: value }), d)));
}

const axisText = () => ({ color: css("--ink-2"), fontSize: 12, fontFamily: "system-ui, 'Segoe UI', sans-serif" });
const valueAxis = (format, extra) => ({
  type: "value", axisLabel: { ...axisText(), formatter: format, hideOverlap: true }, splitNumber: narrow() ? 3 : 4,
  splitLine: { lineStyle: { color: css("--line") } }, axisLine: { show: false }, axisTick: { show: false }, ...extra,
});
const categoryAxis = (data, extra) => ({
  type: "category", data, axisLabel: axisText(), axisTick: { show: false }, axisLine: { lineStyle: { color: css("--axis") } }, ...extra,
});
const legend = (lines) => ({ ...(lines && { icon: "rect", itemStyle: { borderWidth: 0 } }), top: 0, left: 0, itemWidth: 14, itemHeight: lines ? 3 : 8, textStyle: axisText() });
function tooltip(format, trigger) {
  return {
    trigger, confine: true, backgroundColor: css("--surface"), borderColor: css("--axis"), textStyle: { color: css("--ink"), fontSize: 13 },
    axisPointer: { type: trigger === "axis" ? "line" : "none", lineStyle: { color: css("--axis"), type: "solid" } },
    formatter(params) {
      const list = Array.isArray(params) ? params : [params];
      const box = el("div", {}, el("div", { textContent: list[0].name, style: "margin-bottom:4px" }));
      for (const row of format(list)) {
        box.append(el("div", {},
          el("span", { style: `display:inline-block;width:12px;height:2px;margin-right:6px;vertical-align:middle;background:${row.color}` }),
          el("b", { textContent: row.value }), " " + row.label));
      }
      return box;
    },
  };
}
const line = (name, data, color, extra) => ({
  name, type: "line", data, symbol: "circle", symbolSize: 8, showSymbol: false, lineStyle: { width: 2, color },
  itemStyle: { color, borderColor: css("--surface"), borderWidth: 2 }, ...extra,
});
function periodMark(points) {
  const first = points.findIndex((p) => p.current);
  if (first <= 0) return {};
  return { markArea: { silent: true, itemStyle: { color: css("--period") }, label: { ...axisText(), position: "top" }, data: [[{ name: "текущий период", xAxis: first }, { xAxis: points.length - 1 }]] } };
}
const cut = (text, n) => (text.length > n ? text.slice(0, n - 1) + "…" : text);
const names = (rows) => categoryAxis(rows, { inverse: true, axisLabel: { ...axisText(), formatter: (t) => cut(t, narrow() ? 17 : 26) } });

const CHARTS = {
  trend: {
    title: "Выручка и прибыль", hint: () => "Динамика, ₽",
    table: (v) => [["Дата", "Выручка", "Прибыль"], ...v.trend.map((p) => [day(p.date, true), rub(p.revenue), rub(p.profit)])],
    option: (v) => ({
      legend: legend(true), grid: { left: 8, right: 16, top: 34, bottom: 4, containLabel: true },
      tooltip: tooltip((l) => l.map((s) => ({ color: s.color, value: rub(s.value), label: s.seriesName })), "axis"),
      xAxis: categoryAxis(v.trend.map((p) => day(p.date)), { boundaryGap: v.trend.length < 2 }), yAxis: valueAxis(axisNumber),
      series: [
        line("Выручка", v.trend.map((p) => p.revenue), css("--blue"), { ...periodMark(v.trend), showSymbol: v.trend.length < 3 }),
        line("Прибыль", v.trend.map((p) => p.profit), css("--orange"), { showSymbol: v.trend.length < 3 }),
      ],
    }),
  },
  margin: {
    title: "Маржинальность", hint: () => "Прибыль в процентах от выручки",
    table: (v) => [["Дата", "Маржинальность"], ...v.trend.map((p) => [day(p.date, true), pct(p.margin)])],
    option: (v) => ({
      grid: { left: 8, right: 16, top: 24, bottom: 4, containLabel: true },
      tooltip: tooltip((l) => l.map((s) => ({ color: s.color, value: pct(s.value), label: s.seriesName })), "axis"),
      xAxis: categoryAxis(v.trend.map((p) => day(p.date)), { boundaryGap: v.trend.length < 2 }), yAxis: valueAxis((x) => num(x) + "%", { minInterval: 1 }),
      series: [line("Маржинальность", v.trend.map((p) => p.margin), css("--orange"), { ...periodMark(v.trend), showSymbol: v.trend.length < 3 })],
    }),
  },
  factors: {
    title: "Почему изменилась прибыль",
    hint: (v) => v.explanation ? `${shortRub(v.explanation.profit_before)} → ${shortRub(v.explanation.profit_after)}: вклад факторов, ₽` : "",
    table: (v) => v.explanation && [["Фактор", "Влияние на прибыль"], ...v.explanation.factors.map((f) => [f.label, signed(f.effect, rub)]), ["Итого", signed(v.explanation.change, rub)]],
    option(v) {
      const rows = v.explanation?.factors;
      if (!rows?.length) return null;
      const max = Math.max(...rows.map((f) => Math.abs(f.effect))) * (narrow() ? 2.3 : 1.5);
      return {
        grid: { left: 8, right: 8, top: 4, bottom: 4, containLabel: true },
        tooltip: tooltip((l) => l.map((s) => ({ color: s.color, value: signed(s.value, rub), label: "к прибыли" })), "item"),
        // Запас по краям, чтобы подписи не наезжали на названия факторов
        xAxis: valueAxis(short, { min: -max, max, axisLabel: { show: false }, splitLine: { show: false } }),
        yAxis: names(rows.map((f) => f.label)),
        series: [{
          type: "bar", barMaxWidth: 18,
          markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: css("--axis"), type: "solid", width: 1 }, data: [{ xAxis: 0 }] },
          data: rows.map((f) => ({
            value: f.effect,
            itemStyle: { color: css(f.effect < 0 ? "--red" : "--blue"), borderRadius: f.effect < 0 ? [4, 0, 0, 4] : [0, 4, 4, 0] },
            label: { show: true, position: f.effect < 0 ? "left" : "right", ...axisText(), color: css("--ink"), formatter: () => signed(f.effect, short) },
          })),
        }],
      };
    },
  },
  costs: {
    title: "На что уходит выручка", hint: () => "Доля расходов в выручке, %",
    table: (v) => [["Расход", "Сумма", "Доля", ...(v.prev ? ["Было"] : [])], ...v.costs.map((c) => [c.label, rub(c.amount), pct(c.share), ...(v.prev ? [pct(c.prev_share)] : [])])],
    option(v) {
      const bar = (name, key, color, label) => ({
        name, type: "bar", barMaxWidth: 12, barGap: "20%", itemStyle: { color, borderRadius: [0, 4, 4, 0] }, data: v.costs.map((c) => c[key]),
        label: { show: label, position: "right", ...axisText(), color: css("--ink"), formatter: (s) => pct(s.value) },
      });
      return {
        ...(v.prev && { legend: legend() }), grid: { left: 8, right: 44, top: v.prev ? 34 : 4, bottom: 4, containLabel: true },
        tooltip: tooltip((l) => l.map((s) => ({ color: s.color, value: pct(s.value), label: s.seriesName })), "axis"),
        xAxis: valueAxis((x) => num(x) + "%"), yAxis: names(v.costs.map((c) => c.label)),
        series: [...(v.prev ? [bar("Прошлый период", "prev_share", css("--prev"), false)] : []), bar("Текущий период", "share", css("--violet"), true)],
      };
    },
  },
  products: {
    title: "Выручка и прибыль по товарам",
    hint: (v) => (v.products.length > 10 ? "10 товаров с наибольшей выручкой, ₽" : "За текущий период, ₽"),
    table: (v) => [["Товар", "Выручка", "Прибыль", "Маржинальность"], ...v.products.slice(0, 10).map((p) => [p.name, rub(p.revenue), rub(p.profit), pct(p.margin)])],
    option(v) {
      const rows = v.products.slice(0, 10);
      const bar = (name, key, color) => ({
        name, type: "bar", barMaxWidth: 12, barGap: "20%", itemStyle: { color }, data: rows.map((p) => ({ value: p[key], itemStyle: { borderRadius: p[key] < 0 ? [4, 0, 0, 4] : [0, 4, 4, 0] } })),
      });
      return {
        legend: legend(), grid: { left: 8, right: 24, top: 34, bottom: 4, containLabel: true },
        tooltip: tooltip((l) => l.map((s) => ({ color: s.color, value: rub(s.value), label: s.seriesName })), "axis"),
        xAxis: valueAxis(axisNumber), yAxis: names(rows.map((p) => p.name)),
        series: [bar("Выручка", "revenue", css("--blue")), bar("Прибыль", "profit", css("--orange"))],
      };
    },
  },
};

function renderCard(card) {
  const key = card.dataset.chart;
  const spec = CHARTS[key];
  const v = state.view;
  const rows = spec.table(v);
  // Без предыдущего периода раскладывать нечего — карточка уступает место соседней
  if (key === "factors") card.hidden = !v.explanation;
  if (key === "costs") card.classList.toggle("wide", !v.explanation);
  const asTable = rows && state.tables.has(key);
  const toggle = rows && el("button", {
    className: "link", type: "button", textContent: asTable ? "График" : "Таблица",
    onclick() {
      asTable ? state.tables.delete(key) : state.tables.add(key);
      renderCard(card);
      card.querySelector(".link").focus();
    },
  });
  charts.get(key)?.dispose();
  charts.delete(key);
  const body = asTable
    ? el("div", { className: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ...rows[0].map((h) => el("th", { textContent: h, scope: "col" })))),
      el("tbody", {}, ...rows.slice(1).map((r) => el("tr", {}, ...r.map((c) => el("td", { textContent: c })))))))
    : el("div", { className: "plot", role: "img", "aria-label": spec.title });
  card.replaceChildren(el("div", { className: "card-head" }, el("div", {}, el("h3", { textContent: spec.title }), el("p", { textContent: spec.hint(v) })), toggle), body);
  if (asTable) return;
  const option = spec.option(v);
  if (key === "products") body.style.height = Math.min(v.products.length, 10) * 36 + 70 + "px";
  if (!option || card.hidden) return;
  const chart = echarts.init(body);
  chart.setOption({ animation: false, ...option });
  charts.set(key, chart);
}

function renderProducts() {
  const { products, prev } = state.view;
  const cell = (text, change, format) => {
    const td = el("td", { textContent: text });
    if (change != null) td.append(el("span", { className: "sub " + (change > 0 ? "up" : change < 0 ? "down" : ""), textContent: signed(change, format) }));
    return td;
  };
  const columns = [
    ["name", "Товар", (p) => el("td", { textContent: p.name })],
    ["units", "Продано, шт", (p) => cell(num(p.units))],
    ["revenue", "Выручка", (p) => cell(rub(p.revenue), p.revenue_change_pct, pct)],
    ["profit", "Прибыль", (p) => cell(rub(p.profit), p.profit_change, rub)],
    ["margin", "Маржинальность", (p) => cell(pct(p.margin), p.margin_change_pp, (x) => num(x, 1) + NBSP + "п.п.")],
    ["ad_share", "Доля рекламы", (p) => cell(pct(p.ad_share))],
    ["profit_per_unit", "Прибыль с шт.", (p) => cell(rub(p.profit_per_unit))],
  ];
  if (prev) columns.push(["cause", "Главный фактор", (p) => cell(p.main_factor?.label ?? "—", p.main_factor?.effect, rub)]);
  const { key, dir } = state.sort;
  const value = (p) => (key === "cause" ? p.main_factor?.effect : p[key]);
  const rows = [...products].sort((a, b) => {
    const [x, y] = [value(a), value(b)];
    if (x == null || y == null) return (x == null) - (y == null);
    return dir * (typeof x === "string" ? x.localeCompare(y, "ru") : x - y);
  });
  $("products-hint").textContent = prev ? "Под значением — изменение к прошлому периоду" : "";
  $("products").classList.toggle("with-cause", Boolean(prev));
  $("products").replaceChildren(
    el("thead", {}, el("tr", {}, ...columns.map(([id, title]) => {
      const th = el("th", { scope: "col" }, el("button", {
        type: "button", textContent: title + (id === key ? (dir < 0 ? " ↓" : " ↑") : ""),
        onclick() {
          state.sort = { key: id, dir: id === key ? -dir : id === "name" || id === "cause" ? 1 : -1 };
          renderProducts();
          $("products").querySelector("th[aria-sort] button").focus();
        },
      }));
      if (id === key) th.setAttribute("aria-sort", dir < 0 ? "descending" : "ascending");
      return th;
    }))),
    el("tbody", {}, ...rows.map((p) => el("tr", {}, ...columns.map(([, , make]) => make(p))))),
  );
}

/* ---------- Ассистент ---------- */
function suggestions() {
  const v = state.view;
  if (!v) return [];
  const list = [];
  const c = v.change;
  if (c?.revenue_pct > 0 && c?.profit_pct < 0) list.push("Почему растёт выручка, но падает прибыль и что с этим делать?");
  else if (c) list.push("Что сильнее всего повлияло на прибыль и что делать дальше?");
  const worst = [...v.products].filter((p) => p.revenue > 0).sort((a, b) => (a.profit_change ?? a.profit) - (b.profit_change ?? b.profit))[0];
  if (worst) list.push(`Что изменится, если поднять цену на «${worst.name}» на 5%?`);
  list.push("Где сократить рекламу с наименьшим риском?", "На какие товары сделать ставку в следующем месяце?");
  return list;
}
function renderScope() {
  const f = filters();
  $("chat-scope").textContent = "Видит: " + [$("f-period").selectedOptions[0]?.text.toLowerCase(), f.marketplace ?? "все площадки", f.category ?? "все категории"].join(", ");
}
function renderWelcome() {
  if (!state.ai) return;
  const enabled = state.ai.ai_enabled;
  const box = enabled
    ? el("p", { textContent: "Спросите о своих продажах. Ассистент сверится с данными, посчитает сценарии и предложит шаги." })
    : el("div", { className: "setup" }, el("p", {}, "Ассистент не подключён. Добавьте ", el("code", { textContent: "OPENAI_API_KEY" }), " или ", el("code", { textContent: "DEEPSEEK_API_KEY" }), " в файл ", el("code", { textContent: ".env" }), " и перезапустите сервер. Дашборд работает и без ключа."));
  $("chat-log").replaceChildren(box, el("div", { className: "suggest" }, ...suggestions().map((text) =>
    el("button", { type: "button", textContent: text, disabled: !enabled, onclick: () => ask(text) }))));
}
function clearChat() {
  state.busy?.abort();
  state.busy = null;
  state.messages = [];
  $("chat-clear").hidden = true;
  setBusy(false);
  renderWelcome();
}
function setBusy(busy) {
  $("chat-send").textContent = busy ? "Стоп" : "Спросить";
  $("ask-why").disabled = busy || !state.ai?.ai_enabled;
  $("chat-send").disabled = $("chat-input").disabled = !state.ai?.ai_enabled;
}
const markdown = (text) => DOMPurify.sanitize(marked.parse(text, { breaks: true }), { FORBID_TAGS: ["img", "style", "form", "input"], FORBID_ATTR: ["style"] });

async function ask(text) {
  text = text.trim();
  if (!text || state.busy || !state.dataset || !state.ai?.ai_enabled) return;
  const log = $("chat-log");
  if (!state.messages.length) log.replaceChildren();
  state.messages.push({ role: "user", content: text });
  const steps = el("ul", { className: "steps" }, el("li", { textContent: "Думаю…" }));
  const body = el("div", { className: "body" });
  const question = el("div", { className: "msg user", textContent: text });
  log.append(question, el("div", { className: "msg" }, steps, body));
  question.scrollIntoView({ block: "nearest" });
  log.scrollTop = log.scrollHeight;
  $("chat-clear").hidden = false;
  const controller = (state.busy = new AbortController());
  setBusy(true);

  let answer = "";
  let failure = "";
  let fresh = true;
  const seen = new Set();
  const paint = () => {
    const pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
    body.innerHTML = markdown(answer);
    if (pinned) log.scrollTop = log.scrollHeight;
  };
  const handle = (event) => {
    if (event.type === "delta") {
      if (!answer && !seen.size) steps.replaceChildren();
      if (!fresh && answer) answer += "\n\n";
      fresh = true;
      answer += event.text;
      paint();
    } else if (event.type === "step") {
      if (!seen.size) steps.replaceChildren();
      fresh = false;
      if (!seen.has(event.text)) steps.append(el("li", { textContent: event.text }));
      seen.add(event.text);
      log.scrollTop = log.scrollHeight;
    } else if (event.type === "error") failure = event.text;
    else if (event.type === "done") controller.finished = true;
  };
  try {
    const response = await api(`datasets/${state.dataset.id}/chat`, {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: controller.signal,
      body: JSON.stringify({ messages: state.messages.slice(-12), ...filters() }),
    });
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      lines.filter(Boolean).forEach((l) => handle(JSON.parse(l)));
    }
    if (!controller.finished && !failure) failure = "Ответ оборвался. Попробуйте повторить вопрос.";
  } catch (error) {
    failure = controller.signal.aborted ? "Остановлено." : error.status ? error.message : "Связь с сервером прервалась. Повторите вопрос.";
  }
  if (state.busy !== controller) return; // диалог уже очищен
  if (!seen.size) steps.replaceChildren();
  if (failure) body.append(el("p", { className: "error", textContent: failure }));
  // Неотвеченный вопрос не должен попадать в историю следующего запроса
  if (answer) state.messages.push({ role: "assistant", content: answer.slice(0, 20000) });
  else state.messages.pop();
  state.busy = null;
  setBusy(false);
}

/* ---------- События ---------- */
$("upload-btn").onclick = () => $("file-input").click();
$("file-input").onchange = (e) => { openFile(e.target.files[0]); e.target.value = ""; };
$("demo-btn").onclick = openDemo;
["f-period", "f-marketplace", "f-category"].forEach((id) => ($(id).onchange = refresh));
$("chat-clear").onclick = clearChat;
$("ask-why").onclick = () => { $("chat").scrollIntoView({ block: "nearest" }); ask(suggestions()[0]); };
$("chat-form").onsubmit = (e) => {
  e.preventDefault();
  if (state.busy) return state.busy.abort();
  const text = $("chat-input").value;
  if (!text.trim()) return;
  $("chat-input").value = "";
  ask(text);
};
$("chat-input").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!state.busy) $("chat-form").requestSubmit();
  }
};
let dragDepth = 0;
const hasFile = (e) => e.dataTransfer?.types.includes("Files");
addEventListener("dragenter", (e) => { if (hasFile(e)) { dragDepth++; $("drop").hidden = false; } });
addEventListener("dragleave", (e) => { if (hasFile(e) && --dragDepth <= 0) { dragDepth = 0; $("drop").hidden = true; } });
addEventListener("dragover", (e) => hasFile(e) && e.preventDefault());
addEventListener("drop", (e) => { if (hasFile(e)) { e.preventDefault(); dragDepth = 0; $("drop").hidden = true; openFile(e.dataTransfer.files[0]); } });
let wasNarrow = narrow();
new ResizeObserver(() => {
  if (state.view && narrow() !== wasNarrow) { wasNarrow = narrow(); render(); }
  charts.forEach((c) => c.resize());
}).observe($("main"));
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => state.view && render());
new IntersectionObserver(([entry]) => document.querySelector(".to-chat").classList.toggle("away", entry.isIntersecting)).observe($("chat"));

(async () => {
  try {
    state.ai = await (await api("config")).json();
  } catch (error) {
    $("file-info").textContent = "Данные не загружены";
    $("main").setAttribute("aria-busy", "false");
    return showError(error.message);
  }
  setBusy(false);
  await openDemo();
})();
