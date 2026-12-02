import json
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin
from playwright.sync_api import sync_playwright

MYT = timezone(timedelta(hours=8))

DATE_PATTERNS = [
    r"(?:Closing Date|Application Deadline|Apply Before|Posting End Date|Tarikh Tutup|End Date)\s*[:\-]?\s*([A-Za-z0-9,/\-\s]{6,25})",
]

def parse_date(date_str):
    if not date_str:
        return None
    cleaned = re.sub(r"\s+", " ", date_str).strip(" .,|-")
    formats = [
        "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d-%m-%Y",
        "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
        "%d-%b-%Y", "%b %d %Y"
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
            # Potong jika terambil perkataan selepas tahun
            year_match = re.search(r"(.+?\b20\d{2}\b)", raw)
            if year_match:
                raw = year_match.group(1).strip()
            parsed = parse_date(raw)
            return raw, parsed
    return None, None

def scrape_tnb(browser):
    url = "https://jobs.tnb.com.my/search/"
    jobs = []
    page = browser.new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36")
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

        # Semak halaman butiran untuk dapatkan tarikh tutup (hadkan 15 terkini supaya laju)
        for title, job_url in candidates[:15]:
            closing_raw = "Semak di portal"
            closing_iso = None
            is_closed = False
            location = "Malaysia"
            try:
                detail = browser.new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36")
                detail.goto(job_url, wait_until="domcontentloaded", timeout=25000)
                detail.wait_for_timeout(1500)
                body_text = detail.inner_text("body")
                raw, parsed = extract_closing_date(body_text)
                if raw:
                    closing_raw = raw
                if parsed:
                    closing_iso = parsed.strftime("%Y-%m-%d")
                    is_closed = parsed.date() < datetime.now(MYT).date()
                loc_match = re.search(r"(?:Location|Lokasi)\s*[:\-]?\s*([A-Za-z0-9,\-\s]{3,40})", body_text, re.IGNORECASE)
                if loc_match:
                    location = loc_match.group(1).strip().split("\n")[0]
                detail.close()
            except Exception:
                pass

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

def scrape_petronas(browser):
    url = "https://careers.petronas.com/en/sites/CX_1/jobs"
    jobs = []
    page = browser.new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36")
    try:
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(5000)

        links = page.locator('a[href*="/job/"]').all()
        seen = set()
        candidates = []

        for link in links:
            href = link.get_attribute("href")
            title = (link.inner_text() or "").strip().split("\n")[0].strip()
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
            try:
                detail = browser.new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36")
                detail.goto(job_url, wait_until="networkidle", timeout=35000)
                detail.wait_for_timeout(2000)
                body_text = detail.inner_text("body")
                raw, parsed = extract_closing_date(body_text)
                if raw:
                    closing_raw = raw
                if parsed:
                    closing_iso = parsed.strftime("%Y-%m-%d")
                    is_closed = parsed.date() < datetime.now(MYT).date()
                loc_match = re.search(r"(?:Locations|Location)\s*[:\-]?\s*([A-Za-z0-9,\-\s]{3,45})", body_text, re.IGNORECASE)
                if loc_match:
                    location = loc_match.group(1).strip().split("\n")[0]
                detail.close()
            except Exception:
                pass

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
