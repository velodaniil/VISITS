"use strict";
// Боковая панель: очередь заявок и справочники. Использует $, token и statusEl из viewer.js.

const LABELS = {
  last: "Фамилия", first: "Имя", middle: "Отчество", passport: "Номер паспорта",
  number: "Номер автомобиля", trailer: "Номер прицепа",
  container: "Номер контейнера", booking: "Номер букинга",
};
const DIRECTORY = {
  drivers: { fields: ["last", "first", "middle", "passport"], name: "водителя" },
  vehicles: { fields: ["number", "trailer"], name: "автомобиль" },
};

let data = { queue: [], drivers: [], vehicles: [] };
let tab = "queue";
let dragged = null;
let collect = null; // возвращает запись из открытой формы

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(path, method = "GET", body) {
  const response = await fetch("/api/" + path, {
    method,
    headers: { "X-Token": token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.detail || "Ошибка " + response.status);
  return result;
}

async function change(path, method, body) {
  $("panel-error").textContent = "";
  try {
    data = await api(path, method, body);
  } catch (error) {
    $("panel-error").textContent = error.message;
  }
  render();
}

async function loadData() {
  try {
    data = await api("data");
    render();
  } catch (error) {
    $("panel-error").textContent = error.message;
  }
}

const byId = (kind, id) => data[kind].find((item) => item.id === id);
const fullName = (d) => [d.last, d.first, d.middle].filter(Boolean).join(" ");

function details(pairs) {
  const list = el("dl");
  for (const [field, value] of pairs) {
    list.append(el("dt", { textContent: LABELS[field] }), el("dd", { textContent: value || "—" }));
  }
  return list;
}

function button(text, title, onclick, disabled = false) {
  return el("button", { type: "button", textContent: text, title, onclick, disabled });
}

function removeButton(kind, id, what) {
  return button("Удалить", "Удалить", () => {
    if (confirm(`Удалить ${what}?`)) change(`${kind}/${id}`, "DELETE");
  });
}

function move(from, to) {
  const ids = data.queue.map((a) => a.id);
  ids.splice(to, 0, ...ids.splice(from, 1));
  change("order", "POST", ids);
}

function queueCard(app, index) {
  const driver = byId("drivers", app.driverId) || {};
  const vehicle = byId("vehicles", app.vehicleId) || {};
  const title = `${app.container} / ${app.booking}`;
  const card = el("li", { className: "card", draggable: true },
    el("h3", { textContent: `${index + 1}. ${title}` }),
    details([
      ["last", driver.last], ["first", driver.first], ["middle", driver.middle],
      ["passport", driver.passport], ["number", vehicle.number],
      ["trailer", app.trailer ?? vehicle.trailer],
      ["container", app.container], ["booking", app.booking],
    ]),
    el("div", { className: "actions" },
      button("↑", "Выше в очереди", () => move(index, index - 1), index === 0),
      button("↓", "Ниже в очереди", () => move(index, index + 1), index === data.queue.length - 1),
      button("Изменить", "Редактировать заявку", () => openQueueEditor(app)),
      removeButton("queue", app.id, `заявку ${title}`)));

  card.ondragstart = (e) => {
    dragged = index;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", app.id); // без этого Firefox не тащит
    card.classList.add("dragging");
  };
  card.ondragend = () => { dragged = null; card.classList.remove("dragging"); };
  card.ondragover = (e) => { if (dragged !== null) e.preventDefault(); };
  card.ondrop = (e) => {
    e.preventDefault();
    if (dragged !== null && dragged !== index) move(dragged, index);
  };
  return card;
}

function directoryCard(kind, item) {
  const { fields, name } = DIRECTORY[kind];
  const title = kind === "drivers" ? fullName(item) : item.number;
  return el("li", { className: "card" },
    el("h3", { textContent: title }),
    details(fields.map((f) => [f, item[f]])),
    el("div", { className: "actions" },
      button("Изменить", "Редактировать", () => openDirectoryEditor(kind, item)),
      removeButton(kind, item.id, `${name} ${title}`)));
}

function render() {
  document.querySelectorAll("nav button").forEach((b) =>
    b.classList.toggle("active", b.dataset.tab === tab));
  $("add").textContent = tab === "queue" ? "+ Новая заявка" : "+ Добавить " + DIRECTORY[tab].name;
  const cards = data[tab].map((item, i) =>
    tab === "queue" ? queueCard(item, i) : directoryCard(tab, item));
  const empty = el("li", { className: "empty", textContent: "Пока пусто. Нажмите «+»." });
  $("list").replaceChildren(...(cards.length ? cards : [empty]));
}

// --- формы ----------------------------------------------------------------

function field(name, value = "", readOnly = false) {
  const input = el("input", { value: value ?? "", readOnly, autocomplete: "off", spellcheck: false });
  input.dataset.name = name;
  return { input, label: el("label", { textContent: LABELS[name] }, input) };
}

function openEditor(title, nodes, getItem, kind) {
  $("editor-title").textContent = title;
  $("editor-fields").replaceChildren(...nodes);
  $("editor-error").textContent = "";
  collect = () => ({ kind, item: getItem() });
  $("editor").showModal();
}

function openDirectoryEditor(kind, item = {}) {
  const { fields, name } = DIRECTORY[kind];
  const inputs = fields.map((f) => field(f, item[f]));
  openEditor(
    (item.id ? "Изменить " : "Добавить ") + name,
    inputs.map((i) => i.label),
    () => ({ id: item.id, ...Object.fromEntries(inputs.map((i) => [i.input.dataset.name, i.input.value])) }),
    kind);
}

function select(text, kind, selected, describe) {
  const node = el("select", {}, el("option", { value: "", textContent: "— выберите —" }),
    ...data[kind].map((item) => el("option", { value: item.id, textContent: describe(item) })));
  node.value = selected || "";
  return { node, label: el("label", { textContent: text }, node) };
}

function openQueueEditor(app = {}) {
  const driver = select("Водитель", "drivers", app.driverId, (d) => `${fullName(d)} · ${d.passport}`);
  const vehicle = select("Автомобиль", "vehicles", app.vehicleId,
    (v) => [v.number, v.trailer].filter(Boolean).join(" · прицеп "));
  const shown = ["last", "first", "middle", "passport"].map((f) => field(f, "", true));
  const number = field("number", "", true);
  const trailer = field("trailer");
  const container = field("container", app.container);
  const booking = field("booking", app.booking);

  const showDriver = () => {
    const d = byId("drivers", driver.node.value) || {};
    shown.forEach(({ input }) => (input.value = d[input.dataset.name] || ""));
  };
  const showVehicle = (trailerValue) => {
    const v = byId("vehicles", vehicle.node.value) || {};
    number.input.value = v.number || "";
    trailer.input.value = trailerValue ?? v.trailer ?? "";
  };
  driver.node.onchange = showDriver;
  vehicle.node.onchange = () => showVehicle();
  showDriver();
  showVehicle(app.trailer);

  openEditor(
    app.id ? `Заявка ${app.container} / ${app.booking}` : "Новая заявка",
    [driver.label, ...shown.map((s) => s.label), vehicle.label, number.label, trailer.label,
      container.label, booking.label],
    () => {
      const usual = (byId("vehicles", vehicle.node.value) || {}).trailer || "";
      const value = trailer.input.value.trim().toUpperCase();
      return {
        id: app.id, driverId: driver.node.value, vehicleId: vehicle.node.value,
        // Другой прицеп запоминается только в этой заявке.
        trailer: value === usual ? null : value,
        container: container.input.value, booking: booking.input.value,
      };
    },
    "queue");
}

$("editor-form").onsubmit = async (e) => {
  e.preventDefault();
  const { kind, item } = collect();
  try {
    data = await api(kind, "POST", item);
    $("editor").close();
    render();
  } catch (error) {
    $("editor-error").textContent = error.message;
  }
};
$("cancel").onclick = () => $("editor").close();

document.querySelectorAll("nav button").forEach((b) => (b.onclick = () => {
  tab = b.dataset.tab;
  $("panel-error").textContent = "";
  render();
}));

$("add").onclick = () => (tab === "queue" ? openQueueEditor() : openDirectoryEditor(tab));
$("toggle").onclick = () => ($("panel").hidden = !$("panel").hidden);
$("snap").onclick = async () => {
  try {
    const { path } = await api("snapshot", "POST");
    statusEl.textContent = "Снимок сохранён: " + path;
  } catch (error) {
    statusEl.textContent = "Не удалось сохранить снимок: " + error.message;
  }
};

document.addEventListener("data-changed", loadData);
loadData();
