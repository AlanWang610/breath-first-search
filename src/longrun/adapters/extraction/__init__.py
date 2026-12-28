"""Tier 4: a model's reading of an agency's own page (ADR 0062).

The fallback when no ladder answers for a jurisdiction. The page comes from `pages.yaml`
(`pages.py`), its text from `text.py`, the reading from a model the extractor is handed
(`model.py`; the call itself is `agent/extraction.py`). Output carries confidence <= 0.5,
names its publisher and the page, and is marked unverified in the coverage manifest.
HTML or a PDF's text layer; a scan is refused, not read.
"""
