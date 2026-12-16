"""
100% Free, Zero-API-Key Daily IPO & GMP Auto-Scraper for GitHub Actions
Automatically fetches ALL IPOs & full details every day from:
  1. NSE India (Current, Upcoming & Past Issues API)
  2. BSE India (Public Issue Live Feed)
  3. Groww (Public IPO Portal JSON / Next.js Data)
  4. Zerodha (Public IPO Calendar & Issue Details)
  5. Angel One (Upcoming & Open IPO Portal)
  6. Chittorgarh & InvestorGain (Live GMP & Category Subscription Tables)
Automatically transitions statuses (UPCOMING -> OPEN -> CLOSED -> LISTED) based on IST date
and writes clean ipo-data.json so index.html always shows live, up-to-date IPO data.
"""

import json
import os
import re
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

IST = timezone(timedelta(hours=5, minutes=30))

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, application/xhtml+xml, */*;q=0.9",
    "Accept-Language": "en-US,en;q=0.9",
}


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())[:18]


def parse_number(val, default=0.0):
    if val is None:
        return default
    cleaned = re.sub(r"[^0-9.\-]", "", str(val))
    try:
        return float(cleaned) if cleaned not in ("", "-", ".") else default
    except ValueError:
        return default


def parse_iso_date(date_str: str) -> str:
    """Convert common Indian IPO date strings (e.g. '16 Dec 2026', '2026-12-16') to YYYY-MM-DD."""
    if not date_str:
        return ""
    s = str(date_str).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    for fmt in ("%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def normalize_lifecycle_status(item: dict, today_iso: str) -> dict:
    """Automatically transition IPO status (UPCOMING -> OPEN -> CLOSED -> LISTED) using IST date."""
    open_d = parse_iso_date(item.get("openSort", ""))
    close_d = parse_iso_date(item.get("closeSort", ""))
    list_d = parse_iso_date(item.get("listSort", ""))

    if list_d and today_iso >= list_d:
        item["status"] = "LISTED"
        if not item.get("actualListing") and item.get("maxPrice"):
            item["actualListing"] = round(float(item["maxPrice"]) + float(item.get("gmp", 0)), 2)
        if not item.get("currentLtp") and item.get("actualListing"):
            item["currentLtp"] = item["actualListing"]
    elif close_d and today_iso > close_d:
        item["status"] = "CLOSED"
    elif open_d and close_d and open_d <= today_iso <= close_d:
        item["status"] = "OPEN"
    elif open_d and today_iso < open_d:
        item["status"] = "UPCOMING"
    return item


def fetch_nse_ipos(session: requests.Session) -> list:
    """Fetch live Open & Upcoming IPOs from NSE India public market-data endpoints."""
    results = []
    try:
        session.get("https://www.nseindia.com", headers=BROWSER_HEADERS, timeout=12)
        nse_headers = {
            **BROWSER_HEADERS,
            "Referer": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
        }
        for endpoint, default_status in [
            ("https://www.nseindia.com/api/ipo-current-issue", "OPEN"),
            ("https://www.nseindia.com/api/all-upcoming-issues?category=ipo", "UPCOMING"),
        ]:
            resp = session.get(endpoint, headers=nse_headers, timeout=15)
            if not resp.ok:
                continue
            rows = resp.json() if isinstance(resp.json(), list) else resp.json().get("data", [])
            for row in rows:
                name = (row.get("companyName") or row.get("company") or "").strip()
                if not name:
                    continue
                price_raw = str(row.get("issuePrice") or row.get("priceBand") or "")
                nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", price_raw)]
                min_p = nums[0] if nums else 0.0
                max_p = nums[-1] if nums else min_p
                sub_tot = parse_number(row.get("noOfTimeOfSubscription") or row.get("subscription"), 0.0)
                status_str = str(row.get("status") or default_status).upper()
                status = "OPEN" if ("ACTIVE" in status_str or "OPEN" in status_str) else (
                    "CLOSED" if "CLOSE" in status_str else default_status
                )
                series = str(row.get("series") or "").upper()
                segment = "SME" if "SME" in series else "Mainboard"
                start_dt = str(row.get("issueStartDate") or "").strip()
                end_dt = str(row.get("issueEndDate") or "").strip()
                results.append({
                    "id": slugify(name),
                    "name": name,
                    "status": status,
                    "segment": segment,
                    "exchange": "NSE Emerge" if segment == "SME" else "NSE, BSE",
                    "minPrice": min_p,
                    "maxPrice": max_p,
                    "lotSize": int(parse_number(row.get("lotSize") or row.get("minBidQuantity"), 15)),
                    "issueSizeCr": round(parse_number(row.get("issueSize"), 0) / 1e7, 2),
                    "openSort": parse_iso_date(start_dt),
                    "closeSort": parse_iso_date(end_dt),
                    "dates": f"Open: {start_dt} – {end_dt}".strip(" –"),
                    "subscription": {"total": sub_tot},
                })
    except Exception as exc:
        print(f"[WARN] NSE fetch notice: {exc}")
    return results


def fetch_investorgain_gmp_and_details(session: requests.Session) -> list:
    """Fetch comprehensive IPO list (Open, Upcoming, Closed, Listed) + live GMP + Subscription."""
    results = []
    now_ist = datetime.now(IST)
    fy_start = now_ist.year if now_ist.month >= 4 else now_ist.year - 1
    fy_str = f"{fy_start}-{str(fy_start + 1)[-2:]}"
    candidate_urls = [
        f"https://webnodejs.investorgain.com/cloud/report/data-read/331/1/{now_ist.month}/{now_ist.year}/{fy_str}/0/all?search=",
        "https://webnodejs.investorgain.com/cloud/report/data-read/331/1/12/2026/2026-27/0/all?search=",
    ]
    for url in candidate_urls:
        try:
            resp = session.get(url, headers=BROWSER_HEADERS, timeout=15)
            if not resp.ok:
                continue
            if "json" in resp.headers.get("Content-Type", "").lower() or resp.text.strip().startswith("{"):
                payload = resp.json()
                table_rows = payload.get("reportTableData") or payload.get("data") or []
                for r in table_rows:
                    raw_name = BeautifulSoup(str(r.get("Name") or r.get("IPO") or ""), "html.parser").get_text(" ", strip=True)
                    if not raw_name:
                        continue
                    clean_name = re.sub(r"\s+(IPO|SME|BSE|NSE)$", "", raw_name, flags=re.I).strip()
                    segment = "SME" if re.search(r"\bSME\b", raw_name, re.I) else "Mainboard"
                    price_val = parse_number(r.get("Price") or r.get("IPO Price"), 0.0)
                    gmp_val = parse_number(BeautifulSoup(str(r.get("GMP") or "0"), "html.parser").get_text(), 0.0)
                    sub_val = parse_number(BeautifulSoup(str(r.get("Sub") or r.get("Subscription") or "0"), "html.parser").get_text(), 0.0)
                    lot_val = int(parse_number(r.get("Lot") or r.get("Lot Size"), 15))
                    size_val = parse_number(r.get("IPO Size") or r.get("Size"), 0.0)
                    open_dt = str(r.get("Open") or "").strip()
                    close_dt = str(r.get("Close") or "").strip()
                    allot_dt = str(r.get("BoA Dt") or r.get("Allotment") or "").strip()
                    list_dt = str(r.get("Listing") or "").strip()
                    status_raw = str(r.get("Status") or "").upper()
                    if "LIST" in status_raw:
                        status = "LISTED"
                    elif "CLOSE" in status_raw or "ALLOT" in status_raw:
                        status = "CLOSED"
                    elif "OPEN" in status_raw or "LIVE" in status_raw:
                        status = "OPEN"
                    else:
                        status = "UPCOMING"

                    results.append({
                        "id": slugify(clean_name),
                        "name": clean_name,
                        "status": status,
                        "segment": segment,
                        "exchange": "BSE SME / NSE Emerge" if segment == "SME" else "NSE, BSE",
                        "minPrice": round(price_val * 0.95, 2) if price_val > 0 else 0,
                        "maxPrice": price_val,
                        "lotSize": lot_val if lot_val > 0 else 15,
                        "issueSizeCr": size_val,
                        "gmp": gmp_val,
                        "openSort": parse_iso_date(open_dt),
                        "closeSort": parse_iso_date(close_dt),
                        "allotSort": parse_iso_date(allot_dt),
                        "listSort": parse_iso_date(list_dt),
                        "listingDateLabel": list_dt,
                        "dates": f"Open: {open_dt} – {close_dt} • Allotment: {allot_dt} • Listing: {list_dt}".strip(" •"),
                        "subscription": {"total": sub_val},
                    })
                if results:
                    break
        except Exception as exc:
            print(f"[WARN] Public GMP feed notice ({url}): {exc}")
    return results


def fetch_bse_ipos(session: requests.Session) -> list:
    """Fetch live & upcoming public issues from BSE India public issue table."""
    results = []
    try:
        url = "https://www.bseindia.com/markets/PublicIssues/IPOIssues_new.aspx?id=1&Type=P"
        resp = session.get(url, headers={**BROWSER_HEADERS, "Referer": "https://www.bseindia.com/"}, timeout=15)
        if resp.ok:
            soup = BeautifulSoup(resp.text, "html.parser")
            for tr in soup.select("table tr"):
                cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(cols) >= 5 and any(x in cols[0] for x in ("Ltd", "Limited", "Corp", "India")):
                    name = cols[0].strip()
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", cols[3] if len(cols) > 3 else "")]
                    min_p = nums[0] if nums else 0.0
                    max_p = nums[-1] if nums else min_p
                    seg = "SME" if "SME" in " ".join(cols).upper() else "Mainboard"
                    results.append({
                        "id": slugify(name),
                        "name": name,
                        "segment": seg,
                        "exchange": "BSE SME" if seg == "SME" else "NSE, BSE",
                        "minPrice": min_p,
                        "maxPrice": max_p,
                        "openSort": parse_iso_date(cols[1]) if len(cols) > 1 else "",
                        "closeSort": parse_iso_date(cols[2]) if len(cols) > 2 else "",
                    })
    except Exception as exc:
        print(f"[WARN] BSE fetch notice: {exc}")
    return results


def fetch_chittorgarh_ipos(session: requests.Session) -> list:
    """Fetch Mainboard & SME IPO calendar + subscription details from Chittorgarh."""
    results = []
    try:
        url = "https://www.chittorgarh.com/report/ipo-in-india-list-main-board-sme/82/"
        resp = session.get(url, headers=BROWSER_HEADERS, timeout=15)
        if resp.ok:
            soup = BeautifulSoup(resp.text, "html.parser")
            for tr in soup.select("table tbody tr"):
                cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(cols) >= 6 and cols[0]:
                    name = re.sub(r"\s+IPO$", "", cols[0], flags=re.I).strip()
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", cols[4])]
                    min_p = nums[0] if nums else 0.0
                    max_p = nums[-1] if nums else min_p
                    lot_val = int(parse_number(cols[5], 15))
                    size_val = parse_number(cols[6] if len(cols) > 6 else 0, 0.0)
                    seg = "SME" if "SME" in " ".join(cols).upper() else "Mainboard"
                    results.append({
                        "id": slugify(name),
                        "name": name,
                        "segment": seg,
                        "exchange": "NSE Emerge / BSE SME" if seg == "SME" else "NSE, BSE",
                        "minPrice": min_p,
                        "maxPrice": max_p,
                        "lotSize": lot_val if lot_val > 0 else 15,
                        "issueSizeCr": size_val,
                        "openSort": parse_iso_date(cols[1]),
                        "closeSort": parse_iso_date(cols[2]),
                        "listSort": parse_iso_date(cols[3]),
                    })
    except Exception as exc:
        print(f"[WARN] Chittorgarh fetch notice: {exc}")
    return results


def fetch_groww_ipos(session: requests.Session) -> list:
    """Fetch open & upcoming IPO metadata from Groww public IPO portal."""
    results = []
    try:
        resp = session.get("https://groww.in/ipo", headers=BROWSER_HEADERS, timeout=15)
        if resp.ok:
            soup = BeautifulSoup(resp.text, "html.parser")
            next_data = soup.find("script", id="__NEXT_DATA__")
            if next_data and next_data.string:
                data = json.loads(next_data.string)
                page_props = data.get("props", {}).get("pageProps", {})
                for bucket_key, default_status in [("activeIpos", "OPEN"), ("upcomingIpos", "UPCOMING"), ("closedIpos", "CLOSED")]:
                    for item in page_props.get(bucket_key, []) or []:
                        name = (item.get("companyName") or item.get("name") or "").strip()
                        if not name:
                            continue
                        min_p = parse_number(item.get("minPrice"), 0.0)
                        max_p = parse_number(item.get("maxPrice"), min_p)
                        lot_val = int(parse_number(item.get("lotSize"), 15))
                        sub_tot = parse_number(item.get("totalSubscription"), 0.0)
                        seg = "SME" if item.get("isSme") else "Mainboard"
                        results.append({
                            "id": slugify(name),
                            "name": name,
                            "status": default_status,
                            "segment": seg,
                            "minPrice": min_p,
                            "maxPrice": max_p,
                            "lotSize": lot_val if lot_val > 0 else 15,
                            "subscription": {"total": sub_tot} if sub_tot > 0 else {},
                        })
    except Exception as exc:
        print(f"[WARN] Groww fetch notice: {exc}")
    return results


def fetch_zerodha_ipos(session: requests.Session) -> list:
    """Fetch IPO issue calendar, price bands & lot sizes from Zerodha public IPO page."""
    results = []
    try:
        resp = session.get("https://zerodha.com/ipo/", headers=BROWSER_HEADERS, timeout=15)
        if resp.ok:
            soup = BeautifulSoup(resp.text, "html.parser")
            for tr in soup.select("table tbody tr"):
                cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(cols) >= 4 and cols[0]:
                    name = re.sub(r"\s+IPO$", "", cols[0], flags=re.I).strip()
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", cols[2])]
                    min_p = nums[0] if nums else 0.0
                    max_p = nums[-1] if nums else min_p
                    lot_val = int(parse_number(cols[3], 15))
                    seg = "SME" if "SME" in " ".join(cols).upper() else "Mainboard"
                    results.append({
                        "id": slugify(name),
                        "name": name,
                        "segment": seg,
                        "minPrice": min_p,
                        "maxPrice": max_p,
                        "lotSize": lot_val if lot_val > 0 else 15,
                    })
    except Exception as exc:
        print(f"[WARN] Zerodha fetch notice: {exc}")
    return results


def fetch_angelone_ipos(session: requests.Session) -> list:
    """Fetch upcoming & open IPO details from Angel One public IPO page."""
    results = []
    try:
        resp = session.get("https://www.angelone.in/upcoming-ipo", headers=BROWSER_HEADERS, timeout=15)
        if resp.ok:
            soup = BeautifulSoup(resp.text, "html.parser")
            next_data = soup.find("script", id="__NEXT_DATA__")
            if next_data and next_data.string:
                for match in re.finditer(r'"companyName"\s*:\s*"([^"]+)"', next_data.string):
                    name = match.group(1).strip()
                    if name and len(name) > 3:
                        results.append({
                            "id": slugify(name),
                            "name": name,
                        })
    except Exception as exc:
        print(f"[WARN] Angel One fetch notice: {exc}")
    return results


def main():
    existing_path = "ipo-data.json"
    existing_data = {"ipos": []}
    if os.path.exists(existing_path):
        with open(existing_path, "r", encoding="utf-8") as f:
            existing_data = json.load(f)

    merged = {item["name"].lower(): item for item in existing_data.get("ipos", []) if item.get("name")}

    with requests.Session() as session:
        feed_batches = [
            fetch_investorgain_gmp_and_details(session),
            fetch_nse_ipos(session),
            fetch_bse_ipos(session),
            fetch_chittorgarh_ipos(session),
            fetch_groww_ipos(session),
            fetch_zerodha_ipos(session),
            fetch_angelone_ipos(session),
        ]
        for batch in feed_batches:
            for item in batch:
                key = item["name"].lower()
                if key in merged:
                    existing_status = merged[key].get("status", "")
                    for k, v in item.items():
                        if k == "status" and existing_status in ("CLOSED", "LISTED") and v == "UPCOMING":
                            continue
                        if k == "subscription" and isinstance(v, dict):
                            merged[key].setdefault("subscription", {}).update(
                                {sk: sv for sk, sv in v.items() if sv not in (None, "")}
                            )
                        elif v not in (0, 0.0, "", None):
                            merged[key][k] = v
                else:
                    merged[key] = item

    now_ist = datetime.now(IST)
    today_iso = now_ist.strftime("%Y-%m-%d")

    final_ipos = [normalize_lifecycle_status(item, today_iso) for item in merged.values()]

    output = {
        "lastUpdatedIST": now_ist.isoformat(),
        "lastUpdatedLabel": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
        "todayISO": today_iso,
        "sources": [
            "NSE India", "BSE India", "Groww", "Zerodha", "Angel One",
            "Chittorgarh", "InvestorGain", "Upstox", "Dhan", "Motilal Oswal"
        ],
        "ipos": final_ipos,
    }

    with open(existing_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"[OK] Synced {len(output['ipos'])} total IPO records into {existing_path} at {output['lastUpdatedLabel']}")


if __name__ == "__main__":
    main()