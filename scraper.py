import json
import re
import urllib.request
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse
from playwright.sync_api import sync_playwright

MYT = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

DATE_PATTERNS = [
    r"(?:Closing Date|Application Closing Date|Application Deadline|Apply Before|Apply By|Posting End Date|Valid Through|Tarikh Tutup|Last Date to Apply|End Date)\s*[:\-]?\s*([A-Za-z0-9,/\-\s]{6,30})",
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

def scrape_tnb(context):
    url = "https://jobs.tnb.com.my/search/"
    jobs = []
    page = context.new_page()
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

        print(f"[TNB] Dijumpai {len(candidates)} pautan jawatan.")

        for title, job_url in candidates[:15]:
            closing_raw = "Semak di portal"
            closing_iso = None
            is_closed = False
            location = "Malaysia"
            detail = context.new_page()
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
        print(f"[TNB] Ralat: {e}")
        return {"status": "error", "error": str(e), "portal": url, "jobs": []}
    finally:
        page.close()

def extract_requisitions_from_json(data):
    reqs = []
    total_count = None
    if not isinstance(data, dict):
        return reqs, total_count
    items = data.get("items") or []
    for it in items:
        if isinstance(it, dict):
            if "requisitionList" in it:
                if "TotalJobsCount" in it:
                    total_count = it.get("TotalJobsCount")
                reqs.extend(it.get("requisitionList") or [])
            elif it.get("Id") and it.get("Title"):
                reqs.append(it)
    return reqs, total_count

def format_oracle_jobs(reqs, api_origin=None, site_code="CX_1"):
    results = []
    seen = set()
    for r in reqs[:15]:
        job_id = str(r.get("Id") or "").strip()
        title = (r.get("Title") or "").strip()
        if not job_id or not title or job_id in seen:
            continue
        seen.add(job_id)

        job_url = f"https://careers.petronas.com/en/sites/{site_code}/job/{job_id}"
        location = (r.get("PrimaryLocation") or "Malaysia").strip()
        end_date_val = (
            r.get("ExternalPostedEndDate")
            or r.get("PostingEndDate")
            or r.get("ApplyByDate")
            or r.get("EndDate")
        )

        # Cuba ambil tarikh tutup dari API butiran Oracle jika ada alamat pelayan
        if not end_date_val and api_origin:
            try:
                detail_url = (
                    f"{api_origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                    f"?expand=all&onlyData=true&finder=ById;Id=%22{job_id}%22,siteNumber={site_code}"
                )
                d_json = fetch_json(detail_url, timeout=12)
                d_items = d_json.get("items") or []
                if d_items:
                    item = d_items[0]
                    end_date_val = (
                        item.get("ExternalPostedEndDate")
                        or item.get("PostingEndDate")
                        or item.get("ApplyByDate")
                        or item.get("EndDate")
                    )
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
                closing_raw = str(end_date_val)[:20]

        results.append({
            "title": title,
            "url": job_url,
            "location": location,
            "closing_date_text": closing_raw,
            "closing_date_iso": closing_iso,
            "is_closed": is_closed
        })
    return results

def discover_oracle_origins(text_blob):
    origins = set()
    if not text_blob:
        return origins
    for m in re.findall(r"https://[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)*\.oraclecloud\.com", text_blob, re.IGNORECASE):
        origins.add(m.rstrip("/"))
    for m in re.findall(r"(https://[^\"'\s<>]+)/hcmRestApi", text_blob, re.IGNORECASE):
        origins.add(m.rstrip("/"))
    return origins

def scrape_petronas(context):
    portal_url = "https://careers.petronas.com/en/sites/CX_1/jobs"
    page = context.new_page()
    intercepted_reqs = []
    intercepted_origin = None
    api_total_count = None
    discovered_origins = set()
    observed_api_logs = []

    def inspect_url(url_str, status=None):
        discovered_origins.update(discover_oracle_origins(url_str))
        low = url_str.lower()
        is_static = any(low.split("?")[0].endswith(ext) for ext in (".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".woff", ".woff2", ".gif", ".ico"))
        if not is_static and any(k in low for k in ("oraclecloud", "hcmrestapi", "requisition", "api", "search", "jobs", "site", "graphql")):
            entry = f"{status or 'REQ'} {url_str[:140]}"
            if entry not in observed_api_logs and len(observed_api_logs) < 15:
                observed_api_logs.append(entry)

    def handle_request(request):
        inspect_url(request.url)

    def handle_response(response):
        nonlocal intercepted_origin, api_total_count
        inspect_url(response.url, response.status)
        if response.status != 200:
            return
        ctype = (response.headers.get("content-type") or "").lower()
        if "json" not in ctype:
            return
        try:
            data = response.json()
            reqs, total = extract_requisitions_from_json(data)
            if total is not None:
                api_total_count = total
            if reqs:
                parsed_u = urlparse(response.url)
                intercepted_origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
                intercepted_reqs.extend(reqs)
        except Exception:
            pass

    page.on("request", handle_request)
    page.on("response", handle_response)

    try:
        resp = page.goto(portal_url, wait_until="domcontentloaded", timeout=60000)
        http_status = resp.status if resp else None
        print(f"[PETRONAS] HTTP Status: {http_status} | Final URL: {page.url}")

        # Tunggu 5 saat dahulu, kemudian klik banner cookie jika ada
        page.wait_for_timeout(5000)
        cookie_selectors = [
            "#onetrust-accept-btn-handler",
            'button:has-text("Accept All")',
            'button:has-text("Accept")',
            'button:has-text("I Agree")',
            'button:has-text("Allow All")',
            'button:has-text("OK")',
        ]
        for sel in cookie_selectors:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=2000)
                    print(f"[PETRONAS] Clicked cookie button: {sel}")
                    page.wait_for_timeout(2000)
                    break
            except Exception:
                pass

        # Tatal ke bawah sedikit untuk mencetuskan pemuatan senarai kerja
        try:
            page.evaluate("window.scrollTo(0, 500)")
        except Exception:
            pass

        # Tunggu sehingga 15 saat (berhenti awal sebaik sahaja data API masuk)
        for _ in range(15):
            if intercepted_reqs:
                break
            page.wait_for_timeout(1000)

        # Kumpulkan semua alamat pelayan Oracle daripada kod HTML, skrip & iframe
        try:
            html_content = page.content()
            discovered_origins.update(discover_oracle_origins(html_content))
            perf_urls = page.evaluate("() => performance.getEntriesByType('resource').map(e => e.name)")
            for u in perf_urls:
                discovered_origins.update(discover_oracle_origins(u))
        except Exception:
            pass

        frame_urls = [f.url for f in page.frames if f.url]
        for fu in frame_urls:
            discovered_origins.update(discover_oracle_origins(fu))

        print(f"[PETRONAS] Discovered Oracle origins: {sorted(discovered_origins)}")
        print(f"[PETRONAS] Frames ({len(frame_urls)}): {frame_urls[:5]}")
        print(f"[PETRONAS] Observed API/Net logs: {observed_api_logs[:8]}")
        print(f"[PETRONAS] Intercepted API jobs: {len(intercepted_reqs)} (TotalJobsCount={api_total_count})")

        # KAEDAH 1: Data daripada trafik JSON yang ditangkap terus
        if intercepted_reqs:
            jobs = format_oracle_jobs(intercepted_reqs, api_origin=intercepted_origin, site_code="CX_1")
            return {"status": "ok", "portal": portal_url, "jobs": jobs}

        # KAEDAH 2: Tembak terus pelayan Oracle HCM yang dijumpai melalui Python (bypass sekatan pelayar)
        sorted_origins = sorted(
            discovered_origins,
            key=lambda x: (0 if ".fa." in x else 1, x)
        )
        for origin in sorted_origins:
            for site_code in ["CX_1", "CX_7"]:
                api_url = (
                    f"{origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
                    f"?onlyData=true&expand=requisitionList.secondaryLocations"
                    f"&finder=findReqs;siteNumber={site_code},limit=20,sortBy=POSTING_DATES_DESC"
                )
                try:
                    data = fetch_json(api_url, timeout=20)
                    reqs, total = extract_requisitions_from_json(data)
                    print(f"[PETRONAS] Direct API {origin} ({site_code}) -> {len(reqs)} jobs (Total={total})")
                    if total is not None:
                        api_total_count = total
                    if reqs:
                        jobs = format_oracle_jobs(reqs, api_origin=origin, site_code=site_code)
                        return {"status": "ok", "portal": portal_url, "jobs": jobs}
                except Exception as ex:
                    print(f"[PETRONAS] Direct API {origin} ({site_code}) error: {ex}")

        # KAEDAH 3: Imbas DOM pada halaman utama DAN semua iframe
        dom_jobs = []
        seen_urls = set()
        for frame in page.frames:
            try:
                found = frame.evaluate(
                    """() => {
                        const results = [];
                        const cards = document.querySelectorAll('.job-tile, [data-qa="searchResultItem"], .job-list-item, .job-grid-item, li.search-results-item');
                        cards.forEach(card => {
                            const titleEl = card.querySelector('.job-tile__title, .job-list-item__title, [data-qa="jobTitle"], h2, h3, span[data-bind*="Title"]');
                            const linkEl = card.querySelector('a[href]');
                            const locEl = card.querySelector('.job-tile__subheader, .job-list-item__location, [data-qa="jobLocation"]');
                            let title = titleEl ? titleEl.innerText.trim() : '';
                            if (!title && linkEl) title = (linkEl.getAttribute('aria-label') || linkEl.getAttribute('title') || linkEl.innerText || '').trim();
                            let href = linkEl ? linkEl.getAttribute('href') : '';
                            if (!title || title.length < 3) return;
                            results.push({
                                title: title.split('\\n')[0].trim(),
                                url: href ? new URL(href, window.location.href).href : window.location.href,
                                location: locEl ? locEl.innerText.trim().split('\\n')[0] : 'Malaysia'
                            });
                        });
                        if (results.length === 0) {
                            document.querySelectorAll('a[href*="/job/"], a[href*="/requisitions/"]').forEach(a => {
                                const fullUrl = new URL(a.getAttribute('href'), window.location.href).href;
                                let title = (a.innerText || a.getAttribute('aria-label') || a.getAttribute('title') || '').trim();
                                if (!title && a.parentElement) title = a.parentElement.innerText.trim();
                                title = title.split('\\n')[0].trim();
                                if (!title || title.length < 3) return;
                                results.push({ title, url: fullUrl, location: 'Malaysia' });
                            });
                        }
                        return results;
                    }"""
                )
                for item in found:
                    if item["url"] not in seen_urls:
                        seen_urls.add(item["url"])
                        dom_jobs.append({
                            "title": item["title"],
                            "url": item["url"],
                            "location": item["location"],
                            "closing_date_text": "Semak di portal",
                            "closing_date_iso": None,
                            "is_closed": False
                        })
            except Exception:
                pass

        print(f"[PETRONAS] DOM extracted jobs: {len(dom_jobs)}")
        if dom_jobs:
            return {"status": "ok", "portal": portal_url, "jobs": dom_jobs[:15]}

        # Log teks kandungan sebenar (buang menu atas) untuk semakan tepat
        body_full = (page.inner_text("body") or "").replace("\n", " ")
        body_tail = body_full[-500:] if len(body_full) > 500 else body_full
        print(f"[PETRONAS] Page title: {page.title()}")
        print(f"[PETRONAS] Body tail: {body_tail}")

        if api_total_count == 0 or "0 results" in body_full.lower() or "no open" in body_full.lower():
            return {"status": "ok", "portal": portal_url, "jobs": []}

        return {
            "status": "error",
            "error": f"Gagal kesan API/senarai kerja PETRONAS (HTTP {http_status})",
            "portal": portal_url,
            "jobs": []
        }
    except Exception as e:
        print(f"[PETRONAS] Exception: {e}")
        return {"status": "error", "error": str(e), "portal": portal_url, "jobs": []}
    finally:
        page.close()

def main():
    now_myt = datetime.now(MYT).strftime("%d %b %Y, %I:%M %p MYT")
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            user_agent=UA,
            viewport={"width": 1366, "height": 900},
            locale="en-MY",
            timezone_id="Asia/Kuala_Lumpur",
        )
        context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")

        tnb_data = scrape_tnb(context)
        petronas_data = scrape_petronas(context)

        context.close()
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
