const $ = (s) => document.querySelector(s);
// The operator key lives only for this tab.
const store = {
  get() { try { return sessionStorage.getItem("operatorKey"); } catch { return null; } },
  set(k) { try { k ? sessionStorage.setItem("operatorKey", k) : sessionStorage.removeItem("operatorKey"); } catch {} },
};
let operatorKey = store.get();

class SignedOut extends Error {}

const api = async (path, opts = {}) => {
  const headers = { "Content-Type": "application/json", Authorization: `Bearer ${operatorKey}` };
  const res = await fetch(path, { ...opts, headers });
  const body = await res.json().catch(() => ({}));
  if (res.status === 401 || res.status === 403) { signOut("That key was not accepted."); throw new SignedOut(); }
  if (!res.ok) {
    // A proxy in front of the switch may answer with HTML, which has no detail to show.
    const detail = body.detail === undefined ? `${res.status} ${res.statusText || "error"}` : body.detail;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return body;
};

function signOut(message) {
  operatorKey = null; store.set(null);
  $("#console").hidden = true; $("#sign-in").hidden = false;
  $("[data-testid=sign-in-error]").textContent = message ?? "";
  $("[data-testid=operator-key]").focus();
}

async function start() {
  $("#sign-in").hidden = true; $("#console").hidden = false;
  try { await Promise.all([loadHosts(), loadTxns()]); } catch (err) { if (!(err instanceof SignedOut)) throw err; }
}

$("#sign-in-form").addEventListener("submit", (e) => {
  e.preventDefault();
  operatorKey = new FormData(e.target).get("key"); store.set(operatorKey);
  e.target.reset();
  start();
});
const el = (tag, text, cls) => { const e = document.createElement(tag); e.textContent = text ?? ""; if (cls) e.className = cls; return e; };
const nextStan = () => String(Math.floor(Math.random() * 1e6)).padStart(6, "0");
$("[name=stan]").value = nextStan();

async function loadHosts() {
  const box = $("#hosts"); box.replaceChildren();
  for (const h of await api("/v1/hosts")) {
    const row = el("div", "", "host"); row.dataset.testid = `host-${h.id}`;
    row.append(el("span", h.name));
    const select = el("select"); select.dataset.testid = `host-status-${h.id}`; select.className = h.status;
    select.setAttribute("aria-label", `${h.name} status`);
    for (const s of ["up", "down", "timeout"]) { const o = el("option", s); o.selected = s === h.status; select.append(o); }
    select.addEventListener("change", async () => {
      await api(`/v1/hosts/${h.id}`, { method: "PATCH", body: JSON.stringify({ status: select.value }) });
      select.className = select.value;
    });
    row.append(select); box.append(row);
  }
}

const PAGE = 25;

// Older pages start after the last row shown, so new transactions never repeat a row.
async function loadTxns(older = false) {
  const body = $("#txns");
  const last = older ? body.lastElementChild?.dataset.id : undefined;
  const page = await api(`/v1/transactions?limit=${PAGE}` + (last ? `&before=${last}` : ""));
  if (!last) body.replaceChildren();
  $("#older-row").hidden = page.length < PAGE;
  for (const t of page) {
    const tr = document.createElement("tr"); tr.dataset.testid = `txn-${t.rrn}`; tr.dataset.id = t.id;
    tr.append(el("td", new Date(t.created_at).toLocaleTimeString()), el("td", t.type), el("td", t.pan_masked),
      el("td", (t.amount / 100).toFixed(2), "num"), el("td", t.rrn), el("td", t.host_id ?? "none"),
      el("td", `${t.response_code} ${t.response_message}`), el("td", t.status, t.status));
    const cell = el("td");
    if (t.status === "APPROVED" && !t.batch_id) {
      const b = el("button", "Reverse"); b.dataset.testid = "reverse";
      b.addEventListener("click", async () => { await api(`/v1/transactions/${t.id}/reversal`, { method: "POST" }); loadTxns(); });
      cell.append(b);
    }
    tr.append(cell); body.append(tr);
  }
}

$("#txn-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const data = Object.fromEntries(new FormData(e.target));
  data.amount = Number(data.amount); data.merchant_id = "MERCHANT0000001";
  try {
    const t = await api("/v1/transactions", { method: "POST", body: JSON.stringify(data) });
    $("[data-testid=result]").textContent = `${t.status} ${t.response_code} ${t.response_message} | RRN ${t.rrn}${t.duplicate ? " | duplicate" : ""}`;
    $("[name=stan]").value = nextStan();
  } catch (err) { if (err instanceof SignedOut) return; $("[data-testid=result]").textContent = `Error: ${err.message}`; }
  loadTxns();
});

$("#close-batch").addEventListener("click", async () => {
  try {
    const b = await api("/v1/settlement/batches", { method: "POST", body: "{}" });
    const totals = Object.entries(b.totals).map(([c, t]) => `${c}: net ${(t.net / 100).toFixed(2)}`).join(", ");
    $("[data-testid=batch-result]").textContent = `Batch closed: ${b.transaction_count} transactions, ${totals}`;
  } catch (err) { if (err instanceof SignedOut) return; $("[data-testid=batch-result]").textContent = `Error: ${err.message}`; }
  loadTxns();
});

$("#retry").addEventListener("click", async () => {
  const r = await api("/v1/reversals/retry", { method: "POST" });
  $("[data-testid=batch-result]").textContent = `Reversals delivered: ${r.delivered.length}, still pending: ${r.still_pending.length}`;
  loadTxns();
});

$("#older").addEventListener("click", () => loadTxns(true));

if (operatorKey) start(); else signOut();
