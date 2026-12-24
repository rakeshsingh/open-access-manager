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

document.querySelectorAll("time[data-show]").forEach((el) => {
  const options = { day: "numeric", month: "short", year: "numeric" };
  if (el.dataset.show === "stamp") Object.assign(options, { hour: "2-digit", minute: "2-digit" });
  el.textContent = new Date(el.dateTime).toLocaleString(undefined, options);
});

// --- people and role picker ------------------------------------------------

function setUpPicker(box) {
  const input = box.querySelector("input");
  const list = box.querySelector("ul");
  const kinds = box.dataset.kinds.split(" ");
  let latest = 0, timer;
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  const choose = (li) => { box.picked = { id: li.dataset.id, kind: li.dataset.kind }; input.value = li.dataset.name; input.setCustomValidity(""); close(); };
  const mark = (li) => {
    for (const x of list.children) x.setAttribute("aria-selected", String(x === li));
    if (li) { input.setAttribute("aria-activedescendant", li.id); li.scrollIntoView({ block: "nearest" }); }
  };
  input.addEventListener("input", () => {
    box.picked = null;
    input.setCustomValidity(input.value ? "Choose someone from the list" : "");
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q) return close();
    timer = setTimeout(async () => {
      const mine = ++latest;
      const response = await fetch("/api/v1/search?q=" + encodeURIComponent(q));
      if (!response.ok || mine !== latest || box.picked) return;
      const found = (await response.json()).filter((x) => kinds.includes("any") || kinds.includes(x.kind));
      list.replaceChildren(...found.map((x, i) => {
        const li = document.createElement("li");
        li.id = `${list.id}-${i}`;
        li.role = "option";
        Object.assign(li.dataset, { id: x.id, kind: x.kind, name: x.name });
        li.textContent = `${x.name} (${x.kind === "person" ? x.id : x.kind + ", " + x.id})`;
        li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(li); });
        return li;
      }));
      if (!found.length) {
        const li = document.createElement("li");
        li.textContent = "No match";
        list.append(li);
      } else mark(list.firstElementChild);
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }, 150);
  });
  input.addEventListener("keydown", (e) => {
    if (list.hidden) return;
    const now = list.querySelector("[aria-selected=true]");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      mark((e.key === "ArrowDown" ? now?.nextElementSibling : now?.previousElementSibling) ?? now);
    } else if (e.key === "Enter" && now) { e.preventDefault(); choose(now); }
    else if (e.key === "Escape") close();
  });
  input.addEventListener("blur", close);
}
document.querySelectorAll(".picker").forEach(setUpPicker);

// --- forms that call the API -----------------------------------------------

function localMidnight(day, plusDays) {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(y, m - 1, d + plusDays).toISOString();
}

document.querySelectorAll("form[data-api]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (form.dataset.confirm && !confirm(form.dataset.confirm)) return;
    const [method, url] = form.dataset.api.split(" ");
    const body = {};
    for (const [key, value] of new FormData(form, event.submitter)) if (value !== "") body[key] = value;
    if ("approve" in body) body.approve = body.approve === "true";
    if (body.valid_from) {
      // Starting today means now, not midnight this morning.
      const start = localMidnight(body.valid_from, 0);
      if (new Date(start) > new Date()) body.valid_from = start; else delete body.valid_from;
    }
    // The last day is included, so access ends at the following midnight.
    if (body.valid_until) body.valid_until = localMidnight(body.valid_until, 1);
    const picked = form.querySelector(".picker")?.picked;
    if (picked) body[url.endsWith("/roles") ? "owner_id" : picked.kind === "role" ? "role_id" : "identity_id"] = picked.id;
    run(form, async () => {
      const result = await send(method, url, body);
      if (form.dataset.go) location.href = form.dataset.go.replace("{id}", encodeURIComponent(result.id));
      else location.reload();
    });
  });
});

// --- rule editor -----------------------------------------------------------

function showPreview(output, p) {
  const people = (n) => (n === 1 ? "1 person" : `${n.toLocaleString()} people`);
  const list = (rows, n) => rows.slice(0, 5).map((r) => r.name).join(", ") + (n > 5 ? ` and ${(n - 5).toLocaleString()} more` : "");
  const lines = [`${people(p.total)} would have this role.`];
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
  const url = `/api/v1/roles/${ruleForm.dataset.role}/rule`;
  const rows = document.getElementById("conditions");
  const match = document.getElementById("match");
  const json = document.getElementById("rule-json");
  const advanced = document.getElementById("advanced");
  const simple = document.getElementById("simple");
  const words = { eq: "is", neq: "is not", in: "is one of", gte: "is at least", lte: "is at most" };
  let pickers = 0;

  const addRow = (c) => {
    const row = document.getElementById("condition").content.cloneNode(true).firstElementChild;
    const attr = row.querySelector(".attr"), op = row.querySelector(".op"), value = row.querySelector(".value");
    const isNumber = () => "number" in attr.selectedOptions[0].dataset;
    const draw = (given) => {
      value.replaceChildren();
      if (attr.value === "reports_to") {
        op.replaceChildren(new Option("directly", "direct"), new Option("at any level", "all"));
        if (given) op.value = given.depth ?? "direct";
        const box = Object.assign(document.createElement("div"), { className: "picker" });
        box.dataset.kinds = "person";
        const input = document.createElement("input"), list = document.createElement("ul");
        list.id = `manager-${++pickers}`; list.hidden = true; list.role = "listbox";
        Object.assign(input, { type: "search", autocomplete: "off", placeholder: "Manager's name or ID", role: "combobox" });
        input.setAttribute("aria-label", "Manager"); input.setAttribute("aria-expanded", "false"); input.setAttribute("aria-controls", list.id);
        box.append(input, list);
        setUpPicker(box);
        if (given) { box.picked = { id: given.reports_to, kind: "person" }; input.value = given.reports_to; }
        value.append(box);
      } else {
        op.replaceChildren(...(isNumber() ? ["eq", "gte", "lte", "neq", "in"] : ["eq", "in", "neq"]).map((o) => new Option(words[o], o)));
        if (given) op.value = given.op;
        const input = document.createElement("input");
        input.setAttribute("aria-label", "Value");
        const hint = () => (input.placeholder = op.value === "in" ? "Separate values with commas" : "Value");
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
      const picked = row.querySelector(".picker").picked;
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
    run(ruleForm, async () => { await send("PUT", url, { definition: read() }); location.reload(); });
  });
  document.getElementById("remove-rule")?.addEventListener("click", () => {
    if (confirm("Remove the rule? People who only match the rule lose this role."))
      run(ruleForm, async () => { await send("PUT", url, { definition: null }); location.reload(); });
  });
}

// --- refresh once the worker has finished ----------------------------------

const head = document.querySelector("[data-state=updating]");
if (head) {
  const poll = async () => {
    const response = await fetch(`/api/v1/roles/${head.dataset.role}`).catch(() => null);
    const busy = !response?.ok || (await response.json()).state === "updating";
    // Never reload over a form someone is filling in.
    const editing = document.querySelector("main details[open], main input:focus");
    if (!busy && !editing) location.reload();
    else setTimeout(poll, 1000);
  };
  setTimeout(poll, 700);
}
