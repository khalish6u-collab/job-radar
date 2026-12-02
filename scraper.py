import json
import re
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

def format_oracle_jobs(reqs, page, site_code="CX_1"):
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

        # Semak tarikh tutup melalui API butiran dari dalam pelayar (guna cookies sama)
        if not end_date_val:
            try:
                detail_data = page.evaluate(
                    """async ({jobId, siteCode}) => {
                        const url = `${window.location.origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id=%22${jobId}%22,siteNumber=${siteCode}`;
                        try {
                            const res = await fetch(url, { headers: { 'Accept': 'application/json' } });
                            if (!res.ok) return null;
                            const d = await res.json();
                            const item = (d.items && d.items[0]) || null;
                            if (!item) return null;
                            return item.ExternalPostedEndDate || item.PostingEndDate || item.ApplyByDate || item.EndDate || null;
                        } catch (e) {
                            return null;
                        }
                    }""",
                    {"jobId": job_id, "siteCode": site_code},
                )
                if detail_data:
                    end_date_val = detail_data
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

def scrape_petronas(context):
    portal_url = "https://careers.petronas.com/en/sites/CX_1/jobs"
    page = context.new_page()
    intercepted_reqs = []
    api_total_count = None

    def handle_response(response):
        nonlocal api_total_count
        url_lower = response.url.lower()
        if response.status == 200 and ("recruitingcejobrequisitions" in url_lower or "requisition" in url_lower):
            try:
                ctype = response.headers.get("content-type", "")
                if "json" not in ctype:
                    return
                data = response.json()
                for it in (data.get("items") or []):
                    if isinstance(it, dict) and "requisitionList" in it:
                        if "TotalJobsCount" in it:
                            api_total_count = it.get("TotalJobsCount")
                        reqs = it.get("requisitionList") or []
                        intercepted_reqs.extend(reqs)
            except Exception:
                pass

    page.on("response", handle_response)

    try:
        resp = page.goto(portal_url, wait_until="domcontentloaded", timeout=60000)
        http_status = resp.status if resp else None
        print(f"[PETRONAS] HTTP Status: {http_status} | Final URL: {page.url}")

        # Tunggu kad kerja Oracle selesai dimuatkan oleh JavaScript
        try:
            page.wait_for_selector(
                '.job-tile, [data-qa="searchResultItem"], .job-list-item, .search-results-item, a[href*="/job/"]',
                timeout=25000
            )
            page.wait_for_timeout(3000)
        except Exception:
            page.wait_for_timeout(6000)

        # Tutup banner cookie jika muncul
        for btn_text in ["Accept All", "Accept", "I Agree", "OK"]:
            try:
                btn = page.get_by_role("button", name=btn_text, exact=False)
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(timeout=2000)
                    page.wait_for_timeout(3000)
                    break
            except Exception:
                pass

        # KAEDAH 1: Data daripada trafik API Oracle yang ditangkap
        print(f"[PETRONAS] Intercepted API jobs: {len(intercepted_reqs)} (TotalJobsCount={api_total_count})")
        if intercepted_reqs:
            jobs = format_oracle_jobs(intercepted_reqs, page, site_code="CX_1")
            return {"status": "ok", "portal": portal_url, "jobs": jobs}

        # KAEDAH 2: Panggil API Oracle terus dari dalam pelayar (guna cookies & domain sebenar)
        api_res = page.evaluate(
            """async () => {
                const url = `${window.location.origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=CX_1,limit=20,offset=0,sortBy=POSTING_DATES_DESC`;
                try {
                    const res = await fetch(url, { headers: { 'Accept': 'application/json' } });
                    const text = await res.text();
                    if (!res.ok) return { ok: false, status: res.status, snippet: text.slice(0, 200) };
                    return { ok: true, status: res.status, data: JSON.parse(text) };
                } catch (e) {
                    return { ok: false, error: String(e) };
                }
            }"""
        )
        print(f"[PETRONAS] In-browser API result: ok={api_res.get('ok')} status={api_res.get('status')}")
        if api_res.get("ok") and api_res.get("data"):
            reqs = []
            for it in (api_res["data"].get("items") or []):
                if isinstance(it, dict) and "requisitionList" in it:
                    if "TotalJobsCount" in it:
                        api_total_count = it.get("TotalJobsCount")
                    reqs.extend(it.get("requisitionList") or [])
            if reqs:
                jobs = format_oracle_jobs(reqs, page, site_code="CX_1")
                return {"status": "ok", "portal": portal_url, "jobs": jobs}

        # KAEDAH 3: Baca struktur kad DOM Oracle (termasuk tag <a> tanpa teks dalaman)
        dom_jobs = page.evaluate(
            """() => {
                const results = [];
                const seen = new Set();
                const cards = document.querySelectorAll('.job-tile, [data-qa="searchResultItem"], .job-list-item, .job-grid-item, li.search-results-item');

                cards.forEach(card => {
                    const titleEl = card.querySelector('.job-tile__title, .job-list-item__title, [data-qa="jobTitle"], h2, h3, span[data-bind*="Title"]');
                    const linkEl = card.querySelector('a[href]');
                    const locEl = card.querySelector('.job-tile__subheader, .job-list-item__location, [data-qa="jobLocation"]');

                    let title = titleEl ? titleEl.innerText.trim() : '';
                    if (!title && linkEl) {
                        title = (linkEl.getAttribute('aria-label') || linkEl.getAttribute('title') || linkEl.innerText || '').trim();
                    }
                    let href = linkEl ? linkEl.getAttribute('href') : '';
                    if (!title || title.length < 3) return;
                    const fullUrl = href ? new URL(href, window.location.href).href : window.location.href;
                    if (seen.has(title + fullUrl)) return;
                    seen.add(title + fullUrl);

                    results.push({
                        title: title.split('\\n')[0].trim(),
                        url: fullUrl,
                        location: locEl ? locEl.innerText.trim().split('\\n')[0] : 'Malaysia',
                        closing_date_text: 'Semak di portal',
                        closing_date_iso: null,
                        is_closed: false
                    });
                });

                // Fallback imbas semua pautan /job/ dengan aria-label atau teks induk
                if (results.length === 0) {
                    document.querySelectorAll('a[href*="/job/"], a[href*="/requisitions/"]').forEach(a => {
                        const fullUrl = new URL(a.getAttribute('href'), window.location.href).href;
                        let title = (a.innerText || a.getAttribute('aria-label') || a.getAttribute('title') || '').trim();
                        if (!title && a.parentElement) title = a.parentElement.innerText.trim();
                        title = title.split('\\n')[0].trim();
                        if (!title || title.length < 3 || seen.has(fullUrl)) return;
                        seen.add(fullUrl);
                        results.push({
                            title,
                            url: fullUrl,
                            location: 'Malaysia',
                            closing_date_text: 'Semak di portal',
                            closing_date_iso: null,
                            is_closed: false
                        });
                    });
                }
                return results.slice(0, 15);
            }"""
        )

        print(f"[PETRONAS] DOM extracted jobs: {len(dom_jobs)}")
        if dom_jobs:
            return {"status": "ok", "portal": portal_url, "jobs": dom_jobs}

        # Pengesahan: Memang 0 kerja ATAU disekat oleh portal?
        page_title = page.title()
        body_text = (page.inner_text("body") or "")[:400].replace("\n", " ")
        print(f"[PETRONAS] Page title: {page_title}")
        print(f"[PETRONAS] Body preview: {body_text}")

        if api_total_count == 0 or "0 results" in body_text.lower() or "no open" in body_text.lower():
            return {"status": "ok", "portal": portal_url, "jobs": []}

        return {
            "status": "error",
            "error": f"Portal menyekat atau gagal dimuatkan (HTTP {http_status}, Title: {page_title})",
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
