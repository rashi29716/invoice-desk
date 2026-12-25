"""Run with: pytest"""
import csv, io, json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from reportlab.pdfgen import canvas

import reader, store
from engine import process

HERE = Path(__file__).parent


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")


def run(data, name="x.pdf", ledger=None):
    steps = list(process(data, name, store.reference(), store.ledger() if ledger is None else ledger))
    return steps[-1].pop("result"), steps


def pdf(vendor="Kaveri Office Supplies", gstin="29TESTA0001A1Z5", no="K-1", po="PO-2001", rate=260, qty=100, total=None, date="18 Dec 2026"):
    sub = rate * qty
    rows = [vendor, f"GSTIN {gstin}", f"Invoice no. {no}" if no else "", f"Invoice date {date}", f"PO number {po}" if po else "",
            "Description Qty Rate Amount", f"A4 copier paper (ream) {qty} {rate:.2f} {sub:.2f}", f"Subtotal {sub:.2f}",
            f"IGST 18% {sub * .18:.2f}", f"Total payable {total or sub * 1.18:.2f}"]
    buf = io.BytesIO(); c = canvas.Canvas(buf)
    for i, r in enumerate(rows): c.drawString(50, 780 - 20 * i, r)
    c.save(); return buf.getvalue()


@pytest.mark.parametrize("row", list(csv.DictReader(open(HERE / "data/expected_results.csv"))), ids=lambda r: r["file"])
def test_samples(row):
    result, steps = run((HERE / "samples" / row["file"]).read_bytes(), row["file"])
    assert result["decision"] == row["decision"], result["reasons"]
    assert result["po_number"] == row["matched_po"].split()[0]
    assert len(steps) == 7


def test_same_invoice_twice_is_rejected():
    data = (HERE / "samples/01_clean_match.pdf").read_bytes()
    result, steps = run(data)
    store.save("a", result, steps, 1)
    again, _ = run(data)
    assert again["decision"] == "Reject" and "Duplicate" in again["reasons"][0]


def test_split_invoices_cannot_each_use_the_tolerance():
    data = (HERE / "samples/05_small_overage.pdf").read_bytes()
    used = [dict(vendor_id="V005", invoice_number="Z", invoice_date="2026-12-01", po_number="PO-2005", amount=1500, status="Approved")]
    assert run(data, ledger=used)[0]["decision"] == "Human review"


@pytest.mark.parametrize("kw,decision,words", [
    ({}, "Approve", "Every check"),
    (dict(vendor="Quickfix Traders", gstin="27TESTF0006F1Z5", po=""), "Reject", "blocked"),
    (dict(vendor="Unknown Ltd", gstin="00TESTZ0000Z1Z5"), "Human review", "not on the approved list"),
    (dict(vendor="Pinecrest Packaging"), "Human review", "GSTIN belongs to"),
    (dict(po="PO-9999"), "Human review", "does not exist"),
    (dict(po="PO-2003"), "Human review", "different vendor"),
    (dict(no=""), "Human review", "invoice number"),
    (dict(total=99999), "Human review", "does not equal"),
    (dict(rate=300), "Human review", "rate"),
    (dict(date="01 Jan 2026"), "Human review", "dated before"),
])
def test_rules(kw, decision, words):
    result, _ = run(pdf(**kw))
    assert result["decision"] == decision and words in " ".join(result["reasons"])


@pytest.mark.parametrize("data", [b"hello", b"%PDF-1.4 broken"])
def test_bad_files_go_to_a_person(data):
    result, steps = run(data)
    assert result["decision"] == "Human review"
    store.save("bad", result, steps, 0)
    store.ledger()


def test_ai_reader_parses_and_falls_back(monkeypatch):
    reply = dict(vendor_name="Kaveri Office Supplies", invoice_number="K-9", invoice_date="2026-12-18", po_number="PO-2001",
                 subtotal=26000, tax=4680, total="30,680.00", lines=[dict(description="A4 copier paper", quantity=100, unit_price=260, amount=26000)])
    client = NS(messages=NS(create=lambda **k: NS(content=[NS(type="text", text="```json\n" + json.dumps(reply) + "\n```")])))
    assert reader.read_with_ai(b"%PDF", "k", client)["total"] == 30680
    monkeypatch.setattr(reader, "read_with_ai", lambda *a: 1 / 0)
    fields, info = reader.read_invoice(pdf(), "k")
    assert fields["total"] == 30680 and info["reader"] == "Built-in reader" and info["notes"]
