"""Reference data (CSV files) and run history (SQLite)."""
import csv, json, sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).parent / "data"
DB = DATA / "runs.db"
IST = timezone(timedelta(hours=5, minutes=30))


def rows(name):
    with open(DATA / name, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def reference():
    pos = [r | {"po_total": float(r["po_total_before_tax"])} for r in rows("purchase_orders.csv")]
    lines = [r | {"quantity": float(r["quantity"]), "unit_price": float(r["unit_price"])} for r in rows("po_lines.csv")]
    return {"vendors": rows("vendors.csv"), "pos": pos, "po_lines": lines}


def connect():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, filename TEXT,
        vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_date TEXT, po_number TEXT, amount REAL, total REAL,
        decision TEXT, status TEXT, seconds REAL, result TEXT, stages TEXT, review_note TEXT)""")
    return con


def save(filename, result, stages, seconds):
    f = result["fields"]
    status = {"Approve": "Approved", "Human review": "Waiting for review", "Reject": "Rejected"}[result["decision"]]
    with closing(connect()) as con, con:
        return con.execute(
            "INSERT INTO runs (created,filename,vendor_id,vendor_name,invoice_number,invoice_date,po_number,amount,total,"
            "decision,status,seconds,result,stages) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"), filename, result["vendor_id"], result["vendor_name"],
             f.get("invoice_number"), f.get("invoice_date"), result["po_number"], f.get("subtotal"), f.get("total"),
             result["decision"], status, seconds, json.dumps(result), json.dumps(stages))).lastrowid


def runs():
    with closing(connect()) as con:
        out = [dict(r) for r in con.execute("SELECT * FROM runs ORDER BY id DESC")]
    for r in out:
        r["result"], r["stages"] = json.loads(r["result"]), json.loads(r["stages"])
    return out


def ledger():
    """Earlier invoices: the imported history plus everything this app approved or is holding."""
    old = [dict(vendor_id=r["vendor_id"], invoice_number=r["invoice_number"], invoice_date=r["invoice_date"],
                po_number=r["po_number"], amount=float(r["amount_before_tax"]), status=r["status"])
           for r in rows("invoice_history.csv")]
    new = [{k: r[k] for k in ("vendor_id", "invoice_number", "invoice_date", "po_number", "amount", "status")}
           for r in runs() if r["status"] != "Rejected" and r["amount"] is not None]
    return old + new


def review(run_id, status, note, po_number=None):
    """Only a run that is still waiting can be changed."""
    with closing(connect()) as con, con:
        con.execute("UPDATE runs SET status=?, review_note=?, po_number=COALESCE(?, po_number) "
                    "WHERE id=? AND status='Waiting for review'", (status, note, po_number, run_id))


def reset():
    with closing(connect()) as con, con:
        con.execute("DELETE FROM runs")
