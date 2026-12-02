#!/usr/bin/env python3
"""Hourly live health checks for the SAIS directory."""
import json
import os
import sys
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

BASE = "https://directory.somersetanimalinformationservices.com"
API = "https://script.google.com/macros/s/AKfycbzk8c1UV6PT-SvZho7QAbBQjjV0HLoQk6s-FUX3SkIQbVN3khrLjZBjmZ2zfUmlQgUP/exec"

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "SAIS-Directory-Monitor/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError(f"{url} returned HTTP {response.status}")
        return response.read().decode("utf-8")

def main():
    data = json.loads(get(API))
    # Match the generator's accepted Apps Script response formats:
    # a raw list, or an object containing "businesses" or "data".
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        status = str(data.get("status", "")).strip().lower()
        if status and status not in {"success", "ok"}:
            raise RuntimeError(f"Apps Script reported status: {status}")
        records = data.get("businesses") or data.get("data") or []
    else:
        records = []
    if not isinstance(records, list) or not records:
        preview = json.dumps(data, ensure_ascii=False)[:400]
        raise RuntimeError(f"Apps Script response contains no business records. Response: {preview}")

    def field(record, *names):
        normalise = lambda value: "".join(ch for ch in str(value).lower() if ch.isalnum())
        lookup = {normalise(k): v for k, v in record.items()}
        for name in names:
            value = lookup.get(normalise(name))
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    active = [b for b in records if isinstance(b, dict) and field(b, "Active").lower() in {"yes", "true", "1", "active"}]
    ids = [field(b, "Business ID", "BusinessID", "SAIS ID", "ID").upper() for b in active]
    if not active:
        raise RuntimeError("Apps Script returned zero active listings")
    if any(not x for x in ids):
        raise RuntimeError("At least one active listing has no Business ID")
    if len(ids) != len(set(ids)):
        raise RuntimeError("Duplicate active Business IDs in Apps Script response")

    sitemap = ET.fromstring(get(BASE + "/sitemap.xml"))
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = [e.text.strip() for e in sitemap.findall(".//sm:loc", ns) if e.text]
    business_urls = [u for u in urls if "/business/" in u]
    actual = {u.rstrip("/") for u in business_urls}
    if len(business_urls) != len(active):
        raise RuntimeError(f"Sitemap has {len(business_urls)} business URLs but Apps Script has {len(active)} active records")

    # Spreadsheet Directory Link values can retain older slugs. Verify
    # generated pages by their stable SAIS Business ID instead of comparing
    # those legacy links literally with the current canonical sitemap URLs.
    missing_ids = [
        bid for bid in ids
        if not any(f"/{bid.lower()}-" in url.lower() or url.lower().endswith(f"/{bid.lower()}") for url in actual)
    ]
    if missing_ids:
        raise RuntimeError("Active Business IDs missing from sitemap: " + ", ".join(missing_ids[:8]))

    # Check homepage, interactive search/filter controls, live results and a sample of business pages.
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        response = page.goto(BASE + "/", wait_until="networkidle", timeout=60000)
        if not response or response.status != 200:
            raise RuntimeError(f"Homepage did not return HTTP 200 (got {response.status if response else 'no response'})")
        for selector in ["#search", "#categoryFilter", "#locationFilter", "#clearButton", "#directoryGrid"]:
            if page.locator(selector).count() != 1:
                raise RuntimeError(f"Homepage missing expected control: {selector}")
        page.wait_for_function("document.querySelector('#directoryGrid') && document.querySelector('#directoryGrid').children.length > 0", timeout=45000)
        initial_count = page.locator("#directoryGrid .business-card").count()
        if initial_count == 0:
            # Keep compatibility with card class changes; ensure at least one visible listing card.
            initial_count = page.locator("#directoryGrid").locator("> *").count()
        if initial_count == 0:
            raise RuntimeError("Directory loaded but no business cards appeared")

        page.locator("#search").fill("sais-monitor-no-match-928374")
        page.wait_for_timeout(700)
        if page.locator("#directoryGrid").locator("> *").count() != 0 and page.locator("#emptyState").is_hidden():
            raise RuntimeError("Search did not filter the directory to no results")
        page.locator("#clearButton").click()
        page.wait_for_timeout(500)
        if page.locator("#directoryGrid").locator("> *").count() == 0:
            raise RuntimeError("Clear filters did not restore directory results")
        if page.locator("#categoryFilter option").count() < 2:
            raise RuntimeError("Category filter has no populated categories")
        browser.close()

    sample = list(dict.fromkeys(business_urls))[:10]
    for url in sample:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "SAIS-Directory-Monitor/1.0"}), timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"Business page failed: {url} HTTP {response.status}")
            body = response.read(5000).decode("utf-8", errors="replace")
            if "<html" not in body.lower():
                raise RuntimeError(f"Business page does not look like HTML: {url}")

    print(f"MONITOR OK: {len(records)} total API records; {len(active)} active; {len(records)-len(active)} inactive.")
    print(f"MONITOR OK: {len(business_urls)} business URLs in sitemap; homepage/search/filters/clear tested; {len(sample)} business pages returned HTTP 200.")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"MONITOR FAILED: {exc}", file=sys.stderr)
        raise
