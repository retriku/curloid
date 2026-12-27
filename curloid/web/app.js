"use strict";

const $ = id => document.getElementById(id);
const one = selector => document.querySelector(selector);
const token = location.hash.slice(1);
let library = {requests: [], messages: [], environments: []};
let pending = 0, switching = false;
let linkedMessages = [];
let current = "", session = "", busy = false;

function el(tag, text = "", cls = "") {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "glyph");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}
document.querySelectorAll("[data-icon]").forEach(node => node.prepend(icon(node.dataset.icon)));

const theme = $("theme");
function applyTheme(value) {
  document.documentElement.dataset.theme = value;
  theme.value = value;
  theme.parentElement.querySelector("svg")?.remove();
  theme.before(icon(value));
}
applyTheme(document.documentElement.dataset.theme);
theme.onchange = async () => {
  const value = theme.value;
  applyTheme(value);
  theme.disabled = true;
  try {
    await requestAPI("theme", {value});
  } catch (error) {
    notice("Theme applied for this tab only. " + error.message, true);
  } finally {
    theme.disabled = false;
  }
};

function input(label, value = "", tag = "input") {
  const field = el(tag);
  field.placeholder = label;
  field.setAttribute("aria-label", label);
  field.autocomplete = "off";
  field.spellcheck = false;
  field.value = value;
  return field;
}

function button(label, fn, cls = "", symbol = "") {
  const btn = el("button", cls.includes("icon") ? "" : label, cls);
  btn.type = "button";
  if (symbol) btn.prepend(icon(symbol));
  if (cls.includes("icon")) {
    btn.title = label;
    btn.setAttribute("aria-label", label);
  }
  btn.onclick = guard(fn);
  return btn;
}

function notice(message = "", error = false) {
  $("notice").hidden = !message;
  $("notice").textContent = message;
  $("notice").classList.toggle("error", error);
}

function guard(fn) {
  return async () => {
    $("modalError").textContent = "";
    try {
      await fn();
    } catch (error) {
      if ($("modal").open) $("modalError").textContent = error.message;
      else notice(error.message, true);
    }
  };
}

// Every tab sends its own selection. Delay switching until earlier calls finish.
function projectControls() {
  $("project").title = session ? "Disconnect before switching projects" : library.project || "Custom database";
  $("project").disabled = !library.project || busy || !!session || switching || pending > 0;
}

async function api(action, fields = {}) {
  pending++;
  projectControls();
  try {
    const workspace = fields.workspace ?? library.project;
    // A name can be reused after deletion. Bind operations to the database we loaded.
    const projectId = workspace === library.project ? library.projectId : undefined;
    return await requestAPI(action, {workspace, projectId, ...fields});
  } finally {
    pending--;
    projectControls();
  }
}

async function requestAPI(action, fields) {
  if (!token) throw Error("Open the full URL printed by curloid gui.");
  const response = await fetch("/api", {
    method: "POST", headers: {"Content-Type": "application/json", "X-Curloid-Token": token},
    body: JSON.stringify({action, ...fields}), keepalive: action === "ws_close"
  }).catch(() => { throw Error("Cannot reach Curloid. Check that the local server is running."); });
  const result = await response.json();
  if (!response.ok) throw Error(result.error);
  return result;
}

function options(select, names, placeholder, selected) {
  select.replaceChildren(new Option(placeholder, ""), ...names.map(name => new Option(name, name)));
  if (names.includes(selected)) select.value = selected;
}

function renderLibrary() {
  const query = $("filter").value.toLowerCase();
  $("requestCount").textContent = library.requests.length;
  for (const group of ["requests", "messages"]) {
    const request = group === "requests";
    const list = $(group);
    list.replaceChildren();
    for (const name of library[group]) {
      if (!name.toLowerCase().includes(query)) continue;
      const btn = button("", () => request ? edit(name) : messageDialog(name));
      btn.title = name;
      if (request) {
        const method = library.methods[name];
        btn.append(el("b", method, method.toLowerCase()));
        btn.classList.toggle("active", name === current);
      } else btn.append(icon("bubble"));
      btn.append(el("span", name));
      list.append(btn);
    }
    if (!list.childElementCount) list.append(el("p", query ? "No matches" :
      request ? "Save a request to reuse it here." : "Save WebSocket messages with +."));
  }
}

function projectOptions(names) {
  const selector = $("project");
  if (library.project) {
    selector.replaceChildren(...names.map(name => new Option(name, name)),
      new Option("＋ New project…", ":new"), new Option("Git sharing…", ":git"),
      new Option("Refresh projects", ":refresh"));
    if (library.project !== "curloid_project") {
      selector.append(new Option("Rename project…", ":rename"), new Option("Delete project…", ":delete"));
    }
    selector.value = library.project;
  } else {
    selector.replaceChildren(new Option("Custom database", ""));
  }
  projectControls();
}

function showLibrary(state, env) {
  library = state;
  projectOptions(library.projects);
  document.title = (library.project || "Custom database") + " · Curloid";
  options($("env"), library.environments, "Global", env);
  renderMessages();
  renderLibrary();
}

async function refresh(env = $("env").value) {
  showLibrary(await api("state"), env);
}

function lockWorkspace(locked) {
  switching = locked;
  for (const node of document.querySelectorAll("header, #layout, #modal")) node.inert = locked;
  projectControls();
}

function hasRequestDraft() {
  return !$("dirty").hidden || pairs("vars").length || $("timeout").value !== "10";
}

async function changeProject(action, fields, message) {
  if (switching || pending || busy || session) return;
  if ((hasRequestDraft() || $("draft").value) && (action === "state" || action === "project_create") &&
      !confirm("Discard unsaved edits and temporary values to switch projects?")) return;

  lockWorkspace(true);
  try {
    const state = await api(action, fields);
    closeDialog();
    $("modalBody").replaceChildren();
    if (action === "project_rename") {
      // Only the name changed. Preserve the active request, draft and environment.
      showLibrary(state, $("env").value);
    } else {
      $("filter").value = $("draft").value = $("savedMessage").value = "";
      $("dirty").hidden = true;
      showLibrary(state, "");
      await edit();
    }
    history.replaceState({workspace: state.project}, "");
    notice(message + state.project);
  } finally {
    lockWorkspace(false);
  }
}

function projectNameDialog(rename) {
  const name = input("Project name", rename ? library.project : "");
  const submit = rename
    ? button("Rename project", () => changeProject("project_rename", {name: name.value}, "Renamed project to "), "primary")
    : button("Create project", () => changeProject("project_create", {name: name.value}, "Created and opened "), "primary", "plus");
  name.onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      submit.click();
    }
  };
  const actions = row(button("Cancel", closeDialog), submit);
  actions.className = "actions";
  dialog(rename ? "Rename project" : "New project", labeled("Project name", name),
    el("p", "Use 1–64 letters (A–Z), digits, underscores or hyphens. Start with a letter, digit or underscore. Names are saved in lowercase."), actions);
  name.focus();
  if (rename) name.select();
}

function confirmProjectDeletion() {
  const target = library.project;
  const cancel = button("Cancel", closeDialog);
  const remove = button("Delete project", () => changeProject(
    "project_delete", {confirm: target}, "Deleted " + target + ". Opened "
  ), "destructive", "trash");
  const actions = row(cancel, remove);
  actions.className = "actions";
  dialog("Delete project?", el("p", "Permanently delete “" + target + "” and all its saved requests, environments, variables and messages?"),
    el("p", "This cannot be undone. Unsaved edits in this tab will be discarded and curloid_project will open. Any remote Git repository stays intact."), actions);
  cancel.focus();
}

$("project").onchange = guard(async () => {
  const choice = $("project").value;
  $("project").value = library.project;
  if (choice === ":new") return projectNameDialog(false);
  if (choice === ":git") return gitDialog();
  if (choice === ":rename") return projectNameDialog(true);
  if (choice === ":delete") return confirmProjectDeletion();
  if (choice === ":refresh") {
    projectOptions((await api("projects")).projects);
    notice("Project list refreshed");
    return;
  }
  if (choice !== library.project) await changeProject("state", {workspace: choice}, "Opened ");
});
$("modal").oncancel = event => { if (switching) event.preventDefault(); };

$("filter").oninput = renderLibrary;
$("menuBtn").onclick = () => one("aside").classList.toggle("open");

function dialog(title, ...children) {
  $("modalTitle").textContent = title;
  $("modalBody").replaceChildren(...children);
  $("modalError").textContent = "";
  if (!$("modal").open) $("modal").showModal();
}
$("modal").onclose = () => {
  if (!$("modal").open) $("modalBody").replaceChildren();
};
const closeDialog = () => $("modal").close();
$("closeBtn").onclick = closeDialog;

function row(...children) {
  const line = el("div", "", "row");
  line.append(...children);
  return line;
}

function labeled(label, field) {
  const node = el("label", label);
  node.append(field);
  return node;
}

// Keep the project and the review screen fixed while Git is running.
async function gitCall(fields) {
  if (switching || pending || busy || session) throw Error("Finish the current operation first.");
  lockWorkspace(true);
  const heading = $("modalTitle").textContent;
  $("modalTitle").textContent = fields.confirm ? "Applying changes…" : "Checking Git…";
  try {
    const result = await api("git", fields);
    if (fields.confirm) {
      if (!result.done) throw Error("Changes were not applied. Review the project again.");
      closeDialog();
      await refresh();
      if (["join", "pull"].includes(fields.operation)) {
        $("filter").value = "";
        await edit();
      }
    }
    return result;
  } finally {
    $("modalTitle").textContent = heading;
    lockWorkspace(false);
  }
}

function gitPanel(remote) {
  const panel = el("div", "", "git-panel");
  const project = row(el("strong", library.project), el("code", "main"));
  panel.append(project);
  if (remote) panel.append(el("code", remote, "git-remote"));
  return panel;
}

function gitActions(...items) {
  const actions = row(...items);
  actions.className = "actions";
  return actions;
}

async function reviewGit(fields) {
  const op = fields.operation;
  const incoming = op === "pull" || op === "join";
  if (incoming && (hasRequestDraft() || $("draft").value)) {
    throw Error("Save or discard request edits, clear temporary values and reset the timeout to 10 before importing.");
  }
  if (fields.message === "") throw Error("Enter a commit message.");
  const change = await gitCall(fields);
  if (!change.token) throw Error("No changes to review.");
  const panel = gitPanel(change.remote || fields.remote);
  const labels = {share: "Share project", join: "Join project", push: "Commit & push", pull: "Pull changes", unlink: "Disconnect"};
  const completed = {share: "Shared project", join: "Joined project", push: "Pushed changes", pull: "Pulled changes", unlink: "Disconnected Git"};
  if (fields.message) panel.append(el("p", "Commit message · " + fields.message));
  if (fields.resolve) panel.append(el("p", incoming
    ? "The remote version will replace local edits across the entire project."
    : "Your local version will replace the entire shared project in a new commit.", "git-warning"));
  panel.append(el("p", op === "unlink" ? "Keep the local project and remote repository. Only the connection will be removed."
    : incoming ? "Review destinations, headers and capture rules. Imported requests can use your private variables when you run them."
    : "Only saved changes will be shared. Shared initial values are plain text. Captures and local overrides stay private. Check the preview and commit message for embedded secrets."));
  for (const warning of change.warnings) panel.append(el("p", warning, "git-warning"));
  if (change.diff) {
    const diff = el("pre", change.diff, "git-diff");
    diff.tabIndex = 0;
    panel.append(diff);
  }
  const previous = $("modalBody").firstElementChild;
  const back = button("Back", () => dialog("Git sharing", previous));
  panel.append(gitActions(back, button(labels[op], async () => {
    await gitCall({...fields, confirm: change.token});
    notice(completed[op] + " · " + library.project);
  }, fields.resolve ? "destructive" : "primary")));
  dialog("Review · " + labels[op], panel);
  back.focus({preventScroll: true});
  $("modal").scrollTop = 0;
}

async function gitDialog() {
  const disconnect = button("Disconnect…", () => reviewGit({operation: "unlink"}));
  const refreshGit = button("Refresh", gitDialog);
  dialog("Git sharing", gitPanel());
  let status;
  try {
    status = await gitCall({operation: "status"});
  } catch (error) {
    $("modalBody").firstElementChild.append(gitActions(disconnect, refreshGit));
    throw error;
  }
  const panel = gitPanel(status.remote);
  const message = input("Commit message", status.linked ? "" : "Share Curloid project");
  const commit = labeled("Commit message", message);
  if (!status.linked) {
    const remote = input("Git remote");
    remote.placeholder = "git@github.com:team/project.git";
    const mode = el("select");
    mode.append(new Option("Share this project", "share"), new Option("Join a shared project", "join"));
    const hint = el("p");
    const review = button("Review changes", () => {
      const repository = remote.value.trim();
      if (!repository) throw Error("Enter a Git remote.");
      return reviewGit({operation: mode.value, remote: repository,
        ...(mode.value === "share" ? {message: message.value.trim()} : {})});
    }, "primary");
    mode.onchange = () => {
      commit.hidden = mode.value === "join";
      hint.textContent = commit.hidden
        ? "Use a fresh, empty local project to import an existing Curloid repository."
        : "Publish saved requests, messages and environment definitions to an empty repository.";
    };
    mode.onchange();
    panel.append(labeled("Action", mode), hint, labeled("Git remote", remote),
      el("p", "Use SSH, HTTPS or an absolute path to a bare repository. Use your existing Git credentials. Keep tokens out of the URL."),
      commit, gitActions(button("Cancel", closeDialog), review));
    dialog("Git sharing", panel);
    remote.focus();
    return;
  }
  const conflict = status.state === "conflict";
  const states = {
    clean: "Up to date", ahead: "Local changes ready to publish", behind: "Remote changes available",
    conflict: "Both versions changed. Review which version to keep for the whole project."
  };
  panel.append(el("p", states[status.state], conflict ? "git-warning" : "git-state"));
  for (const [label, content] of [["Changes · local → remote", status.diff], ["Recent commits", status.history.join("\n")]]) {
    if (!content) continue;
    const details = el("details");
    const text = el("pre", content, "git-diff");
    text.tabIndex = 0;
    details.append(el("summary", label), text);
    panel.append(details);
  }
  const actions = gitActions(disconnect, refreshGit, el("span", "", "spacer"));
  if (conflict || status.state === "behind") {
    actions.append(button(conflict ? "Review remote" : "Review pull", () =>
      reviewGit({operation: "pull", ...(conflict ? {resolve: "remote"} : {})}), conflict ? "" : "primary"));
  }
  if (conflict || status.state === "ahead") {
    panel.append(commit);
    actions.append(button(conflict ? "Review local" : "Review push", () =>
      reviewGit({operation: "push", message: message.value.trim(), ...(conflict ? {resolve: "local"} : {})}), conflict ? "" : "primary"));
  }
  panel.append(actions);
  dialog("Git sharing", panel);
  refreshGit.focus();
}

async function manage(initial = false) {
  notice();
  const env = $("env").value || null;
  const {keys, shared = [], overridden = []} = await api("vars", {env, initial});
  const scope = el("select");
  scope.setAttribute("aria-label", "Variable scope");
  options(scope, library.environments, "Global", env);
  scope.onchange = guard(() => {
    $("env").value = scope.value;
    return manage(initial);
  });
  const mode = el("select");
  mode.setAttribute("aria-label", "Variable values");
  mode.append(new Option("Current values", "current"), new Option("Shared initial values", "initial"));
  mode.value = initial ? "initial" : "current";
  mode.onchange = guard(() => manage(mode.value === "initial"));
  const scopes = row(scope, mode);
  if (env) scopes.append(button("Delete environment", async () => {
    if (!confirm("Delete " + env + " and all its variables?")) return;
    await api("env_delete", {name: env});
    await refresh("");
    await manage(initial);
  }, "icon danger", "trash"));
  const newEnv = input("Environment name");
  const create = button("Create", async () => {
    const name = newEnv.value.trim();
    await api("env_create", {name});
    await refresh(name);
    await manage(initial);
  }, "", "plus");
  const key = input("Variable name"), value = input("Value", "", "textarea");
  value.rows = 1;
  let editId = 0;
  key.oninput = value.oninput = () => { editId++; };
  const set = button("Set", async () => {
    const name = key.value.trim();
    if (initial && !confirm("Save " + name + " as a shared initial value? Anyone with repository access can read it after you push.")) return;
    if (!initial && keys.includes(name) && !confirm("Replace the value of " + name + "?")) return;
    await api("var_set", {env, initial, key: name, value: value.value});
    await manage(initial);
  }, "primary");
  dialog("Manage variables", scopes, row(newEnv, create),
    el("p", initial
      ? "Git shares these values in plain text. Use an empty value for tokens. Captures stay local."
      : "Edits and captures stay local. Reset removes the local override and restores the shared initial value."),
    row(key, value, set));
  for (const name of keys) {
    const details = el("div", "", "key");
    const saved = el("div", "", "saved-value");
    saved.hidden = true;
    const reset = !initial && overridden.includes(name);
    details.append(el("span", name));
    if (!initial && shared.includes(name)) details.append(el("small", reset ? "Local override" : "Shared initial"));
    details.append(saved);
    const loadValue = () => api("var_get", {env, initial, key: name});
    const toggle = button("Show", async () => {
      if (saved.hidden) {
        toggle.disabled = true;
        try {
          const result = await loadValue();
          saved.textContent = result.value === "" ? "(empty)" : result.value;
        } finally {
          toggle.disabled = false;
        }
      } else {
        saved.textContent = "";
      }
      saved.hidden = !saved.hidden;
      toggle.textContent = saved.hidden ? "Show" : "Hide";
      toggle.setAttribute("aria-expanded", String(!saved.hidden));
    });
    toggle.setAttribute("aria-expanded", "false");
    const edit = button("Edit", async () => {
      const id = ++editId;
      const result = await loadValue();
      if (id !== editId || !key.isConnected || !$("modal").open) return;
      key.value = name;
      value.value = result.value;
      value.focus();
      value.select();
    });
    const line = row(details, toggle, edit);
    if (initial || reset || !shared.includes(name)) {
      line.append(button(reset ? "Reset" : "Remove " + name, async () => {
        const action = reset ? "Reset to the shared initial value for " : initial ? "Remove shared initial value for " : "Remove ";
        if (!confirm(action + name + " in " + (env || "Global") + "?")) return;
        await api("var_unset", {env, initial, key: name});
        await manage(initial);
      }, reset ? "" : "icon danger", reset ? "" : "trash"));
    }
    line.setAttribute("role", "group");
    line.setAttribute("aria-label", name);
    $("modalBody").append(line);
  }
}
$("manage").onclick = guard(() => manage());

function updateMessagePicker() {
  const count = linkedMessages.length;
  if (count) tab("linked").dataset.count = count;
  else delete tab("linked").dataset.count;
  options($("savedMessage"), count ? linkedMessages : library.messages, "Saved message", $("savedMessage").value);
}

function renderMessages() {
  const available = new Set(library.messages);
  linkedMessages = linkedMessages.filter(name => available.has(name));
  const choices = $("messageChoices");
  choices.replaceChildren();
  for (const name of library.messages) {
    const checkbox = el("input");
    checkbox.type = "checkbox";
    checkbox.checked = linkedMessages.includes(name);
    checkbox.onchange = () => {
      if (checkbox.checked) linkedMessages.push(name);
      else linkedMessages = linkedMessages.filter(item => item !== name);
      updateMessagePicker();
    };
    const label = el("label");
    label.append(checkbox, name);
    choices.append(label);
  }
  updateMessagePicker();
}

async function messageDialog(original = "", link = false) {
  const name = input("Message name", original);
  const text = input("Message text", original ? (await api("message_load", {name: original})).text : "", "textarea");
  text.rows = 5;
  const actions = row();
  actions.className = "actions";
  if (original) actions.append(button("Delete", async () => {
    if (!confirm("Delete message " + original + " and unlink it from all saved connections?")) return;
    await api("message_delete", {name: original});
    closeDialog();
    await refresh();
  }, "danger"));
  actions.append(button("Save message", async () => {
    const target = name.value.trim();
    const replace = library.messages.includes(target);
    if (replace && !confirm("Replace message " + target + "?")) return;
    await api("message_save", {name: target, text: text.value, replace});
    if (link && !linkedMessages.includes(target)) {
      linkedMessages.push(target);
      changed("linked");
    }
    closeDialog();
    await refresh();
  }, "primary"));
  dialog(original ? "Edit message" : "New message", labeled("Name", name), labeled("Text", text),
    el("p", 'Use {token} in text or JSON string values, such as "Bearer {token}". Curloid fills in variables when you send the message. Keep secrets out of saved text.'), actions);
  name.focus();
}
$("newMessage").onclick = guard(() => messageDialog());
$("linkNew").onclick = guard(() => messageDialog("", true));

// The editor keeps run-time overrides separate from reusable templates.
const panels = {
  headers: ["Header", "Value", "header", ""],
  vars: ["Variable", "Value", "variable", "Overrides for this run only. Use Manage variables to store defaults."],
  capture: ["Save as", "Selector", "capture", "Save values from successful responses in the selected environment or globally."]
};
const tab = id => one('[data-page="' + id + '"]');
function selectTab(id) {
  for (const page of document.querySelectorAll(".page")) {
    page.hidden = page.id !== id;
    tab(page.id).classList.toggle("active", !page.hidden);
    tab(page.id).setAttribute("aria-pressed", String(!page.hidden));
  }
}
for (const btn of $("tabs").children) btn.onclick = () => selectTab(btn.dataset.page);

function pairs(id) {
  return Array.from($(id).querySelectorAll(".pair:not(.heading)")).filter(pair =>
    Array.from(pair.querySelectorAll("input")).some(field => field.value));
}

function countRows(id) {
  const count = pairs(id).length;
  if (count) tab(id).dataset.count = count;
  else delete tab(id).dataset.count;
}

function editor(id, entries = []) {
  const [left, right, label, hint] = panels[id];
  const rows = el("div", "", "rows");
  const heading = el("div", "", "pair heading " + id);
  if (id === "capture") heading.append(el("span", "Source"));
  heading.append(el("span", left), el("span", right));
  rows.append(heading);
  function add(spec = "", source = "JSONPath") {
    const pair = el("div", "", "pair " + id);
    const pos = spec.indexOf(id === "headers" ? ":" : "=");
    const key = input(left, spec.slice(0, pos));
    const raw = spec.slice(pos + 1);
    const value = input(right, id === "headers" ? raw.replace(/^ +/, "") : raw);
    if (id === "capture") {
      const kind = el("select");
      kind.setAttribute("aria-label", "Capture source");
      kind.append(new Option("JSONPath"), new Option("Header"));
      kind.value = source;
      kind.onchange = () => { value.placeholder = kind.value === "Header" ? "X-Request-ID" : "$.token"; };
      kind.onchange();
      pair.append(kind);
    }
    pair.append(key, value, button("Remove " + label, () => {
      if (key.value || value.value) changed(id);
      pair.remove();
      if (rows.children.length === 1) add();
      countRows(id);
    }, "icon", "close"));
    rows.append(pair);
    return key;
  }
  $(id).replaceChildren();
  if (id === "headers") {
    const info = el("p", "For GraphQL, set Sec-WebSocket-Protocol to graphql-transport-ws. Automatic headers appear in Response after connecting.", "hint");
    info.id = "wsHint";
    $(id).append(info);
  }
  if (hint) $(id).append(el("p", hint, "hint"));
  $(id).append(rows, button("Add " + label, () => add().focus(), "add", "plus"));
  if (!entries.length) add();
  for (const [spec, source] of entries) add(spec, source);
  countRows(id);
}

function changed(id) {
  if (id !== "vars" && id !== "settings") $("dirty").hidden = false;
  if (panels[id]) countRows(id);
  notice();
}
one(".editor").oninput = event => changed(event.target.closest(".page").id);
$("url").oninput = () => changed("url");
$("bodyType").onchange = () => { $("payload").hidden = $("bodyType").value === "none"; };

// Keep a draft per method within this editor. Switching from PUT to DELETE
// must never silently attach the PUT payload to the DELETE request.
const bodyMethods = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const bodyDrafts = new Map();
let activeMethod = "GET";

function switchBody(item) {
  if (item) bodyDrafts.clear();
  else if (bodyMethods.has(activeMethod)) {
    bodyDrafts.set(activeMethod, {bodyType: $("bodyType").value, body: $("payload").value});
  }
  activeMethod = $("method").value;
  const draft = item || bodyDrafts.get(activeMethod);
  $("bodyType").value = draft?.bodyType || "none";
  $("payload").value = draft?.body || "";
  $("bodyType").onchange();
}

function fields(saving = false) {
  const method = $("method").value;
  const bodyType = bodyMethods.has(method) ? $("bodyType").value : "none";
  const result = {url: $("url").value.trim(), method, headers: [], vars: [], captureHeaders: [], captureJson: [],
    bodyType, body: bodyType === "none" ? "" : $("payload").value};
  if (saving && method === "WS") result.messages = [...linkedMessages];
  if (!saving) {
    result.env = $("env").value || null;
    result.timeout = Number($("timeout").value);
  }
  for (const id of Object.keys(panels)) {
    if ((saving && id === "vars") || (method === "WS" && id === "capture")) continue;
    for (const pair of pairs(id)) {
      const [key, value] = pair.querySelectorAll("input");
      const name = key.value.trim();
      const separator = id === "headers" ? ":" : "=";
      if (!name || name.includes(separator)) {
        selectTab(id);
        key.focus();
        throw Error("Enter a valid " + panels[id][2] + " name.");
      }
      const target = id === "capture" ? (pair.querySelector("select").value === "Header" ? "captureHeaders" : "captureJson") : id;
      result[target].push(name + separator + value.value);
    }
  }
  return result;
}

function controls() {
  projectControls();
  const method = $("method").value, ws = method === "WS";
  $("method").className = method.toLowerCase();
  $("url").placeholder = ws ? "Enter a ws:// or wss:// URL" : "Enter a URL or {baseUrl}/users";
  tab("linked").hidden = !ws;
  if ($("wsHint")) $("wsHint").hidden = !ws;
  $("remove").hidden = !current;
  tab("body").hidden = !bodyMethods.has(method);
  tab("capture").hidden = ws;
  if (one("#tabs .active").hidden) selectTab("headers");
  const label = session ? "Disconnect" : ws ? "Connect" : "Send";
  $("send").replaceChildren(icon(session ? "close" : "plane"), el("span", busy ? "Working…" : label));
  $("send").setAttribute("aria-label", label);
  $("send").disabled = busy;
  $("saveBtn").disabled = busy;
  for (const id of ["url", "method", "env", "preview", "manage", "new", "remove"]) {
    $(id).disabled = busy || !!session;
  }
  one(".editor").inert = busy || !!session;
  one(".composer").hidden = !session;
}

$("method").onchange = () => {
  changed("method");
  switchBody();
  controls();
  selectTab(bodyMethods.has($("method").value) ? "body" : "headers");
  resetResult();
};

function title(name) {
  current = name;
  $("title").textContent = name || "Untitled request";
  $("dirty").hidden = true;
  renderLibrary();
  controls();
}

async function edit(name = "") {
  if (session || busy) return notice("Finish the current request or disconnect first.");
  if ((!$("dirty").hidden || $("draft").value) && !confirm("Discard unsaved request changes and message draft?")) return;
  const item = name ? await api("load", {name}) : {};
  // The CLI may have linked a new message since this tab loaded the library.
  if (item.messages?.some(message => !library.messages.includes(message))) await refresh();
  $("draft").value = $("savedMessage").value = "";
  linkedMessages = item.messages || [];
  renderMessages();
  $("method").value = item.method || "GET";
  $("url").value = item.url || "";
  switchBody(item);
  $("timeout").value = 10;
  editor("headers", (item.headers || []).map(spec => [spec]));
  editor("vars");
  editor("capture", [
    ...(item.captureHeaders || []).map(spec => [spec, "Header"]),
    ...(item.captureJson || []).map(spec => [spec, "JSONPath"])
  ]);
  selectTab("headers");
  title(name);
  resetResult();
  notice();
  one("aside").classList.remove("open");
  $("url").focus();
}
$("new").onclick = guard(() => edit());

$("saveBtn").onclick = guard(() => {
  const request = fields(true);
  const ws = request.method === "WS";
  const label = ws ? "Save connection" : "Save request";
  const name = input(ws ? "Connection name" : "Request name", current);
  const save = button(label, async () => {
    const target = name.value.trim();
    const replace = library.requests.includes(target);
    if (replace && !confirm("Replace saved request " + target + "?")) return;
    await api("save", {...request, name: target, replace});
    switchBody(request);
    closeDialog();
    await refresh();
    title(target);
    notice("Saved " + target);
  }, "primary");
  name.onkeydown = e => { if (e.key === "Enter") save.click(); };
  const summary = ws
    ? "Saves the URL, headers and " + (linkedMessages.length ? "linked messages by name." : "access to all project messages.")
    : "Saves the URL, headers, body and captures.";
  dialog(label, labeled("Name", name),
    el("p", summary + " Use placeholders for secrets. Templates are stored in plain text. Environment, overrides and timeout stay out of the template."), save);
  name.select();
});

$("remove").onclick = guard(async () => {
  if (!confirm("Remove saved request “" + current + "” from this project and discard any edits? Saved messages will be kept.")) return;
  await api("delete", {name: current});
  $("draft").value = "";
  $("dirty").hidden = true;
  await edit();
  await refresh();
});

function status(text, error = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", error);
}

function resetResult() {
  status("");
  $("empty").hidden = false;
  $("stats").textContent = "";
  for (const id of ["stream", "output", "responseTabs", "copyBtn"]) $(id).hidden = true;
  for (const btn of $("responseTabs").children) btn.onclick = null;
  $("wsHandshake").hidden = true;
  $("wsHandshake").open = false;
  $("wsHeaders").textContent = "";
  $("stream").replaceChildren();
  $("output").textContent = "";
}

function showResponse(result) {
  status("HTTP " + result.status, result.status >= 400);
  const bytes = size => size.toLocaleString() + " B";
  const sizes = result.compressed_size == null ? bytes(result.size)
    : bytes(result.compressed_size) + " compressed · " + bytes(result.size) + " uncompressed";
  $("stats").textContent = result.elapsed_ms + " ms · " + sizes;
  if (result.capture_error) notice("Capture failed. " + result.capture_error, true);
  $("responseTabs").hidden = $("output").hidden = $("copyBtn").hidden = false;
  const views = {raw: result.body, pretty: result.body,
    responseHeaders: result.headers.map(pair => pair.join(": ")).join("\n")};
  try {
    // Keep the original text if reformatting would round numbers or lose duplicate keys.
    const formatted = JSON.stringify(JSON.parse(result.body), null, 2);
    const compact = text => text.replace(/"(?:[^"\\]|\\.)*"|\s+/g, part => part[0] === '"' ? part : "");
    if (compact(formatted) === compact(result.body)) views.pretty = formatted;
  } catch { /* Plain text stays unchanged. */ }
  for (const btn of $("responseTabs").children) {
    btn.onclick = () => {
      $("output").textContent = views[btn.dataset.view];
      $("output").scrollTop = 0;
      for (const other of $("responseTabs").children) {
        other.classList.toggle("active", other === btn);
        other.setAttribute("aria-pressed", String(other === btn));
      }
    };
  }
  $("responseTabs").firstElementChild.click();
}

$("copyBtn").onclick = guard(async () => {
  await navigator.clipboard.writeText($("output").textContent);
  notice("Copied response");
});

function logMessage(text, sent = false) {
  const stream = $("stream");
  const entry = el("div", "", sent ? "sent" : "");
  entry.append(el("b", sent ? "Sent" : "Received"), text);
  stream.append(entry);
  if (stream.childElementCount > 300) stream.firstElementChild.remove();
  stream.scrollTop = stream.scrollHeight;
}

function endSession(failed = false) {
  session = "";
  status(failed ? "Connection lost" : "Disconnected", failed);
  controls();
}

async function receive(key) {
  try {
    while (session === key) {
      const result = await api("ws_poll", {session: key});
      if (session !== key) return;
      for (const text of result.messages || []) logMessage(text);
      if (result.closed) endSession(result.failed);
    }
  } catch (error) {
    if (session !== key) return;
    endSession(true);
    notice(error.message, true);
    await api("ws_close", {session: key}).catch(() => {});
  }
}

$("savedMessage").onchange = guard(async () => {
  const name = $("savedMessage").value;
  // Avoid interpreting an earlier manual draft as a template while loading.
  $("draft").value = "";
  if (!name) return;
  one(".composer").inert = true;
  try {
    const {text} = await api("message_load", {name});
    if ($("savedMessage").value === name) $("draft").value = text;
  } catch (error) {
    $("savedMessage").value = "";
    throw error;
  } finally {
    one(".composer").inert = false;
  }
});

$("transmit").onclick = guard(async () => {
  const text = $("draft").value, key = session, name = $("savedMessage").value;
  if (!key) return;
  notice();
  $("transmit").disabled = true;
  try {
    const result = await api("ws_send", {session: key, text, template: !!name});
    if (key !== session) return;
    if (!result.sent) return endSession(true);
    logMessage(text, true);
    if ($("draft").value === text && $("savedMessage").value === name) {
      $("draft").value = "";
      $("savedMessage").value = "";
    }
  } finally {
    $("transmit").disabled = false;
  }
});
window.addEventListener("pagehide", () => {
  if (session) api("ws_close", {session}).catch(() => {});
});

async function run(preview) {
  if (busy) return;
  notice();
  busy = true;
  controls();
  try {
    if (session) {
      const key = session;
      endSession();
      await api("ws_close", {session: key});
      return;
    }
    const request = fields();
    if (preview) {
      const result = await api("preview", request);
      notice(result.url);
      return;
    }
    resetResult();
    $("empty").hidden = true;
    if (request.method === "WS") {
      status("Connecting…");
      const opened = await api("ws_open", request);
      session = opened.session;
      $("wsHeaders").textContent = opened.automaticHeaders.map(([name, value]) => name + ": " + value).join("\n");
      $("wsHandshake").hidden = false;
      $("stats").textContent = "Subprotocol: " + (opened.subprotocol || "none");
      $("stream").hidden = false;
      status("Connected");
      receive(session);
    } else {
      status("Sending…");
      showResponse(await api("send", request));
    }
  } catch (error) {
    if (!preview) status("Failed", true);
    throw error;
  } finally {
    busy = false;
    controls();
  }
}
$("preview").onclick = guard(() => run(true));
$("send").onclick = guard(() => run(false));
$("env").onchange = () => notice();
document.addEventListener("keydown", event => {
  if (switching || !(event.metaKey || event.ctrlKey) || $("modal").open) return;
  if (event.key === "Enter" || event.key.toLowerCase() === "s") {
    event.preventDefault();
    if (event.key === "Enter") $(session ? "transmit" : "send").click();
    else if (!$("saveBtn").hidden) $("saveBtn").click();
  }
});
async function initialize() {
  await edit();
  const previous = history.state?.workspace;
  if (!previous) return refresh();
  try {
    showLibrary(await api("state", {workspace: previous}), "");
  } catch (error) {
    await refresh();
    history.replaceState(null, "");
    notice("Could not reopen the previous project. " + error.message, true);
  }
}

lockWorkspace(true);
guard(initialize)().finally(() => lockWorkspace(false));
