import json
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urlparse
from playwright.sync_api import sync_playwright

MYT = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

DATE_PATTERNS = [
    r"(?:Closing Date|Application Closing Date|Application Deadline|Apply Before|Apply By|Posting End Date|Valid Through|Tarikh Tutup Iklan|Tarikh Tutup Permohonan|Tarikh Tutup|Last Date to Apply|End Date)\s*[:\-]?\s*([^\n\r]{4,35})",
]

BAD_LOCATIONS = {
    "language", "select", "search", "home", "menu", "apply", "apply now",
    "login", "sign in", "register", "share", "description", "overview"
}

def parse_date(date_str):
    if not date_str:
        return None
    cleaned = re.sub(r"\s+", " ", str(date_str)).strip(" .,|-:")
    if not re.search(r"\d", cleaned):
        return None

    iso_match = re.match(r"^(\d{4}-\d{2}-\d{2})", cleaned)
    if iso_match:
        try:
            return datetime.strptime(iso_match.group(1), "%Y-%m-%d").replace(tzinfo=MYT)
        except ValueError:
            pass

    formats = [
        "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d-%m-%Y",
        "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
        "%d-%b-%Y", "%d-%B-%Y", "%b %d %Y", "%d.%m.%Y"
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
            raw = match.group(1).strip()
            # Pastikan mesti ada nombor (elak tangkap perkataan seperti "Iklan")
            if not re.search(r"\d", raw):
                continue
            year_match = re.search(r"(.+?\b20\d{2}\b)", raw)
            if year_match:
                raw = year_match.group(1).strip()
            parsed = parse_date(raw)
            if parsed:
                return parsed.strftime("%d %b %Y"), parsed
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
                            if loc_str and loc_str.lower() not in BAD_LOCATIONS:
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
            closing_raw = "Aktif (Semak portal)"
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

                # Semak elemen lokasi rasmi SAP SuccessFactors TNB
                if location == "Malaysia":
                    for loc_sel in ['[data-careersite-propertyid="location"]', '.jobLocation', 'span.jobGeoLocation']:
                        el = detail.locator(loc_sel).first
                        if el.count() > 0:
                            txt = (el.inner_text() or "").strip().split("\n")[0].strip()
                            if txt and len(txt) >= 3 and txt.lower() not in BAD_LOCATIONS:
                                location = txt
                                break

                body_text = detail.inner_text("body")
                if not closing_iso:
                    raw, parsed = extract_closing_date(body_text)
                    if raw and parsed:
                        closing_raw = raw
                        closing_iso = parsed.strftime("%Y-%m-%d")
                        is_closed = parsed.date() < datetime.now(MYT).date()

                if location == "Malaysia":
                    loc_match = re.search(r"(?:Location|Lokasi)\s*[:\-]\s*([^\n\r]{3,45})", body_text, re.IGNORECASE)
                    if loc_match:
                        cand_loc = loc_match.group(1).strip()
                        if cand_loc.lower() not in BAD_LOCATIONS:
                            location = cand_loc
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

def find_oracle_jobs_in_payload(obj, found=None, total_holder=None):
    if found is None:
        found = []
    if total_holder is None:
        total_holder = {"total": None}

    if isinstance(obj, dict):
        if "TotalJobsCount" in obj and isinstance(obj["TotalJobsCount"], int):
            total_holder["total"] = obj["TotalJobsCount"]

        if "requisitionList" in obj and isinstance(obj["requisitionList"], list):
            for item in obj["requisitionList"]:
                if isinstance(item, dict) and item.get("Title"):
                    found.append(item)
        elif obj.get("Title") and (obj.get("Id") or obj.get("PrimaryLocation") or obj.get("PostedDate")):
            found.append(obj)

        for v in obj.values():
            if isinstance(v, (dict, list)):
                find_oracle_jobs_in_payload(v, found, total_holder)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                find_oracle_jobs_in_payload(v, found, total_holder)

    return found, total_holder["total"]

def format_oracle_jobs(reqs, page, api_origin=None, site_code="CX_1"):
    results = []
    seen = set()
    for r in reqs:
        job_id = str(r.get("Id") or r.get("RequisitionId") or "").strip()
        title = (r.get("Title") or "").strip()
        key = job_id or title.lower()
        if not title or key in seen:
            continue
        seen.add(key)

        job_url = (
            f"https://careers.petronas.com/en/sites/{site_code}/job/{job_id}"
            if job_id else f"https://careers.petronas.com/en/sites/{site_code}/jobs"
        )
        location = (r.get("PrimaryLocation") or r.get("Location") or "Malaysia").strip()
        posted_val = r.get("PostedDate") or r.get("ExternalPostedStartDate")
        end_date_val = (
            r.get("ExternalPostedEndDate")
            or r.get("PostingEndDate")
            or r.get("ApplyByDate")
            or r.get("EndDate")
        )

        # Cuba dapatkan tarikh tutup daripada API butiran Oracle dari dalam pelayar
        if not end_date_val and job_id and api_origin:
            try:
                end_date_val = page.evaluate(
                    """async ({origin, jobId, siteCode}) => {
                        const url = `${origin}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id=%22${jobId}%22,siteNumber=${siteCode}`;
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
                    {"origin": api_origin, "jobId": job_id, "siteCode": site_code},
                )
            except Exception:
                pass

        closing_raw = "Aktif (Semak portal)"
        if posted_val:
            p_posted = parse_date(posted_val)
            if p_posted:
                closing_raw = f"Dibuka {p_posted.strftime('%d %b %Y')} • Semak tutup di portal"

        closing_iso = None
        is_closed = False
        if end_date_val:
            parsed = parse_date(end_date_val)
            if parsed:
                closing_raw = parsed.strftime("%d %b %Y")
                closing_iso = parsed.strftime("%Y-%m-%d")
                is_closed = parsed.date() < datetime.now(MYT).date()

        results.append({
            "title": title,
            "url": job_url,
            "location": location,
            "closing_date_text": closing_raw,
            "closing_date_iso": closing_iso,
            "is_closed": is_closed
        })
        if len(results) >= 20:
            break
    return results

def extract_petronas_from_rendered_page(page, portal_url):
    """Membaca kad kerja & teks terpapar di skrin termasuk Shadow DOM dan Oracle Redwood."""
    return page.evaluate(
        """(defaultUrl) => {
            const results = [];
            const seen = new Set();
            const ignoreTitles = new Set([
                'TRENDING', 'NEW', 'HOT', 'SHOW FILTERS', 'HIDE FILTERS',
                'WORK LOCATIONS', 'WORKPLACE', 'POSTING DATE', 'SEARCH JOBS',
                'ASK HR', 'REVIEW TERMS AND CONDITIONS', 'CLEAR FILTERS'
            ]);

            function collectAllElements(root, out = []) {
                if (!root) return out;
                const nodes = root.querySelectorAll('*');
                for (const el of nodes) {
                    out.push(el);
                    if (el.shadowRoot) {
                        collectAllElements(el.shadowRoot, out);
                    }
                }
                return out;
            }

            const allEls = collectAllElements(document);

            // 1. Cari semua pautan <a> yang menuju ke halaman kerja (/job/ atau /requisition)
            for (const el of allEls) {
                if (el.tagName !== 'A') continue;
                const href = el.getAttribute('href') || '';
                if (!href || (!href.includes('/job/') && !href.includes('/requisition'))) continue;

                const fullUrl = new URL(href, window.location.href).href;
                const card = el.closest('li, article, [role="listitem"], [class*="job"], [class*="card"], [class*="item"]') || el.parentElement;
                const rawBlock = (card ? card.innerText : (el.innerText || el.getAttribute('aria-label') || '')).trim();
                const lines = rawBlock.split('\\n').map(s => s.trim()).filter(Boolean);

                let title = '';
                let location = 'Malaysia';
                let posted = '';

                for (const line of lines) {
                    const upper = line.toUpperCase();
                    if (ignoreTitles.has(upper)) continue;
                    if (line.includes('Posting Date')) {
                        const parts = line.split('•');
                        if (parts.length > 1 && !parts[0].includes('Posting Date')) {
                            location = parts[0].trim();
                        }
                        const m = line.match(/Posting Date\\s*([0-9\\/\\-]+)/i);
                        if (m) posted = m[1].trim();
                        continue;
                    }
                    if (!title && line.length >= 4 && line.length <= 120) {
                        title = line;
                        continue;
                    }
                    if (title && location === 'Malaysia' && (line.includes('Malaysia') || line.includes(','))) {
                        location = line.replace(/^•\\s*/, '').trim();
                    }
                }

                if (title && !seen.has(title.toLowerCase())) {
                    seen.add(title.toLowerCase());
                    results.push({ title, url: fullUrl, location, posted });
                }
            }

            if (results.length > 0) return results;

            // 2. Fallback terus daripada teks terpapar di skrin (berdasarkan corak "Posting Date")
            const bodyLines = (document.body.innerText || '')
                .split('\\n')
                .map(s => s.trim())
                .filter(Boolean);

            for (let i = 0; i < bodyLines.length; i++) {
                const line = bodyLines[i];
                if (!/Posting Date\\s*[0-9\\/\\-]+/i.test(line)) continue;

                let title = '';
                let location = 'Malaysia';
                const pMatch = line.match(/Posting Date\\s*([0-9\\/\\-]+)/i);
                const posted = pMatch ? pMatch[1].trim() : '';

                // Jika lokasi berada pada baris sama: "Perak, Malaysia • Posting Date 11/27/2026"
                const beforeBullet = line.split('•')[0].trim();
                if (beforeBullet && !/Posting Date/i.test(beforeBullet)) {
                    location = beforeBullet;
                }

                // Cari tajuk kerja 1-2 baris di atas baris Posting Date
                for (let back = 1; back <= 3; back++) {
                    const prev = bodyLines[i - back];
                    if (!prev) continue;
                    const up = prev.toUpperCase();
                    if (ignoreTitles.has(up)) continue;
                    if (/Posting Date/i.test(prev) || /OPEN JOBS/i.test(prev)) continue;
                    if ((prev.includes('Malaysia') || prev.includes(',')) && location === 'Malaysia' && back === 1) {
                        location = prev;
                        continue;
                    }
                    if (prev.length >= 4 && prev.length <= 120) {
                        title = prev;
                        break;
                    }
                }

                if (title && !seen.has(title.toLowerCase())) {
                    seen.add(title.toLowerCase());
                    results.push({ title, url: defaultUrl, location, posted });
                }
            }

            return results;
        }""",
        portal_url,
    )

def scrape_petronas(context):
    portal_url = "https://careers.petronas.com/en/sites/CX_1/jobs"
    page = context.new_page()
    intercepted_reqs = []
    intercepted_origin = None
    api_total_count = None

    def handle_response(response):
        nonlocal intercepted_origin, api_total_count
        if response.status != 200:
            return
        url_low = response.url.lower()
        ctype = (response.headers.get("content-type") or "").lower()
        if "json" not in ctype and "hcmrestapi" not in url_low and "requisition" not in url_low:
            return
        try:
            data = response.json()
            reqs, total = find_oracle_jobs_in_payload(data)
            if total is not None:
                api_total_count = total
            if reqs:
                parsed_u = urlparse(response.url)
                intercepted_origin = f"{parsed_u.scheme}://{parsed_u.netloc}"
                intercepted_reqs.extend(reqs)
        except Exception:
            pass

    page.on("response", handle_response)

    try:
        resp = page.goto(portal_url, wait_until="domcontentloaded", timeout=60000)
        http_status = resp.status if resp else None
        print(f"[PETRONAS] HTTP Status: {http_status}")

        # Tunggu pemuatan awal & klik banner cookie jika ada
        page.wait_for_timeout(5000)
        for sel in ["#onetrust-accept-btn-handler", 'button:has-text("Accept All")', 'button:has-text("Accept")', 'button:has-text("I Agree")']:
            try:
                btn = page.locator(sel).first
                if btn.count() > 0 and btn.is_visible():
                    btn.click(timeout=2000)
                    page.wait_for_timeout(2000)
                    break
            except Exception:
                pass

        # Tunggu sehingga data API atau teks "Posting Date" muncul (maksimum 18 saat)
        for _ in range(18):
            if intercepted_reqs:
                break
            try:
                body_check = page.inner_text("body")
                if "Posting Date" in body_check or "0 OPEN JOBS" in body_check.upper():
                    break
            except Exception:
                pass
            page.wait_for_timeout(1000)

        # Tatal sedikit untuk pastikan semua kad terpapar
        try:
            page.evaluate("window.scrollTo(0, 600)")
            page.wait_for_timeout(1500)
        except Exception:
            pass

        print(f"[PETRONAS] Intercepted API jobs: {len(intercepted_reqs)} (TotalJobsCount={api_total_count})")

        # KAEDAH 1: Data daripada trafik JSON Oracle yang ditangkap
        if intercepted_reqs:
            jobs = format_oracle_jobs(intercepted_reqs, page, api_origin=intercepted_origin, site_code="CX_1")
            if jobs:
                return {"status": "ok", "portal": portal_url, "jobs": jobs}

        # KAEDAH 2: Terus daripada paparan kad & teks skrin (termasuk Shadow DOM)
        rendered_items = extract_petronas_from_rendered_page(page, portal_url)
        print(f"[PETRONAS] Rendered page extracted jobs: {len(rendered_items)}")

        if rendered_items:
            jobs = []
            for item in rendered_items[:20]:
                closing_raw = "Aktif (Semak portal)"
                if item.get("posted"):
                    closing_raw = f"Dibuka {item['posted']} • Semak tutup di portal"
                closing_iso = None
                is_closed = False

                # Jika ada pautan khusus jawatan (/job/ID), cuba semak tarikh tutup sebenar
                if "/job/" in item["url"] and len(jobs) < 10:
                    detail = context.new_page()
                    try:
                        detail.goto(item["url"], wait_until="domcontentloaded", timeout=20000)
                        detail.wait_for_timeout(2000)
                        ld_raw, ld_parsed, _ = extract_jsonld(detail)
                        if ld_parsed:
                            closing_raw = ld_raw
                            closing_iso = ld_parsed.strftime("%Y-%m-%d")
                            is_closed = ld_parsed.date() < datetime.now(MYT).date()
                        else:
                            raw, parsed = extract_closing_date(detail.inner_text("body"))
                            if raw and parsed:
                                closing_raw = raw
                                closing_iso = parsed.strftime("%Y-%m-%d")
                                is_closed = parsed.date() < datetime.now(MYT).date()
                    except Exception:
                        pass
                    finally:
                        detail.close()

                jobs.append({
                    "title": item["title"],
                    "url": item["url"],
                    "location": item.get("location") or "Malaysia",
                    "closing_date_text": closing_raw,
                    "closing_date_iso": closing_iso,
                    "is_closed": is_closed
                })
            return {"status": "ok", "portal": portal_url, "jobs": jobs}

        # Semak bilangan OPEN JOBS pada teks halaman sebelum isytihar NO JOB
        body_full = page.inner_text("body") or ""
        open_match = re.search(r"(\d+)\s+OPEN\s+JOBS", body_full, re.IGNORECASE)
        if open_match:
            count_on_page = int(open_match.group(1))
            print(f"[PETRONAS] Teks portal menunjukkan: {count_on_page} OPEN JOBS")
            if count_on_page == 0:
                return {"status": "ok", "portal": portal_url, "jobs": []}
            return {
                "status": "error",
                "error": f"Portal memaparkan {count_on_page} OPEN JOBS tetapi kad belum sempat dimuatkan.",
                "portal": portal_url,
                "jobs": []
            }

        if api_total_count == 0:
            return {"status": "ok", "portal": portal_url, "jobs": []}

        return {
            "status": "error",
            "error": f"Portal PETRONAS tidak memaparkan senarai kerja pada sync ini (HTTP {http_status}).",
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
