const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const FILE_ACCEPT = "image/jpeg,image/png,image/webp,image/gif,video/mp4,video/webm,video/quicktime,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv";

function escapeHTML(value = "") {
  return String(value).replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"
  })[char]);
}

function showToast(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => toast.classList.remove("show"), 3200);
}

function formatSize(bytes) {
  if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB";
  return Math.max(1, Math.round(bytes / 1024)) + " KB";
}

// Every admin request carries the CSRF token. JSON bodies get a JSON header;
// FormData (file uploads) must NOT, so the browser can add its own boundary.
async function api(url, options = {}) {
  const headers = { "X-CSRF-Token": csrfToken, ...(options.headers || {}) };
  if (!(options.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401) { window.location.href = "/admin/login"; throw new Error("Please log in again."); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || "Something went wrong. Please try again.");
  return data;
}

function setStatus(el, message, kind) {
  el.textContent = message;
  el.className = "form-message" + (kind ? " " + kind : "");
}

/* ---------- Tabs ---------- */
$$(".dash-tab").forEach(tab => tab.addEventListener("click", () => {
  $$(".dash-tab").forEach(t => { t.classList.toggle("active", t === tab); t.setAttribute("aria-selected", String(t === tab)); });
  $$(".dash-panel").forEach(p => p.classList.toggle("hidden", p.id !== "tab-" + tab.dataset.tab));
  if (tab.dataset.tab === "accounts") loadAdministratorAccounts();
  if (tab.dataset.tab === "logs") loadActivityLogs();
}));

/* ---------- Summary ---------- */
async function loadSummary() {
  try {
    const s = await api("/api/admin/summary");
    $("#sumAnnouncements").textContent = s.announcements;
    $("#sumEvents").textContent = s.events;
    $("#sumArchived").textContent = s.archived;
    $("#sumNew").textContent = s.new_suggestions;
    $("#sumReports").textContent = s.new_reports;
    for (const [id, n] of [["#tabBadge", s.new_suggestions], ["#reportBadge", s.new_reports]]) {
      $(id).textContent = n;
      $(id).classList.toggle("hidden", n === 0);
    }
  } catch (e) { /* the list areas show their own errors */ }
}

/* ---------- Choosing files in a form (with "Add more") ---------- */
// prefix "a" = announcement form, "e" = event form, "g" = guide form
function makePicker(prefix) {
  const input = $(`#${prefix}Files`), list = $(`#${prefix}Picked`);
  let chosen = [];
  function draw() {
    list.innerHTML = chosen.map((f, i) => `
      <div class="picked"><span>${escapeHTML(f.name)} <small>${formatSize(f.size)}</small></span>
      <button type="button" data-remove-picked="${i}" aria-label="Remove ${escapeHTML(f.name)}">×</button></div>`).join("");
  }
  $(`#${prefix}AddMore`).addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    chosen.push(...input.files);
    input.value = "";               // lets the same file be chosen again
    draw();
  });
  list.addEventListener("click", event => {
    const b = event.target.closest("[data-remove-picked]");
    if (b) { chosen.splice(Number(b.dataset.removePicked), 1); draw(); }
  });
  return { files: () => chosen, clear: () => { chosen = []; draw(); } };
}
const pickers = { a: makePicker("a"), e: makePicker("e"), g: makePicker("g") };

function buildForm(fields, picker) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  picker.files().forEach(f => fd.append("media", f));
  return fd;
}

/* ---------- Preview (admin) ---------- */
function openPreview(url, kind, name) {
  const stage = $("#viewerStage");
  stage.innerHTML = "";
  let node;
  if (kind === "image") { node = document.createElement("img"); node.src = url; node.alt = name; }
  else if (kind === "video") { node = document.createElement("video"); node.src = url; node.controls = true; node.autoplay = true; node.setAttribute("playsinline", ""); }
  else { node = document.createElement("iframe"); node.src = url; node.title = name; }
  stage.appendChild(node);
  $("#viewerTitle").textContent = name;
  $("#viewerOpen").href = url;
  $("#viewer").classList.remove("hidden");
}
function closePreview() { $("#viewer").classList.add("hidden"); $("#viewerStage").innerHTML = ""; }
$("#viewerClose").addEventListener("click", closePreview);
$("#viewer").addEventListener("click", e => { if (e.target.id === "viewerStage") closePreview(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closePreview(); });

/* ---------- Lists of announcements / events / guides ---------- */
const LISTS = {
  announcements: {
    live: "#aList", archive: "#aArchive", empty: "No announcements yet. Post one using the form.",
    sub: i => `${i.category} · ${i.date}`, title: i => i.title
  },
  events: {
    live: "#eList", archive: "#eArchive", empty: "No events yet. Add one using the form.",
    sub: i => `${i.date} · ${i.time} · ${i.location}`, title: i => i.title
  },
  guides: {
    live: "#gList", archive: "#gArchive", empty: "No guides yet. Teach the AI using the form.",
    sub: i => `Keywords: ${(i.keywords || []).join(", ") || "none"}`, title: i => i.topic
  }
};
const verificationPollTimers = {};

function thumbsHTML(kind, item) {
  return (item.media || []).map(m => {
    const body = m.kind === "image" ? `<img src="${escapeHTML(m.url)}" alt="" loading="lazy">`
      : m.kind === "video" ? `<video src="${escapeHTML(m.url)}#t=0.1" muted playsinline preload="metadata"></video><b>▶</b>`
      : `<span class="thumb-file">${escapeHTML(m.name.split(".").pop().toUpperCase())}</span>`;
    return `<div class="thumb" title="${escapeHTML(m.name)}">
      <button type="button" class="thumb-open" data-act="preview" data-url="${escapeHTML(m.url)}" data-mkind="${m.kind}" data-name="${escapeHTML(m.name)}">${body}</button>
      <button type="button" class="thumb-x" data-act="rm-media" data-kind="${kind}" data-id="${item.id}" data-mid="${m.id}" aria-label="Remove ${escapeHTML(m.name)}">×</button>
    </div>`;
  }).join("");
}

function rowHTML(kind, item, archived) {
  const cfg = LISTS[kind];
  const note = archived && item.archived_on ? ` · archived ${escapeHTML(item.archived_on)}` : "";
  const answer = kind === "guides" ? `<p class="guide-answer">${escapeHTML(item.answer)}</p>` : "";
  const data = `data-kind="${kind}" data-id="${item.id}"`;
  const checkable = ["announcements", "events"].includes(kind);
  const verificationStatus = item.verification_status || "pending";
  const verificationLabels = {
    pending: "Indexing...",
    verified: "Verified",
    needs_review: "Needs Review",
    local_only: "Local Only"
  };
  const referenceNote = item.verified_reference || (
    verificationStatus === "local_only" ? "Indexed from the local post only; not independently verified." : ""
  );
  const verification = checkable && !archived ? `
    <div class="ai-reference">
      <span class="ai-reference-badge ${escapeHTML(verificationStatus)}"
        title="${escapeHTML(referenceNote || "AI reference status")}">
        AI Reference: ${escapeHTML(verificationLabels[verificationStatus] || "Needs Review")}
      </span>
      ${["needs_review", "local_only"].includes(verificationStatus) && referenceNote
        ? `<small class="ai-reference-note">${escapeHTML(referenceNote)}</small>` : ""}
    </div>` : "";
  return `<div class="admin-list-item stack">
    <div class="row-main"><div><strong>${escapeHTML(cfg.title(item))}</strong><small>${escapeHTML(cfg.sub(item))}${note}</small></div></div>
    ${verification}
    ${answer}
    ${item.media.length ? `<div class="thumbs">${thumbsHTML(kind, item)}</div>` : ""}
    <div class="row-actions">
      <button class="act-btn" type="button" data-act="add-media" ${data}>+ Add more photos</button>
      ${archived
        ? `<button class="act-btn" type="button" data-act="restore" ${data}>Restore</button>
           <button class="delete-btn" type="button" data-act="delete" ${data}>Delete permanently</button>`
        : `<button class="act-btn" type="button" data-act="archive" ${data}>Add to archive</button>
           ${checkable ? `<button class="act-btn" type="button" data-act="edit" ${data}>Edit</button>
             <button class="act-btn" type="button" data-act="recheck" ${data}>Re-check for AI</button>` : ""}
           ${kind === "announcements" ? `<button class="delete-btn" type="button" data-act="delete" ${data}>Delete announcement</button>` : ""}`}
    </div>
  </div>`;
}

async function loadKind(kind) {
  const cfg = LISTS[kind];
  try {
    const items = await api(`/api/admin/${kind}`);
    const live = items.filter(i => i.status === "Published");
    const old = items.filter(i => i.status === "Archived");
    $(cfg.live).innerHTML = live.map(i => rowHTML(kind, i, false)).join("") || `<p class="empty-note">${cfg.empty}</p>`;
    $(cfg.archive).innerHTML = old.map(i => rowHTML(kind, i, true)).join("") || `<p class="empty-note">Nothing in the archive.</p>`;
    clearTimeout(verificationPollTimers[kind]);
    if (["announcements", "events"].includes(kind)
        && live.some(item => (item.verification_status || "pending") === "pending")) {
      verificationPollTimers[kind] = setTimeout(() => loadKind(kind), 3500);
    }
  } catch (e) { $(cfg.live).textContent = e.message; }
}
const reloadAll = () => { loadKind("announcements"); loadKind("events"); loadKind("guides"); loadSummary(); };

// One click handler for every button inside the lists.
document.addEventListener("click", async event => {
  const btn = event.target.closest("[data-act]");
  if (!btn) return;
  const { act, kind, id, mid } = btn.dataset;
  try {
    if (act === "preview") { openPreview(btn.dataset.url, btn.dataset.mkind, btn.dataset.name); return; }
    if (act === "edit") {
      const item = (await api(`/api/admin/${kind}`)).find(record => record.id === Number(id));
      if (!item) throw new Error("Post not found. Refresh the list and try again.");
      openPostEditor(kind, item);
      return;
    }
    if (act === "recheck") {
      btn.disabled = true;
      btn.textContent = "Refreshing...";
      try {
        showToast((await api(`/api/admin/${kind}/${id}/recheck`, { method: "POST" })).message);
        reloadAll();
      } finally {
        btn.disabled = false;
      }
      return;
    }
    if (act === "add-media") {
      const input = document.createElement("input");
      input.type = "file"; input.multiple = true; input.accept = FILE_ACCEPT;
      input.addEventListener("change", async () => {
        if (!input.files.length) return;
        const fd = new FormData();
        [...input.files].forEach(f => fd.append("media", f));
        showToast("Uploading...");
        try { await api(`/api/admin/${kind}/${id}/media`, { method: "POST", body: fd }); showToast("Added."); reloadAll(); }
        catch (e) { showToast(e.message); }
      });
      input.click();                  // must run straight from the tap so phones allow it
      return;
    }
    if (act === "rm-media") {
      if (!confirm("Remove this file from the post?")) return;
      await api(`/api/admin/${kind}/${id}/media/${mid}`, { method: "DELETE" });
      showToast("File removed.");
    } else if (act === "archive") {
      if (!confirm("Add to archive? Residents will no longer see it. It never expires and you can restore it at any time.")) return;
      showToast((await api(`/api/admin/${kind}/${id}/archive`, { method: "POST" })).message);
    } else if (act === "restore") {
      showToast((await api(`/api/admin/${kind}/${id}/restore`, { method: "POST" })).message);
    } else if (act === "delete") {
      if (!confirm("Delete permanently? This cannot be undone, and its photos and files will be erased.")) return;
      showToast((await api(`/api/admin/${kind}/${id}`, { method: "DELETE" })).message);
    }
    reloadAll();
  } catch (e) { showToast(e.message); }
});

/* ---------- Edit announcement or event ---------- */
let editingPost = null;
const editPostModal = $("#editPostModal");
function timeInputValue(value) {
  const match = String(value || "").match(/^(\d{1,2}):(\d{2})\s*(AM|PM)$/i);
  if (!match) return "";
  let hour = Number(match[1]) % 12;
  if (match[3].toUpperCase() === "PM") hour += 12;
  return `${String(hour).padStart(2, "0")}:${match[2]}`;
}
function openPostEditor(kind, item) {
  editingPost = { kind, id: item.id };
  $("#editPostTitle").textContent = kind === "events" ? "Edit event" : "Edit announcement";
  $("#editPostCategoryField").classList.toggle("hidden", kind !== "announcements");
  $("#editPostEventFields").classList.toggle("hidden", kind !== "events");
  $("#editPostCategory").disabled = kind !== "announcements";
  $$("#editPostEventFields input, #editPostEventFields textarea").forEach(input => { input.disabled = kind !== "events"; });
  $("#editPostDescription").maxLength = kind === "events" ? 600 : 1200;
  $("#editPostDescription").required = kind === "announcements";
  $("#editPostTitleInput").value = item.title || "";
  $("#editPostDescription").value = item.description || "";
  $("#editPostCategory").value = item.category || "Community";
  $("#editPostDate").value = item.date_input || "";
  $("#editPostTime").value = timeInputValue(item.time);
  $("#editPostLocation").value = item.location || "";
  $("#editPostRequirements").value = item.requirements || "";
  editPostModal.classList.remove("hidden");
  $("#editPostTitleInput").focus();
}
function closePostEditor() {
  editPostModal.classList.add("hidden");
  editingPost = null;
}
$("#editPostCancel").addEventListener("click", closePostEditor);
$("#editPostCancelSecondary").addEventListener("click", closePostEditor);
editPostModal.addEventListener("click", event => {
  if (event.target === editPostModal) closePostEditor();
});
$("#editPostForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (!editingPost) return;
  const submit = $("#editPostSave");
  const kind = editingPost.kind;
  const payload = {
    title: $("#editPostTitleInput").value.trim(),
    description: $("#editPostDescription").value.trim()
  };
  if (kind === "announcements") {
    payload.category = $("#editPostCategory").value;
  } else {
    payload.date = $("#editPostDate").value;
    payload.time = $("#editPostTime").value;
    payload.location = $("#editPostLocation").value.trim();
    payload.requirements = $("#editPostRequirements").value.trim();
  }
  submit.disabled = true;
  try {
    await api(`/api/admin/${kind}/${editingPost.id}`, {
      method: "PUT",
      body: JSON.stringify(payload)
    });
    closePostEditor();
    showToast("Post updated. Local AI index refreshed.");
    reloadAll();
  } catch (e) {
    showToast(e.message);
  } finally {
    submit.disabled = false;
  }
});

/* ---------- Forms ---------- */
async function submitForm({ formEl, statusEl, buttonEl, url, fields, picker, okText, busyText }) {
  setStatus(statusEl, busyText);
  buttonEl.disabled = true;
  try {
    await api(url, { method: "POST", body: buildForm(fields(), picker) });
    setStatus(statusEl, okText, "success");
    formEl.reset(); picker.clear();
    showToast(okText);
    reloadAll();
  } catch (e) { setStatus(statusEl, e.message, "error"); }
  finally { buttonEl.disabled = false; }
}

$("#announcementForm").addEventListener("submit", event => {
  event.preventDefault();
  submitForm({ formEl: event.target, statusEl: $("#aStatus"), buttonEl: $("#aSubmit"), url: "/api/admin/announcements",
    picker: pickers.a, okText: "Announcement published.", busyText: "Publishing (large videos may take a moment)...",
    fields: () => ({ title: $("#aTitle").value, category: $("#aCategory").value, description: $("#aDescription").value }) });
});
$("#eventForm").addEventListener("submit", event => {
  event.preventDefault();
  submitForm({ formEl: event.target, statusEl: $("#eStatus"), buttonEl: $("#eSubmit"), url: "/api/admin/events",
    picker: pickers.e, okText: "Event added.", busyText: "Adding...",
    fields: () => ({ title: $("#eTitle").value, date: $("#eDate").value, time: $("#eTime").value,
      location: $("#eLocation").value, description: $("#eDescription").value,
      requirements: $("#eRequirements").value }) });
});
$("#guideForm").addEventListener("submit", event => {
  event.preventDefault();
  submitForm({ formEl: event.target, statusEl: $("#gStatus"), buttonEl: $("#gSubmit"), url: "/api/admin/guides",
    picker: pickers.g, okText: "Guide saved. The AI will now use it.", busyText: "Saving...",
    fields: () => ({ topic: $("#gTopic").value, keywords: $("#gKeywords").value, answer: $("#gAnswer").value }) });
});

/* ---------- Try the assistant ---------- */
async function askTest() {
  const q = $("#testQuestion").value.trim();
  if (!q) return;
  const box = $("#testAnswer");
  box.textContent = "Thinking...";
  try {
    const r = await api("/api/chat", { method: "POST", body: JSON.stringify({ message: q }) });
    box.textContent = r.reply;
    const media = r.media || [];
    const video = media.find(m => m.kind === "video");
    const pics = media.filter(m => m.kind === "image");
    if (video) { const b = document.createElement("button"); b.type = "button"; b.className = "chat-demo-btn"; b.textContent = "▶ Watch guide video"; b.onclick = () => openPreview(video.url, "video", video.name); box.append(document.createElement("br"), b); }
    if (pics.length) { const b = document.createElement("button"); b.type = "button"; b.className = "chat-demo-btn alt"; b.textContent = "🖼 View guide pictures"; b.onclick = () => openPreview(pics[0].url, "image", pics[0].name); box.append(document.createElement("br"), b); }
    if ((r.sources || []).length) {
      const sourceRow = document.createElement("div");
      sourceRow.className = "chat-source-row";
      const label = document.createElement("strong");
      label.textContent = "Official references:";
      sourceRow.appendChild(label);
      r.sources.forEach(source => {
        const link = document.createElement("a");
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = source.title || source.url;
        sourceRow.appendChild(link);
      });
      box.appendChild(sourceRow);
    }
  } catch (e) { box.textContent = e.message; }
}
$("#testAsk").addEventListener("click", askTest);
$("#testQuestion").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); askTest(); } });

/* ---------- Suggestions ---------- */
async function loadSuggestions() {
  const list = $("#sList");
  try {
    const items = await api("/api/admin/suggestions");
    list.innerHTML = items.map(item => `
      <article class="suggestion-item ${item.status === "New" ? "is-new" : ""}">
        <div class="suggestion-item-top">
          <strong>${escapeHTML(item.subject)}</strong>
          <span class="status-pill ${item.status === "New" ? "new" : ""}">${escapeHTML(item.status)}</span>
        </div>
        <p>${escapeHTML(item.message)}</p>
        <div class="suggestion-item-bottom">
          <small>From ${escapeHTML(item.name)} · ${escapeHTML(item.date)}</small>
          <span>
            ${item.status === "New" ? `<button class="text-link" data-read="${item.id}" type="button">Mark as read</button>` : ""}
            <button class="delete-btn" data-del-s="${item.id}" type="button">Delete</button>
          </span>
        </div>
      </article>`).join("") || `<p class="empty-note">No suggestions yet. Ones sent from the public form appear here.</p>`;
    $$("#sList [data-read]").forEach(btn => btn.addEventListener("click", async () => {
      try { await api(`/api/admin/suggestions/${btn.dataset.read}/read`, { method: "POST" }); loadSuggestions(); loadSummary(); }
      catch (e) { showToast(e.message); }
    }));
    $$("#sList [data-del-s]").forEach(btn => btn.addEventListener("click", async () => {
      if (!confirm("Delete this suggestion permanently?")) return;
      try { await api(`/api/admin/suggestions/${btn.dataset.delS}`, { method: "DELETE" }); showToast("Suggestion deleted."); loadSuggestions(); loadSummary(); }
      catch (e) { showToast(e.message); }
    }));
  } catch (e) { list.textContent = e.message; }
}
$("#refreshSuggestions").addEventListener("click", () => { loadSuggestions(); loadSummary(); });

/* ---------- Problem reports ---------- */
async function loadReports() {
  const list = $("#rList");
  try {
    const items = await api("/api/admin/reports");
    list.innerHTML = items.map(r => `
      <article class="suggestion-item ${r.status === "New" ? "is-new" : ""}">
        <div class="suggestion-item-top">
          <strong>#${r.id} · ${escapeHTML(r.type)}</strong>
          <span class="status-pill ${r.status === "New" ? "new" : ""}">${escapeHTML(r.status)}</span>
        </div>
        <p>${escapeHTML(r.details)}</p>
        <details class="tech"><summary>Technical details</summary>
          <dl>
            <dt>Page</dt><dd>${escapeHTML(r.page_url || "not included")}</dd>
            <dt>Device</dt><dd>${escapeHTML(r.user_agent || "not included")}</dd>
            <dt>Screen</dt><dd>${escapeHTML(r.viewport || "not included")}</dd>
            <dt>Errors</dt><dd>${(r.js_errors || []).map(escapeHTML).join("<br>") || "none recorded"}</dd>
            <dt>Contact</dt><dd>${escapeHTML(r.contact || "not provided")}</dd>
          </dl>
        </details>
        <div class="suggestion-item-bottom">
          <small>${escapeHTML(r.date)} · ${escapeHTML(r.time)}</small>
          <span>
            ${r.status === "New" ? `<button class="text-link" data-resolve="${r.id}" type="button">Mark as resolved</button>` : ""}
            <button class="delete-btn" data-del-r="${r.id}" type="button">Delete</button>
          </span>
        </div>
      </article>`).join("") || `<p class="empty-note">No problem reports. Good news!</p>`;
    $$("#rList [data-resolve]").forEach(btn => btn.addEventListener("click", async () => {
      try { await api(`/api/admin/reports/${btn.dataset.resolve}/resolve`, { method: "POST" }); loadReports(); loadSummary(); }
      catch (e) { showToast(e.message); }
    }));
    $$("#rList [data-del-r]").forEach(btn => btn.addEventListener("click", async () => {
      if (!confirm("Delete this report permanently?")) return;
      try { await api(`/api/admin/reports/${btn.dataset.delR}`, { method: "DELETE" }); loadReports(); loadSummary(); }
      catch (e) { showToast(e.message); }
    }));
  } catch (e) { list.textContent = e.message; }
}
$("#refreshReports").addEventListener("click", () => { loadReports(); loadSummary(); });

/* ---------- Administrator account management ---------- */
let logPage = 1;

function closeAccountModal() {
  $("#accountModal").classList.add("hidden");
  $("#accountForm").reset();
  setStatus($("#accountFormStatus"), "");
}

function openAccountModal(account = null) {
  $("#accountForm").reset();
  $("#accountId").value = account ? account.admin_id : "";
  $("#accountFullName").value = account?.full_name || "";
  $("#accountUsername").value = account?.username || "";
  $("#accountPasswordFields").classList.toggle("hidden", Boolean(account));
  $("#accountPassword").required = !account;
  $("#accountPasswordConfirmation").required = !account;
  $("#accountModalTitle").textContent = account ? "Edit administrator" : "Add administrator";
  $("#accountModalHelp").textContent = account
    ? "Update account identity. Password changes use Reset password."
    : "Create an account with equal administrative permissions.";
  $("#accountFormSubmit").textContent = account ? "Save changes" : "Create account";
  setStatus($("#accountFormStatus"), "");
  $("#accountModal").classList.remove("hidden");
  $("#accountFullName").focus();
}

async function loadAdministratorAccounts() {
  try {
    const data = await api("/api/admin/accounts");
    $("#accountTotal").textContent = data.summary.total || 0;
    $("#accountActive").textContent = data.summary.active || 0;
    $("#accountInactive").textContent = data.summary.inactive || 0;
    $("#accountTableBody").innerHTML = data.accounts.map(account => `
      <tr>
        <td data-label="Full name">${escapeHTML(account.full_name)}</td>
        <td data-label="Username">${escapeHTML(account.username)}</td>
        <td data-label="Status"><span class="status-pill ${account.is_active ? "new" : ""}">${account.is_active ? "Active" : "Inactive"}</span>${account.must_change_password ? '<small class="account-warning">Password change required</small>' : ""}</td>
        <td data-label="Created">${escapeHTML(account.created_at || "–")}</td>
        <td data-label="Last login">${escapeHTML(account.last_login || "Never")}</td>
        <td data-label="Actions">
          <div class="account-actions">
            <button class="act-btn" type="button" data-edit-admin="${account.admin_id}">Edit</button>
            <button class="act-btn" type="button" data-reset-admin="${account.admin_id}">Reset password</button>
            <button class="${account.is_active ? "delete-btn" : "act-btn"}" type="button" data-status-admin="${account.admin_id}" data-status="${account.is_active ? "0" : "1"}">${account.is_active ? "Deactivate" : "Activate"}</button>
          </div>
        </td>
      </tr>`).join("") || '<tr><td colspan="6">No administrator accounts.</td></tr>';

    $$("#accountTableBody [data-edit-admin]").forEach(button => {
      button.addEventListener("click", () => {
        const account = data.accounts.find(item => item.admin_id === Number(button.dataset.editAdmin));
        if (account) openAccountModal(account);
      });
    });
    $$("#accountTableBody [data-reset-admin]").forEach(button => {
      button.addEventListener("click", () => openAccountConfirm("reset", Number(button.dataset.resetAdmin)));
    });
    $$("#accountTableBody [data-status-admin]").forEach(button => {
      button.addEventListener("click", () => openAccountConfirm(
        button.dataset.status === "1" ? "activate" : "deactivate",
        Number(button.dataset.statusAdmin),
      ));
    });
  } catch (error) {
    $("#accountTableBody").innerHTML = `<tr><td colspan="6">${escapeHTML(error.message)}</td></tr>`;
  }
}

$("#addAdministrator").addEventListener("click", () => openAccountModal());
$("#accountModalClose").addEventListener("click", closeAccountModal);
$("#accountModalCancel").addEventListener("click", closeAccountModal);
$("#accountModal").addEventListener("click", event => { if (event.target === event.currentTarget) closeAccountModal(); });

$("#accountForm").addEventListener("submit", async event => {
  event.preventDefault();
  const adminId = $("#accountId").value;
  const editing = Boolean(adminId);
  const body = {
    full_name: $("#accountFullName").value.trim(),
    username: $("#accountUsername").value.trim(),
    current_password: $("#accountCurrentPassword").value,
  };
  if (!editing) {
    body.password = $("#accountPassword").value;
    body.confirmation = $("#accountPasswordConfirmation").value;
  }
  setStatus($("#accountFormStatus"), "Saving...");
  $("#accountFormSubmit").disabled = true;
  try {
    const result = await api(editing ? `/api/admin/accounts/${adminId}` : "/api/admin/accounts", {
      method: editing ? "PUT" : "POST",
      body: JSON.stringify(body),
    });
    showToast(result.message);
    closeAccountModal();
    loadAdministratorAccounts();
  } catch (error) {
    setStatus($("#accountFormStatus"), error.message, "error");
  } finally {
    $("#accountFormSubmit").disabled = false;
  }
});

function closeAccountConfirm() {
  $("#accountConfirmModal").classList.add("hidden");
  $("#accountConfirmForm").reset();
  setStatus($("#accountConfirmStatus"), "");
}

function openAccountConfirm(mode, adminId) {
  $("#accountConfirmForm").reset();
  $("#accountConfirmId").value = String(adminId);
  $("#accountConfirmMode").value = mode;
  $("#accountResetFields").classList.toggle("hidden", mode !== "reset");
  $("#accountResetPassword").required = mode === "reset";
  $("#accountResetConfirmation").required = mode === "reset";
  const titles = {
    reset: ["Reset administrator password", "The affected administrator will need to change this temporary password."],
    activate: ["Activate administrator", "The account will be able to log in with a new session."],
    deactivate: ["Deactivate administrator", "The account's existing sessions will be invalidated."],
  };
  $("#accountConfirmTitle").textContent = titles[mode][0];
  $("#accountConfirmHelp").textContent = titles[mode][1];
  $("#accountConfirmSubmit").textContent = mode === "reset" ? "Reset password" : mode === "activate" ? "Activate" : "Deactivate";
  setStatus($("#accountConfirmStatus"), "");
  $("#accountConfirmModal").classList.remove("hidden");
  $("#accountConfirmPassword").focus();
}

$("#accountConfirmClose").addEventListener("click", closeAccountConfirm);
$("#accountConfirmCancel").addEventListener("click", closeAccountConfirm);
$("#accountConfirmModal").addEventListener("click", event => { if (event.target === event.currentTarget) closeAccountConfirm(); });

$("#accountConfirmForm").addEventListener("submit", async event => {
  event.preventDefault();
  const adminId = $("#accountConfirmId").value;
  const mode = $("#accountConfirmMode").value;
  const body = { current_password: $("#accountConfirmPassword").value };
  let url = "";
  let method = "POST";
  if (mode === "reset") {
    url = `/api/admin/accounts/${adminId}/reset-password`;
    body.password = $("#accountResetPassword").value;
    body.confirmation = $("#accountResetConfirmation").value;
  } else {
    url = `/api/admin/accounts/${adminId}/status`;
    body.is_active = mode === "activate";
  }
  setStatus($("#accountConfirmStatus"), "Saving...");
  $("#accountConfirmSubmit").disabled = true;
  try {
    const result = await api(url, { method, body: JSON.stringify(body) });
    showToast(result.message);
    closeAccountConfirm();
    loadAdministratorAccounts();
  } catch (error) {
    setStatus($("#accountConfirmStatus"), error.message, "error");
  } finally {
    $("#accountConfirmSubmit").disabled = false;
  }
});

async function loadActivityLogs(page = 1) {
  logPage = page;
  const params = new URLSearchParams({
    q: $("#logSearch").value.trim(),
    from: $("#logDateFrom").value,
    to: $("#logDateTo").value,
    page: String(page),
  });
  const adminId = $("#logAdminFilter").value;
  if (adminId) params.set("admin_id", adminId);
  try {
    const data = await api(`/api/admin/logs?${params}`);
    $("#logAdminFilter").innerHTML = '<option value="">All administrators</option>' + data.accounts.map(
      account => `<option value="${account.admin_id}" ${String(account.admin_id) === adminId ? "selected" : ""}>${escapeHTML(account.full_name)}</option>`
    ).join("");
    $("#logTableBody").innerHTML = data.logs.map(log => `
      <tr>
        <td data-label="Administrator">${escapeHTML(log.admin_name || log.admin_username || "Unknown")}</td>
        <td data-label="Action">${escapeHTML(log.action)}</td>
        <td data-label="Record">${escapeHTML(log.entity_type)}${log.entity_id ? ` #${escapeHTML(log.entity_id)}` : ""}</td>
        <td data-label="Description">${escapeHTML(log.description)}</td>
        <td data-label="Date">${escapeHTML(log.created_at)}</td>
      </tr>`).join("") || '<tr><td colspan="5">No activity matches this filter.</td></tr>';
    $("#logPagination").innerHTML = data.pages > 1
      ? `<button class="act-btn" type="button" id="logPrev" ${page <= 1 ? "disabled" : ""}>Previous</button>
         <span>Page ${data.page} of ${data.pages}</span>
         <button class="act-btn" type="button" id="logNext" ${page >= data.pages ? "disabled" : ""}>Next</button>`
      : "";
    $("#logPrev")?.addEventListener("click", () => loadActivityLogs(page - 1));
    $("#logNext")?.addEventListener("click", () => loadActivityLogs(page + 1));
  } catch (error) {
    $("#logTableBody").innerHTML = `<tr><td colspan="5">${escapeHTML(error.message)}</td></tr>`;
  }
}

$("#logSearchButton").addEventListener("click", () => loadActivityLogs(1));
$("#logSearch").addEventListener("keydown", event => { if (event.key === "Enter") loadActivityLogs(1); });

reloadAll(); loadSuggestions(); loadReports();
