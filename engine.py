"""The decision rules. Plain Python, no AI: the same invoice always gets the same answer."""
import re
from difflib import SequenceMatcher

from reader import read_invoice

STAGES = ["Receive file", "Read invoice", "Check completeness", "Validate vendor, maths and duplicates",
          "Match purchase order", "Compare amounts", "Decide"]
APPROVE, REVIEW, REJECT = "Approve", "Human review", "Reject"


def rupees(x):
    if x is None:
        return "not found"
    sign, (whole, dec) = "-" if x < 0 else "", f"{abs(x):.2f}".split(".")
    head, out = whole[:-3], whole[-3:]
    while head:
        out, head = head[-2:] + "," + out, head[:-2]
    return f"{sign}₹{out}" + ("" if dec == "00" else "." + dec)


def norm(s):
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def similar(a, b):
    """0 to 1. Share of the shorter text's words found in the other, or spelling closeness."""
    # Dropping a final "s" lets "flyers" match "flyer".
    wa, wb = ({w.rstrip("s") for w in re.findall(r"[a-z]{3,}", str(x).lower())} for x in (a, b))
    words = len(wa & wb) / min(len(wa), len(wb)) if wa and wb else 0
    return max(words, SequenceMatcher(None, str(a).lower(), str(b).lower()).ratio())


def find_vendor(fields, vendors):
    """Returns (vendor or None, problem or None)."""
    by_gstin = next((v for v in vendors if fields["gstin"] and norm(v["gstin"]) == norm(fields["gstin"])), None)
    name = fields["vendor_name"] or ""
    best = max(vendors, key=lambda v: SequenceMatcher(None, norm(name), norm(v["vendor_name"])).ratio())
    by_name = best if SequenceMatcher(None, norm(name), norm(best["vendor_name"])).ratio() >= 0.85 else None
    if by_gstin and by_name and by_gstin is not by_name:
        return by_gstin, f"The GSTIN belongs to {by_gstin['vendor_name']} but the invoice says {name}"
    if by_gstin and not by_name:
        return by_gstin, f"The GSTIN belongs to {by_gstin['vendor_name']} but the name on the invoice is different"
    return by_gstin or by_name, None


def process(data, filename, ref, ledger, tolerance=2.0, api_key=None):
    """Runs every stage. Yields one dict per stage; the last one carries the full result.

    ref: {"vendors": [...], "pos": [...], "po_lines": [...]}
    ledger: earlier invoices, each with vendor_id, invoice_number, invoice_date, po_number, amount, status
    """
    rejects, reviews = [], []
    f, info, vendor, po = {}, {}, None, None

    def stage(i, status, summary, details=()):
        return {"name": STAGES[i], "status": status, "summary": summary, "details": list(details)}

    def finish():
        decision = REJECT if rejects else REVIEW if reviews else APPROVE
        reasons = rejects + reviews
        if not reasons:
            reasons = [f"Every check passed against {po['po_number']}"]
        out = stage(6, {APPROVE: "pass", REVIEW: "warn", REJECT: "fail"}[decision], decision, reasons)
        out["result"] = {"decision": decision, "reasons": reasons, "fields": f, "info": info,
                         "vendor_id": vendor and vendor["vendor_id"],
                         "vendor_name": vendor["vendor_name"] if vendor else f.get("vendor_name"),
                         "po_number": po and po["po_number"]}
        return out

    # 1. Receive
    if not data.startswith(b"%PDF"):
        reviews.append("The file is not a PDF, so nothing could be checked")
        yield stage(0, "warn", "Not a valid PDF")
        yield finish()
        return
    yield stage(0, "pass", filename, [f"{len(data) / 1024:.0f} KB PDF"])

    # 2. Read
    try:
        f, info = read_invoice(data, api_key)
    except Exception as e:
        reviews.append("The PDF could not be opened. It may be damaged or password-protected")
        yield stage(1, "warn", "Could not open the PDF", [type(e).__name__])
        yield finish()
        return
    pages = f"{info['pages']} page" + ("s" if info["pages"] != 1 else "")
    yield stage(1, "warn" if info["source"] == "scan (unreadable)" else "pass",
                f"{info['reader']}, {info['source']}, {pages}",
                [f"Vendor: {f['vendor_name'] or 'not found'}", f"Invoice number: {f['invoice_number'] or 'not found'}",
                 f"Date: {f['invoice_date'] or 'not found'}", f"PO number: {f['po_number'] or 'not found'}",
                 f"Before tax: {rupees(f['subtotal'])}, total: {rupees(f['total'])}", *info["notes"]])

    # 3. Completeness
    needed = {"vendor name": f["vendor_name"], "invoice number": f["invoice_number"], "invoice date": f["invoice_date"],
              "total": f["total"], "amount before tax": f["subtotal"]}
    missing = [k for k, v in needed.items() if v is None]
    if missing:
        reviews.append("Missing or unreadable: " + ", ".join(missing))
    if info["pages"] > 5:
        reviews.append(f"The PDF has {info['pages']} pages; a person checks anything over 5")
    if f["currency"] not in (None, "INR"):
        reviews.append(f"The invoice is in {f['currency']}; this process only handles INR")
    if info.get("total_not_printed"):
        reviews.append("The total the AI read is not printed on the page")
    notes = [] if f["po_number"] else ["No PO number, so a match will be searched for"]
    ok = not reviews
    yield stage(2, "pass" if ok else "warn", "All critical fields found" if ok else reviews[0], reviews[1:] + notes)

    # 4. Vendor, maths, duplicates
    details, before = [], len(rejects) + len(reviews)
    vendor, problem = find_vendor(f, ref["vendors"])
    if problem:
        reviews.append(problem)
        details.append(problem)
    if vendor is None:
        reviews.append("The vendor is not on the approved list")
        details.append("Vendor: not on the approved list")
    elif vendor["status"] != "Approved":
        rejects.append(f"{vendor['vendor_name']} is marked {vendor['status'].lower()} in the vendor list")
        details.append(f"Vendor: {vendor['status'].lower()}")
    else:
        details.append(f"Vendor: {vendor['vendor_name']} is approved")

    maths = []
    amounts = [x["amount"] for x in f["lines"]]
    if amounts and None not in amounts and f["subtotal"] is not None:
        # Lines may be printed before or including tax, so either total is acceptable.
        if min(abs(sum(amounts) - f["subtotal"]), abs(sum(amounts) - (f["total"] or 0))) > 1:
            maths.append(f"Line items add up to {rupees(sum(amounts))}, not {rupees(f['subtotal'])}")
    for x in f["lines"]:
        if None not in (x["quantity"], x["unit_price"], x["amount"]) and abs(x["quantity"] * x["unit_price"] - x["amount"]) > 1:
            maths.append(f"{x['description']}: quantity times rate is not {rupees(x['amount'])}")
    if f["subtotal"] is not None and f["total"] is not None and abs(f["subtotal"] + (f["tax"] or 0) - f["total"]) > 1:
        maths.append(f"Subtotal plus tax does not equal the total of {rupees(f['total'])}")
    reviews += maths
    if f["total"] is not None:
        details += maths or ["Maths: the totals add up"]

    dup = None
    if vendor:
        mine = [h for h in ledger if h["vendor_id"] == vendor["vendor_id"]]
        same_no = [h for h in mine if f["invoice_number"] and norm(h["invoice_number"]) == norm(f["invoice_number"])]
        close = lambda h: f["subtotal"] is not None and abs(h["amount"] - f["subtotal"]) <= 1
        exact = next((h for h in same_no if close(h)), None)
        twin = next((h for h in mine if close(h) and f["invoice_date"] and h["invoice_date"] == f["invoice_date"]), None)
        if exact:
            dup = (f"Duplicate of {exact['invoice_number']}: same vendor and amount, "
                   + ("and the number only differs in punctuation" if exact["invoice_number"] != f["invoice_number"]
                      else "and the same invoice number"))
            rejects.append(dup)
        elif same_no:
            dup = f"Invoice number {same_no[0]['invoice_number']} was already used for {rupees(same_no[0]['amount'])}"
            reviews.append(dup)
        elif twin:
            dup = f"Possible duplicate of {twin['invoice_number']}: same vendor, date and amount"
            reviews.append(dup)
        details.append(dup or "Duplicates: none found")
    issues = len(rejects) + len(reviews) - before
    yield stage(3, "fail" if rejects else "warn" if issues else "pass",
                f"{issues} issue{'s' if issues != 1 else ''} found" if issues else "Vendor approved, maths correct, no duplicate",
                details)

    # 5. Match PO
    billed = lambda p: sum(h["amount"] for h in ledger if h["po_number"] == p["po_number"] and h["status"] == "Approved")
    lines_of = lambda p: [x for x in ref["po_lines"] if x["po_number"] == p["po_number"]]
    mine = [p for p in ref["pos"] if vendor and p["vendor_id"] == vendor["vendor_id"]]
    details, explicit = [], False
    if f["po_number"]:
        po = next((p for p in ref["pos"] if norm(p["po_number"]) == norm(f["po_number"])), None)
        if po is None:
            reviews.append(f"{f['po_number']} does not exist in the purchase order list")
            details.append(reviews[-1])
        elif vendor and po["vendor_id"] != vendor["vendor_id"]:
            reviews.append(f"{po['po_number']} belongs to a different vendor")
            details.append(reviews[-1])
            po = None
        else:
            explicit = True
            yield stage(4, "pass", f"{po['po_number']}, stated on the invoice", [f"PO value: {rupees(po['po_total'])}"])
    if not explicit:
        scored, text = [], " ".join(x["description"] for x in f["lines"])
        for p in mine:
            left = p["po_total"] - billed(p)
            gap = min(abs((f["subtotal"] or 0) - t) / t for t in (left, p["po_total"]) if t > 0)
            words = max((similar(text, x["description"]) for x in lines_of(p)), default=0) if text else 0
            # Half the score is how close the amount is, half is how well the description fits.
            scored.append((round(50 * max(0, 1 - gap / 0.25) + 50 * words), p))
        scored.sort(key=lambda s: -s[0])
        details += [f"{p['po_number']}: match score {s}/100, {rupees(p['po_total'])}, {lines_of(p)[0]['description']}"
                    for s, p in scored[:3]]
        if scored and scored[0][0] >= 60 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 10):
            po = scored[0][1]
            if not f["po_number"]:
                reviews.append(f"No PO number on the invoice. Best match is {po['po_number']} "
                               f"(score {scored[0][0]}/100); please confirm")
            yield stage(4, "warn", f"Suggested {po['po_number']}, needs confirming", details)
        else:
            if not f["po_number"]:
                reviews.append("No PO number on the invoice and no clear match")
            yield stage(4, "warn", "No reliable match", details)

    # 6. Compare amounts
    if po is None or f["subtotal"] is None:
        yield stage(5, "skip", "Skipped: nothing reliable to compare")
    else:
        issues, notes = [], []
        used, value = billed(po), po["po_total"]
        over = used + f["subtotal"] - value
        pct = 100 * over / value
        details = [f"PO value: {rupees(value)}", f"Already billed: {rupees(used)}",
                   f"This invoice: {rupees(f['subtotal'])}", f"Left on the PO before it: {rupees(value - used)}"]
        if over > 0.5:
            # The tolerance applies to the whole PO, so split invoices cannot each use it.
            text = f"{rupees(over)} ({pct:.1f}%) over {po['po_number']}"
            if pct <= tolerance:
                notes.append(f"{text}, within the {tolerance:g}% tolerance")
            else:
                issues.append(f"{text}; the limit is {tolerance:g}%" + (f". {rupees(used)} was already billed" if used else ""))
        for x in f["lines"]:
            if x["unit_price"] is None:
                continue
            best = max(lines_of(po), key=lambda y: similar(x["description"], y["description"]))
            if similar(x["description"], best["description"]) < 0.5:
                issues.append(f"{x['description']} is not on {po['po_number']}")
            else:
                if x["unit_price"] > best["unit_price"] * (1 + tolerance / 100) + 0.005:
                    issues.append(f"{x['description']}: rate {rupees(x['unit_price'])} against {rupees(best['unit_price'])} on the PO")
                if (x["quantity"] or 0) > best["quantity"]:
                    issues.append(f"{x['description']}: {x['quantity']:g} billed, {best['quantity']:g} ordered")
        if f["invoice_date"] and f["invoice_date"] < po["po_date"]:
            issues.append(f"The invoice is dated before the PO ({po['po_date']})")
        reviews += issues
        yield stage(5, "warn" if issues else "pass", issues[0] if issues else notes[0] if notes else "Within the PO",
                    details + issues[1:])
    yield finish()
