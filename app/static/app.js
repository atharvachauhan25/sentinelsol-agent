"use strict";

const state = {
  signalType: "",
  search: "",
  scanning: false,
};

const els = {
  statusPill: document.getElementById("scanner-status-pill"),
  statusText: document.getElementById("scanner-status-text"),
  modeChip: document.getElementById("mode-chip"),
  rpcChip: document.getElementById("rpc-chip"),
  runScanBtn: document.getElementById("run-scan-btn"),
  runScanLabel: document.getElementById("run-scan-label"),
  scanSpinner: document.getElementById("scan-spinner"),
  statTotal: document.getElementById("stat-total"),
  statWash: document.getElementById("stat-wash"),
  statThin: document.getElementById("stat-thin"),
  statControl: document.getElementById("stat-control"),
  statVerified: document.getElementById("stat-verified"),
  statLastScan: document.getElementById("stat-last-scan"),
  searchInput: document.getElementById("search-input"),
  feedContainer: document.getElementById("feed-container"),
  emptyState: document.getElementById("empty-state"),
  toastBanner: document.getElementById("toast-banner"),
};

function fmtUsd(value) {
  const num = Number(value || 0);
  if (num >= 1_000_000) return `$${(num / 1_000_000).toFixed(2)}M`;
  if (num >= 1_000) return `$${(num / 1_000).toFixed(2)}K`;
  return `$${num.toFixed(2)}`;
}

function shortAddr(addr) {
  if (!addr || addr.length < 10) return addr || "--";
  return `${addr.slice(0, 6)}...${addr.slice(-4)}`;
}

function fmtTimestamp(iso) {
  if (!iso) return "--";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function showToast(message, isError = false) {
  els.toastBanner.textContent = message;
  els.toastBanner.className = isError ? "toast-banner error" : "toast-banner";
  els.toastBanner.hidden = false;
  window.clearTimeout(showToast._timer);
  showToast._timer = window.setTimeout(() => {
    els.toastBanner.hidden = true;
  }, 6000);
}

function makeEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function makeExternalLink(href, label) {
  const a = document.createElement("a");
  a.className = "addr-link";
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = label;
  return a;
}

function makeEvidenceCell(label, value) {
  const box = makeEl("div", "evidence-item");
  box.appendChild(makeEl("div", "evidence-k", label));
  const v = makeEl("div", "evidence-v", value);
  v.title = String(value);
  box.appendChild(v);
  return box;
}

function renderBriefCard(brief) {
  const ev = brief.evidence || {};
  const card = makeEl("article", "brief-card");

  // Header
  const header = makeEl("div", "brief-header");
  const titleGroup = makeEl("div", "brief-title-group");
  titleGroup.appendChild(makeEl("span", "token-heading", brief.token_symbol || "UNKNOWN"));
  titleGroup.appendChild(makeEl("span", "token-name-sub", brief.token_name || ""));
  titleGroup.appendChild(
    makeEl("span", `signal-badge signal-${brief.signal_type}`, brief.signal_type)
  );
  titleGroup.appendChild(makeEl("span", "severity-pill", brief.severity));
  titleGroup.appendChild(makeEl("span", "severity-pill", brief.dex_id || "solana"));
  header.appendChild(titleGroup);

  const metaRight = makeEl("div", "brief-meta-right");
  metaRight.appendChild(makeEl("span", "", `Age: ${Number(brief.age_hours).toFixed(1)}h`));
  metaRight.appendChild(makeEl("span", "", fmtTimestamp(brief.timestamp)));
  header.appendChild(metaRight);
  card.appendChild(header);

  // Grounded summary text (safe textContent, zero innerHTML)
  card.appendChild(makeEl("p", "brief-summary", brief.summary));

  // Grounded evidence grid
  const grid = makeEl("div", "evidence-grid");
  grid.appendChild(makeEvidenceCell("Reserve USD", fmtUsd(brief.reserve_usd)));
  grid.appendChild(makeEvidenceCell("24h Volume", fmtUsd(brief.volume_24h_usd)));
  grid.appendChild(
    makeEvidenceCell(
      "Vol / Reserve",
      ev.volume_to_reserve_ratio !== undefined ? `${ev.volume_to_reserve_ratio}x` : "--"
    )
  );
  grid.appendChild(
    makeEvidenceCell(
      "24h Change",
      ev.price_change_24h_pct !== undefined
        ? `${Number(ev.price_change_24h_pct) >= 0 ? "+" : ""}${Number(ev.price_change_24h_pct).toFixed(2)}%`
        : "--"
    )
  );

  const mintLabel =
    ev.is_mint_active === true
      ? `ACTIVE (${shortAddr(ev.mint_authority)})`
      : ev.is_mint_active === false
      ? "REVOKED"
      : ev.mint_authority || "UNVERIFIED";
  const freezeLabel =
    ev.is_freeze_active === true
      ? `ACTIVE (${shortAddr(ev.freeze_authority)})`
      : ev.is_freeze_active === false
      ? "REVOKED"
      : ev.freeze_authority || "UNVERIFIED";

  grid.appendChild(makeEvidenceCell("Mint Authority", mintLabel));
  grid.appendChild(makeEvidenceCell("Freeze Authority", freezeLabel));
  grid.appendChild(
    makeEvidenceCell(
      "Trades Sampled",
      ev.sampled_trades_count ? `${ev.sampled_trades_count} (${ev.anomalous_trades_count || 0} anom)` : "0"
    )
  );
  grid.appendChild(
    makeEvidenceCell("RPC Verified", ev.verified_via_rpc ? "YES (Mainnet)" : "Token Info Only")
  );
  card.appendChild(grid);

  // Safe external links
  const links = makeEl("div", "brief-links");
  links.appendChild(
    makeExternalLink(
      `https://www.geckoterminal.com/solana/pools/${encodeURIComponent(brief.pool_address)}`,
      `Pool: ${shortAddr(brief.pool_address)} (GeckoTerminal)`
    )
  );
  links.appendChild(
    makeExternalLink(
      `https://solscan.io/token/${encodeURIComponent(brief.token_address)}`,
      `Mint: ${shortAddr(brief.token_address)} (Solscan)`
    )
  );
  card.appendChild(links);

  return card;
}

async function fetchHealth() {
  try {
    const res = await fetch("/health");
    if (!res.ok) return;
    const data = await res.json();

    els.modeChip.textContent = `MODE: ${(data.coingecko_mode || "public").toUpperCase()}`;
    els.rpcChip.textContent = `RPC: ${data.solana_rpc_host || "--"}`;

    els.statusPill.classList.remove("scanning", "degraded");
    if (data.scan_in_progress) {
      els.statusPill.classList.add("scanning");
      els.statusText.textContent = "Scanning Solana pools...";
    } else if (data.status === "degraded") {
      els.statusPill.classList.add("degraded");
      els.statusText.textContent = "Degraded (check scan log)";
    } else if (data.scanner_running) {
      els.statusText.textContent = `Autonomous (${data.scan_interval_seconds}s)`;
    } else {
      els.statusText.textContent = "Standby";
    }

    if (data.last_scan) {
      const s = data.last_scan;
      els.statLastScan.textContent =
        `Last ${s.trigger} scan: ${s.pools_discovered} pools, +${s.briefs_persisted} briefs (${fmtTimestamp(s.finished_at || s.started_at)})`;
    }
  } catch (err) {
    els.statusText.textContent = "Offline";
  }
}

async function fetchBriefs() {
  const params = new URLSearchParams({ limit: "60" });
  if (state.signalType) params.set("signal_type", state.signalType);
  if (state.search) params.set("search", state.search);

  try {
    const res = await fetch(`/api/briefs?${params.toString()}`);
    if (!res.ok) return;
    const data = await res.json();

    const counts = data.counts_by_signal || {};
    const totalAll = Object.values(counts).reduce((acc, n) => acc + Number(n || 0), 0);
    els.statTotal.textContent = String(totalAll);
    els.statWash.textContent = String(counts.WASH_VOLUME_RISK || 0);
    els.statThin.textContent = String(counts.THIN_LIQUIDITY_TRAP || 0);
    els.statControl.textContent = String(counts.CONTROL_RISK || 0);
    els.statVerified.textContent = String(counts.VERIFIED_MOMENTUM || 0);

    els.feedContainer.replaceChildren();
    const briefs = Array.isArray(data.briefs) ? data.briefs : [];
    if (briefs.length === 0) {
      els.emptyState.hidden = false;
    } else {
      els.emptyState.hidden = true;
      const frag = document.createDocumentFragment();
      for (const brief of briefs) {
        frag.appendChild(renderBriefCard(brief));
      }
      els.feedContainer.appendChild(frag);
    }
  } catch (err) {
    showToast("Failed to load intelligence briefs from API.", true);
  }
}

async function triggerManualScan() {
  if (state.scanning) return;
  state.scanning = true;
  els.runScanBtn.disabled = true;
  els.scanSpinner.hidden = false;
  els.runScanLabel.textContent = "Scanning...";

  try {
    const res = await fetch("/api/scan", { method: "POST" });
    const data = await res.json();
    showToast(data.message || "Scan completed.", data.status === "error");
    await Promise.all([fetchHealth(), fetchBriefs()]);
  } catch (err) {
    showToast("Manual scan request failed.", true);
  } finally {
    state.scanning = false;
    els.runScanBtn.disabled = false;
    els.scanSpinner.hidden = true;
    els.runScanLabel.textContent = "Run Scan Now";
  }
}

function bindEvents() {
  els.runScanBtn.addEventListener("click", triggerManualScan);

  document.querySelectorAll(".filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".filter-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.signalType = btn.dataset.signal || "";
      fetchBriefs();
    });
  });

  let searchTimer = null;
  els.searchInput.addEventListener("input", () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => {
      state.search = els.searchInput.value.trim();
      fetchBriefs();
    }, 220);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  fetchHealth();
  fetchBriefs();
  window.setInterval(() => {
    fetchHealth();
    fetchBriefs();
  }, 15000);
});
