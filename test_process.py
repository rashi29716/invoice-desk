"""Run with: pytest"""
import csv, io, json
from pathlib import Path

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


@pytest.mark.parametrize("row", [r for r in csv.DictReader(open(HERE / "data/expected_results.csv")) if not r["file"].startswith("07")], ids=lambda r: r["file"])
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


LETTER = dict(vendor_name="Lotus Print Works", gstin="29TESTG0007G1Z5", invoice_number="LPW/0459", invoice_date="2026-12-17",
              po_number="P.O. 2008", currency="INR", subtotal=53000, tax=9540, total="62,540", tax_rate=18,
              lines=[dict(description="product catalogues", quantity=500, unit_price=90, amount=45000),
                     dict(description="flyers", quantity=2000, unit_price=4, amount=8000)])


def test_messy_letter_needs_ai(monkeypatch):
    data = (HERE / "samples/07_messy_letter.pdf").read_bytes()
    assert run(data)[0]["decision"] == "Human review"
    monkeypatch.setattr(reader, "ask_gemini", lambda *a: json.dumps(LETTER))
    result = list(process(data, "x", store.reference(), store.ledger(), api_key="k"))[-1]["result"]
    assert (result["decision"], result["po_number"]) == ("Approve", "PO-2008"), result["reasons"]
    monkeypatch.setattr(reader, "ask_gemini", lambda *a: json.dumps(LETTER | dict(subtotal=52000, tax=9360, total=61360)))
    result = list(process(data, "x", store.reference(), store.ledger(), api_key="k"))[-1]["result"]
    assert result["decision"] == "Human review" and "not printed" in " ".join(result["reasons"])


def test_falls_back_when_gemini_fails(monkeypatch):
    monkeypatch.setattr(reader, "ask_gemini", lambda *a: 1 / 0)
    fields, info = reader.read_invoice(pdf(), "k")
    assert fields["total"] == 30680 and info["reader"] == "Built-in reader" and "unavailable" in info["notes"][0]


def test_gemini_request_shape_and_second_model(monkeypatch):
    """Runs Google's real library against a pretend server that says the first model is busy."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class Fake(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            busy = "gemini-3.8-flash" in self.path
            body = {"error": {"code": 429, "message": "busy", "status": "RESOURCE_EXHAUSTED"}} if busy else {
                "candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(LETTER)}]}}]}
            out = json.dumps(body).encode()
            self.send_response(429 if busy else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    try:
        assert reader.read_with_ai(pdf(), "fake-key")["po_number"] == "PO-2008"
    finally:
        server.shutdown()
    assert "gemini-3.8-flash:generateContent" in seen[0][0] and "gemini-3.5-flash-lite" in seen[-1][0]
    part = seen[0][1]["contents"][0]["parts"][0]["inlineData"]
    assert "application/pdf" in part.values() and part["data"].startswith("JVBER")
