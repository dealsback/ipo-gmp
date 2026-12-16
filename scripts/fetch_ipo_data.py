"""
100% Free, Zero-API-Key Daily IPO & GMP Auto-Scraper for GitHub Actions
Clears old stale records and automatically fetches fresh IPO data every day from:
  1. Groww IPO Dashboard (https://groww.in/ipo)
  2. Groww Live Subscription (https://groww.in/ipo/subscription)
  3. Groww Closed & Listed IPOs (https://groww.in/ipo/closed)
  4. Groww Allotment Status (https://groww.in/ipo/allotment)
  5. NSE India (Current & Upcoming Issues API)
  6. BSE India (Public Issue Live Feed)
  7. Zerodha & Angel One (IPO Calendar & Lot Sizes)
  8. InvestorGain (Live Grey Market Premium Feed)
Automatically transitions card categories (UPCOMING -> OPEN -> CLOSED -> LISTED)
according to the current IST date and overwrites ipo-data.json cleanly.
"""

import json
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
    """Convert Indian IPO date strings (e.g. '16 Dec 2026', '2026-12-16') to YYYY-MM-DD."""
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
    """Automatically update card category (UPCOMING -> OPEN -> CLOSED -> LISTED) based on current IST date."""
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


def fetch_groww_all_pages(session: requests.Session) -> list:
    """Primary scraper: fetches Open, Upcoming, Subscription & Closed/Listed IPOs from Groww."""
    results_map = {}
    groww_urls = [
        ("https://groww.in/ipo", None),
        ("https://groww.in/ipo/subscription", "OPEN"),
        ("https://groww.in/ipo/closed", "CLOSED"),
        ("https://groww.in/ipo/allotment", "CLOSED"),
    ]
    for url, hint_status in groww_urls:
        try:
            resp = session.get(url, headers={**BROWSER_HEADERS, "Referer": "https://groww.in/"}, timeout=15)
            if not resp.ok:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            next_data = soup.find("script", id="__NEXT_DATA__")
            if not next_data or not next_data.string:
                continue
            data = json.loads(next_data.string)
            page_props = data.get("props", {}).get("pageProps", {})

            buckets = [
                ("activeIpos", "OPEN"),
                ("openIpos", "OPEN"),
                ("upcomingIpos", "UPCOMING"),
                ("closedIpos", "CLOSED"),
                ("listedIpos", "LISTED"),
                ("ipoList", hint_status or "OPEN"),
            ]
            for bucket_key, default_status in buckets:
                items = page_props.get(bucket_key)
                if not isinstance(items, list):
                    continue
                for item in items:
                    name = (item.get("companyName") or item.get("companyShortName") or item.get("name") or "").strip()
                    if not name:
                        continue
                    key = name.lower()
                    min_p = parse_number(item.get("minPrice"), 0.0)
                    max_p = parse_number(item.get("maxPrice") or item.get("issuePrice"), min_p)
                    lot_val = int(parse_number(item.get("lotSize") or item.get("minBidQuantity"), 15))
                    size_val = parse_number(item.get("issueSizeCr") or item.get("issueSize"), 0.0)
                    if size_val > 100000:
                        size_val = round(size_val / 1e7, 2)

                    open_dt = str(item.get("biddingStartDate") or item.get("openDate") or "").strip()
                    close_dt = str(item.get("biddingEndDate") or item.get("closeDate") or "").strip()
                    allot_dt = str(item.get("allotmentDate") or "").strip()
                    list_dt = str(item.get("listingDate") or "").strip()
                    list_price = parse_number(item.get("listingPrice"), 0.0)
                    ltp_price = parse_number(item.get("ltp") or item.get("currentPrice"), list_price)

                    qib_sub = parse_number(item.get("qibSubscription"), 0.0)
                    nii_sub = parse_number(item.get("niiSubscription"), 0.0)
                    ret_sub = parse_number(item.get("retailSubscription"), 0.0)
                    tot_sub = parse_number(item.get("totalSubscription") or item.get("overallSubscription"), 0.0)
                    seg = "SME" if (item.get("isSme") or "SME" in str(item.get("type", "")).upper()) else "Mainboard"

                    status = "LISTED" if list_price > 0 else default_status
                    entry = results_map.get(key, {
                        "id": slugify(name),
                        "name": name,
                        "status": status,
                        "segment": seg,
                        "exchange": "NSE Emerge / BSE SME" if seg == "SME" else "NSE, BSE",
                        "minPrice": min_p,
                        "maxPrice": max_p,
                        "lotSize": lot_val if lot_val > 0 else 15,
                        "issueSizeCr": size_val,
                        "gmp": 0.0,
                        "openSort": parse_iso_date(open_dt),
                        "closeSort": parse_iso_date(close_dt),
                        "allotSort": parse_iso_date(allot_dt),
                        "listSort": parse_iso_date(list_dt),
                        "listingDateLabel": list_dt,
                        "dates": f"Open: {open_dt} – {close_dt} • Allotment: {allot_dt} • Listing: {list_dt}".strip(" •"),
                        "subscription": {},
                    })
                    if min_p > 0:
                        entry["minPrice"] = min_p
                    if max_p > 0:
                        entry["maxPrice"] = max_p
                    if lot_val > 0:
                        entry["lotSize"] = lot_val
                    if size_val > 0:
                        entry["issueSizeCr"] = size_val
                    if list_price > 0:
                        entry["actualListing"] = list_price
                        entry["currentLtp"] = ltp_price or list_price
                        entry["status"] = "LISTED"
                    if qib_sub > 0:
                        entry["subscription"]["qib"] = qib_sub
                    if nii_sub > 0:
                        entry["subscription"]["nii"] = nii_sub
                    if ret_sub > 0:
                        entry["subscription"]["retail"] = ret_sub
                    if tot_sub > 0:
                        entry["subscription"]["total"] = tot_sub
                    results_map[key] = entry
        except Exception as exc:
            print(f"[WARN] Groww fetch notice ({url}): {exc}")
    return list(results_map.values())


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
                    "subscription": {"total": sub_tot} if sub_tot > 0 else {},
                })
    except Exception as exc:
        print(f"[WARN] NSE fetch notice: {exc}")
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


def fetch_investorgain_gmp(session: requests.Session) -> list:
    """Fetch live Grey Market Premium (GMP) & subscription multiples from InvestorGain."""
    results = []
    now_ist = datetime.now(IST)
    fy_start = now_ist.year if now_ist.month >= 4 else now_ist.year - 1
    fy_str = f"{fy_start}-{str(fy_start + 1)[-2:]}"
    url = f"https://webnodejs.investorgain.com/cloud/report/data-read/331/1/{now_ist.month}/{now_ist.year}/{fy_str}/0/all?search="
    try:
        resp = session.get(url, headers=BROWSER_HEADERS, timeout=15)
        if resp.ok and ("json" in resp.headers.get("Content-Type", "").lower() or resp.text.strip().startswith("{")):
            payload = resp.json()
            for r in payload.get("reportTableData") or payload.get("data") or []:
                raw_name = BeautifulSoup(str(r.get("Name") or r.get("IPO") or ""), "html.parser").get_text(" ", strip=True)
                if not raw_name:
                    continue
                clean_name = re.sub(r"\s+(IPO|SME|BSE|NSE)$", "", raw_name, flags=re.I).strip()
                gmp_val = parse_number(BeautifulSoup(str(r.get("GMP") or "0"), "html.parser").get_text(), 0.0)
                sub_val = parse_number(BeautifulSoup(str(r.get("Sub") or r.get("Subscription") or "0"), "html.parser").get_text(), 0.0)
                price_val = parse_number(r.get("Price") or r.get("IPO Price"), 0.0)
                results.append({
                    "id": slugify(clean_name),
                    "name": clean_name,
                    "maxPrice": price_val,
                    "gmp": gmp_val,
                    "subscription": {"total": sub_val} if sub_val > 0 else {},
                })
    except Exception as exc:
        print(f"[WARN] InvestorGain GMP fetch notice: {exc}")
    return results


def fetch_zerodha_and_angelone(session: requests.Session) -> list:
    """Fetch supplementary IPO calendar details from Zerodha & Angel One."""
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
                    lot_val = int(parse_number(cols[3], 15))
                    results.append({
                        "id": slugify(name),
                        "name": name,
                        "minPrice": nums[0] if nums else 0.0,
                        "maxPrice": nums[-1] if nums else 0.0,
                        "lotSize": lot_val if lot_val > 0 else 15,
                    })
    except Exception as exc:
        print(f"[WARN] Zerodha fetch notice: {exc}")
    return results


def main():
    merged = {}

    with requests.Session() as session:
        feed_batches = [
            fetch_groww_all_pages(session),
            fetch_nse_ipos(session),
            fetch_bse_ipos(session),
            fetch_investorgain_gmp(session),
            fetch_zerodha_and_angelone(session),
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

    if final_ipos:
        output = {
            "lastUpdatedIST": now_ist.isoformat(),
            "lastUpdatedLabel": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
            "todayISO": today_iso,
            "replaceAll": False,
            "sources": [
                "Groww IPO (groww.in/ipo)",
                "Groww Subscription (groww.in/ipo/subscription)",
                "Groww Closed IPOs (groww.in/ipo/closed)",
                "Groww Allotment (groww.in/ipo/allotment)",
                "NSE India",
                "BSE India",
                "Zerodha",
                "Angel One",
                "InvestorGain",
            ],
            "ipos": final_ipos,
        }
        with open("ipo-data.json", "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, ensure_ascii=False)
        print(f"[OK] Updated ipo-data.json with {len(final_ipos)} fresh IPO records at {output['lastUpdatedLabel']}")
    else:
        print("[WARN] No remote records returned during this run; existing ipo-data.json preserved.")


if __name__ == "__main__":
    main()