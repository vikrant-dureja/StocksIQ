const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => Array.from(el.querySelectorAll(sel));

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "text") node.textContent = v;
    else if (k === "html") node.innerHTML = v;
    else node.setAttribute(k, v);
  }
  for (const child of children) node.appendChild(child);
  return node;
}

async function api(path) {
  const res = await fetch(path);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Request failed: ${res.status}`);
  }
  return res.json();
}

// --- Verify (save current data to a local JSON file) --------------------

function downloadJSON(filename, data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = el("a", { href: url, download: filename });
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function wireVerifyButton(buttonId, getData, getFilenamePrefix) {
  const btn = $(`#${buttonId}`);
  btn.addEventListener("click", () => {
    const data = getData();
    if (!data) return;
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
    downloadJSON(`${getFilenamePrefix()}-${stamp}.json`, data);
  });
}

// --- Tab switching -----------------------------------------------------
//
// Nothing fetches on page load - the landing page shows only the three
// top-level pills. Each panel's own data is lazy-inited on its first
// click only (see shInitialized/communityInitialized below), and within
// Super Heroes, clicking the group pill just reveals the lens pills -
// an actual screen only loads once a specific lens (MB Scan and its
// peers) or Strong Picks is clicked.

let shInitialized = false;
let communityInitialized = false;

$("#home-link").addEventListener("click", () => {
  $$(".tab-btn").forEach((b) => b.classList.remove("active"));
  $$(".tab-panel").forEach((p) => p.classList.remove("active"));
  $("#landing-hint").style.display = "";
});

$$(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".tab-btn").forEach((b) => b.classList.remove("active"));
    $$(".tab-panel").forEach((p) => p.classList.remove("active"));
    $("#landing-hint").style.display = "none";
    btn.classList.add("active");
    $(`#tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "super-heroes" && !shInitialized) {
      shInitialized = true;
      initSuperHeroes();
    }
    if (btn.dataset.tab === "community" && !communityInitialized) {
      communityInitialized = true;
      initCommunityScreens();
    }
  });
});

// --- RAG reasons popover (click, not hover-only - a native title
// tooltip isn't discoverable, doesn't work on touch, and its "help"
// cursor reads as a stray question mark rather than "click for detail") --

let ragPopoverEl = null;

function getRagPopover() {
  if (!ragPopoverEl) {
    ragPopoverEl = el("div", { class: "rag-popover" });
    document.body.appendChild(ragPopoverEl);
  }
  return ragPopoverEl;
}

function toggleRagPopover(cell, text) {
  const popover = getRagPopover();
  const alreadyOpenForThisCell = popover.classList.contains("visible") && popover._forCell === cell;
  popover.classList.remove("visible");
  popover._forCell = null;
  if (alreadyOpenForThisCell) return;
  popover.textContent = text;
  const rect = cell.getBoundingClientRect();
  popover.style.left = `${window.scrollX + rect.left}px`;
  popover.style.top = `${window.scrollY + rect.bottom + 6}px`;
  popover._forCell = cell;
  popover.classList.add("visible");
}

document.addEventListener("click", () => {
  if (ragPopoverEl) ragPopoverEl.classList.remove("visible");
});

// --- Stocks table rendering ---------------------------------------------

function renderStocksTable(container, stocks) {
  container.innerHTML = "";
  if (!stocks.length) {
    container.appendChild(el("p", { class: "hint", text: "No matches." }));
    return;
  }
  const columns = Object.keys(stocks[0]).filter((c) => !c.startsWith("_"));
  // Freeze every column up to and including Name (RAG + Name, typically) so
  // the stock is always identifiable no matter how far right the table is
  // scrolled - the remaining, usually-numerous ratio columns scroll freely.
  const nameIdx = columns.indexOf("Name");
  const stickyCount = nameIdx === -1 ? 1 : nameIdx + 1;

  const table = el("table");
  const thead = el("thead");
  const headRow = el("tr");
  columns.forEach((col, i) => {
    const th = el("th", { text: col });
    if (i < stickyCount) th.classList.add("sticky-col");
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = el("tbody");
  for (const stock of stocks) {
    const row = el("tr");
    columns.forEach((col, i) => {
      const cell = el("td");
      if (i < stickyCount) cell.classList.add("sticky-col");
      if (col === "Name" && stock._url) {
        const link = el("a", { class: "stock-link", href: stock._url, target: "_blank", text: stock[col] });
        cell.appendChild(link);
      } else if (col === "RAG") {
        cell.classList.add("rag-cell");
        if (stock._rag_status) cell.classList.add(`rag-${stock._rag_status}`);
        cell.appendChild(document.createTextNode(stock[col]));
        if (stock._needs_qual_review) {
          // Visible inline, not hover-only - a Green must never look fully
          // verified when Q1/Q2/Q3/Q6/Q8 (moat, margin trend, etc) haven't
          // actually been checked.
          cell.appendChild(el("span", { class: "rag-review-badge", text: " (review)" }));
        }
        if (stock._rag_reasons) {
          cell.addEventListener("click", (e) => {
            e.stopPropagation();
            toggleRagPopover(cell, stock._rag_reasons);
          });
        }
      } else {
        cell.textContent = stock[col];
      }
      row.appendChild(cell);
    });
    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  container.appendChild(table);

  // Sticky-left offsets depend on actual rendered column widths, which
  // aren't known until the table is in the DOM - measure the header cells
  // once and assign each frozen column (th + every td in that column) its
  // cumulative left offset.
  if (stickyCount > 0) {
    const headerCells = headRow.querySelectorAll("th");
    let left = 0;
    for (let i = 0; i < stickyCount; i++) {
      const width = headerCells[i].offsetWidth;
      $$(`td:nth-child(${i + 1}), th:nth-child(${i + 1})`, table).forEach((c) => {
        c.style.left = `${left}px`;
      });
      left += width;
    }
  }
}

// --- Super Heroes ------------------------------------------------------

let shActiveKey = null;
let shCurrentData = null;

async function initSuperHeroes() {
  const tabsEl = $("#sh-tabs");
  const resultsEl = $("#sh-results");
  resultsEl.innerHTML = '<p class="hint">Pick a screen above to load its results.</p>';
  const list = await api("/api/super-heroes");
  const keys = Object.keys(list);
  for (const key of keys) {
    const btn = el("button", { text: list[key].label, "data-key": key });
    btn.addEventListener("click", () => loadSuperHeroes(key));
    tabsEl.appendChild(btn);
  }
  const strongBtn = el("button", { text: "⭐ Strong Picks", "data-key": "strong_picks" });
  strongBtn.addEventListener("click", () => loadSuperHeroes("strong_picks"));
  tabsEl.appendChild(strongBtn);
  wireVerifyButton("sh-verify-btn", () => shCurrentData, () => `stocksiq-${shActiveKey || "screen"}`);
}

function showLoadingModal() {
  $("#loading-modal").classList.add("visible");
}

function hideLoadingModal() {
  $("#loading-modal").classList.remove("visible");
}

async function loadSuperHeroes(key) {
  shActiveKey = key;
  shCurrentData = null;
  $$("#sh-tabs button").forEach((b) => b.classList.toggle("active", b.dataset.key === key));
  const summaryEl = $("#sh-summary");
  const resultsEl = $("#sh-results");
  const verifyBtn = $("#sh-verify-btn");
  verifyBtn.disabled = true;
  summaryEl.textContent = "";
  resultsEl.innerHTML = "";
  showLoadingModal();
  try {
    const data = await api(`/api/super-heroes/${key}`);
    shCurrentData = data;
    summaryEl.textContent = `${data.description} — ${data.summary}`;
    renderStocksTable(resultsEl, data.stocks);
    verifyBtn.disabled = false;
  } catch (e) {
    resultsEl.innerHTML = "";
    resultsEl.appendChild(el("p", { class: "error", text: e.message }));
  } finally {
    hideLoadingModal();
  }
}

// --- Community screens -----------------------------------------------------

let communityCurrentData = null;

async function initCommunityScreens() {
  const listEl = $("#community-list");
  const verifyBtn = $("#community-verify-btn");
  listEl.innerHTML = '<p class="loading">Loading…</p>';
  try {
    const data = await api("/api/community-screens");
    communityCurrentData = data;
    listEl.innerHTML = "";
    const tabs = el("div", { class: "screen-tabs" });
    for (const screen of data.screens) {
      tabs.appendChild(
        el("a", { class: "screen-tab-link", href: screen.href, target: "_blank", text: screen.text })
      );
    }
    listEl.appendChild(tabs);
    verifyBtn.disabled = false;
  } catch (e) {
    listEl.innerHTML = "";
    listEl.appendChild(el("p", { class: "error", text: e.message }));
  }
  wireVerifyButton("community-verify-btn", () => communityCurrentData, () => "stocksiq-community-screens");
}

// --- Stock lookup ------------------------------------------------------

let lookupCurrentData = null;
let lookupCurrentSymbol = null;

$("#lookup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const symbol = $("#lookup-input").value.trim();
  if (!symbol) return;
  const resultsEl = $("#lookup-results");
  const verifyBtn = $("#lookup-verify-btn");
  verifyBtn.disabled = true;
  resultsEl.innerHTML = '<p class="loading">Scanning…</p>';
  try {
    const data = await api(`/api/stock/${encodeURIComponent(symbol)}`);
    lookupCurrentData = data;
    lookupCurrentSymbol = symbol;
    renderLookupResult(resultsEl, data);
    verifyBtn.disabled = false;
  } catch (e2) {
    resultsEl.innerHTML = "";
    resultsEl.appendChild(el("p", { class: "error", text: e2.message }));
  }
});

wireVerifyButton("lookup-verify-btn", () => lookupCurrentData, () => `stocksiq-lookup-${lookupCurrentSymbol || "stock"}`);

function renderLookupResult(container, data) {
  container.innerHTML = "";
  const heading = el("h2", {});
  if (data.url) {
    heading.appendChild(
      el("a", { class: "stock-link", href: data.url, target: "_blank", text: `${data.name} (${data.symbol})` })
    );
  } else {
    heading.textContent = `${data.name} (${data.symbol})`;
  }
  container.appendChild(heading);

  const ratioGrid = el("div", { class: "ratio-grid" });
  for (const [label, value] of Object.entries(data.ratios)) {
    ratioGrid.appendChild(
      el("div", { class: "ratio-card" }, [
        el("div", { class: "label", text: label }),
        el("div", { class: "value", text: value }),
      ])
    );
  }
  container.appendChild(ratioGrid);

  container.appendChild(el("h3", { text: "Vikrant's Super Heroes — hard-filter pre-screen" }));
  const verdictGrid = el("div", { class: "verdict-grid" });
  for (const [, v] of Object.entries(data.super_heroes_verdicts)) {
    verdictGrid.appendChild(
      el("div", { class: `verdict-card ${v.passes_hard_filters ? "pass" : "fail"}` }, [
        el("div", { text: v.label }),
        el("div", { class: "status", text: v.passes_hard_filters ? "PASSES hard filters" : "does not pass" }),
      ])
    );
  }
  container.appendChild(verdictGrid);

  container.appendChild(el("p", { class: "hint", text: data.note }));
}
