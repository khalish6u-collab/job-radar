import json
import re
import urllib.request
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse
from playwright.sync_api import sync_playwright

MYT = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

DATE_PATTERNS = [
    r"(?:Closing Date|Application Closing Date|Application Deadline|Apply Before|Posting End Date|Valid Through|Tarikh Tutup|Last Date to Apply|End Date)\s*[:\-]?\s*([A-Za-z0-9,/\-\s]{6,30})",
]

def parse_date(date_str):
    if not date_str:
        return None
    cleaned = re.sub(r"\s+", " ", str(date_str)).strip(" .,|-")
    iso_match = re.match(r"^(\d{4}-\d{2}-\d{2})", cleaned)
    if iso_match:
        try:
            return datetime.strptime(iso_match.group(1), "%Y-%m-%d").replace(tzinfo=MYT)
        except ValueError:
            pass

    formats = [
        "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d-%m-%Y",
        "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
        "%d-%b-%Y", "%d-%B-%Y", "%b %d %Y"
    ]
    for fmt in formats:
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=MYT)
        except ValueError:
            continue
    return None

def extract_closing_date(text):
    for pattern in DATE_PATTERNS:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            raw = match.group(1).strip().split("\n")[0].strip()
            year_match = re.search(r"(.+?\b20\d{2}\b)", raw)
            if year_match:
                raw = year_match.group(1).strip()
            parsed = parse_date(raw)
            return raw, parsed
    return None, None

def extract_jsonld(page):
    closing_raw, closing_parsed, location = None, None, None
    try:
        scripts = page.locator('script[type="application/ld+json"]').all()
        for sc in scripts:
            content = sc.inner_text()
            if not content:
                continue
            try:
                data = json.loads(content)
            except Exception:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("@type") == "JobPosting":
                    vt = item.get("validThrough")
                    if vt:
                        parsed = parse_date(vt)
                        if parsed:
                            closing_parsed = parsed
                            closing_raw = parsed.strftime("%d %b %Y")
                    jl = item.get("jobLocation")
                    if isinstance(jl, list) and jl:
                        jl = jl[0]
                    if isinstance(jl, dict):
                        addr = jl.get("address", {})
                        if isinstance(addr, dict):
                            parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
                            loc_str = ", ".join([p for p in parts if p])
                            if loc_str:
                                location = loc_str
    except Exception:
        pass
    return closing_raw, closing_parsed, location

def fetch_json(url, timeout=20):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))

def scrape_tnb(browser):
    url = "https://jobs.tnb.com.my/search/"
    jobs = []
    page = browser.new_page(user_agent=UA)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)

        links = page.locator('a[href*="/job/"]').all()
        seen = set()
        candidates = []

        for link in links:
            href = link.get_attribute("href")
            title = (link.inner_text() or "").strip()
            if not href or not title or len(title) < 3:
                continue
            full_url = urljoin(url, href)
            if full_url in seen:
                continue
            seen.add(full_url)
            candidates.append((title, full_url))

        for title, job_url in candidates[:15]:
            closing_raw = "Semak di portal"
            closing_iso = None
            is_closed = False
            location = "Malaysia"
            detail = browser.new_page(user_agent=UA)
            try:
                detail.goto(job_url, wait_until="domcontentloaded", timeout=25000)
                detail.wait_for_timeout(1500)

                ld_raw, ld_parsed, ld_loc = extract_jsonld(detail)
                if ld_loc:
                    location = ld_loc
                if ld_parsed:
                    closing_raw = ld_raw
                    closing_iso = ld_parsed.strftime("%Y-%m-%d")
                    is_closed = ld_parsed.date() < datetime.now(MYT).date()
                else:
                    body_text = detail.inner_text("body")
                    raw, parsed = extract_closing_date(body_text)
                    if raw:
                        closing_raw = raw
                    if parsed:
                        closing_iso = parsed.strftime("%Y-%m-%d")
                        is_closed = parsed.date() < datetime.now(MYT).date()
                    if location == "Malaysia":
                        loc_match = re.search(r"(?:Location|Lokasi)\s*[:\-]?\s*([A-Za-z0-9,\-\s]{3,40})", body_text, re.IGNORECASE)
                        if loc_match:
                            location = loc_match.group(1).strip().split("\n")[0]
            except Exception:
                pass
            finally:
                detail.close()

            jobs.append({
                "title": title,
                "url": job_url,
                "location": location,
                "closing_date_text": closing_raw,
                "closing_date_iso": closing_iso,
                "is_closed": is_closed
            })

        return {"status": "ok", "portal": url, "jobs": jobs}
    except Exception as e:
        return {"status": "error", "error": str(e), "portal": url, "jobs": []}
    finally:
        page.close()

def parse_oracle_requisitions(reqs, site_code="CX_1", api_origin="https://careers.petronas.com"):
    results = []
    seen = set()
    for r in reqs:
        job_id = str(r.get("Id") or "").strip()
        title = (r.get("Title") or "").strip()
        if not job_id or not title or job_id in seen:
            continue
        seen.add(job_id)

        job_url = f"https://careers.petronas.com/en/sites/{site_code}/job/{job_id}"
        location = (r.get("PrimaryLocation") or "Malaysia").strip()
        end_date_val = r.get("ExternalPostedEndDate") or r.get("PostingEndDate")

        # Cuba ambil tarikh tutup tepat melalui API butiran Oracle jika tiada dalam senarai ringkas
        if not end_date_val:
            try:
                detail_api = (
                    f"{api_origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                    f"?expand=all&onlyData=true&finder=ById;Id=%22{job_id}%22,siteNumber={site_code}"
                )
                d_json = fetch_json(detail_api, timeout=12)
                d_items = d_json.get("items") or []
                if d_items:
                    end_date_val = d_items[0].get("ExternalPostedEndDate") or d_items[0].get("PostingEndDate")
            except Exception:
                pass

        closing_raw = "Semak di portal"
        closing_iso = None
        is_closed = False
        if end_date_val:
            parsed = parse_date(end_date_val)
            if parsed:
                closing_raw = parsed.strftime("%d %b %Y")
                closing_iso = parsed.strftime("%Y-%m-%d")
                is_closed = parsed.date() < datetime.now(MYT).date()
            else:
                closing_raw = str(end_date_val)[:15]

        results.append({
            "title": title,
            "url": job_url,
            "location": location,
            "closing_date_text": closing_raw,
            "closing_date_iso": closing_iso,
            "is_closed": is_closed
        })
    return results

def scrape_petronas(browser):
    portal_url = "https://careers.petronas.com/en/sites/CX_1/jobs"
    jobs = []
    seen_urls = set()

    # LAPISAN 1: Tarik terus daripada API rasmi Oracle Recruiting Cloud PETRONAS (Tetap CX_1 & Graduan CX_7)
    for site_code in ["CX_1", "CX_7"]:
        api_url = (
            f"https://careers.petronas.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
            f"?onlyData=true&expand=requisitionList.secondaryLocations"
            f"&finder=findReqs;siteNumber={site_code},limit=15,sortBy=POSTING_DATES_DESC"
        )
        try:
            data = fetch_json(api_url, timeout=20)
            items = data.get("items") or []
            reqs = []
            for it in items:
                if isinstance(it, dict) and "requisitionList" in it:
                    reqs.extend(it.get("requisitionList") or [])
            parsed_jobs = parse_oracle_requisitions(reqs[:15], site_code=site_code)
            for j in parsed_jobs:
                if j["url"] not in seen_urls:
                    seen_urls.add(j["url"])
                    jobs.append(j)
        except Exception:
            pass

    if jobs:
        return {"status": "ok", "portal": portal_url, "jobs": jobs[:20]}

    # LAPISAN 2: Jika API langsung disekat, buka pelayar Chromium & tangkap trafik API latar belakang
    page = browser.new_page(user_agent=UA, viewport={"width": 1366, "height": 900})
    page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
    intercepted_reqs = []
    api_origin = "https://careers.petronas.com"

    def handle_response(response):
        nonlocal api_origin
        if "recruitingCEJobRequisitions" in response.url and response.status == 200:
            try:
                parsed_u = urlparse(response.url)
                api_origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
                data = response.json()
                for it in (data.get("items") or []):
                    if isinstance(it, dict) and "requisitionList" in it:
                        intercepted_reqs.extend(it.get("requisitionList") or [])
            except Exception:
                pass

    page.on("response", handle_response)

    try:
        page.goto(portal_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(8000)

        # Cuba tutup banner cookie jika ada
        for btn_text in ["Accept", "Accept All", "I Agree", "OK"]:
            try:
                btn = page.get_by_role("button", name=btn_text, exact=False)
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(timeout=2000)
                    page.wait_for_timeout(2000)
                    break
            except Exception:
                pass

        if intercepted_reqs:
            jobs = parse_oracle_requisitions(intercepted_reqs[:20], site_code="CX_1", api_origin=api_origin)
            return {"status": "ok", "portal": portal_url, "jobs": jobs}

        # LAPISAN 3: Imbas pelbagai bentuk pautan DOM jika trafik API tidak muncul
        selectors = 'a[href*="/job/"], a[href*="/requisitions/"], a.job-list-item__link, .job-tile a'
        links = page.locator(selectors).all()
        for link in links[:20]:
            href = link.get_attribute("href")
            title = (link.inner_text() or "").strip().split("\n")[0].strip()
            if not href or not title or len(title) < 3:
                continue
            full_url = urljoin(portal_url, href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)
            jobs.append({
                "title": title,
                "url": full_url,
                "location": "Malaysia",
                "closing_date_text": "Semak di portal",
                "closing_date_iso": None,
                "is_closed": False
            })

        return {"status": "ok", "portal": portal_url, "jobs": jobs}
    except Exception as e:
        return {"status": "error", "error": str(e), "portal": portal_url, "jobs": []}
    finally:
        page.close()

def main():
    now_myt = datetime.now(MYT).strftime("%d %b %Y, %I:%M %p MYT")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        tnb_data = scrape_tnb(browser)
        petronas_data = scrape_petronas(browser)
        browser.close()

    output = {
        "last_sync": now_myt,
        "tnb": tnb_data,
        "petronas": petronas_data
    }

    with open("jobs.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
