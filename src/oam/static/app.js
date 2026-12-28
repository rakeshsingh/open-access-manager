"use strict";

async function send(method, url, body) {
  const response = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
  if (response.status === 401) { location.href = "/sign-in"; return new Promise(() => {}); }
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw new Error(data?.error ?? "Something went wrong. Try again.");
  return data;
}

async function run(form, work) {
  const error = form.querySelector(".error");
  const buttons = [...form.querySelectorAll("button")];
  if (error) error.textContent = "";
  buttons.forEach((b) => (b.disabled = true));
  try {
    await work();
  } catch (e) {
    if (error) error.textContent = e.message;
    buttons.forEach((b) => (b.disabled = false));
  }
}

// Wait briefly for the worker, so the page that comes next shows the result.
async function settled(group) {
  for (let i = 0; i < 12; i++) {
    const response = await fetch(`/api/v1/groups/${group}`).catch(() => null);
    if (response?.ok && (await response.json()).state !== "updating") return;
    await new Promise((next) => setTimeout(next, 400));
  }
}

const DAY = { day: "numeric", month: "short", year: "numeric" };
const showDay = (d) => d.toLocaleDateString(undefined, DAY);

// Access that ends at midnight is shown by its last full day.
function showEnd(end) {
  const midnight = end.getHours() + end.getMinutes() + end.getSeconds() === 0;
  return midnight ? showDay(new Date(end - 1000)) : end.toLocaleString(undefined, { ...DAY, hour: "2-digit", minute: "2-digit" });
}
document.querySelectorAll("time[data-show]").forEach((el) => {
  const t = new Date(el.dateTime);
  const midnight = t.getHours() + t.getMinutes() + t.getSeconds() === 0;
  el.textContent = el.dataset.show === "day" ? showDay(t) : el.dataset.show === "end" ? showEnd(t) : el.dataset.show === "start" && midnight ? showDay(t) : t.toLocaleString(undefined, { ...DAY, hour: "2-digit", minute: "2-digit" });
});

// --- messages after a change -----------------------------------------------

function later(message) { try { sessionStorage.setItem("done", message); } catch { /* the page still updates */ } }
try {
  const message = sessionStorage.getItem("done");
  if (message) {
    document.getElementById("toast").textContent = message;
    // Keep it through the refresh that follows once the worker has finished.
    if (!document.querySelector("[data-state=updating]")) sessionStorage.removeItem("done");
    setTimeout(() => (document.getElementById("toast").textContent = ""), 6000);
  }
} catch { /* storage can be blocked */ }

function ask(text, action, danger = true) {
  const box = document.getElementById("confirm");
  document.getElementById("confirm-text").textContent = text;
  const yes = box.querySelector("button[value=yes]");
  yes.textContent = action;
  yes.className = danger ? "danger" : "";
  box.returnValue = "no";
  box.showModal();
  box.querySelector("button[value=no]").focus();
  return new Promise((done) => box.addEventListener("close", () => done(box.returnValue === "yes"), { once: true }));
}

// --- people and group picker ------------------------------------------------

const KIND = { person: "", system: "System account", agent: "Agent", group: "Group" };

// box.picks holds the choices. With data-multi there can be several, shown as chips.
function setUpPicker(box) {
  const input = box.querySelector("input");
  const list = box.querySelector("ul");
  const kinds = box.dataset.kinds.split(" ");
  const multi = "multi" in box.dataset;
  const chips = Object.assign(document.createElement("div"), { className: "chips" });
  if (multi) box.prepend(chips);
  box.picks = [];
  let latest = 0, timer;
  const changed = () => box.dispatchEvent(new CustomEvent("picked", { bubbles: true }));
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  const drawChips = () => chips.replaceChildren(...box.picks.map((p) => {
    const chip = Object.assign(document.createElement("span"), { className: "chip", textContent: p.name });
    const remove = Object.assign(document.createElement("button"), { type: "button", textContent: "×" });
    remove.setAttribute("aria-label", `Remove ${p.name}`);
    remove.addEventListener("click", () => { box.picks = box.picks.filter((x) => x !== p); drawChips(); changed(); input.focus(); });
    chip.append(remove);
    return chip;
  }));
  box.pick = (p) => {
    if (multi) { box.picks.push(p); drawChips(); input.value = ""; }
    else { box.picks = [p]; input.value = p.name; }
    latest++;
    close();
    changed();
  };
  box.clear = () => { box.picks = []; input.value = ""; drawChips(); close(); changed(); };
  const mark = (li) => {
    for (const x of list.children) x.setAttribute("aria-selected", String(x === li));
    if (li) { input.setAttribute("aria-activedescendant", li.id); li.scrollIntoView({ block: "nearest" }); }
  };
  input.addEventListener("input", () => {
    if (!multi && box.picks.length) { box.picks = []; changed(); }
    clearTimeout(timer);
    const mine = ++latest;
    const q = input.value.trim();
    if (!q) return close();
    timer = setTimeout(async () => {
      const response = await fetch("/api/v1/search?q=" + encodeURIComponent(q) + ("grantable" in box.dataset ? "&grantable=true" : ""));
      if (!response.ok || mine !== latest) return;
      const found = (await response.json()).filter((x) => kinds.includes(x.kind) && !box.picks.some((p) => p.id === x.id && p.kind === x.kind));
      list.replaceChildren(...found.map((x, i) => {
        const li = document.createElement("li");
        li.id = `${list.id}-${i}`;
        li.role = "option";
        li.choice = x;
        li.append(x.name, Object.assign(document.createElement("span"), { className: "help", textContent: [KIND[x.kind], x.id].filter(Boolean).join(", ") }));
        li.addEventListener("mousedown", (e) => { e.preventDefault(); box.pick(x); });
        return li;
      }));
      if (found.length) mark(list.firstElementChild);
      else list.append(Object.assign(document.createElement("li"), { textContent: "No match" }));
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }, 150);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Backspace" && multi && !input.value && box.picks.length) { box.picks.pop(); drawChips(); changed(); }
    if (e.key === "Enter" && (multi || input.value) && !box.picks.length) e.preventDefault(); // not a finished form yet
    if (list.hidden) return;
    const now = list.querySelector("[aria-selected=true]");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      mark((e.key === "ArrowDown" ? now?.nextElementSibling : now?.previousElementSibling) ?? now);
    } else if (e.key === "Enter" && now) { e.preventDefault(); box.pick(now.choice); }
    else if (e.key === "Escape") { e.preventDefault(); close(); }
  });
  input.addEventListener("blur", close);
}
document.querySelectorAll(".picker").forEach(setUpPicker);

// --- how long --------------------------------------------------------------

const fromInput = (value) => { const [y, m, d] = value.split("-").map(Number); return new Date(y, m - 1, d); };
const toInput = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const plusDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);

// box.base is the day the choices count from. box.end() gives a time, or null for no end.
function setUpLength(box) {
  const date = box.querySelector("input[type=date]");
  const outcome = box.querySelector(".outcome");
  box.base = new Date();
  box.end = () => {
    const choice = box.querySelector("input:checked").value;
    if (choice === "none") return null;
    if (choice === "date" && !date.value) throw new Error("Choose the last day");
    // The last day is included, so access ends at the following midnight.
    return plusDays(choice === "date" ? fromInput(date.value) : plusDays(box.base, Number(choice)), 1);
  };
  box.high = (on) => {
    const none = box.querySelector("input[value=none]");
    none.parentElement.hidden = on;
    if (on && none.checked) box.querySelector("input[value='30']").checked = true;
    box.draw();
  };
  box.draw = () => {
    date.hidden = box.querySelector("input:checked").value !== "date";
    date.min = toInput(new Date());
    try {
      const end = box.end();
      outcome.textContent = end ? `Access ends by itself after ${showEnd(end)}.` : "Access continues until someone removes it.";
    } catch { outcome.textContent = "Choose the last day of access."; }
  };
  box.addEventListener("change", (e) => { box.draw(); if (e.target.value === "date") date.focus(); });
  box.draw();
}
document.querySelectorAll(".length").forEach(setUpLength);

// --- dialogs ---------------------------------------------------------------

document.querySelectorAll("[data-open]").forEach((button) => button.addEventListener("click", () => {
  const box = document.getElementById(button.dataset.open);
  const { relation, pick, kind, name } = button.dataset;
  box.querySelectorAll(".error").forEach((e) => (e.textContent = ""));
  if (relation) {
    box.querySelector("[name=relation]").value = relation;
    box.querySelector("h2").textContent = `Add ${relation}`;
    box.querySelector(".actions button").textContent = `Add ${relation}`;
  }
  if (box.id === "exclude") {
    const picker = box.querySelector(".picker");
    picker.clear();
    if (pick) picker.pick({ id: pick, kind, name });
  }
  box.showModal();
}));
document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

const grant = document.getElementById("grant-form");
if (grant) {
  const who = document.getElementById("grant-who")?.closest(".picker");
  const group = document.getElementById("grant-group")?.closest(".picker");
  const length = grant.querySelector(".length");
  const isLater = document.getElementById("later"), start = document.getElementById("start");
  const button = document.getElementById("grant-button");
  grant.addEventListener("picked", () => {
    if (group) {
      const high = group.picks[0]?.risk_tier === "high";
      length.high(high);
      document.getElementById("high-note").hidden = !high;
    } else button.textContent = who.picks.length > 1 ? `Add ${who.picks.length} members` : "Add member" + (who.picks.length ? "" : "s");
  });
  const starts = () => {
    start.hidden = !isLater.checked;
    start.min = toInput(plusDays(new Date(), 1));
    length.base = isLater.checked && start.value ? fromInput(start.value) : new Date();
    length.querySelector("input[value='0'] + span").textContent = isLater.checked ? "1 day" : "Today only";
    length.draw();
  };
  isLater.addEventListener("change", () => { starts(); if (isLater.checked) start.focus(); });
  start.addEventListener("change", starts);
  grant.addEventListener("submit", (e) => {
    e.preventDefault();
    run(grant, async () => {
      const typed = [who, group].find((p) => p && p.querySelector("input").value.trim() && !p.picks.length);
      if (typed) throw new Error(`Choose “${typed.querySelector("input").value.trim()}” from the list`);
      const holders = who ? who.picks : [{ id: grant.dataset.who, kind: "person", name: grant.dataset.name }];
      if (!holders.length) throw new Error("Choose who to add");
      if (group && !group.picks.length) throw new Error("Choose a group");
      if (isLater.checked && !start.value) throw new Error("Choose the first day");
      const from = isLater.checked ? fromInput(start.value) : null, end = length.end();
      if (from && end && end <= from) throw new Error("The last day is before the first day");
      const names = holders.length === 1 ? holders[0].name : `${holders.length} members`;
      const groupId = grant.dataset.group ?? group.picks[0].id;
      await send("POST", `/api/v1/groups/${groupId}/members`, {
        holders: holders.map((h) => ({ kind: h.kind === "group" ? "group" : "identity", id: h.id })),
        valid_from: from && from > new Date() ? from.toISOString() : null,
        valid_until: end?.toISOString() ?? null,
        reason: document.getElementById("grant-reason").value,
      });
      later(`Added ${names}${group ? ` to ${group.picks[0].name}` : ""}${from ? ` from ${showDay(from)}` : ""}${end ? ` until ${showEnd(end)}` : ", with no end date"}`);
      await settled(groupId);
      location.reload();
    });
  });
}

const endForm = document.getElementById("end-form");
if (endForm) {
  const length = endForm.querySelector(".length");
  let current;
  document.querySelectorAll("[data-end]").forEach((button) => button.addEventListener("click", () => {
    current = button.dataset;
    const until = current.until ? new Date(current.until) : null;
    document.getElementById("end-now").textContent = until
      ? `${current.name}'s access ends after ${showEnd(until)}.` : `${current.name}'s access has no end date.`;
    // Extending counts from the current last day; a first end date counts from today.
    length.base = until ? new Date(until - 1000) : new Date();
    for (const [value, more, fresh] of [["7", "1 more week", "1 week"], ["30", "30 more days", "30 days"], ["90", "90 more days", "90 days"]])
      length.querySelector(`input[value='${value}'] + span`).textContent = until ? more : fresh;
    length.querySelector("input[value='0']").parentElement.hidden = Boolean(until);
    length.querySelector("input[value='30']").checked = true;
    length.high("high" in current);
    endForm.querySelector(".error").textContent = "";
    document.getElementById("end-dialog").showModal();
  }));
  endForm.addEventListener("submit", (e) => {
    e.preventDefault();
    run(endForm, async () => {
      const end = length.end();
      await send("PUT", `/api/v1/assignments/${current.end}/end-date`, { valid_until: end?.toISOString() ?? null });
      later(end ? `${current.name}'s access now ends after ${showEnd(end)}` : `${current.name}'s access has no end date now`);
      location.reload();
    });
  });
}

// --- forms that call the API -----------------------------------------------

document.querySelectorAll("form[data-api]").forEach((form) => {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const [method, url] = form.dataset.api.split(" ");
    const body = {};
    for (const [key, value] of new FormData(form, event.submitter)) if (value !== "") body[key] = value;
    if (form.dataset.confirm && !(await ask(form.dataset.confirm, event.submitter?.textContent ?? "Continue", event.submitter?.classList.contains("danger")))) return;
    if ("approve" in body) body.approve = body.approve === "true";
    run(form, async () => {
      const picker = form.querySelector(".picker");
      if (picker) {
        const [picked] = picker.picks;
        if (!picked) throw new Error("Choose a name from the list");
        body[url.endsWith("/groups") ? "owner_id" : picked.kind === "group" ? "group_id" : "identity_id"] = picked.id;
      }
      const result = await send(method, url, body);
      if (form.dataset.done) later(form.dataset.done);
      if (form.dataset.go) location.href = form.dataset.go.replace("{id}", encodeURIComponent(result.id));
      else location.reload();
    });
  });
});

// Suggest an ID from the name until someone edits it.
document.querySelectorAll("[data-from]").forEach((id) => {
  const name = document.getElementById(id.dataset.from);
  let edited = false;
  id.addEventListener("input", () => (edited = id.value !== ""));
  name.addEventListener("input", () => {
    if (!edited) id.value = name.value.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+/, "").slice(0, 63).replace(/-+$/, "");
  });
});

// --- rule editor -----------------------------------------------------------

function showPreview(output, p) {
  const people = (n) => (n === 1 ? "1 person" : `${n.toLocaleString()} people`);
  const list = (rows, n) => rows.slice(0, 5).map((r) => r.name).join(", ") + (n > 5 ? ` and ${(n - 5).toLocaleString()} more` : "");
  const lines = [`${people(p.total)} would be in this group.`];
  if (p.added) lines.push(`Adds ${p.added.toLocaleString()}: ${list(p.added_sample, p.added)}.`);
  if (p.removed) lines.push(`Removes ${p.removed.toLocaleString()}: ${list(p.removed_sample, p.removed)}.`);
  if (!p.added && !p.removed) lines.push("Nobody is added or removed.");
  output.replaceChildren(...lines.map((t) => Object.assign(document.createElement("div"), { textContent: t })));
}

document.querySelectorAll("[data-preview]").forEach((button) =>
  button.addEventListener("click", async () => {
    const form = button.closest("form");
    const base = form.dataset.api.split(" ")[1].replace(/\/rule\/.*/, "/rule/preview");
    await run(form, async () => showPreview(form.querySelector("output"), await send("POST", base, { definition: JSON.parse(button.dataset.preview) })));
    form.querySelectorAll("button").forEach((b) => (b.disabled = false));
  }));

const ruleForm = document.getElementById("rule-form");
if (ruleForm) {
  const url = `/api/v1/groups/${ruleForm.dataset.group}/rule`;
  const rows = document.getElementById("conditions");
  const match = document.getElementById("match");
  const json = document.getElementById("rule-json");
  const advanced = document.getElementById("advanced");
  const simple = document.getElementById("simple");
  const words = { eq: "is", neq: "is not", in: "is one of", gte: "is at least", lte: "is at most" };
  const names = JSON.parse(ruleForm.dataset.names);
  let pickers = 0;

  // Suggest the values that are really in use.
  const suggest = async (attribute) => {
    const id = `values-${attribute}`;
    if (document.getElementById(id)) return;
    const list = Object.assign(document.createElement("datalist"), { id });
    ruleForm.append(list);
    const response = await fetch(`/api/v1/attributes/${attribute}/values`).catch(() => null);
    if (response?.ok) list.append(...(await response.json()).map((v) => new Option(v, v)));
  };

  const addRow = (c) => {
    const row = document.getElementById("condition").content.cloneNode(true).firstElementChild;
    const attr = row.querySelector(".attr"), op = row.querySelector(".op"), value = row.querySelector(".value");
    const isNumber = () => "number" in attr.selectedOptions[0].dataset;
    const draw = (given) => {
      value.replaceChildren();
      if (attr.value === "reports_to") {
        op.replaceChildren(new Option("directly", "direct"), new Option("directly or further down", "all"));
        if (given) op.value = given.depth ?? "direct";
        const box = Object.assign(document.createElement("div"), { className: "picker" });
        box.dataset.kinds = "person";
        const input = document.createElement("input"), list = document.createElement("ul");
        list.id = `manager-${++pickers}`; list.hidden = true; list.role = "listbox";
        Object.assign(input, { type: "search", autocomplete: "off", placeholder: "Manager's name", role: "combobox" });
        input.setAttribute("aria-label", "Manager"); input.setAttribute("aria-expanded", "false"); input.setAttribute("aria-controls", list.id);
        box.append(input, list);
        setUpPicker(box);
        if (given) box.pick({ id: given.reports_to, kind: "person", name: names[given.reports_to] ?? given.reports_to });
        value.append(box);
      } else {
        op.replaceChildren(...(isNumber() ? ["eq", "gte", "lte", "neq", "in"] : ["eq", "in", "neq"]).map((o) => new Option(words[o], o)));
        if (given) op.value = given.op;
        const input = document.createElement("input");
        input.setAttribute("aria-label", "Value");
        const hint = () => {
          input.placeholder = op.value === "in" ? "Separate with commas" : "Start typing to choose";
          if (op.value === "in") input.removeAttribute("list"); else input.setAttribute("list", `values-${attr.value}`);
        };
        suggest(attr.value);
        op.onchange = hint; hint();
        if (given) input.value = [].concat(given.value).join(", ");
        value.append(input);
      }
    };
    if (c) attr.value = "reports_to" in c ? "reports_to" : c.attr;
    draw(c);
    attr.addEventListener("change", () => draw());
    row.querySelector(".remove").addEventListener("click", () => row.remove());
    rows.append(row);
  };

  const readRow = (row) => {
    const attr = row.querySelector(".attr"), op = row.querySelector(".op").value, input = row.querySelector(".value input");
    if (attr.value === "reports_to") {
      const [picked] = row.querySelector(".picker").picks;
      if (!picked) throw new Error("Choose the manager from the list");
      return { reports_to: picked.id, depth: op };
    }
    const number = "number" in attr.selectedOptions[0].dataset;
    const one = (text) => {
      text = text.trim();
      if (!text) throw new Error("Fill in every value");
      if (number && !/^-?\d+$/.test(text)) throw new Error(`“${text}” isn't a whole number`);
      return number ? Number(text) : text;
    };
    return { attr: attr.value, op, value: op === "in" ? input.value.split(",").map(one) : one(input.value) };
  };

  const read = () => {
    if (advanced.open) {
      try { return JSON.parse(json.value); } catch { throw new Error("That isn't valid JSON"); }
    }
    const found = [...rows.children].map(readRow);
    if (!found.length) throw new Error("Add at least one condition");
    return { [match.value]: found };
  };

  // Show the saved rule in the simple editor when it fits, otherwise as JSON.
  const saved = JSON.parse(ruleForm.dataset.rule);
  const key = saved && (saved.any ? "any" : saved.all ? "all" : null);
  const children = key ? saved[key] : saved ? [saved] : [null];
  const fits = children.every((c) => !c || (!c.any && !c.all));
  if (fits) { if (key) match.value = key; children.forEach(addRow); }
  else { json.value = JSON.stringify(saved, null, 2); advanced.open = true; simple.hidden = true; }

  advanced.addEventListener("toggle", () => {
    if (advanced.open && !simple.hidden) {
      let current = { any: [{ attr: "department", op: "eq", value: "" }] };
      try { current = { [match.value]: [...rows.children].map(readRow) }; } catch { /* keep the example */ }
      json.value = JSON.stringify(current, null, 2);
    }
    if (fits) simple.hidden = advanced.open; else if (!advanced.open) advanced.open = true;
  });
  document.getElementById("add-condition").addEventListener("click", () => addRow());
  const enable = () => ruleForm.querySelectorAll("button").forEach((b) => (b.disabled = false));
  document.getElementById("preview-rule").addEventListener("click", async () => {
    await run(ruleForm, async () => showPreview(ruleForm.querySelector("output"), await send("POST", url + "/preview", { definition: read() })));
    enable();
  });
  ruleForm.addEventListener("submit", (e) => {
    e.preventDefault();
    run(ruleForm, async () => { await send("PUT", url, { definition: read() }); later(ruleForm.dataset.high ? "Rule sent for approval" : "Rule saved"); location.reload(); });
  });
  document.getElementById("remove-rule")?.addEventListener("click", async () => {
    if (await ask("People who are in this group only because of the rule will be removed.", "Remove rule"))
      run(ruleForm, async () => { await send("PUT", url, { definition: null }); later("Rule removed"); location.reload(); });
  });
}

// --- refresh once the worker has finished ----------------------------------

const head = document.querySelector("[data-state=updating]");
if (head) {
  const poll = async () => {
    const response = await fetch(`/api/v1/groups/${head.dataset.group}`).catch(() => null);
    const busy = !response?.ok || (await response.json()).state === "updating";
    // Never reload over a form someone is filling in.
    const editing = document.querySelector("dialog[open], main details[open], main input:focus, main select:focus");
    if (!busy && !editing) location.reload();
    else setTimeout(poll, 1000);
  };
  setTimeout(poll, 700);
}
