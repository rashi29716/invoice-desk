# Invoice desk

Takes a vendor invoice PDF, checks it against vendors, purchase orders and past invoices, and decides: approve, reject or send to a person. Every step and reason is shown and saved.

## How it works

1. **Receive file**: accepts a PDF.
2. **Read invoice**: digital text or a scan (OCR). Uses Gemini if an API key is set, otherwise a built-in reader. If Gemini is unavailable, the built-in reader takes over.
3. **Check completeness**: vendor, number, date, total and pre-tax amount must be present.
4. **Validate**: approved vendor, correct maths, no duplicate.
5. **Match purchase order**: by PO number, or by amount and description if there is none.
6. **Compare amounts**: against what is left on the PO, plus rates and quantities per line.
7. **Decide**: any hard failure rejects, any doubt goes to a person, otherwise it is approved.

AI only reads the document. Fixed rules in `engine.py` make the decision, so the same invoice and records always give the same answer.

## Assumptions

- Amounts are compared before tax, in INR only. Dates are day first.
- Up to 2% over is allowed, on the whole PO rather than on each invoice.
- An invoice without a PO number is never approved automatically.
- Only approved invoices use up a PO.

## Limits

- The built-in reader expects common labels and table layouts. Unusual layouts need the AI reader.
- Invoices over 5 pages always go to a person.
- Runs are stored in a local SQLite file, which a hosted app can lose when it restarts.
- There is no login, and Google may use what is sent on its free plan. Use made-up invoices only.

## Run it

    pip install -r requirements.txt
    streamlit run app.py

Reading scans without AI also needs [Tesseract](https://github.com/tesseract-ocr/tesseract). To use the AI reader, set `GEMINI_API_KEY` as an environment variable or Streamlit secret.

Tests: `pip install pytest reportlab`, then `pytest`.
