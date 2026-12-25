"""Invoice desk: the screens. Run with: streamlit run app.py"""
import os, time
from html import escape
from pathlib import Path

import pandas as pd
import streamlit as st

import store
from engine import REVIEW, STAGES, process, rupees

SAMPLES = Path(__file__).parent / "samples"
SAMPLE_NAMES = {
    "01_clean_match.pdf": "1. Clean match", "02_split_po_over_limit.pdf": "2. Split PO, not enough left",
    "03_disguised_duplicate.pdf": "3. Disguised duplicate", "04_scan_no_po.pdf": "4. Scan with no PO number",
    "05_small_overage.pdf": "5. Slightly over the PO", "06_large_overage.pdf": "6. Well over the PO",
    "07_messy_letter.pdf": "7. Messy, written as a letter"}

st.set_page_config(page_title="Invoice desk", page_icon="🧾", layout="wide")
st.markdown("""<style>
.block-container{max-width:1120px;padding-top:3.2rem}
.stage{display:flex;gap:14px;padding:11px 4px;border-bottom:1px solid rgba(128,128,128,.22)}
.dot{flex:0 0 26px;height:26px;border-radius:50%;display:grid;place-items:center;font-size:13px;font-weight:700;color:#fff}
.pass{background:#1f7a4d}.warn{background:#a85f00}.fail{background:#b3261e}.skip,.wait{background:#7b8088}.run{background:#2f5fb3}
.stage b{font-weight:600}.stage .s{opacity:.85}.stage ul{margin:4px 0 0;padding-left:18px;font-size:.88rem;opacity:.78}
.stage.pending{opacity:.45}
.verdict{border-radius:10px;padding:16px 20px;color:#fff;margin:4px 0 14px}
.verdict h3{color:#fff;margin:0;padding:0;font-size:1.45rem}.verdict ul{margin:8px 0 0;padding-left:20px}
</style>""", unsafe_allow_html=True)


def secret(name):
    try:
        return st.secrets.get(name) or os.environ.get(name)
    except Exception:  # no secrets file: fine, the built-in reader is used
        return os.environ.get(name)


def bullets(items):
    return "<ul>" + "".join(f"<li>{escape(str(i))}</li>" for i in items) + "</ul>" if items else ""


def show_stages(done, running=None):
    mark = {"pass": "✓", "warn": "!", "fail": "✕", "skip": "–"}
    by_name, out = {s["name"]: s for s in done}, []
    for i, name in enumerate(STAGES):
        if name in by_name:
            s = by_name[name]
            out.append(f'<div class="stage"><div class="dot {s["status"]}">{mark[s["status"]]}</div><div><b>{escape(name)}</b><br>'
                       f'<span class="s">{escape(s["summary"])}</span>{bullets(s["details"])}</div></div>')
        elif i == running:
            out.append(f'<div class="stage"><div class="dot run">{i + 1}</div><div><b>{escape(name)}</b><br><span class="s">Running…</span></div></div>')
        elif running is not None:
            out.append(f'<div class="stage pending"><div class="dot wait">{i + 1}</div><div><b>{escape(name)}</b></div></div>')
    return "".join(out)


def verdict(result):
    kind, title = {"Approve": ("pass", "Approved"), "Human review": ("warn", "Needs human review"),
                   "Reject": ("fail", "Rejected")}[result["decision"]]
    st.markdown(f'<div class="verdict {kind}"><h3>{title}</h3>{bullets(result["reasons"])}</div>', unsafe_allow_html=True)


def show_fields(result):
    f = result["fields"]
    if not f:
        return
    items = [("Vendor", f["vendor_name"]), ("Invoice number", f["invoice_number"]), ("Date", f["invoice_date"]),
             ("PO on invoice", f["po_number"]), ("Before tax", rupees(f["subtotal"])), ("Tax", rupees(f["tax"])),
             ("Total", rupees(f["total"]))]
    st.dataframe(pd.DataFrame([(k, v or "not found") for k, v in items], columns=["Field", "Read from invoice"]),
                 hide_index=True, width="stretch")
    if f["lines"]:
        st.dataframe(pd.DataFrame([{"Qty": "" if x["quantity"] is None else f"{x['quantity']:g}",
                                    "Rate": "" if x["unit_price"] is None else rupees(x["unit_price"]),
                                    "Amount": rupees(x["amount"]), "Item": x["description"]} for x in f["lines"]]), hide_index=True, width="stretch")


ref, key = store.reference(), secret("GEMINI_API_KEY")

with st.sidebar:
    st.header("Settings")
    tolerance = st.slider("Allowed over the PO (%)", 0.0, 10.0, 2.0, 0.5,
                          help="Applies to the whole PO, including earlier invoices.")
    slow = st.toggle("Pause between stages", True, help="Adds 0.6 seconds per stage so people can follow along.")
    use_ai = st.toggle("Read with Gemini AI", bool(key), disabled=not key,
                       help="AI only reads the invoice. Fixed rules always make the decision.")
    if use_ai:
        st.caption("Invoices are sent to Google to be read. Use made-up invoices only.")
    elif not key:
        st.caption("No Gemini key is set, so the built-in reader is used.")
    st.divider()
    if st.button("Clear all runs", help="Removes every run so the samples can be shown again."):
        store.reset()
        st.session_state.clear()
        st.rerun()

st.title("Invoice desk")
st.caption("Upload an invoice PDF. It is checked against vendors, purchase orders and past invoices, then approved, rejected or sent to a person.")
tab_run, tab_dash, tab_ref = st.tabs(["Process an invoice", "Dashboard", "Reference data"])

with tab_run:
    left, right = st.columns([5, 6], gap="large")
    with left:
        upload = st.file_uploader("Invoice PDF", type="pdf")
        choice = st.selectbox("Or use a sample", list(SAMPLE_NAMES), format_func=SAMPLE_NAMES.get, disabled=upload is not None)
        go = st.button("Process invoice", type="primary", width="stretch")
    with right:
        box = st.empty()
        if go:
            data = upload.getvalue() if upload else (SAMPLES / choice).read_bytes()
            name = upload.name if upload else choice
            done, spent, steps = [], 0.0, process(data, name, ref, store.ledger(), tolerance, key if use_ai else None)
            while True:
                box.markdown(show_stages(done, len(done)), unsafe_allow_html=True)
                if slow:
                    time.sleep(0.6)
                start = time.perf_counter()
                step = next(steps, None)
                spent += time.perf_counter() - start  # real work only, not the pauses
                if step is None:
                    break
                done.append(step)
                if "result" in step:
                    break
            result = done[-1].pop("result")
            run_id = store.save(name, result, done, spent)
            st.session_state["last"] = (run_id, result, done, spent)
        if "last" in st.session_state:
            run_id, result, done, spent = st.session_state["last"]
            with box.container():
                verdict(result)
                st.markdown(show_stages(done), unsafe_allow_html=True)
                st.caption(f"Run {run_id}, {spent:.1f} seconds of processing")
        else:
            box.info("Each stage will appear here as it runs.")
    if "last" in st.session_state:
        with left:
            st.subheader("What was read")
            show_fields(st.session_state["last"][1])

with tab_dash:
    runs = store.runs()
    if not runs:
        st.info("No runs yet. Process an invoice and it will appear here.")
    else:
        auto = sum(r["decision"] != REVIEW for r in runs)
        waiting = [r for r in runs if r["status"] == "Waiting for review"]
        c = st.columns(4)
        c[0].metric("Invoices processed", len(runs))
        c[1].metric("Decided automatically", f"{100 * auto / len(runs):.0f}%")
        c[2].metric("Waiting for a person", len(waiting))
        c[3].metric("Approved, with tax", rupees(round(sum(r["total"] or 0 for r in runs if r["status"] == "Approved"))))
        status = st.selectbox("Show", ["All runs", "Waiting for review", "Approved", "Rejected"])
        shown = [r for r in runs if status in ("All runs", r["status"])]
        st.dataframe(pd.DataFrame([{"Run": r["id"], "Time": r["created"][5:16], "Vendor": r["vendor_name"] or "Unknown",
                                    "Invoice": r["invoice_number"] or "Not found", "PO": r["po_number"] or "None",
                                    "Total": rupees(r["total"]), "Status": r["status"].split()[0],
                                    "Main reason": r["result"]["reasons"][0]} for r in shown],
                                  columns=["Run", "Time", "Vendor", "Invoice", "PO", "Total", "Status", "Main reason"]),
                     hide_index=True, width="stretch")
        if shown:
            st.subheader("Run details")
            by_id = {r["id"]: r for r in shown}
            pick = by_id[st.selectbox("Open a run", list(by_id), format_func=lambda i:
                         f"Run {i}: {by_id[i]['vendor_name'] or by_id[i]['filename']}, {by_id[i]['status'].lower()}")]
            a, b = st.columns([5, 6], gap="large")
            with b:
                verdict(pick["result"])
                st.markdown(show_stages(pick["stages"]), unsafe_allow_html=True)
            with a:
                if pick["status"] == "Waiting for review":
                    with st.form(f"review{pick['id']}"):
                        st.markdown("**Your decision**")
                        options = [p["po_number"] for p in ref["pos"] if p["vendor_id"] == pick["vendor_id"]]
                        po = st.selectbox("Bill against", options, index=options.index(pick["po_number"])
                                          if pick["po_number"] in options else None, placeholder="Choose a PO")
                        note = st.text_input("Reason (required)")
                        x, y = st.columns(2)
                        yes = x.form_submit_button("Approve", type="primary", width="stretch")
                        no = y.form_submit_button("Reject", width="stretch")
                    if yes or no:
                        if not note.strip():
                            st.error("Add a reason so there is a record of why.")
                        elif yes and (not po or pick["amount"] is None):
                            st.error("Approving needs a PO and a readable amount. Reject it and ask for a clearer invoice.")
                        else:
                            store.review(pick["id"], "Approved" if yes else "Rejected", note.strip(), po if yes else None)
                            st.rerun()
                elif pick["review_note"]:
                    st.info(f"{pick['status']} by a person: {pick['review_note']}")
                show_fields(pick["result"])

with tab_ref:
    st.caption("The records every invoice is checked against. Edit the CSV files in the data folder to change them.")
    books = store.ledger()
    st.subheader("Purchase orders")
    names = {v["vendor_id"]: v["vendor_name"] for v in ref["vendors"]}
    table = []
    for p in ref["pos"]:
        used = sum(h["amount"] for h in books if h["po_number"] == p["po_number"] and h["status"] == "Approved")
        table.append({"PO": p["po_number"], "Vendor": names[p["vendor_id"]], "Date": p["po_date"], "Value": rupees(p["po_total"]),
                      "Billed": rupees(used), "Left": rupees(p["po_total"] - used)})
    st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch")
    st.subheader("Vendors")
    st.dataframe(pd.DataFrame(ref["vendors"]), hide_index=True, width="stretch")
