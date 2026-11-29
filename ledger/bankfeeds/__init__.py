"""Bank feed (optional feature "bank_feeds", decision D32-bankfeeds).

Lines from the HOA's bank arrive two ways: SimpleFIN Bridge (``simplefin.py``,
``feed.py``; D113, replacing Teller) or a statement file the bank lets anyone
download (CSV, Excel, OFX/QFX or a PDF read by Gemini: ``imports.py``, with a
preview, batches and their reversal in ``reversal.py``). They are stored
append-only as ``BankTransaction`` rows and matched to the cash book (deposits, vendor
payments, returned payments) by a person (``matching.py``); confirmed matches
are pre-ticked on the monthly reconciliation. Nothing is ever posted to the
ledger from the feed.

Never stored: full account or routing numbers (last four digits only), the
SimpleFIN Access URL outside Keys and connections (sealed there), or
descriptions in audit metadata.
"""
