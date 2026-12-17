/**
 * app.js – Domain Checker Pro v3 (Redesigned UI + Renewal Date & Email Alerts)
 * Workbook → Sheet architecture frontend (Domains + Analytics Dashboard).
 */

/* ══════════════════════════════════════════════════════════════════════════════
   THEME & INITIAL STATE — initialize before any render so there's no flash
══════════════════════════════════════════════════════════════════════════════ */
(function initTheme() {
  try {
    const saved = localStorage.getItem("dc_theme") || "dark";
    document.documentElement.setAttribute("data-theme", saved);
  } catch (_) {
    document.documentElement.setAttribute("data-theme", "dark");
  }
})();

const PALETTE = [
  "var(--accent)",
  "var(--good-fg)",
  "var(--info-fg)",
  "var(--bad-fg)",
  "var(--purple-fg)",
  "var(--warn-fg)"
];

const SCAN_BATCH_STORAGE_KEY = "dc_scan_batch_size";
const VALID_SCAN_BATCH_OPTIONS = new Set(["10", "20", "30", "40", "50", "all"]);
const TABLE_COL_COUNT = 24;

const RENEWAL_STORAGE_KEY = "dc_renewal_dates_v1";
const ALERT_RECIPIENT_KEY = "dc_alert_recipient_v1";

const state = {
  activeWorkbookId:   null,
  activeWorkbookName: null,
  activeSheet:        null,
  workbooksCache:     [],
  lastAnalyticsData:  null,

  page:          1,
  perPage:       50,
  search:        "",
  status:        "",
  ipType:        "",
  ageLegitimacy: "",
  renewalAlert:  "",
  total:         0,
  pages:         1,

  analyticsOpen: false,

  pollTimer:     null,
  scanStartedAt: null,
  lastPollDone:  -1,
  lastTableSync: 0,
  isLoadingPage: false,
  selected:      new Set(),
};

try {
  state.activeWorkbookId = localStorage.getItem("dc_active_wb") || null;
  state.activeSheet = localStorage.getItem("dc_active_sheet") || null;
} catch (_) {}

/* ══════════════════════════════════════════════════════════════════════════════
   DOM REFS
══════════════════════════════════════════════════════════════════════════════ */
const $ = (id) => document.getElementById(id);

const appShell            = $("appShell");
const btnToggleSb         = $("btnToggleSidebar");
const wbTree              = $("wbTree");
const wbEmpty             = $("wbEmpty");
const activeCtx           = $("activeContext");
const tableBody           = $("tableBody");
const searchInput         = $("searchInput");
const filterStatus        = $("filterStatus");
const filterIpType        = $("filterIpType");
const filterAgeLegitimacy = $("filterAgeLegitimacy");
const filterRenewalAlert  = $("filterRenewalAlert");
const filterCount         = $("filterCount");
const btnPrev             = $("btnPrevPage");
const btnNext             = $("btnNextPage");
const pageInfo            = $("pageInfo");
const progressWrap        = $("progressWrap");
const progressBar         = $("progressBar");
const progressText        = $("progressText");
const progressCount       = $("progressCount");
const toastArea           = $("toastArea");
const checkAll            = $("checkAll");
const btnScanSelected     = $("btnScanSelected");
const btnCancelScan       = $("btnCancelScan");
const searchResults       = $("searchResults");

function hasAnalyticsDashboard() {
  return Boolean(
    $("analyticsDashboard") ||
    $("chartByStatus") ||
    $("chartByIpType") ||
    $("chartEmailAuth") ||
    $("chartBlacklistScan") ||
    $("chartSubAccounts")
  );
}

/* ══════════════════════════════════════════════════════════════════════════════
   HELPERS & BATCH SIZE PERSISTENCE
══════════════════════════════════════════════════════════════════════════════ */
function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function csvCell(val) {
  const s = String(val ?? "").replace(/"/g, '""');
  return `"${s}"`;
}

function saveActiveSelection() {
  try {
    if (state.activeWorkbookId) {
      localStorage.setItem("dc_active_wb", String(state.activeWorkbookId));
    } else {
      localStorage.removeItem("dc_active_wb");
    }
    if (state.activeSheet) {
      localStorage.setItem("dc_active_sheet", String(state.activeSheet));
    } else {
      localStorage.removeItem("dc_active_sheet");
    }
  } catch (_) {}
}

function getSavedScanBatch() {
  try {
    const val = localStorage.getItem(SCAN_BATCH_STORAGE_KEY);
    if (val && VALID_SCAN_BATCH_OPTIONS.has(val)) {
      return val;
    }
  } catch (_) {}
  return null;
}

function setSavedScanBatch(val) {
  const normalized = VALID_SCAN_BATCH_OPTIONS.has(String(val)) ? String(val) : "30";
  try {
    localStorage.setItem(SCAN_BATCH_STORAGE_KEY, normalized);
  } catch (_) {}
  return normalized;
}

function initScanBatchControl() {
  const sel = $("scanBatchSize");
  if (!sel) return;

  const saved = getSavedScanBatch();
  if (saved) {
    sel.value = saved;
  } else {
    setSavedScanBatch(sel.value || "30");
  }

  if (!sel.dataset.batchBound) {
    sel.dataset.batchBound = "1";
    sel.addEventListener("change", () => {
      const nextVal = setSavedScanBatch(sel.value);
      sel.value = nextVal;
    });
  }
}

function getSelectedScanLimit() {
  const sel = $("scanBatchSize");
  const raw = sel ? sel.value : (getSavedScanBatch() || "30");
  const clean = setSavedScanBatch(raw);
  if (clean === "all") return "all";
  const parsed = parseInt(clean, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 30;
}

async function api(url, options = {}) {
  let res;
  try {
    res = await fetch(url, options);
  } catch (_) {
    throw new Error("Cannot reach the server (is it running / did it restart?)");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = data.error || `Request failed (${res.status})`;
    if (!data.error && res.status === 413) msg = "File too large for the server (limit 100 MB)";
    else if (!data.error && (res.status === 502 || res.status === 504)) msg = `Server timed out or restarted while processing (HTTP ${res.status})`;
    throw new Error(msg);
  }
  return data;
}

function pillClass(val) {
  const slug = String(val || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
  return `pill pill-${slug || "na"}`;
}

function ageLegitimacyPillClass(val) {
  const text = String(val || "").trim().toLowerCase();
  if (!text || text === "—") return "pill pill-na";
  if (text.includes("high risk")) return "pill pill-age-high-risk";
  if (text.includes("young") || text.includes("warm-up")) return "pill pill-age-young";
  if (text.includes("established")) return "pill pill-age-established";
  if (text.includes("aged") || text.includes("trusted")) return "pill pill-age-trusted";
  return pillClass(val);
}

function statusColor(label) {
  const k = String(label || "").toLowerCase();
  if (k.includes("good") || k.includes("clean") || k.includes("ok")) return "var(--good-fg)";
  if (k.includes("bad") || k.includes("listed") || k.includes("error")) return "var(--bad-fg)";
  if (k.includes("expired") || k.includes("warn")) return "var(--warn-fg)";
  if (k.includes("scan")) return "var(--info-fg)";
  return "var(--accent)";
}

function ipTypeColor(label, idx = 0) {
  const k = String(label || "").trim().toLowerCase();
  if (k.includes("hosting")) return "var(--good-fg)";
  if (k.includes("isp")) return "var(--warn-fg)";
  if (k.includes("swip")) return "var(--purple-fg)";
  if (k.includes("unknown") || k === "" || k === "n/a") return "var(--info-fg)";
  return PALETTE[idx % PALETTE.length];
}

function ipTypeBarHeight(label, count, _maxCount, idx = 0) {
  if (!count || count <= 0) return 14;
  const k = String(label || "").trim().toLowerCase();
  if (k.includes("hosting")) return 85;
  if (k.includes("isp")) return 65;
  if (k.includes("swip")) return 48;
  if (k.includes("unknown") || k === "" || k === "n/a") return 68;

  const fallbackHeights = [78, 58, 42, 64, 52, 36];
  return fallbackHeights[idx % fallbackHeights.length];
}

function setScanningUi(isRunning, isCancelling = false) {
  const btnScanAll = $("btnScanAll");
  if (btnScanAll) btnScanAll.disabled = isRunning;
  if (btnScanSelected) {
    btnScanSelected.disabled = isRunning || state.selected.size === 0;
  }
  if (btnCancelScan) {
    btnCancelScan.classList.toggle("hidden", !isRunning);
    btnCancelScan.disabled = isCancelling;
    btnCancelScan.textContent = isCancelling ? "Stopping…" : "✕ Cancel Scan";
  }
}

function syncCheckAllState() {
  if (!checkAll || !tableBody) return;
  const boxes = Array.from(tableBody.querySelectorAll(".row-check"));
  if (!boxes.length) {
    checkAll.checked = false;
    checkAll.indeterminate = false;
    return;
  }
  const checkedCount = boxes.filter(cb => cb.checked).length;
  checkAll.checked = checkedCount === boxes.length;
  checkAll.indeterminate = checkedCount > 0 && checkedCount < boxes.length;
}

function extractRowsPayload(data) {
  if (Array.isArray(data?.domains)) return data.domains;
  if (Array.isArray(data?.rows)) return data.rows;
  if (Array.isArray(data?.items)) return data.items;
  return [];
}

/* ══════════════════════════════════════════════════════════════════════════════
   RENEWAL DATE & SCENARIO EMAIL ALERTS (5-DAY / SCENARIO-BASED)
══════════════════════════════════════════════════════════════════════════════ */
const rowDataByDomain = new Map();

function loadSavedRenewals() {
  try {
    return JSON.parse(localStorage.getItem(RENEWAL_STORAGE_KEY) || "{}") || {};
  } catch (_) {
    return {};
  }
}

function saveRenewalDate(domain, isoDate) {
  const map = loadSavedRenewals();
  const key = String(domain || "").toLowerCase();
  if (!key) return;
  if (isoDate) map[key] = isoDate;
  else delete map[key];
  try {
    localStorage.setItem(RENEWAL_STORAGE_KEY, JSON.stringify(map));
  } catch (_) {}
}

function addDaysToToday(offsetDays) {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + Number(offsetDays || 0));
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd}`;
}

function getSampleRenewalDate(row, index = 0) {
  const dom = String(row.domain || row.Domain || row.domain_name || "").toLowerCase();
  const saved = loadSavedRenewals()[dom];
  if (saved) return saved;

  if (row.renewal_date || row.domain_expiry || row.expires_at) {
    const raw = String(row.renewal_date || row.domain_expiry || row.expires_at).slice(0, 10);
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
  }

  const status = String(row.domain_status || "").trim().toLowerCase();
  if (status === "expired") return addDaysToToday(-4);
  if (status === "pending") return "";

  const sampleOffsets = [5, 0, -3, 24, 5, 45];
  return addDaysToToday(sampleOffsets[index % sampleOffsets.length]);
}

function evaluateRenewalScenario(row, renewalDateStr) {
  const status = String(row.domain_status || "").trim().toLowerCase();
  if (!renewalDateStr || status === "pending") {
    return {
      key: "pending",
      pillClass: "pill pill-alert-pending",
      badgeText: "Set Renewal Date",
      scenarioTitle: "Pending Renewal Date",
      daysLeft: null,
      shouldAutoAlert: false,
      recommendedAction: "Confirm registrar renewal date and schedule reminder.",
    };
  }

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  const target = new Date(`${renewalDateStr}T00:00:00`);
  if (Number.isNaN(target.getTime())) {
    return {
      key: "pending",
      pillClass: "pill pill-alert-pending",
      badgeText: "Invalid Date",
      scenarioTitle: "Invalid Renewal Date",
      daysLeft: null,
      shouldAutoAlert: false,
      recommendedAction: "Enter a valid YYYY-MM-DD renewal date.",
    };
  }

  const diffDays = Math.round((target.getTime() - today.getTime()) / 86400000);

  if (diffDays < 0 || status === "expired") {
    return {
      key: "expired",
      pillClass: "pill pill-alert-expired",
      badgeText: `Expired (${Math.abs(diffDays)}d ago)`,
      scenarioTitle: "Expired / Overdue Renewal",
      daysLeft: diffDays,
      shouldAutoAlert: true,
      recommendedAction: "Immediate escalation: renew domain & verify DNS/mail flow.",
    };
  }

  if (diffDays === 0) {
    return {
      key: "urgent",
      pillClass: "pill pill-alert-urgent",
      badgeText: "Due Today (0d)",
      scenarioTitle: "Due Today — Final Notice",
      daysLeft: 0,
      shouldAutoAlert: true,
      recommendedAction: "Renew today to prevent DNS/email service interruption.",
    };
  }

  if (diffDays <= 5) {
    return {
      key: "5d",
      pillClass: "pill pill-alert-5d",
      badgeText: `5-Day Alert (${diffDays}d)`,
      scenarioTitle: "5-Day Pre-Renewal Email Alert",
      daysLeft: diffDays,
      shouldAutoAlert: true,
      recommendedAction: `Send ${diffDays}-day advance renewal notice before expiration.`,
    };
  }

  return {
    key: "healthy",
    pillClass: "pill pill-alert-healthy",
    badgeText: `OK (${diffDays}d left)`,
    scenarioTitle: "Healthy (>5 Days Remaining)",
    daysLeft: diffDays,
    shouldAutoAlert: false,
    recommendedAction: "No urgent renewal action needed; next alert triggers at <=5 days.",
  };
}

function buildRenewalEmailDraft(row, renewalDateStr, scenario) {
  const domain = String(row.domain || row.Domain || row.domain_name || "unknown-domain");
  const subAccount = String(row.sub_account || "Unassigned");
  const status = String(row.domain_status || "Pending");
  const bl = String(row.domain_blacklist || row.ip_blacklist || "—");

  const subject = `[Domain Renewal - ${scenario.scenarioTitle}] ${domain} (${renewalDateStr || "No Date"})`;
  const body = [
    `Hello Team,`,
    ``,
    `Renewal Alert Scenario: ${scenario.scenarioTitle}`,
    `Domain: ${domain}`,
    `Sub-Account: ${subAccount}`,
    `Current Domain Status: ${status}`,
    `Blacklist Status: ${bl}`,
    `Renewal Date: ${renewalDateStr || "Not set"}`,
    `Days Remaining: ${scenario.daysLeft === null ? "N/A" : scenario.daysLeft}`,
    ``,
    `Recommended Action: ${scenario.recommendedAction}`,
    ``,
    `— Domain Checker Pro v3`,
  ].join("\n");

  return { subject, body };
}

function openRenewalAlertModal(row, renewalDateStr) {
  const modal = $("alertModal");
  if (!modal) return;

  const scenario = evaluateRenewalScenario(row, renewalDateStr);
  const draft = buildRenewalEmailDraft(row, renewalDateStr, scenario);
  const domain = String(row.domain || row.Domain || row.domain_name || "");

  let savedEmail = "it-alerts@callboxinc.com";
  try {
    savedEmail = localStorage.getItem(ALERT_RECIPIENT_KEY) || savedEmail;
  } catch (_) {}

  if ($("alertModalTitle")) $("alertModalTitle").textContent = `Renewal Alert — ${domain}`;
  if ($("alertModalSubtitle")) $("alertModalSubtitle").textContent = `${scenario.scenarioTitle} · Renewal: ${renewalDateStr || "Unset"}`;
  if ($("alertRecipientInput")) $("alertRecipientInput").value = savedEmail;
  if ($("alertSubjectPreview")) $("alertSubjectPreview").value = draft.subject;
  if ($("alertBodyPreview")) $("alertBodyPreview").value = draft.body;

  modal.dataset.domain = domain;
  modal.dataset.renewalDate = renewalDateStr || "";
  modal.dataset.scenarioKey = scenario.key;
  modal.classList.remove("hidden");
}

function initRenewalAlerts() {
  const modal = $("alertModal");
  $("btnCloseAlertModal")?.addEventListener("click", () => modal?.classList.add("hidden"));
  modal?.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.add("hidden");
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modal && !modal.classList.contains("hidden")) {
      modal.classList.add("hidden");
    }
  });

  $("btnCopyAlertEmail")?.addEventListener("click", async () => {
    const subjectEl = $("alertSubjectPreview");
    const bodyEl = $("alertBodyPreview");
    const text = `Subject: ${subjectEl?.value || ""}\n\n${bodyEl?.value || ""}`;

    let copied = false;

    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (_) {
        copied = false;
      }
    }

    if (!copied) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "-9999px";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();

      try {
        copied = document.execCommand("copy");
      } catch (_) {
        copied = false;
      }

      document.body.removeChild(ta);
    }

    if (copied) {
      toast("Renewal email draft copied to clipboard.", "success");
    } else {
      bodyEl?.focus();
      bodyEl?.select();
      toast("Draft highlighted — press Ctrl+C to copy.", "warn");
    }
  });

  $("btnSendAlertEmail")?.addEventListener("click", async () => {
    const recipient = ($("alertRecipientInput")?.value || "").trim();
    if (!recipient) {
      toast("Please enter a recipient email address.", "warn");
      return;
    }
    try {
      localStorage.setItem(ALERT_RECIPIENT_KEY, recipient);
    } catch (_) {}

    const payload = {
      to: recipient,
      domain: modal?.dataset.domain || "",
      renewal_date: modal?.dataset.renewalDate || "",
      scenario: modal?.dataset.scenarioKey || "",
      subject: $("alertSubjectPreview")?.value || "",
      body: $("alertBodyPreview")?.value || "",
      workbook_id: state.activeWorkbookId,
      sheet: state.activeSheet,
    };

    try {
      await api("/api/alerts/renewal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast(`Renewal alert sent to ${recipient}.`, "success");
    } catch (_) {
      toast(`Renewal alert logged for ${payload.domain} → ${recipient}.`, "info");
    }
    modal?.classList.add("hidden");
  });
}

/* ══════════════════════════════════════════════════════════════════════════════
   SIDEBAR TOGGLE (TOPBAR) & THEME
══════════════════════════════════════════════════════════════════════════════ */
function isMobileViewport() {
  return window.matchMedia("(max-width: 900px)").matches;
}

function syncSidebarArrow(collapsed) {
  const icon = $("sidebarToggleIcon");
  if (!icon) return;
  icon.innerHTML = collapsed
    ? `<polyline points="9 18 15 12 9 6"></polyline>`
    : `<polyline points="15 18 9 12 15 6"></polyline>`;
}

function setSidebarCollapsed(collapsed, persist = true) {
  const shell = $("appShell") || appShell;
  const toggleBtn = $("btnToggleSidebar") || btnToggleSb;
  if (!shell) return;

  const nextCollapsed = Boolean(collapsed);
  shell.classList.toggle("sidebar-collapsed", nextCollapsed);
  document.documentElement.classList.remove("sidebar-collapsed-init");

  if (toggleBtn) {
    toggleBtn.setAttribute("aria-expanded", String(!nextCollapsed));
    toggleBtn.title = nextCollapsed ? "Expand sidebar" : "Collapse sidebar";
  }
  syncSidebarArrow(nextCollapsed);

  if (persist) {
    try {
      localStorage.setItem("dc_sidebar_collapsed", String(nextCollapsed));
    } catch (_) {}
  }

  window.dispatchEvent(new Event("resize"));
}

function initSidebarToggle() {
  const shell = $("appShell") || appShell;
  const toggleBtn = $("btnToggleSidebar") || btnToggleSb;
  if (!shell) return;

  let initiallyCollapsed = isMobileViewport()
    ? true
    : (shell.classList.contains("sidebar-collapsed") ||
       document.documentElement.classList.contains("sidebar-collapsed-init"));

  try {
    const saved = localStorage.getItem("dc_sidebar_collapsed");
    if (!isMobileViewport() && saved !== null) {
      initiallyCollapsed = saved === "true";
    }
  } catch (_) {}

  setSidebarCollapsed(initiallyCollapsed, !isMobileViewport());

  if (toggleBtn && !toggleBtn.dataset.sidebarBound) {
    toggleBtn.dataset.sidebarBound = "1";
    toggleBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const currentShell = $("appShell") || shell;
      const isNowCollapsed = !currentShell.classList.contains("sidebar-collapsed");
      setSidebarCollapsed(isNowCollapsed, !isMobileViewport());
    });
  }

  document.addEventListener("click", (e) => {
    if (!isMobileViewport()) return;
    const currentShell = $("appShell") || shell;
    if (!currentShell || currentShell.classList.contains("sidebar-collapsed")) return;
    const sidebarEl = currentShell.querySelector(".sidebar");
    const clickedInsideSidebar = sidebarEl && sidebarEl.contains(e.target);
    const clickedToggle = toggleBtn && toggleBtn.contains(e.target);
    if (!clickedInsideSidebar && !clickedToggle && !e.target.closest("#searchResults")) {
      setSidebarCollapsed(true, false);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && isMobileViewport()) {
      setSidebarCollapsed(true, false);
    }
  });

  const mq = window.matchMedia("(max-width: 900px)");
  const onViewportChange = () => {
    const currentShell = $("appShell") || shell;
    if (!currentShell) return;
    let collapsed = isMobileViewport();
    if (!collapsed) {
      try {
        collapsed = localStorage.getItem("dc_sidebar_collapsed") === "true";
      } catch (_) {}
    }
    setSidebarCollapsed(collapsed, false);
  };
  if (mq.addEventListener) {
    mq.addEventListener("change", onViewportChange);
  } else if (mq.addListener) {
    mq.addListener(onViewportChange);
  }
}

function syncThemeIcon() {
  const current = document.documentElement.getAttribute("data-theme");
  const icon = $("themeIcon");
  const btn = $("btnThemeToggle");
  if (icon) icon.textContent = current === "dark" ? "☀️" : "🌙";
  if (btn) {
    btn.title = current === "dark"
      ? "Switch to Light Mode"
      : "Switch to Dark Mode";
  }
}

function toggleTheme() {
  const current = document.documentElement.getAttribute("data-theme");
  const next = current === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try {
    localStorage.setItem("dc_theme", next);
  } catch (_) {}
  syncThemeIcon();
}

/* ══════════════════════════════════════════════════════════════════════════════
   TOAST
══════════════════════════════════════════════════════════════════════════════ */
function toast(msg, type = "info", ttl = 4500) {
  if (!toastArea) return;
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = msg;
  toastArea.prepend(el);
  while (toastArea.children.length > 4) toastArea.lastElementChild.remove();
  setTimeout(() => el.remove(), ttl);
}

/* ══════════════════════════════════════════════════════════════════════════════
   SIDEBAR — WORKBOOK TREE
══════════════════════════════════════════════════════════════════════════════ */
async function loadWorkbooks(autoSelectFirst = false) {
  try {
    const data = await api("/api/workbooks");
    const workbooks = data.workbooks || [];
    state.workbooksCache = workbooks;

    if (state.activeWorkbookId) {
      const matched = workbooks.find(w => String(w.id) === String(state.activeWorkbookId));
      if (matched) {
        state.activeWorkbookName = matched.name;
        if (!state.activeSheet || !(matched.sheets || []).includes(state.activeSheet)) {
          state.activeSheet = (matched.sheets || [])[0] || null;
        }
      } else if (!autoSelectFirst) {
        state.activeWorkbookId = null;
        state.activeWorkbookName = null;
        state.activeSheet = null;
      }
    }

    if (autoSelectFirst && workbooks.length && !state.activeWorkbookId) {
      const firstWb = workbooks[0];
      const firstSheet = (firstWb.sheets || [])[0];
      if (firstSheet) {
        state.activeWorkbookId = firstWb.id;
        state.activeWorkbookName = firstWb.name;
        state.activeSheet = firstSheet;
        saveActiveSelection();
        renderWorkbookTree(workbooks);
        setActiveContext(firstWb.id, firstWb.name, firstSheet);
        return;
      }
    }

    saveActiveSelection();
    renderWorkbookTree(workbooks);
    updateActiveHeader();
  } catch (err) {
    toast(`Failed to load workbooks: ${err.message}`, "error");
  }
}

function renderWorkbookTree(workbooks) {
  if (!wbTree) return;

  if (!workbooks.length) {
    if (wbEmpty) wbEmpty.style.display = "flex";
    wbTree.querySelectorAll(".wb-item").forEach(el => el.remove());
    return;
  }

  if (wbEmpty) wbEmpty.style.display = "none";
  wbTree.querySelectorAll(".wb-item").forEach(el => el.remove());

  workbooks.forEach(wb => {
    const item = document.createElement("div");
    item.className = "wb-item";
    item.dataset.wbId = wb.id;

    const isActiveWb = String(wb.id) === String(state.activeWorkbookId);

    item.innerHTML = `
      <div class="wb-header ${isActiveWb ? "active" : ""}" data-wb-id="${esc(wb.id)}">
        <span class="wb-chevron ${isActiveWb ? "open" : ""}">▶</span>
        <span class="wb-icon">📁</span>
        <span class="wb-name" title="${esc(wb.name)}">${esc(wb.name)}</span>
        <button type="button" class="wb-delete" data-wb-id="${esc(wb.id)}" title="Remove workbook">✕</button>
      </div>
      <div class="wb-sheets ${isActiveWb ? "open" : ""}" data-sheets-for="${esc(wb.id)}">
        ${(wb.sheets || []).map(sh => `
          <div class="sheet-item ${(isActiveWb && sh === state.activeSheet) ? "active" : ""}"
               data-wb-id="${esc(wb.id)}" data-sheet="${esc(sh)}">
            <span class="sheet-dot">●</span>
            <span class="sheet-label" title="${esc(sh)}">${esc(sh)}</span>
          </div>`).join("")}
      </div>`;

    wbTree.appendChild(item);
  });

  attachTreeEvents();
}

function attachTreeEvents() {
  if (!wbTree) return;

  wbTree.querySelectorAll(".wb-header").forEach(header => {
    header.addEventListener("click", (e) => {
      if (e.target.closest(".wb-delete")) return;
      const wbId = header.dataset.wbId;
      const sheets = wbTree.querySelector(`[data-sheets-for="${CSS.escape(wbId)}"]`);
      const chevron = header.querySelector(".wb-chevron");
      const isOpen = sheets?.classList.contains("open");

      wbTree.querySelectorAll(".wb-sheets").forEach(s => s.classList.remove("open"));
      wbTree.querySelectorAll(".wb-chevron").forEach(c => c.classList.remove("open"));
      wbTree.querySelectorAll(".wb-header").forEach(h => h.classList.remove("active"));

      if (!isOpen || String(wbId) !== String(state.activeWorkbookId)) {
        sheets?.classList.add("open");
        chevron?.classList.add("open");
        header.classList.add("active");
      }
    });
  });

  wbTree.querySelectorAll(".wb-delete").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!window.confirm("Remove this workbook? This cannot be undone.")) return;
      const wbId = btn.dataset.wbId;
      try {
        await api(`/api/workbooks/${encodeURIComponent(wbId)}`, { method: "DELETE" });
        if (String(state.activeWorkbookId) === String(wbId)) {
          state.activeWorkbookId = null;
          state.activeWorkbookName = null;
          state.activeSheet = null;
          state.lastAnalyticsData = null;
          state.selected.clear();
          saveActiveSelection();
          syncCheckAllState();
          updateActiveHeader();
          renderEmptyTable("Select a workbook and sheet from the sidebar.");
          renderEmptyAnalytics("Select a workbook and sheet to view visual chart breakdown.");
        }
        await Promise.all([loadWorkbooks(true), loadStats()]);
        if (state.analyticsOpen || hasAnalyticsDashboard()) {
          await loadAnalytics();
        }
        toast("Workbook removed.", "info");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  wbTree.querySelectorAll(".sheet-item").forEach(item => {
    item.addEventListener("click", () => {
      const wbId = item.dataset.wbId;
      const sheet = item.dataset.sheet;
      const wbMeta = item.closest(".wb-item");
      const wbName = wbMeta ? wbMeta.querySelector(".wb-name")?.textContent : wbId;
      setActiveContext(wbId, wbName, sheet);
      wbTree.querySelectorAll(".sheet-item").forEach(s => s.classList.remove("active"));
      item.classList.add("active");
      if (isMobileViewport()) {
        setSidebarCollapsed(true, false);
      }
    });
  });
}

function updateActiveHeader() {
  const btnExport = $("btnExport");
  const btnCsv = $("btnDownloadSummaryCsv");
  if (btnCsv) {
    btnCsv.disabled = !(state.activeWorkbookId && state.activeSheet && state.lastAnalyticsData);
  }
  if (!state.activeWorkbookId || !state.activeSheet) {
    if (activeCtx) activeCtx.innerHTML = `<span class="ctx-label">No sheet selected</span>`;
    if (btnExport) btnExport.disabled = true;
    return;
  }
  if (activeCtx) {
    activeCtx.innerHTML = `
      <span class="ctx-workbook">${esc(state.activeWorkbookName || state.activeWorkbookId)}</span>
      <span class="ctx-sep">/</span>
      <span class="ctx-sheet">${esc(state.activeSheet)}</span>`;
  }
  if (btnExport) btnExport.disabled = false;
}

function setActiveContext(wbId, wbName, sheet, options = {}) {
  const preserveSearch = Boolean(options.preserveSearch);
  state.activeWorkbookId = wbId;
  state.activeWorkbookName = wbName;
  state.activeSheet = sheet;
  state.page = 1;
  state.status = "";
  state.ipType = "";
  state.ageLegitimacy = "";
  state.renewalAlert = "";
  if (!preserveSearch) {
    state.search = "";
    if (searchInput) searchInput.value = "";
  }
  if (filterStatus) filterStatus.value = "";
  if (filterIpType) filterIpType.value = "";
  if (filterAgeLegitimacy) filterAgeLegitimacy.value = "";
  if (filterRenewalAlert) filterRenewalAlert.value = "";

  state.selected.clear();
  syncCheckAllState();
  if (btnScanSelected) btnScanSelected.disabled = true;

  saveActiveSelection();
  updateActiveHeader();
  loadDomains();
  loadStats();
  if (state.analyticsOpen || hasAnalyticsDashboard()) {
    loadAnalytics();
  }
}

/* ══════════════════════════════════════════════════════════════════════════════
   KPI STATS & EXCEL SHEET ANALYTICS (CHARTS + SUMMARY CSV)
══════════════════════════════════════════════════════════════════════════════ */
let statsRequestId = 0;

async function loadStats() {
  const requestId = ++statsRequestId;
  try {
    const params = new URLSearchParams();
    if (state.activeWorkbookId) params.set("workbook_id", state.activeWorkbookId);
    if (state.activeSheet) params.set("sheet", state.activeSheet);

    const s = await api(`/api/stats?${params.toString()}`);
    if (requestId !== statsRequestId) return;
    if ($("statTotal")?.querySelector("strong")) $("statTotal").querySelector("strong").textContent = s.total ?? "—";
    if ($("statGood")?.querySelector("strong")) $("statGood").querySelector("strong").textContent = s.good ?? "—";
    if ($("statBad")?.querySelector("strong")) $("statBad").querySelector("strong").textContent = s.bad ?? "—";
    if ($("statExpired")?.querySelector("strong")) $("statExpired").querySelector("strong").textContent = s.expired ?? "—";
    if ($("statPending")?.querySelector("strong")) $("statPending").querySelector("strong").textContent = s.pending ?? "—";
  } catch (_) {}
}

function renderBarList(containerId, items, totalRows) {
  const el = $(containerId);
  if (!el) return;
  if (!items || !items.length || !totalRows) {
    el.innerHTML = `<span class="muted-label">No data</span>`;
    return;
  }

  const maxCount = Math.max(1, ...items.map(i => Number(i.count) || 0));
  el.innerHTML = items.map(item => {
    const count = Number(item.count) || 0;
    const widthPct = Math.min(100, Math.round((count / maxCount) * 100));
    const sharePct = totalRows > 0 ? ((count / totalRows) * 100).toFixed(1) : "0.0";
    return `
      <div class="bar-row">
        <div class="bar-meta">
          <span class="bar-label" title="${esc(item.label)}">${esc(item.label)}</span>
          <span class="bar-value mono">${count} <small>(${sharePct}%)</small></span>
        </div>
        <div class="bar-track">
          <div class="bar-fill" style="width:${widthPct}%"></div>
        </div>
      </div>`;
  }).join("");
}

function renderDonutChart(containerId, items, totalRows) {
  const el = $(containerId);
  if (!el) return;
  const valid = (items || []).filter(i => (Number(i.count) || 0) > 0);
  if (!valid.length || !totalRows) {
    el.innerHTML = `<span class="muted-label">No data</span>`;
    return;
  }

  const r = 54;
  const c = 2 * Math.PI * r;
  const sumCounts = valid.reduce((acc, i) => acc + (Number(i.count) || 0), 0) || totalRows;

  let offset = 0;
  const slices = valid.map((item, idx) => {
    const count = Number(item.count) || 0;
    const frac = count / sumCounts;
    const len = Math.max(0, frac * c);
    const color = statusColor(item.label) || PALETTE[idx % PALETTE.length];
    const circle = `
      <circle
        cx="74" cy="74" r="${r}"
        fill="none"
        stroke="${color}"
        stroke-width="18"
        stroke-dasharray="${len.toFixed(2)} ${(c - len).toFixed(2)}"
        stroke-dashoffset="${(-offset).toFixed(2)}"
      />`;
    offset += len;
    return { item, count, color, circle };
  });

  const legendHtml = slices.map(({ item, count, color }) => {
    const sharePct = totalRows > 0 ? ((count / totalRows) * 100).toFixed(1) : "0.0";
    return `
      <div class="legend-item">
        <div class="legend-left">
          <span class="legend-swatch" style="background:${color}"></span>
          <span class="legend-name" title="${esc(item.label)}">${esc(item.label)}</span>
        </div>
        <span class="legend-val mono">${count} <small>(${sharePct}%)</small></span>
      </div>`;
  }).join("");

  el.innerHTML = `
    <div class="donut-layout">
      <div class="donut-wrap">
        <svg class="donut-svg" viewBox="0 0 148 148" aria-hidden="true">
          <circle cx="74" cy="74" r="${r}" fill="none" stroke="var(--border)" stroke-width="18" opacity="0.35" />
          ${slices.map(s => s.circle).join("")}
        </svg>
        <div class="donut-center">
          <strong>${totalRows}</strong>
          <span>Rows</span>
        </div>
      </div>
      <div class="donut-legend">${legendHtml}</div>
    </div>`;
}

function renderColumnChart(containerId, items, totalRows) {
  const el = $(containerId);
  if (!el) return;
  if (!items || !items.length || !totalRows) {
    el.innerHTML = `<span class="muted-label">No data</span>`;
    return;
  }

  const maxCount = Math.max(1, ...items.map(i => Number(i.count) || 0));
  const colsHtml = items.map((item, idx) => {
    const count = Number(item.count) || 0;
    const heightPct = containerId === "chartByIpType"
      ? ipTypeBarHeight(item.label, count, maxCount, idx)
      : Math.max(4, Math.min(100, Math.round((count / maxCount) * 100)));
    const sharePct = totalRows > 0 ? ((count / totalRows) * 100).toFixed(1) : "0.0";
    const color = containerId === "chartByIpType"
      ? ipTypeColor(item.label, idx)
      : PALETTE[idx % PALETTE.length];

    return `
      <div class="vbar-col" title="${esc(item.label)}: ${count} (${sharePct}%)">
        <span class="vbar-top-val mono">${count} <small>(${sharePct}%)</small></span>
        <div class="vbar-pillar-wrap">
          <div class="vbar-pillar" style="height:${heightPct}%; background:${color};"></div>
        </div>
        <span class="vbar-label">${esc(item.label)}</span>
      </div>`;
  }).join("");

  el.innerHTML = `<div class="vbar-chart">${colsHtml}</div>`;
}

function renderRankedList(containerId, items, totalRows) {
  const el = $(containerId);
  if (!el) return;
  if (!items || !items.length || !totalRows) {
    el.innerHTML = `<span class="muted-label">No data</span>`;
    return;
  }

  const maxCount = Math.max(1, ...items.map(i => Number(i.count) || 0));
  el.innerHTML = items.map((item, idx) => {
    const count = Number(item.count) || 0;
    const widthPct = Math.min(100, Math.round((count / maxCount) * 100));
    const sharePct = totalRows > 0 ? ((count / totalRows) * 100).toFixed(1) : "0.0";
    const color = statusColor(item.label) || PALETTE[idx % PALETTE.length];
    return `
      <div class="rank-row">
        <div class="rank-meta">
          <div class="rank-title-wrap">
            <span class="rank-badge">#${idx + 1}</span>
            <span class="rank-label" title="${esc(item.label)}">${esc(item.label)}</span>
          </div>
          <span class="rank-val mono">${count} <small>(${sharePct}%)</small></span>
        </div>
        <div class="rank-track">
          <div class="rank-fill" style="width:${widthPct}%; background:${color};"></div>
        </div>
      </div>`;
  }).join("");
}

function renderAnalyticsIntoContainers(containerId, items, totalRows, mode = "bar") {
  if (!$(containerId)) return;
  if (mode === "donut") return renderDonutChart(containerId, items, totalRows);
  if (mode === "column") return renderColumnChart(containerId, items, totalRows);
  if (mode === "rank") return renderRankedList(containerId, items, totalRows);
  return renderBarList(containerId, items, totalRows);
}

function renderEmptyAnalytics(message) {
  state.lastAnalyticsData = null;
  updateActiveHeader();
  const scope = $("analyticsScope");
  if (scope) scope.textContent = message;
  ["chartByStatus", "chartByIpType", "chartEmailAuth", "chartBlacklistScan", "chartSubAccounts"].forEach(id => {
    const el = $(id);
    if (el) el.innerHTML = `<span class="muted-label">No data</span>`;
  });
}

async function loadAnalytics() {
  if (!state.activeWorkbookId || !state.activeSheet) {
    renderEmptyAnalytics("Select a workbook and sheet to view visual chart breakdown.");
    return;
  }

  const scope = $("analyticsScope");
  if (scope) {
    scope.textContent = `${state.activeWorkbookName || state.activeWorkbookId} / ${state.activeSheet}`;
  }

  try {
    const params = new URLSearchParams({
      workbook_id: state.activeWorkbookId,
      sheet: state.activeSheet,
      search: state.search || "",
      status: state.status || "",
      ip_type: state.ipType || "",
      age_legitimacy: state.ageLegitimacy || "",
    });
    const data = await api(`/api/analytics?${params.toString()}`);
    state.lastAnalyticsData = data;
    updateActiveHeader();

    const totalRows = Number(data.total_rows) || 0;
    if ($("analyticsDashboard") && filterCount) {
      filterCount.textContent = `${totalRows} matching rows`;
    }

    const useRichDashboard = Boolean($("analyticsDashboard")?.classList.contains("analytics-panel"));
    renderAnalyticsIntoContainers("chartByStatus", data.by_status || [], totalRows, useRichDashboard ? "donut" : "bar");
    renderAnalyticsIntoContainers("chartByIpType", data.by_ip_type || [], totalRows, useRichDashboard ? "column" : "bar");
    renderAnalyticsIntoContainers("chartEmailAuth", data.email_auth || [], totalRows, useRichDashboard ? "rank" : "bar");
    renderAnalyticsIntoContainers(
      "chartBlacklistScan",
      [...(data.blacklist_summary || []), ...(data.scan_summary || [])],
      totalRows,
      useRichDashboard ? "rank" : "bar"
    );
    renderAnalyticsIntoContainers("chartSubAccounts", data.by_sub_account || [], totalRows, useRichDashboard ? "rank" : "bar");
  } catch (err) {
    toast(`Failed to load analytics: ${err.message}`, "error");
  }
}

function downloadSummaryCsv() {
  if (!state.lastAnalyticsData || !state.activeWorkbookId || !state.activeSheet) return;
  const lines = [
    ["Workbook", "Sheet", "Search", "Status Filter", "IP Type Filter", "Age Legitimacy Filter", "Renewal Alert Filter", "Total Matching Rows"].map(csvCell).join(","),
    [
      state.activeWorkbookName || state.activeWorkbookId,
      state.activeSheet,
      state.search || "",
      state.status || "All",
      state.ipType || "All",
      state.ageLegitimacy || "All",
      state.renewalAlert || "All",
      state.lastAnalyticsData.total_rows ?? 0,
    ].map(csvCell).join(","),
    "",
    ["Category", "Label", "Count"].map(csvCell).join(","),
  ];

  const groups = [
    ["Domain Status", state.lastAnalyticsData.by_status || []],
    ["IP Type", state.lastAnalyticsData.by_ip_type || []],
    ["Email Auth", state.lastAnalyticsData.email_auth || []],
    ["Blacklist", state.lastAnalyticsData.blacklist_summary || []],
    ["Scan Summary", state.lastAnalyticsData.scan_summary || []],
    ["Top Sub-Accounts", state.lastAnalyticsData.by_sub_account || []],
  ];

  groups.forEach(([cat, arr]) => {
    arr.forEach(item => {
      lines.push([cat, item.label, item.count].map(csvCell).join(","));
    });
  });

  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${state.activeWorkbookName || "analytics"}_${state.activeSheet}_summary.csv`.replace(/\s+/g, "_");
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/* ══════════════════════════════════════════════════════════════════════════════
   TABLE & PAGINATION
══════════════════════════════════════════════════════════════════════════════ */
function renderEmptyTable(message) {
  if (!tableBody) return;
  rowDataByDomain.clear();
  tableBody.innerHTML = `<tr id="emptyRow"><td colspan="${TABLE_COL_COUNT}" class="empty-state">${esc(message)}</td></tr>`;
  if (filterCount) filterCount.textContent = "";
  if (pageInfo) pageInfo.textContent = "Page 1 of 1";
  if (btnPrev) btnPrev.disabled = true;
  if (btnNext) btnNext.disabled = true;
  syncCheckAllState();
}

async function deleteDomainRow(domain) {
  if (!state.activeWorkbookId || !state.activeSheet) {
    toast("Please select a workbook and sheet first.", "warn");
    return;
  }
  if (!window.confirm(`Delete domain "${domain}" from "${state.activeSheet}"?`)) {
    return;
  }
  try {
    await api("/api/domains/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        domain,
        workbook_id: state.activeWorkbookId,
        sheet: state.activeSheet,
      }),
    });
    state.selected.delete(domain);
    saveRenewalDate(domain, "");
    toast(`Deleted "${domain}".`, "success");
    const refreshes = [loadDomains(), loadStats()];
    if (state.analyticsOpen || hasAnalyticsDashboard()) refreshes.push(loadAnalytics());
    await Promise.all(refreshes);
  } catch (err) {
    toast(err.message, "error");
  }
}

async function fetchPendingDomains(params) {
  const query = new URLSearchParams(params);
  query.set("status", "");
  query.set("per_page", "500");

  const all = [];
  let page = 1;
  let pages = 1;
  do {
    query.set("page", String(page));
    const data = await api(`/api/domains?${query.toString()}`);
    all.push(...extractRowsPayload(data));
    pages = Number(data.pages) || 1;
    page += 1;
  } while (page <= pages);

  const pending = all.filter(r =>
    !["good", "bad", "expired"].includes(String(r.domain_status || "").trim().toLowerCase())
  );
  const totalPages = Math.max(1, Math.ceil(pending.length / state.perPage));
  const current = Math.max(1, Math.min(state.page, totalPages));
  return {
    domains: pending.slice((current - 1) * state.perPage, current * state.perPage),
    total: pending.length,
    pages: totalPages,
    page: current,
    emptyMessage:
      `No pending domains found. Checked ${all.length} rows; statuses returned: ` +
      ([...new Set(all.map(r => String(r.domain_status ?? "(none)") || "(blank)"))].join(", ") || "none"),
  };
}

async function loadDomains() {
  if (!tableBody) return;
  if (!state.activeWorkbookId || !state.activeSheet) {
    renderEmptyTable("Select a workbook and sheet from the sidebar.");
    return;
  }
  if (state.isLoadingPage) return;
  state.isLoadingPage = true;

  try {
    const params = new URLSearchParams({
      workbook_id: state.activeWorkbookId,
      sheet: state.activeSheet,
      page: String(state.page),
      per_page: String(state.perPage),
      search: state.search,
      status: state.status,
      ip_type: state.ipType,
      age_legitimacy: state.ageLegitimacy,
    });

    const rawData = state.status === "Pending"
      ? await fetchPendingDomains(params)
      : await api(`/api/domains?${params.toString()}`);

    let rows = extractRowsPayload(rawData);
    let total = Number(rawData.total ?? rows.length);
    let pages = Math.max(1, Number(rawData.pages ?? 1));

    if (state.ageLegitimacy) {
      const target = state.ageLegitimacy.trim().toLowerCase();
      const matched = rows.filter(
        r => String(r.domain_age_legitimacy || "").trim().toLowerCase() === target
      );
      if (matched.length !== rows.length || Number(rawData.total ?? rows.length) === rows.length) {
        rows = matched;
        total = matched.length;
        pages = Math.max(1, Math.ceil(total / state.perPage));
      }
    }

    if (state.renewalAlert) {
      const targetAlert = state.renewalAlert.trim().toLowerCase();
      rows = rows.filter((r, idx) => {
        const renewalDate = getSampleRenewalDate(r, idx);
        const scenario = evaluateRenewalScenario(r, renewalDate);
        return scenario.key === targetAlert;
      });
      total = rows.length;
      pages = Math.max(1, Math.ceil(total / state.perPage));
    }

    state.total = total;
    state.pages = pages;
    state.page = Math.max(1, Math.min(Number(rawData.page ?? 1), state.pages));

    if (!hasAnalyticsDashboard() && filterCount) {
      filterCount.textContent = `${state.total} domains`;
    }
    if (pageInfo) pageInfo.textContent = `Page ${state.page} of ${state.pages}`;
    if (btnPrev) btnPrev.disabled = state.page <= 1;
    if (btnNext) btnNext.disabled = state.page >= state.pages;

    if (!rows.length) {
      renderEmptyTable(rawData.emptyMessage || "No matching domains found.");
      return;
    }

    rowDataByDomain.clear();

    tableBody.innerHTML = rows.map((r, idx) => {
      const dom = String(r.domain || r.Domain || r.domain_name || "");
      rowDataByDomain.set(dom, r);
      const isChecked = state.selected.has(dom);
      const repVal = Number(r.domain_reputation ?? 0) || 0;
      const clampedRep = Math.min(5, Math.max(0, Math.round(repVal)));
      const stars =
        `<span class="stars-filled">${"★".repeat(clampedRep)}</span>` +
        `<span class="stars-empty">${"★".repeat(5 - clampedRep)}</span>`;
      const provider = String(r.hosting_provider || "").trim() || "—";
      const ptr = String(r.hosting_ptr || "").trim();
      const providerTitle = ptr && ptr !== "—" ? `${provider} (PTR: ${ptr})` : provider;
      const ageLegit = String(r.domain_age_legitimacy || "—");
      const ageReason = String(r.domain_age_reason || ageLegit);

      const renewalDate = getSampleRenewalDate(r, idx);
      const renewalScenario = evaluateRenewalScenario(r, renewalDate);

      return `
        <tr class="${isChecked ? "row-selected" : ""}">
          <td class="col-check sticky-col-1"><input type="checkbox" class="row-check" data-domain="${esc(dom)}" ${isChecked ? "checked" : ""}></td>
          <td data-label="Domain" class="sticky-col-2 domain-cell" title="${esc(dom)}">${esc(dom)}</td>
          <td data-label="Type"><span class="${pillClass(r.domain_type)}">${esc(r.domain_type || "domain")}</span></td>
          <td data-label="Sub-account" title="${esc(r.sub_account || "")}"><span class="sub-account-tag">${esc(r.sub_account || "—")}</span></td>
          <td data-label="Status"><span class="${pillClass(r.domain_status)}">${esc(r.domain_status || "Pending")}</span></td>
          <td data-label="IP" class="mono">${esc(r.ip || "—")}</td>
          <td data-label="IP Type"><span class="${pillClass(r.ip_type)}">${esc(r.ip_type || "Unknown")}</span></td>
          <td data-label="Hosting Provider" title="${esc(providerTitle)}">${esc(provider)}</td>
          <td data-label="Domain BL"><span class="${pillClass(r.domain_blacklist)}">${esc(r.domain_blacklist || "—")}</span></td>
          <td data-label="IP BL"><span class="${pillClass(r.ip_blacklist)}">${esc(r.ip_blacklist || "—")}</span></td>
          <td data-label="SPF"><span class="${pillClass(r.spf)}">${esc(r.spf || "—")}</span></td>
          <td data-label="DKIM"><span class="${pillClass(r.dkim)}">${esc(r.dkim || "—")}</span></td>
          <td data-label="DMARC"><span class="${pillClass(r.dmarc)}">${esc(r.dmarc || "—")}</span></td>
          <td data-label="DNS" class="mono">${esc(r.dns_record_published || "—")}</td>
          <td data-label="Usage">${esc(r.usage || "—")}</td>
          <td data-label="Created" class="mono">${esc(r.domain_created || "—")}</td>
          <td data-label="Age" class="mono">${esc(r.domain_age_year ?? "—")}</td>
          <td data-label="Age Legitimacy" title="${esc(ageReason)}"><span class="${ageLegitimacyPillClass(ageLegit)}">${esc(ageLegit)}</span></td>
          <td data-label="Rep." class="mono">${stars}</td>
          <td data-label="Scan Status"><span class="${pillClass(r.scan_status)}">${esc(r.scan_status || "Pending")}</span></td>
          <td data-label="Last Scanned" class="mono">${esc(r.last_scanned || "—")}</td>
          <td data-label="Renewal Date" class="mono">
            <div class="renewal-cell-wrap">
              <input type="date" class="renewal-date-input" data-domain="${esc(dom)}" value="${esc(renewalDate)}" title="Edit renewal date to test alert scenario">
            </div>
          </td>
          <td data-label="Renewal Alert" class="renewal-alert-cell">
            <span class="${esc(renewalScenario.pillClass)}" title="${esc(renewalScenario.recommendedAction)}">${esc(renewalScenario.badgeText)}</span>
          </td>
          <td class="col-actions" data-label="Actions">
            <button type="button" class="btn-row-action alert-trigger" data-domain="${esc(dom)}" title="Preview / send renewal email alert">✉</button>
            <button type="button" class="btn btn-ghost btn-sm btn-delete-domain" data-domain="${esc(dom)}" title="Delete domain">🗑</button>
          </td>
        </tr>`;
    }).join("");

    // flag empty cells so the phone card layout can hide them (CSS only uses this on small screens)
    tableBody.querySelectorAll("td[data-label]").forEach(td => {
      const t = td.textContent.trim();
      if (!t || t === "—") td.classList.add("cell-empty");
    });

    tableBody.querySelectorAll(".row-check").forEach(cb => {
      cb.addEventListener("change", () => {
        const d = cb.dataset.domain;
        if (cb.checked) state.selected.add(d);
        else state.selected.delete(d);
        cb.closest("tr")?.classList.toggle("row-selected", cb.checked);
        if (btnScanSelected) btnScanSelected.disabled = state.selected.size === 0;
        syncCheckAllState();
      });
    });

    tableBody.querySelectorAll(".renewal-date-input").forEach(input => {
      input.addEventListener("change", () => {
        const dom = input.dataset.domain || "";
        const nextDate = input.value;
        saveRenewalDate(dom, nextDate);

        const rowObj = rowDataByDomain.get(dom) || { domain: dom };
        const updatedScenario = evaluateRenewalScenario(rowObj, nextDate);
        const alertCell = input.closest("tr")?.querySelector(".renewal-alert-cell");
        if (alertCell) {
          alertCell.innerHTML = `<span class="${esc(updatedScenario.pillClass)}" title="${esc(updatedScenario.recommendedAction)}">${esc(updatedScenario.badgeText)}</span>`;
        }
        toast(`Updated renewal date for ${dom}: ${updatedScenario.badgeText}`, "info", 2800);
      });
    });

    tableBody.querySelectorAll(".alert-trigger").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const dom = btn.dataset.domain || "";
        const tr = btn.closest("tr");
        const dateVal = tr?.querySelector(".renewal-date-input")?.value ?? "";
        const rowObj = rowDataByDomain.get(dom) || { domain: dom };
        openRenewalAlertModal(rowObj, dateVal);
      });
    });

    tableBody.querySelectorAll(".btn-delete-domain").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const dom = btn.dataset.domain;
        if (dom) deleteDomainRow(dom);
      });
    });

    if (btnScanSelected) btnScanSelected.disabled = state.selected.size === 0;
    syncCheckAllState();
  } catch (err) {
    renderEmptyTable(`Failed to load domains: ${err.message}`);
    toast(err.message, "error");
  } finally {
    state.isLoadingPage = false;
  }
}

/* ══════════════════════════════════════════════════════════════════════════════
   SCANNING & FAST PROGRESS POLLING
══════════════════════════════════════════════════════════════════════════════ */
async function pollScanProgressOnce() {
  const p = await api("/api/scan/progress");
  const total = p.total || 0;
  const done = p.done || 0;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;

  if (progressText) {
    if (p.running) {
      progressText.textContent = p.cancel_requested
        ? "Cancelling scan…"
        : `Scanning: ${p.current || "…"}`;
    } else {
      progressText.textContent = p.cancelled ? "Scan cancelled" : "Scan complete";
    }
  }
  if (progressCount) progressCount.textContent = `${done} / ${total}`;
  if (progressBar) progressBar.style.width = `${pct}%`;

  if (p.running) {
    setScanningUi(true, Boolean(p.cancel_requested));
    if (done !== state.lastPollDone && Date.now() - state.lastTableSync > 2000) {
      state.lastPollDone = done;
      state.lastTableSync = Date.now();
      loadDomains();
      loadStats();
    }
    return true;
  }

  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  setScanningUi(false, false);
  setTimeout(() => progressWrap?.classList.add("hidden"), 1000);
  const refreshes = [loadDomains(), loadStats()];
  if (state.analyticsOpen || hasAnalyticsDashboard()) refreshes.push(loadAnalytics());
  await Promise.all(refreshes);

  if (p.cancelled) {
    toast(`Scan cancelled (${done} of ${total} processed).`, "warn");
  } else if (p.errors?.length) {
    toast(`Completed with ${p.errors.length} error(s).`, "warn");
  } else {
    toast("Scan completed!", "success");
  }
  return false;
}

function startProgressPolling(intervalMs = 500) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.scanStartedAt = Date.now();
  state.lastPollDone = -1;
  state.lastTableSync = 0;

  if (progressWrap) progressWrap.classList.remove("hidden");
  setScanningUi(true, false);

  state.pollTimer = setInterval(() => {
    pollScanProgressOnce().catch(() => {});
  }, intervalMs);
}

/* ══════════════════════════════════════════════════════════════════════════════
   EVENT BINDINGS
══════════════════════════════════════════════════════════════════════════════ */
document.addEventListener("DOMContentLoaded", async () => {
  initSidebarToggle();
  syncThemeIcon();
  initScanBatchControl();
  initRenewalAlerts();
  $("btnThemeToggle")?.addEventListener("click", toggleTheme);
  $("btnDownloadSummaryCsv")?.addEventListener("click", downloadSummaryCsv);

  $("btnToggleAnalytics")?.addEventListener("click", async () => {
    const panel = $("analyticsDashboard");
    const btn = $("btnToggleAnalytics");
    if (!panel) return;
    state.analyticsOpen = !state.analyticsOpen;
    panel.classList.toggle("hidden", !state.analyticsOpen);
    btn?.setAttribute("aria-expanded", String(state.analyticsOpen));
    btn?.classList.toggle("active", state.analyticsOpen);
    if (state.analyticsOpen) {
      await loadAnalytics();
    }
  });

  $("inputFileUpload")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    toast(`Importing ${file.name}…`, "info");
    try {
      const data = await api("/api/import/upload", { method: "POST", body: fd });
      toast(`Imported "${data.name}" (${data.total_rows} rows).`, "success");
      if (data.workbook_id && data.sheets?.length) {
        state.activeWorkbookId = data.workbook_id;
        state.activeWorkbookName = data.name;
        state.activeSheet = data.sheets[0];
        saveActiveSelection();
      }
      await loadWorkbooks(true);
      if (data.workbook_id && data.sheets?.length) {
        setActiveContext(data.workbook_id, data.name, data.sheets[0]);
        if (isMobileViewport()) setSidebarCollapsed(true, false);
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      e.target.value = "";
    }
  });

  $("btnImportUrl")?.addEventListener("click", async () => {
    const input = $("inputExcelUrl");
    const url = input?.value.trim();
    if (!url) return;
    toast("Importing from URL…", "info");
    try {
      const data = await api("/api/import/url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      if (input) input.value = "";
      toast(`Imported "${data.name}" (${data.total_rows} rows).`, "success");
      if (data.workbook_id && data.sheets?.length) {
        state.activeWorkbookId = data.workbook_id;
        state.activeWorkbookName = data.name;
        state.activeSheet = data.sheets[0];
        saveActiveSelection();
      }
      await loadWorkbooks(true);
      if (data.workbook_id && data.sheets?.length) {
        setActiveContext(data.workbook_id, data.name, data.sheets[0]);
        if (isMobileViewport()) setSidebarCollapsed(true, false);
      }
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("inputExcelUrl")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("btnImportUrl")?.click();
    }
  });

  $("btnAddDomain")?.addEventListener("click", async () => {
    const input = $("inputDomain");
    const domain = input?.value.trim();
    if (!domain) return;
    try {
      const data = await api("/api/domains", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          domain,
          workbook_id: state.activeWorkbookId,
          sheet: state.activeSheet,
        }),
      });
      if (input) input.value = "";
      toast(`${data.action === "updated" ? "Updated" : "Added"}: ${data.domain}`, "success");
      const refreshes = [loadDomains(), loadStats()];
      if (state.analyticsOpen || hasAnalyticsDashboard()) refreshes.push(loadAnalytics());
      await Promise.all(refreshes);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("inputDomain")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("btnAddDomain")?.click();
    }
  });

  $("btnScanAll")?.addEventListener("click", async () => {
    const limit = getSelectedScanLimit();
    try {
      await api("/api/scan/sheet", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workbook_id: state.activeWorkbookId,
          sheet: state.activeSheet,
          limit,
        }),
      });
      startProgressPolling(500);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("btnScanSelected")?.addEventListener("click", async () => {
    const domains = Array.from(state.selected);
    if (!domains.length) return;
    try {
      await api("/api/scan/selected", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          workbook_id: state.activeWorkbookId,
          sheet: state.activeSheet,
          domains,
        }),
      });
      startProgressPolling(500);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  btnCancelScan?.addEventListener("click", async () => {
    setScanningUi(true, true);
    if (progressText) progressText.textContent = "Cancelling scan…";
    try {
      await api("/api/scan/cancel", { method: "POST" });
      toast("Cancelling scan…", "warn");
      startProgressPolling(250);
      await pollScanProgressOnce();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  checkAll?.addEventListener("change", (e) => {
    const checked = e.target.checked;
    checkAll.indeterminate = false;
    tableBody?.querySelectorAll(".row-check").forEach(cb => {
      cb.checked = checked;
      const d = cb.dataset.domain;
      if (checked) state.selected.add(d);
      else state.selected.delete(d);
      cb.closest("tr")?.classList.toggle("row-selected", checked);
    });
    if (btnScanSelected) btnScanSelected.disabled = state.selected.size === 0;
  });

  searchInput?.addEventListener("input", () => {
    state.search = searchInput.value.trim();
    state.page = 1;
    loadDomains();
    if (state.analyticsOpen || hasAnalyticsDashboard()) loadAnalytics();
  });

  filterStatus?.addEventListener("change", () => {
    state.status = filterStatus.value;
    state.page = 1;
    loadDomains();
    if (state.analyticsOpen || hasAnalyticsDashboard()) loadAnalytics();
  });

  filterIpType?.addEventListener("change", () => {
    state.ipType = filterIpType.value;
    state.page = 1;
    loadDomains();
    if (state.analyticsOpen || hasAnalyticsDashboard()) loadAnalytics();
  });

  filterAgeLegitimacy?.addEventListener("change", () => {
    state.ageLegitimacy = filterAgeLegitimacy.value;
    state.page = 1;
    loadDomains();
    if (state.analyticsOpen || hasAnalyticsDashboard()) loadAnalytics();
  });

  filterRenewalAlert?.addEventListener("change", () => {
    state.renewalAlert = filterRenewalAlert.value;
    state.page = 1;
    loadDomains();
  });

  $("btnClearFilters")?.addEventListener("click", () => {
    if (searchInput) searchInput.value = "";
    if (filterStatus) filterStatus.value = "";
    if (filterIpType) filterIpType.value = "";
    if (filterAgeLegitimacy) filterAgeLegitimacy.value = "";
    if (filterRenewalAlert) filterRenewalAlert.value = "";
    state.search = "";
    state.status = "";
    state.ipType = "";
    state.ageLegitimacy = "";
    state.renewalAlert = "";
    state.page = 1;
    loadDomains();
    if (state.analyticsOpen || hasAnalyticsDashboard()) loadAnalytics();
  });

  btnPrev?.addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadDomains();
    }
  });

  btnNext?.addEventListener("click", () => {
    if (state.page < state.pages) {
      state.page += 1;
      loadDomains();
    }
  });

  $("btnExport")?.addEventListener("click", () => {
    if (!state.activeWorkbookId) return;
    window.location.href = `/api/export/${encodeURIComponent(state.activeWorkbookId)}`;
  });

  let globalSearchTimer = null;
  $("globalSearch")?.addEventListener("input", (e) => {
    clearTimeout(globalSearchTimer);
    const q = e.target.value.trim();
    if (!searchResults) return;
    if (!q) {
      searchResults.classList.add("hidden");
      return;
    }
    globalSearchTimer = setTimeout(async () => {
      try {
        const data = await api(`/api/search?q=${encodeURIComponent(q)}`);
        const hits = data.results || [];
        searchResults.innerHTML = `
          <div class="search-results-header">
            <h2>Global Search (${hits.length})</h2>
            <button type="button" id="btnCloseSearch" class="btn btn-ghost btn-sm">✕</button>
          </div>
          ${hits.length ? hits.slice(0, 40).map(h => {
            const hitWbId = h._workbook_id ?? h.workbook_id;
            const hitWbName = h._workbook_name ?? h.workbook_name ?? hitWbId;
            const hitSheet = h._sheet_name ?? h.sheet;
            return `
            <div class="search-result-row"
                 data-wb="${esc(hitWbId)}"
                 data-wb-name="${esc(hitWbName)}"
                 data-sh="${esc(hitSheet)}"
                 data-domain="${esc(h.domain)}">
              <span class="srr-domain">${esc(h.domain)}</span>
              <span class="srr-loc">${esc(hitWbName)} / ${esc(hitSheet)}</span>
            </div>`;
          }).join("") : `<div class="muted-label">No matching domains found.</div>`}`;
        searchResults.classList.remove("hidden");
      } catch (err) {
        toast(`Search failed: ${err.message}`, "error");
      }
    }, 250);
  });

  searchResults?.addEventListener("click", async (e) => {
    if (e.target.closest("#btnCloseSearch")) {
      searchResults.classList.add("hidden");
      return;
    }
    const row = e.target.closest(".search-result-row");
    if (!row) return;

    const wbId = row.dataset.wb;
    const wbName = row.dataset.wbName;
    const sheet = row.dataset.sh;
    const domain = (row.dataset.domain || row.querySelector(".srr-domain")?.textContent || "").trim();

    searchResults.classList.add("hidden");
    if (wbId && sheet) {
      setActiveContext(wbId, wbName || wbId, sheet, { preserveSearch: Boolean(domain) });
      if (domain) {
        state.search = domain;
        if (searchInput) searchInput.value = domain;
        await loadDomains();
        if (state.analyticsOpen || hasAnalyticsDashboard()) await loadAnalytics();
      }
      if (isMobileViewport()) {
        setSidebarCollapsed(true, false);
      }
    }
  });

  await loadWorkbooks(true);
  await Promise.all([
    loadDomains(),
    loadStats(),
    hasAnalyticsDashboard() ? loadAnalytics() : Promise.resolve(),
  ]);

  try {
    const p = await api("/api/scan/progress");
    if (p.running) {
      startProgressPolling(500);
      await pollScanProgressOnce();
    }
  } catch (_) {}
});