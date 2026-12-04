// Glowleaf dashboard: plain JS, everything read from the API (Neon + Gmail). Email text is always escaped.
const $ = (s, r = document) => r.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = (n) => (n == null ? "-" : "₹" + Number(n).toLocaleString("en-IN"));
const when = (t) => (t ? new Date(t).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "-");
const ago = (t) => { if (!t) return "never"; const s = (Date.now() - new Date(t)) / 1000; return s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };
const STATUS_LABEL = { INVITED: "Invited", DRAFTED: "Draft only", AWAITING_CONFIRMATION: "Awaiting yes", COUNTERED: "Countered at max", CLARIFICATION_SENT: "Clarifying", PENDING_MANAGER: "Manager deciding", CONFIRMED: "Confirmed", DECLINED: "Declined", NO_RESPONSE: "No response", DO_NOT_CONTACT: "Do not contact", BLOCKED: "Blocked (opted out before)", CANCELLED: "Cancelled", ESCALATED: "Escalated", IN_PROGRESS: "In progress" };
const pill = (s) => `<span class="pill st-${esc(s)}">${esc(STATUS_LABEL[s] || s)}</span>`;
const COLORS = { CONFIRMED: "#3d8a8d", DECLINED: "#8c6f9e", NO_RESPONSE: "#9aa7b4", PENDING_MANAGER: "#c98d4a", DO_NOT_CONTACT: "#6b5f73", BLOCKED: "#6b5f73", IN_PROGRESS: "#5b8ec2" };
let state = { view: "dashboard", status: null, batch: null, emails: [], selEmail: null };

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}, ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || data.error?.message || r.statusText);
  return data;
}
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.style.display = "block"; clearTimeout(t._h); t._h = setTimeout(() => (t.style.display = "none"), 3500); }

// ---- routing -----------------------------------------------------------------------------------------------
const TITLES = { dashboard: "Dashboard", upload: "Upload roster", creators: "Creators", escalations: "Escalations", emails: "Emails", reports: "Reports", settings: "Settings" };
function route() {
  const v = (location.hash || "#dashboard").slice(1);
  state.view = TITLES[v] ? v : "dashboard";
  closeDrawer();
  document.querySelectorAll("section[data-view]").forEach((s) => s.classList.toggle("hidden", s.dataset.view !== state.view));
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.v === state.view));
  $("#title").textContent = TITLES[state.view];
  refresh();
}
window.addEventListener("hashchange", route);

async function refresh() {
  await loadStatus();
  const v = state.view;
  try {
    if (v === "dashboard") await renderDashboard();
    if (v === "upload") await renderBatches();
    if (v === "creators") await renderCreators();
    if (v === "escalations") await renderEscalations();
    if (v === "emails") await renderEmails();
    if (v === "reports") await renderReports();
    if (v === "settings") await renderSettings();
  } catch (e) { toast(e.message); }
}

// ---- status / send mode ----------------------------------------------------------------------------------------
async function loadStatus() {
  try { state.status = await api("/api/status"); } catch (e) { return; }
  const s = state.status, live = s.send_mode === "live";
  $("#modeTitle").textContent = live ? "Live sending" : "Draft mode";
  $("#modeText").textContent = live ? "Emails go out from your Gmail as they are decided." : "Emails are saved as Gmail drafts. Nothing reaches creators.";
  $("#modeBtn").textContent = live ? "Back to draft mode" : "Enable live sending";
  $("#modeHint").textContent = live ? "Live mode: invitations will be emailed to creators as soon as the file is accepted." : "Draft mode: invitations are written as Gmail drafts only.";
  $("#acct").title = s.gmail.connected ? "Gmail connected" : "Gmail not connected";
}
$("#modeBtn").onclick = async () => {
  const live = state.status?.send_mode === "live";
  if (!live && !confirm("Turn on live sending?\n\nInvitations already saved as drafts will be sent, and every new email (invites, replies, reminders, escalations, the summary) will be sent from your Gmail automatically.")) return;
  try { const r = await api("/api/send-mode", { method: "POST", body: JSON.stringify({ mode: live ? "draft" : "live", confirm: true }) }); toast(r.send_mode === "live" ? `Live sending on${r.drafts_released ? `; ${r.drafts_released} drafted invite(s) queued to send` : ""}` : "Back to draft mode"); refresh(); } catch (e) { toast(e.message); }
};
$("#runNow").onclick = async () => { $("#runNow").disabled = true; try { const r = await api("/api/run-now", { method: "POST" }); toast(r.skipped ? r.skipped : `Checked inbox: ${r.poll?.processed ?? 0} processed, ${r.poll?.ignored ?? 0} ignored`); refresh(); } catch (e) { toast(e.message); } $("#runNow").disabled = false; };

// ---- dashboard --------------------------------------------------------------------------------------------
async function renderDashboard() {
  const h = new Date().getHours();
  $("#greet").textContent = h < 12 ? "Good morning!" : h < 17 ? "Good afternoon!" : "Good evening!";
  const o = await api("/api/overview");
  const c = o.cards;
  $("#cTotal").textContent = c.total; $("#cConf").textContent = c.confirmed; $("#cNoResp").textContent = c.no_response; $("#cDecl").textContent = c.declined;
  $("#cPend").textContent = c.pending_negotiation; $("#cMgr").textContent = c.pending_manager; $("#cEsc").textContent = c.escalated; $("#cDnc").textContent = c.do_not_contact;
  $("#cTotalSub").textContent = o.batch ? `upload #${o.batch.id} · ${o.batch.filename}` : "no upload yet";
  $("#cConfSub").textContent = c.confirmed ? `${inr(c.agreed_total)} agreed` : " ";
  $("#heroLine").textContent = !o.batch ? "Time to lock your next campaign. Upload a roster to begin." :
    c.pending_manager ? `${c.pending_manager} collaboration${c.pending_manager > 1 ? "s need" : " needs"} your decision.` :
    o.batch.summary_sent_at ? "This campaign is wrapped up. The summary is in your inbox." : `${c.pending_negotiation} conversation${c.pending_negotiation === 1 ? " is" : "s are"} in progress.`;
  setBell(c.pending_manager);

  const order = [["INVITED", "Invited"], ["AWAITING_CONFIRMATION", "Awaiting yes"], ["COUNTERED", "Countered"], ["CLARIFICATION_SENT", "Clarifying"], ["PENDING_MANAGER", "Manager"], ["CONFIRMED", "Confirmed"], ["DECLINED", "Declined"], ["NO_RESPONSE", "No reply"]];
  const palette = ["#a9d3e0", "#7fbfcf", "#5aa6b5", "#2f6f85", "#c98d4a", "#3d8a8d", "#8c6f9e", "#9aa7b4"];
  const counts = { ...o.counts }; counts.INVITED = (counts.INVITED || 0) + (counts.DRAFTED || 0);
  const max = Math.max(1, ...order.map(([k]) => counts[k] || 0));
  const top = Math.max(2, Math.ceil(max / 2) * 2);
  $("#bars").innerHTML = `<div class="axis"><span>${top}</span><span>${top / 2}</span><span>0</span></div>` + order.map(([k, l], i) => {
    const n = counts[k] || 0;
    return `<div class="col"><span class="n">${n || ""}</span><div class="bar" style="height:${(n / top) * 150}px;background:${palette[i]}"></div><span class="lbl">${l}</span></div>`;
  }).join("");
  $("#pipeNote").textContent = o.batch ? `upload #${o.batch.id}` : "";

  const mix = [["CONFIRMED", "Confirmed"], ["DECLINED", "Declined"], ["NO_RESPONSE", "No response"], ["PENDING_MANAGER", "With manager"], ["IN_PROGRESS", "In progress"], ["DO_NOT_CONTACT", "Do not contact"]];
  const m = { CONFIRMED: c.confirmed, DECLINED: c.declined, NO_RESPONSE: c.no_response, PENDING_MANAGER: c.pending_manager, IN_PROGRESS: c.pending_negotiation, DO_NOT_CONTACT: c.do_not_contact };
  const total = Object.values(m).reduce((a, b) => a + b, 0);
  let off = 25, arcs = `<circle cx="21" cy="21" r="15.9" fill="none" stroke="rgba(255,255,255,.5)" stroke-width="7"/>`;
  for (const [k] of mix) { const p = total ? (m[k] / total) * 100 : 0; if (p) arcs += `<circle cx="21" cy="21" r="15.9" fill="none" stroke="${COLORS[k]}" stroke-width="7" stroke-dasharray="${p} ${100 - p}" stroke-dashoffset="${off}"/>`; off -= p; }
  arcs += `<text x="21" y="22.5" text-anchor="middle" font-size="6" font-weight="800" fill="#273648">${total}</text><text x="21" y="27" text-anchor="middle" font-size="2.6" fill="#55677a">invites</text>`;
  $("#donut").innerHTML = arcs;
  $("#legend").innerHTML = mix.map(([k, l]) => `<div><i style="background:${COLORS[k]}"></i>${l}<b>${total ? Math.round((m[k] / total) * 100) : 0}%</b></div>`).join("");

  const thumbs = ["#c58f5d", "#5aa6b5", "#8f90c4", "#6f9a87", "#c98d4a", "#5b8ec2"];
  $("#recent").innerHTML = o.recent.length ? o.recent.slice(0, 5).map((r, i) => `<div class="ritem"><div class="thumb" style="background:${thumbs[i % thumbs.length]}">${esc((r.creator_name || "M")[0])}</div><div class="grow"><div class="t">${esc(r.creator_name || "Manager")} <span class="faint">${esc(r.invite_id || "")}</span></div><div class="s">${r.direction === "in" ? "Replied" : r.delivery === "drafted" ? "Draft" : r.delivery === "queued" ? "Queued" : "Sent"} · ${esc(r.purpose || "")} · ${when(r.created_at)}</div></div>${r.invitation_pk ? `<button class="play" title="Open conversation" onclick="openInvitation(${r.invitation_pk})"><svg width="14" height="14" viewBox="0 0 24 24" fill="#fff"><path d="M8 5v14l11-7z"/></svg></button>` : ""}</div>`).join("") : `<div class="empty">No emails yet.</div>`;

  const b = o.batch;
  $("#batchCard").innerHTML = b ? `<div class="batchcard"><h4>${esc(b.filename || "Roster")}</h4><p>Uploaded ${when(b.uploaded_at)} · ${esc(b.status.replace("_", " ").toLowerCase())}</p><p>${b.summary_sent_at ? `Summary sent ${when(b.summary_sent_at)}` : `Summary due by ${when(b.summary_deadline)}`}</p><div class="big">${c.confirmed}/${c.total}</div><p>collaborations confirmed</p></div>` : `<div class="empty">Upload a roster to start a campaign.</div>`;

  $("#dashXlsx").href = o.batch ? `/api/report.xlsx?batch_id=${o.batch.id}` : "/api/report.xlsx";
  state.batchForSummary = o.batch?.id;
  const s = state.status;
  if (s) {
    const lr = s.worker || {};
    $("#monTitle").textContent = s.gmail.connected ? "Inbox monitor" : "Gmail is not connected";
    $("#monText").textContent = `${s.fast_mode?.active ? "Fast mode: checking every minute until " + new Date(s.fast_mode.until * 1000).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) + " · " : ""}Inbox checked ${s.last_poll ? ago(s.last_poll.created_at) : "not yet"}${s.worker_alive ? " · checks every " + s.timers.poll_interval_s + "s" : ""} · ${s.send_mode === "live" ? "live sending" : "draft mode"}${s.uncertain_sends ? ` · ${s.uncertain_sends} send(s) need checking` : ""}`;
  }
}
function setBell(n) { const b = $("#bell"), e = $("#navEsc"); [b, e].forEach((x) => { x.textContent = n; x.classList.toggle("hidden", !n); }); }

// ---- upload ----------------------------------------------------------------------------------------------
const drop = $("#drop");
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("hover"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("hover"); }));
drop.addEventListener("drop", (e) => e.dataTransfer.files[0] && upload(e.dataTransfer.files[0]));
$("#file").onchange = (e) => e.target.files[0] && upload(e.target.files[0]);
async function upload(f) {
  const fd = new FormData(); fd.append("file", f);
  $("#uploadResult").innerHTML = `<div class="alert warn">Reading ${esc(f.name)} and writing invitations...</div>`;
  try {
    const r = await api("/api/upload", { method: "POST", body: fd });
    if (!r.ok) {
      $("#uploadResult").innerHTML = `<div class="alert err"><b>The file has problems, so nothing was sent to any creator.</b>${r.manager_notified.length ? ` The manager (${r.manager_notified.map(esc).join(", ")}) has been emailed this list.` : " No valid manager email was found, so nobody could be notified."}<ul>${r.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>`;
    } else {
      $("#uploadResult").innerHTML = `<div class="alert ok"><b>${r.invitations} invitation(s) accepted</b> (upload #${r.batch_id}). ${r.queued} invitation email(s) ${r.send_mode === "live" ? "sent" : "saved as Gmail drafts"}.${r.fast_mode_minutes ? ` Replies are now checked every minute for the next ${r.fast_mode_minutes} minutes.` : ""}</div>` +
        (r.blocked_message ? `<div class="alert warn"><b>Previously opted out / rejected:</b> ${esc(r.blocked_message)}</div>` : "") +
        (r.warnings.length ? `<div class="alert warn">Warnings:<ul>${r.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>` : "");
    }
    renderBatches();
  } catch (e) { $("#uploadResult").innerHTML = `<div class="alert err">${esc(e.message)}</div>`; }
}
async function renderBatches() {
  const bs = await api("/api/batches");
  $("#batches").innerHTML = bs.length ? `<table><tr><th>#</th><th>File</th><th>Uploaded</th><th>Status</th><th>Invitations</th><th>Notes</th></tr>${bs.map((b) => `<tr><td>${b.id}</td><td>${esc(b.filename)}</td><td>${when(b.uploaded_at)}</td><td>${esc(b.status)}</td><td>${b.invitations}</td><td class="faint">${b.status === "INVALID" ? esc((b.validation.errors || []).length + " problem(s)") : (b.blocked_creators || []).length ? esc(b.blocked_creators.length + " blocked") : ""}</td></tr>`).join("")}</table>` : `<div class="empty">No uploads yet.</div>`;
}

async function batchOptions(sel) {
  const bs = (await api("/api/batches")).filter((b) => b.status !== "INVALID");
  if (!state.batch && bs[0]) state.batch = bs[0].id;
  sel.innerHTML = bs.map((b) => `<option value="${b.id}" ${b.id == state.batch ? "selected" : ""}>Upload #${b.id} · ${esc(b.filename)}</option>`).join("");
  sel.onchange = () => { state.batch = +sel.value; refresh(); };
  return state.batch;
}

// ---- creators -------------------------------------------------------------------------------------------
async function renderCreators() {
  const bid = await batchOptions($("#batchSel"));
  const rows = bid ? await api(`/api/invitations?batch_id=${bid}`) : [];
  const q = $("#search").value.toLowerCase();
  const list = rows.filter((r) => !q || `${r.invite_id} ${r.creator_name} ${r.creator_email} ${r.campaign} ${r.niche}`.toLowerCase().includes(q));
  $("#invTable").innerHTML = `<tr><th>Invite</th><th>Creator</th><th>Campaign</th><th>Status</th><th>Offer</th><th>Asked</th><th>Agreed</th><th>Std / max</th><th>Flags</th></tr>` +
    (list.length ? list.map((r) => `<tr class="click" onclick="openInvitation(${r.id})"><td class="mono">${esc(r.invite_id)}</td><td><b>${esc(r.creator_name)}</b><div class="faint">${esc(r.creator_email)} · ${esc(r.niche || "")}</div></td><td>${esc(r.campaign)}<div class="faint">${esc(r.deliverables)} · by ${esc(r.post_deadline)}</div></td><td>${pill(r.current_status)}<div class="faint" style="max-width:220px">${esc(r.status_detail || "")}</div></td><td>${inr(r.current_offer)}</td><td>${inr(r.requested_fee)}</td><td><b>${inr(r.agreed_fee)}</b></td><td class="faint">${inr(r.standard_fee)} / ${inr(r.max_fee)}${r.approved_cap ? `<br>mgr cap ${inr(r.approved_cap)}` : ""}</td><td class="flags">${r.reminder_sent ? "<span>reminded</span>" : ""}${r.clarification_sent ? "<span>clarified</span>" : ""}${r.max_counter_sent ? "<span>max offered</span>" : ""}${r.escalation_status !== "NONE" ? `<span>esc: ${esc(r.escalation_status.toLowerCase())}</span>` : ""}${r.do_not_contact ? "<span>no contact</span>" : ""}<span>${r.messages} msgs</span></td></tr>`).join("") : `<tr><td colspan="9" class="empty">No invitations${q ? " match" : " yet"}.</td></tr>`);
}
$("#search").addEventListener("input", () => { if (state.view !== "creators") location.hash = "#creators"; else renderCreators(); });

async function openInvitation(pk) {
  const d = await api(`/api/invitations/${pk}`), i = d.invitation;
  $("#drawer").innerHTML = `<div class="row"><h2>${esc(i.creator_name)} <span class="faint mono">${esc(i.invite_id)}</span></h2><button class="btn ghost small" style="margin-left:auto" onclick="closeDrawer()">Close</button></div>
    <p class="muted">${esc(i.creator_email)} · ${esc(i.niche || "")} · ${esc(i.campaign)} · ${esc(i.deliverables)} by ${esc(i.post_deadline)}</p>
    <div class="row" style="margin-bottom:12px">${pill(i.current_status)} <span class="muted">${esc(i.status_detail || "")}</span></div>
    <div class="glass" style="margin-bottom:14px"><div class="row" style="gap:22px"><div><div class="faint">Standard</div><b>${inr(i.standard_fee)}</b></div><div><div class="faint">Max approved</div><b>${inr(i.max_fee)}</b></div><div><div class="faint">Current offer</div><b>${inr(i.current_offer)}</b></div><div><div class="faint">Requested</div><b>${inr(i.requested_fee)}</b></div><div><div class="faint">Agreed</div><b>${inr(i.agreed_fee)}</b></div><div><div class="faint">Manager</div><b>${esc(i.manager_decision || "-")}</b></div></div>${i.manager_note ? `<p class="muted" style="margin:10px 0 0">${esc(i.manager_note)}</p>` : ""}<p class="faint" style="margin:8px 0 0">Gmail thread ${esc(i.gmail_thread_id || "-")} · last processed message ${esc(i.last_processed_message_id || "-")}</p></div>
    <h3>Conversation</h3><div class="msgs">${d.messages.map(msgHtml).join("") || '<div class="empty">No messages.</div>'}</div>
    <h3 style="margin-top:20px">Offers</h3><div class="timeline">${d.offers.map((o) => `<div>${when(o.created_at)} · <b>${esc(o.party)}</b> ${esc(o.kind.replace(/_/g, " "))} <b>${inr(o.amount)}</b></div>`).join("") || '<div class="faint">none</div>'}</div>
    <h3 style="margin-top:20px">Decision history</h3><div class="timeline">${d.events.map((e) => `<div>${when(e.created_at)} · <b>${esc(e.event)}</b> ${e.from_status ? esc(e.from_status) + " → " : ""}${esc(e.to_status || "")}<div class="faint">${esc(e.detail?.reason || "")}</div></div>`).join("")}</div>`;
  $("#drawer").classList.add("open"); $("#drawerBg").classList.add("open");
}
function msgHtml(m) {
  const a = m.analysis;
  const an = a && (a.intent || a.decision) ? `<div class="analysis"><b>${esc(a.intent || a.decision)}</b>${a.confidence != null ? ` · confidence ${(+a.confidence).toFixed(2)}` : ""}${a.requested_fee ? ` · asks ${inr(a.requested_fee)}` : ""}${a.accepted_fee ? ` · accepts ${inr(a.accepted_fee)}` : ""}${a.approved_fee ? ` · fee ${inr(a.approved_fee)}` : ""}${(a.special_requests || []).length ? ` · requests: ${a.special_requests.map((r) => esc(r.kind)).join(", ")}` : ""}${a.decision?.action ? `<br>→ ${esc(a.decision.action)}: ${esc(a.decision.reason)}` : ""}${a.decision_action ? `<br>→ ${esc(a.decision_action)}` : ""}${a.ambiguity ? `<br><i>${esc(a.ambiguity)}</i>` : ""}</div>` : "";
  const cls = m.direction === "out" ? "out" : "in";
  return `<div class="msg ${cls} ${m.role === "manager" ? "mgr" : ""}"><div class="meta"><b>${m.direction === "out" ? "Glowleaf → " + esc(m.to_addr) : esc(m.from_addr) + " →  Glowleaf"}</b><span>${esc(m.subject || "")}</span><span>${when(m.created_at)}</span><span>${esc(m.purpose || "")}</span><span>${esc(m.delivery)}${m.composed_by ? " · " + esc(m.composed_by) : ""}</span></div><pre>${esc(m.body)}</pre>${an}${m.error ? `<div class="faint" style="color:var(--danger)">${esc(m.error)}</div>` : ""}</div>`;
}
function closeDrawer() { $("#drawer").classList.remove("open"); $("#drawerBg").classList.remove("open"); }
$("#drawerBg").onclick = closeDrawer;
window.openInvitation = openInvitation; window.closeDrawer = closeDrawer;

// ---- escalations ------------------------------------------------------------------------------------------
async function renderEscalations() {
  const rows = await api(`/api/escalations${state.batch ? "?batch_id=" + state.batch : ""}`);
  setBell(rows.filter((r) => r.status !== "RESOLVED").length);
  $("#escList").innerHTML = rows.length ? rows.map((x) => `<div class="glass" style="margin-bottom:16px"><h3>${x.status === "RESOLVED" ? "&#10003;" : "&#9888;"} ESCALATION [${esc(x.invite_id)}] · ${esc(x.creator_name)} <span class="pill st-${x.status === "RESOLVED" ? "CONFIRMED" : "PENDING_MANAGER"}" style="margin-left:8px">${esc(x.status.replace("_", " ").toLowerCase())}</span><button class="btn ghost small right" onclick="openInvitation(${x.invitation_pk})">Conversation</button></h3>
    <div class="grid2b"><div><div class="faint">Kind</div><b>${esc(x.kind.replace("_", " "))}</b>${x.over_max ? " (fee above max)" : ""}<div class="faint" style="margin-top:8px">Creator's request</div><pre class="emailbody">${esc(x.creator_request)}</pre><div class="faint" style="margin-top:8px">Why the manager is needed</div><div>${esc(x.reason)}</div></div>
    <div><div class="faint">Campaign</div><div>${esc(x.campaign)} · std ${inr(x.standard_fee)} · max ${inr(x.max_fee)} · offer ${inr(x.current_offer)}${x.requested_fee ? ` · asks ${inr(x.requested_fee)}` : ""}</div><div class="faint" style="margin-top:8px">Manager (${esc(x.manager_email)})</div>${x.decisions.length ? x.decisions.map((d) => `<div style="margin:6px 0"><b>${esc(d.decision)}</b>${d.approved_fee ? " · " + inr(d.approved_fee) : ""} · ${when(d.created_at)}<div class="muted">${esc(d.note || "")}</div><pre class="emailbody faint">${esc((d.raw_text || "").slice(0, 400))}</pre></div>`).join("") : '<div class="muted">Waiting for the manager\'s reply.</div>'}${x.manager_note ? `<div class="faint" style="margin-top:8px">Recorded: ${esc(x.manager_note)}</div>` : ""}<div class="faint" style="margin-top:8px">Invitation now: ${pill(x.current_status)}</div></div></div></div>`).join("") : `<div class="glass empty">No escalations in this upload.</div>`;
}

// ---- emails -------------------------------------------------------------------------------------------------
async function renderEmails() {
  state.emails = await api(`/api/emails${state.batch ? "?batch_id=" + state.batch : ""}`);
  const f = $("#emailFilter").value;
  const list = state.emails.filter((m) => !f || (f === "manager" ? m.role === "manager" : m.direction === f));
  $("#elist").innerHTML = list.length ? list.map((m) => `<div class="eitem ${state.selEmail === m.id ? "sel" : ""}" onclick="previewEmail(${m.id})"><div class="t">${m.direction === "in" ? "&#8601; " : "&#8599; "}${esc(m.subject || "(no subject)")}</div><div class="faint">${esc(m.direction === "in" ? m.from_addr : m.to_addr)} · ${esc(m.purpose || "")} · ${esc(m.delivery)} · ${when(m.created_at)}</div></div>`).join("") : `<div class="empty">No emails.</div>`;
}
$("#emailFilter").onchange = renderEmails;
async function previewEmail(id) {
  state.selEmail = id;
  const m = state.emails.find((x) => x.id === id);
  let ctx = "";
  if (m.invitation_pk) {
    const d = await api(`/api/invitations/${m.invitation_pk}`);
    const thread = d.messages.filter((x) => x.role === m.role && x.id !== m.id);
    ctx = `<h3 style="margin-top:18px">Context · ${pill(d.invitation.current_status)} <button class="btn ghost small right" onclick="openInvitation(${m.invitation_pk})">Full conversation</button></h3><div class="msgs">${thread.slice(-4).map(msgHtml).join("") || '<div class="faint">First message in this thread.</div>'}</div>`;
  }
  $("#epreview").innerHTML = `<h3>${esc(m.subject || "")}</h3><div class="faint">${m.direction === "out" ? "To " + esc(m.to_addr) : "From " + esc(m.from_addr)} · ${when(m.created_at)} · ${esc(m.delivery)}${m.composed_by ? " · written by " + esc(m.composed_by) : ""}${m.gmail_thread_id ? " · thread " + esc(m.gmail_thread_id) : ""}</div><div class="glass" style="margin-top:12px;background:rgba(255,255,255,.7)"><pre class="emailbody">${esc(m.body)}</pre></div>${m.analysis && (m.analysis.intent || m.analysis.decision) ? msgHtml({ ...m, body: "" }).replace(/<pre><\/pre>/, "") : ""}${ctx}`;
  renderEmails();
}
window.previewEmail = previewEmail;
// Results for the manager, exactly in the brief's format: one line per invitation, "INV-001 | CONFIRMED | 12000".
async function openManagerSummary() {
  const r = await api(`/api/report${state.batchForSummary ? "?batch_id=" + state.batchForSummary : ""}`), s = r.stats || {};
  const text = r.lines.join("\n");
  const counts = [["Total invitations", s.total], ["Confirmed", s.CONFIRMED], ["Declined", s.DECLINED], ["No response", s.NO_RESPONSE], ["Escalated", s.escalated_ever]];
  $("#drawer").innerHTML = `<div class="row"><h2>Creator outreach summary</h2><button class="btn ghost small" style="margin-left:auto" onclick="closeDrawer()">Close</button></div>
    <p class="muted">${esc(r.batch?.filename || "")} · upload #${esc(r.batch?.id ?? "")} · ${r.batch?.summary_sent_at ? "emailed to the manager " + when(r.batch.summary_sent_at) : "not emailed yet (goes out when every invitation is settled, or at the 2-hour mark)"}</p>
    <div class="glass" style="background:#fff"><pre class="mono" style="margin:0;font-size:15px;line-height:1.9">${esc(text) || "No invitations yet."}</pre></div>
    <div class="row" style="margin:14px 0"><button class="btn small" id="copySummary">Copy</button><a class="btn ghost small" download="creator_outreach_summary.txt" href="data:text/plain;charset=utf-8,${encodeURIComponent(text)}">Download .txt</a><a class="btn ghost small" href="/api/report.xlsx${r.batch ? "?batch_id=" + r.batch.id : ""}">Download Excel</a></div>
    <table>${counts.map(([l, v]) => `<tr><td>${l}</td><td><b>${v || 0}</b></td></tr>`).join("")}</table>`;
  $("#copySummary").onclick = async () => { try { await navigator.clipboard.writeText(text); toast("Copied"); } catch (e) { toast("Copy failed; select the text instead"); } };
  $("#drawer").classList.add("open"); $("#drawerBg").classList.add("open");
}
$("#mgrSummaryBtn").onclick = openManagerSummary;

// ---- reports ------------------------------------------------------------------------------------------------
async function renderReports() {
  const bid = await batchOptions($("#repSel"));
  if (!bid) { $("#repLines").textContent = "No uploads yet."; return; }
  const r = await api(`/api/report?batch_id=${bid}`), s = r.stats;
  $("#xlsx").href = `/api/report.xlsx?batch_id=${bid}`;
  $("#repStats").innerHTML = [["Total", s.total, "#5b8ec2"], ["Confirmed", s.CONFIRMED, "#3d8a8d"], ["Declined", s.DECLINED, "#8c6f9e"], ["No response", s.NO_RESPONSE, "#9aa7b4"], ["Escalated", s.escalated_ever, "#c9a24a"], ["Awaiting manager", s.ESCALATED, "#c98d4a"], ["Do not contact", s.DO_NOT_CONTACT, "#6b5f73"], ["In progress", s.IN_PROGRESS, "#7fbfcf"]].map(([l, v, c]) => `<div class="glass chip"><i class="dot" style="background:${c}"></i><span>${l}</span><b>${v || 0}</b></div>`).join("");
  $("#repLines").textContent = r.lines.join("\n");
  $("#repEmail").innerHTML = r.summary_email ? `<div class="faint">${esc(r.summary_email.delivery)} · ${when(r.summary_email.created_at)}</div><pre class="emailbody">${esc(r.summary_email.body)}</pre>` : `<div class="muted">Not sent yet. It goes out automatically once every invitation is settled, or ${r.batch?.summary_deadline ? "at " + when(r.batch.summary_deadline) : "two hours after upload"}.</div>`;
  $("#sendSummary").disabled = !!r.batch?.summary_sent_at;
  $("#repTable").innerHTML = `<tr><th>Invite</th><th>Creator</th><th>Status</th><th>Agreed</th><th>Std / max</th><th>Manager note</th><th>Detail</th></tr>` + r.rows.map((x) => `<tr><td class="mono">${esc(x.invite_id)}</td><td>${esc(x.creator)}</td><td>${pill(x.status)}</td><td><b>${inr(x.agreed_fee)}</b></td><td class="faint">${inr(x.standard_fee)} / ${inr(x.max_fee)}</td><td>${esc(x.manager_note || "")}</td><td class="faint">${esc(x.note || "")}</td></tr>`).join("");
}
$("#sendSummary").onclick = async () => { if (!state.batch || !confirm("Send the summary now, with any open invitations shown as they stand?")) return; try { await api(`/api/batches/${state.batch}/summary`, { method: "POST" }); toast("Summary queued"); renderReports(); } catch (e) { toast(e.message); } };
$("#cancelBatch").onclick = async () => { if (!state.batch || !confirm("Cancel this upload? Open invitations stop and no more emails go out for them.")) return; try { const r = await api(`/api/batches/${state.batch}/cancel`, { method: "POST" }); toast(`${r.cancelled} invitation(s) cancelled`); renderReports(); } catch (e) { toast(e.message); } };

// ---- settings ----------------------------------------------------------------------------------------------
async function renderSettings() {
  const s = state.status || {};
  const g = s.gemini || {};
  $("#conn").innerHTML = `<p><b>Gmail (Google OAuth 2.0 + Gmail API)</b>: ${s.gmail?.connected ? "connected" : '<span style="color:var(--danger)">not connected</span> ' + esc(s.gmail?.error || "")}</p>
    <div class="row" style="margin-bottom:12px"><a class="btn small" href="/auth/google">${s.gmail?.connected ? "Reconnect Gmail" : "Connect Gmail"}</a>${s.gmail?.connected ? `<button class="btn ghost small" id="testSend">Send a test email</button>` : ""}</div><p><b>Gemini</b>: ${g.models?.length ? esc(g.models.join(", ")) : esc(g.error || "unknown")}${g.held && Object.keys(g.held).length ? ` <span class="faint">(cooling down: ${esc(Object.keys(g.held).join(", "))})</span>` : ""}</p><p><b>Database</b>: Neon Postgres, schema <span class="mono">glowleaf</span></p><p class="faint">Inbox last checked ${s.last_poll ? ago(s.last_poll.created_at) : "not yet"}</p>`;
  const ts = $("#testSend");
  if (ts) ts.onclick = async () => {
    if (!confirm("Send one test email to the connected Gmail account itself through the Gmail API?")) return;
    ts.disabled = true;
    try { const r = await api("/api/gmail/test-send", { method: "POST" }); toast("Test email sent to the connected account. Check its inbox."); } catch (e) { toast(e.message); }
    ts.disabled = false;
  };
  const p = s.push || {};
  $("#sendBox").dataset.push = "";
  const pushHtml = `<p><b>Instant updates (Gmail push)</b>: ${p.configured ? (p.watch ? `on · renewed ${when(p.watch.renewed_at)}${p.last_push ? ` · last push ${ago(p.last_push)}` : ""}` : "configured, not started") : "not set up (see README: Gmail push)"}</p>${p.configured && !p.watch ? `<div class="alert warn" style="font-size:13px">One-time Google Cloud setup (project of your OAuth client):<ol style="margin:6px 0 0;padding-left:20px"><li>Enable the <b>Cloud Pub/Sub API</b>.</li><li>Create topic <span class="mono">${esc((p.topic || "").split("/").pop())}</span>.</li><li>On the topic, add principal <span class="mono">gmail-api-push@system.gserviceaccount.com</span> with role <b>Pub/Sub Publisher</b>.</li><li>Create a <b>Push</b> subscription on it, acknowledgement deadline <b>300 s</b>, endpoint:<br><input class="txt mono" style="width:100%;margin-top:4px" readonly value="${esc(p.endpoint || "")}" onclick="this.select()"></li><li>Click <b>Start instant updates</b> below.</li></ol></div>` : ""}${p.configured ? `<button class="btn ghost small" id="watchBtn">${p.watch ? "Renew" : "Start"} instant updates</button>` : ""}`;
  const t = s.timers || {};
  $("#sendBox").innerHTML = pushHtml + `<p>Mode: <b>${s.send_mode === "live" ? "Live sending" : "Draft mode (Gmail drafts only)"}</b></p><p class="muted">Reminder after ${t.reminder_after_min} min of silence; marked no response ${t.no_response_after_min} min after the reminder; summary by ${t.summary_deadline_min} min after upload (or earlier once everything is settled). Change these with GLOWLEAF_* settings in .env.</p>${s.uncertain_sends ? `<div class="alert warn">${s.uncertain_sends} email(s) may or may not have been sent (the app stopped mid-send). Check Gmail Sent; they are never re-sent automatically.</div>` : ""}${s.failed_sends ? `<div class="alert err">${s.failed_sends} email(s) failed to send. See the Emails view.</div>` : ""}`;
  const wb = $("#watchBtn");
  if (wb) wb.onclick = async () => { wb.disabled = true; try { await api("/api/gmail/watch", { method: "POST" }); toast("Instant updates on"); await loadStatus(); renderSettings(); } catch (e) { toast(e.message); } wb.disabled = false; };
  const rows = await api("/api/dnc");
  $("#dncTable").innerHTML = `<tr><th>Email</th><th>Name</th><th>Reason</th><th>Source</th><th>Since</th><th></th></tr>` + (rows.length ? rows.map((r) => `<tr><td>${esc(r.email)}</td><td>${esc(r.name || "")}</td><td>${esc(r.reason)}</td><td>${esc(r.source)}</td><td>${when(r.created_at)}</td><td><button class="btn ghost small" onclick="dncRemove('${esc(r.email)}')">Remove</button></td></tr>`).join("") : `<tr><td colspan="6" class="empty">Nobody on the list.</td></tr>`);
}
$("#dncAdd").onclick = async () => {
  const email = $("#dncEmail").value.trim(), reason = $("#dncReason").value.trim() || "added by the manager";
  if (!email) return toast("Enter an email");
  try { await api("/api/dnc", { method: "POST", body: JSON.stringify({ email, name: $("#dncName").value.trim() || null, reason }) }); $("#dncEmail").value = $("#dncName").value = $("#dncReason").value = ""; renderSettings(); } catch (e) { toast(e.message); }
};
window.dncRemove = async (email) => { if (!confirm(`Remove ${email} from the do-not-contact list? They could be emailed in future uploads.`)) return; await api(`/api/dnc/${encodeURIComponent(email)}`, { method: "DELETE" }); renderSettings(); };

{ // back from Google's consent screen
  const q = new URLSearchParams(location.search);
  if (q.get("gmail")) { toast(q.get("gmail") === "connected" ? "Gmail connected. You can send emails now." : `Gmail connection failed: ${q.get("reason") || "unknown"}`); history.replaceState(null, "", "/" + location.hash); }
}
route();
// Hosted (serverless) copy has no background thread: while the dashboard is open it checks Gmail every 20 s
// (Gmail push, when set up, already handles replies the moment they arrive).
let checking = false;
setInterval(async () => {
  if (checking || document.hidden || !state.status || state.status.worker_alive) return;
  checking = true;
  try { const r = await api("/api/run-now", { method: "POST" }); if (r.poll?.processed) refresh(); } catch (e) { /* next round */ }
  checking = false;
}, 20000);
setInterval(() => { if (!document.hidden && !$("#drawer").classList.contains("open")) refresh(); }, 20000);
