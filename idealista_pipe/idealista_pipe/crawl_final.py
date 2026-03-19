import os
import time
import csv
import re
import random
import json
from typing import Optional
from idealista_pipe.items import IdealistaItem
from idealista_pipe.pipelines import PostgresPipeline

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium_stealth import stealth
from webdriver_manager.chrome import ChromeDriverManager
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import WebDriverException


# =========================
# PATHS and CONFIG
# =========================
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", ".."))

# Machine-specific path (adjust if needed)
MACHINE_PATH = os.path.join(PROJECT_ROOT, "machine1")

# Files paths
MUNI_FILE = os.path.join(MACHINE_PATH, "municipality_sale_urls.txt")
DONE_MUNI_FILE = os.path.join(MACHINE_PATH, "municipalities_done.txt")
OUTPUT_FILE = os.path.join(MACHINE_PATH, "spain_results.csv")
LOG_FILE = os.path.join(MACHINE_PATH, "scrape_errors.log")
CHECKPOINT_FILE = os.path.join(MACHINE_PATH, "checkpoint_page.json")

# DB
PG_DSN = "host=localhost port=5432 dbname=idealista user=postgres password=postgres"
PG_TABLE = "idealista_listings_v2"
PG_BATCH_SIZE = 50

PIPELINE = None

# LIMITS
MAX_MUNICIPALITIES = None
MAX_PAGES_PER_MUNI = None

# crawl2_0-style pacing knobs (you can tune)
SLEEP_AFTER_OPEN_MUNI = 4
SLEEP_LISTING_PAGE = 3
SLEEP_AFTER_OPEN_DETAIL = 3
SLEEP_BETWEEN_DETAILS = 3.0
SLEEP_BETWEEN_MUNICIPALITIES = 3.0

# URL-lister-style robustness knobs
GET_RETRIES = 3
JITTER_SHORT = (0.35, 0.9)
JITTER_MED = (0.8, 1.8)
JITTER_LONG = (2.0, 5.0)

# Block handling
HARD_BLOCK_HIT = False
COOLDOWN_RATE_LIMIT = (3600, 7200)   # 1hr to 2hrs for hard blocks or if user fails to clear captcha properly
COOLDOWN_AFTER_SOLVE = (20, 60)     # small cool-off after you solve captcha
COOLDOWN_VARNISH = (86400, 172800)          # 1day to 2days
CAPTCHA_REQUIRE_ENTER = True           # if False, it will just cooldown+retry

# set per municipality (kept as globals like your working style)
MUNICIPALITY = ""
PROVINCE = ""


class DummySpider:
    name = "selenium_bridge"


def jitter(rng):
    time.sleep(random.uniform(rng[0], rng[1]))


def log_error(msg: str):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}\n"
    print("   ⚠️", msg)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line)


def ensure_english_url(url: str) -> str:
    if "idealista.com/en/" in url:
        return url
    return url.replace("idealista.com/", "idealista.com/en/")


def ensure_csv_header(path: str):
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "id", "province", "municipality",
            "price", "surface","title", "type", "year",
            "consumption", "emissions", "url"
        ])


def load_done_munis(path: str) -> set:
    if not os.path.exists(path):
        return set()
    out = set()
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.add(s)
    return out


def append_done_muni(path: str, sale_url: str):
    with open(path, "a", encoding="utf-8") as f:
        f.write(sale_url.strip() + "\n")


def append_row_csv(path: str, item: dict):
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            item.get("id", ""),
            item.get("province", ""),
            item.get("municipality", ""),
            item.get("price", ""),
            item.get("surface", ""),
            item.get("title", ""),
            item.get("type", ""),
            item.get("year", ""),
            item.get("consumption", ""),
            item.get("emissions", ""),
            item.get("url", ""),
        ])


def parse_muni_province_from_sale_url(sale_url: str):
    m = re.search(r"/venta-viviendas/([^/]+)/?", sale_url)
    if not m:
        return "", ""

    slug = m.group(1).strip("/")
    parts = [p for p in slug.split("-") if p]

    if len(parts) < 2:
        return slug.replace("-", " ").title(), ""

    province = parts[-1].replace("-", " ").title()
    municipality = " ".join(parts[:-1]).replace("-", " ").title()
    return municipality, province


def extract_listing_id(url: str) -> str:
    m = re.search(r"/inmueble/(\d+)/", url)
    return m.group(1) if m else ""

# -------------------------------------------------------------------
# BLOCK / CAPTCHA DETECTION + HANDLING (manual solve, no bypass)
# -------------------------------------------------------------------
def page_has_listing_markers(driver) -> bool:
    # Listing pages should have at least some of these when loaded
    try:
        if driver.find_elements(By.CSS_SELECTOR, "article.item"):
            return True
        if driver.find_elements(By.CSS_SELECTOR, "a.item-link[href]"):
            return True
    except:
        pass
    return False


def page_has_detail_markers(driver) -> bool:
    # Detail pages almost always have og:title
    try:
        return driver.find_elements(By.CSS_SELECTOR, "span.main-info__title-main, meta[property='og:title']") != []
    except Exception:
        return False


def detect_block_reason(driver, context: str) -> str:
    """
    context: "listing" or "detail"
    Returns: "", "captcha_or_rate_limit", "hard_block", "varnish"
    """
    html = driver.page_source or ""
    low = html.lower()
    title = (driver.title or "").lower()

    # ✅ If page already shows the expected markers, it is NOT blocked
    if context == "listing" and page_has_listing_markers(driver):
        return ""
    if context == "detail" and page_has_detail_markers(driver):
        return ""

    # --- HARD BLOCK (very specific phrases) ---
    if ("se ha detectado un uso indebido" in low) or ("el acceso se ha bloqueado" in low):
        return "hard_block"
    
    # VARNISH
    if ("varnish" in low and "cache server" in low) or ("error 54113" in low) or ("unknown error" in low and "varnish" in low):
        return "varnish"
    
    # --- CAPTCHA / RATE LIMIT (make it strict) ---
    # Only trigger if there are strong phrases OR typical challenge page structure
    strong_phrases = (
        "vaya! parece que estamos" in low
        or "recibiendo muchas peticiones" in low
        or "muchas peticiones tuyas" in low
    )

    # typical dd/cf minimal page
    dd_minimal = (
        title.strip() == "idealista.com"
        and len(html) < 6000
        and ("var dd" in low or "data-cfasync" in low)
    )

    # common captcha widget hints (more specific than just "captcha")
    widget_hints = (
        "cf-turnstile" in low
        or "hcaptcha" in low
        or "g-recaptcha" in low
    )

    if strong_phrases or dd_minimal or widget_hints:
        return "captcha_or_rate_limit"

    return ""

def reset_driver(driver):
    try:
        driver.quit()
    except Exception:
        pass
    jitter(JITTER_LONG)
    return make_driver()

def handle_block(driver, url: str, context: str) -> bool:
    """
    True = continue
    False = hard-block: caller should retry later (after cooldown)
    """
    reason = detect_block_reason(driver, context)
    if not reason:
        return True

    print("\n🧩 BLOCK DETECTED")
    print(f"Reason: {reason}")
    print(f"URL: {url}")

    if reason == "hard_block":
        cd = random.uniform(*COOLDOWN_RATE_LIMIT)
        print(f"🚫 Hard block. Cooling down for {int(cd)}s (10–20 min)...")
        time.sleep(cd)
        return False
    
    if reason == "varnish":
        cd = random.uniform(*COOLDOWN_VARNISH)
        print(f"🧊 Varnish/cache error. Cooling down for {int(cd)}s, then retry...")
        time.sleep(cd)
        return False

    # captcha / rate limit
    print("Solve the captcha / verification in the opened Chrome window.")
    input("Then press ENTER here to continue... ")

    # Give the browser a moment
    time.sleep(2)

    # ✅ Re-check after user solve
    if CAPTCHA_REQUIRE_ENTER:
        #print("Solve the captcha / verification in the opened Chrome window.")
        #input("Then press ENTER here to continue... ")
        time.sleep(2)
        reason2 = detect_block_reason(driver, context)
        if reason2 == "hard_block":
            cd = random.uniform(*COOLDOWN_RATE_LIMIT)
            print(f"🚫 Now hard-blocked. Cooling down for {int(cd)}s (10–20 min)...")
            time.sleep(cd)
            return False
        if reason2 == "captcha_or_rate_limit":
            # user might not have actually cleared it
            cd = random.uniform(*COOLDOWN_RATE_LIMIT)
            print(f"⚠️ Still blocked after solve. Cooling down for {int(cd)}s (10–20 min)...")
            time.sleep(cd)
            return False
        if reason == "varnish":
            cd = random.uniform(*COOLDOWN_VARNISH)
            print(f"🧊 Varnish/cache error. Cooling down for {int(cd)}s, then retry...")
            time.sleep(cd)
            return False
        cd = random.uniform(*COOLDOWN_AFTER_SOLVE)
        print(f"✅ Cleared. Cooling down for {int(cd)}s...")
        time.sleep(cd)
        return True

def safe_get(driver, url: str, context: str, retries=GET_RETRIES) -> bool:
    for attempt in range(1, retries + 1):
        try:
            driver.get(url)

            ok = handle_block(driver, url, context)
            if ok:
                return True

            # hard-block: after cooldown, retry same url
            continue

        except WebDriverException as e:
            err0 = str(e).splitlines()[0] if str(e) else "WebDriverException"
            log_error(f"GET failed ({attempt}/{retries}) for {url} :: {err0}")
            time.sleep(1.2 * attempt + random.uniform(0.0, 1.0))

    return False

def page_looks_normal(driver) -> bool:
    """
    Returns True if the DOM looks like a real Idealista listing or detail page.
    This prevents false positives during transitions/half-load states.
    """
    try:
        # If we see normal markers, it is NOT a captcha page
        if driver.find_elements(By.CSS_SELECTOR, "article.item"):
            return True
        if driver.find_elements(By.CSS_SELECTOR, "a.item-link[href]"):
            return True
        if driver.find_elements(By.CSS_SELECTOR, "meta[property='og:title']"):
            return True
        if driver.find_elements(By.CSS_SELECTOR, ".info-data-price, .main-info__price"):
            return True
    except:
        pass
    return False


def wait_page_stable(driver, timeout=10):
    """
    Wait until either:
      - a normal marker appears, OR
      - block reason becomes detectable
    """
    def _ready(d):
        return page_looks_normal(d) or detect_block_reason(d) != ""

    try:
        WebDriverWait(driver, timeout).until(_ready)
    except TimeoutException:
        # If it times out, we still proceed (best effort)
        pass

# -------------------------------------------------------------------
# Checkpointing (municipality page URL)
# -------------------------------------------------------------------
def save_checkpoint(sale_url: str, page_url: str, page_num: int):
    payload = {"sale_url": sale_url, "page_url": page_url, "page_num": page_num, "ts": time.time()}
    try:
        with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log_error(f"Could not write checkpoint: {e}")


def load_checkpoint() -> Optional[dict]:
    if not os.path.exists(CHECKPOINT_FILE):
        return None
    try:
        with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None
    
# -------------------------------------------------------------------
# Scraping
# -------------------------------------------------------------------
def extract_details(driver):
    data = {
        "id": extract_listing_id(driver.current_url),
        "province": PROVINCE,
        "municipality": MUNICIPALITY,
        "price": "",
        "surface": "",
        "title": "",
        "type": "",
        "year": "",
        "consumption": "",
        "emissions": "",
        "url": driver.current_url,
    }
    
    wait = WebDriverWait(driver, 15)

    # Wait for a stable marker on detail pages
    try:
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "meta[property='og:title']")))
    except:
        pass

    # TITLE
    try:
        data["title"] = (driver.find_element(By.CSS_SELECTOR, "span.main-info__title-main").get_attribute("textContent").strip())
    except Exception:
        pass

    # PRICE
    for sel in [".info-data-price", "span.info-data-price", ".main-info__price"]:
        try:
            t = driver.find_element(By.CSS_SELECTOR, sel).text.strip()
            if t:
                data["price"] = t
                break
        except Exception:
            pass

    # SURFACE + TYPE
    try:
        facts = driver.find_elements(By.CSS_SELECTOR, "div.info-features span, .info-features span")
        for f in facts:
            t = f.text.strip()
            tl = t.lower()
            if (not data["surface"]) and ("m²" in tl):
                data["surface"] = t
            elif (not data["type"]) and any(k in tl for k in [
                "floor", "flat", "apartment", "house", "chalet",
                "duplex", "penthouse", "studio"
            ]):
                data["type"] = t
    except:
        pass

    # Scroll so characteristics / energy load
    try:
        driver.execute_script("window.scrollBy(0, 900);")
        time.sleep(0.6)
    except Exception:
        pass

    # YEAR BUILT (use textContent)
    try:
        items = driver.find_elements(By.CSS_SELECTOR, "div.details-property_features li, ul.details-property_features li")
        for li in items:
            t = (li.get_attribute("textContent") or "").strip()
            tl = t.lower()

            if any(k in tl for k in [
                "new housing development",
                "new development",
                "new build",
                "newly built",
                "obra nueva",
                "promoción nueva"
            ]):
                data["year"] = "NEW"
                break

            if ("built in" in tl) or ("year of construction" in tl) or ("construido en" in tl) or ("año de construcción" in tl):
                m = re.search(r"\b(19\d{2}|20\d{2})\b", t)
                if m:
                    data["year"] = m.group(1)
                    break
    except:
        pass

    # ENERGY (Consumption + Emissions)
    try:
        def grade_from_icon_class(cls: str) -> str:
            for c in (cls or "").split():
                if c.startswith("icon-energy-c-"):
                    g = c.replace("icon-energy-c-", "").strip()
                    return g.upper() if g else ""
            return ""

        labels = driver.find_elements(
            By.XPATH,
            "//span[starts-with(normalize-space(.), 'Consumption') or starts-with(normalize-space(.), 'Emissions')]"
        )

        for lab in labels:
            label_text = (lab.get_attribute("textContent") or lab.text or "").strip().lower()

            try:
                icon = lab.find_element(By.XPATH, "following-sibling::span[1]")
                icon_cls = icon.get_attribute("class") or ""
            except Exception:
                icon_cls = ""

            grade = grade_from_icon_class(icon_cls)

            in_process = False
            try:
                nearby = (lab.find_element(By.XPATH, "parent::*").get_attribute("textContent") or "").lower()
                if "in process" in nearby or "in progress" in nearby:
                    in_process = True
            except Exception:
                pass

            value = grade if grade else ("In process" if in_process else "")

            if "consumption" in label_text:
                data["consumption"] = value
            elif "emissions" in label_text:
                data["emissions"] = value
    except Exception:
        pass

    if not data["id"]:
        data["id"] = extract_listing_id(data["url"])

    return data

def make_driver():
    options = Options()
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--start-maximized")
    #options.page_load_strategy = "eager"

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()),
        options=options
    )

    stealth(driver,
        languages=["en-US", "en"],
        vendor="Google Inc.",
        platform="Win32",
        webgl_vendor="Intel Inc.",
        renderer="Intel Iris OpenGL Engine",
        fix_hairline=True,
    )
    return driver

def open_detail_in_new_tab(driver, url: str) -> bool:
    try:
        before = len(driver.window_handles)
        driver.execute_script("window.scrollBy(0, 300)")
        time.sleep(random.uniform(0.4,1.1))
        driver.execute_script("window.open(arguments[0])", url)

        # wait briefly for new tab handle to appear
        t0 = time.time()
        while len(driver.window_handles) <= before and time.time() - t0 < 5.0:
            time.sleep(0.05)
        jitter(JITTER_SHORT)
        time.sleep(3)
        if len(driver.window_handles) <= before:
            log_error(f"Tab did not open for {url}")
            return False

        # switch to new tab
        driver.switch_to.window(driver.window_handles[-1])

        # keep crawl2_0 pacing
        time.sleep(SLEEP_AFTER_OPEN_DETAIL)

        # ✅ IMPORTANT: use detail-context block handling
        # Isws edw na valw reset tou hard block flag, giati an to detect_block_reason 
        # vrei hard block, tote to handle_block tha kanei cooldown kai meta tha prepei 
        # na kanoume reset to flag gia na min kanei cooldown se kathe detail page meta 
        # apo hard block
        return True

    except WebDriverException as e:
        err0 = str(e).splitlines()[0] if str(e) else "WebDriverException"
        log_error(f"open_detail_in_new_tab failed for {url} :: {err0}")

        # recover to main tab
        try:
            if len(driver.window_handles) > 1:
                driver.close()
            driver.switch_to.window(driver.window_handles[0])
        except:
            pass
        return False


def crawl_one_municipality(driver, sale_url: str, max_pages=None,start_page_url: Optional[str] = None):
    # start at checkpoint page URL if provided
    entry_url = start_page_url or sale_url
    
    if not safe_get(driver, entry_url, context="listing"):
        log_error(f"Skipping municipality (unreachable): {sale_url}")
        return driver

    time.sleep(SLEEP_AFTER_OPEN_MUNI)
    
    # Determine page number from URL if possible (for checkpointing), otherwise start at 1
    page = 1
    m = re.search(r"/pagina-(\d+)\.htm", driver.current_url)
    if m:
        try:
            page = int(m.group(1))
        except Exception:
            page = 1

    while True:
        current_listing_url = driver.current_url
        print(f"\n🔎 Scraping listing page {page} for {MUNICIPALITY}, {PROVINCE}")
        time.sleep(SLEEP_LISTING_PAGE)

        # checkpoint each successfully opened listing page
        save_checkpoint(sale_url=sale_url, page_url=current_listing_url, page_num=page)

        # collect listing URLs first
        urls = []
        try:
            anchors = driver.find_elements(By.CSS_SELECTOR, "a.item-link[href]")
            for a in anchors:
                u = a.get_attribute("href")
                if u and "/en/inmueble/" in u:
                    urls.append(u)
        except Exception as e:
            log_error(f"Error collecting listing URLs on {driver.current_url} :: {e}")

        # de-dup preserve order
        seen = set()
        urls = [u for u in urls if not (u in seen or seen.add(u))]

        print(f"Found {len(urls)} listing URLs")

        for url in urls:
            print("➡ Opening:", url)

            ok = open_detail_in_new_tab(driver, url)
            if not ok:
                check = detect_block_reason(driver, context="listing")
                # if we got hard-block inside detail, we already cooled down; rebuild driver + return to listing page URL
                if check == "hard_block" or check == "varnish":
                    driver = reset_driver(driver)
                    safe_get(driver, current_listing_url, context="listing")
                jitter(JITTER_SHORT)
                continue

            try:
                details = extract_details(driver)
                # CSV
                append_row_csv(OUTPUT_FILE, details)
                # DB
                item = IdealistaItem(**details)
                PIPELINE.process_item(item, DummySpider())

            except Exception as e:
                log_error(f"Detail scrape failed for {url} :: {e}")

            finally:
                # always close and return to main tab
                try:
                    driver.close()
                    driver.switch_to.window(driver.window_handles[0])
                except:
                    pass

            time.sleep(SLEEP_BETWEEN_DETAILS)
            jitter(JITTER_SHORT)

        if max_pages is not None and page >= max_pages:
            break

        # next page (use safe_get)
        try:
            next_btn = driver.find_element(By.CSS_SELECTOR, "a.icon-arrow-right-after")
            next_url = next_btn.get_attribute("href")
            if not next_url:
                break
            print("➡ Going to next page:", next_url)

            if not safe_get(driver, next_url, context="listing"):
                log_error(f"Skipping pagination (unreachable): {next_url}")
                break

            page += 1
            jitter(JITTER_MED)

        except:
            print("❌ No more pages.")
            break
    return driver

def main():
    ensure_csv_header(OUTPUT_FILE)

    global PIPELINE
    PIPELINE = PostgresPipeline(dsn=PG_DSN, batch_size=PG_BATCH_SIZE, table_name=PG_TABLE)
    PIPELINE.open_spider(DummySpider())

    done = load_done_munis(DONE_MUNI_FILE)

    with open(MUNI_FILE, "r", encoding="utf-8") as f:
        muni_urls = [line.strip() for line in f if line.strip()]

    if MAX_MUNICIPALITIES is not None:
        muni_urls = muni_urls[:MAX_MUNICIPALITIES]

    # Resume from checkpoint (optional)
    ck = load_checkpoint()
    resume_sale = ck["sale_url"] if ck and ck.get("sale_url") else None
    resume_page_url = ck["page_url"] if ck and ck.get("page_url") else None

    print(f"Loaded {len(muni_urls)} municipality sale URLs")
    print(f"Already done: {len(done)}")
    if resume_sale and resume_page_url:
        print(f"Checkpoint found: sale_url={resume_sale} page_url={resume_page_url}")

    driver = make_driver()

    try:
        skipping_until_resume = bool(resume_sale)

        for idx, raw_sale_url in enumerate(muni_urls, 1):
            sale_url = ensure_english_url(raw_sale_url)

            if sale_url in done:
                continue

            # If checkpoint exists, skip until that municipality
            start_page_url = None
            if skipping_until_resume:
                if sale_url != ensure_english_url(resume_sale):
                    continue
                skipping_until_resume = False
                start_page_url = ensure_english_url(resume_page_url) if resume_page_url else None

            global MUNICIPALITY, PROVINCE
            MUNICIPALITY, PROVINCE = parse_muni_province_from_sale_url(sale_url)

            print(f"\n[{idx}/{len(muni_urls)}] Municipality sale URL: {sale_url}")
            print(f"   Parsed: {MUNICIPALITY}, {PROVINCE}")

            try:
                driver = crawl_one_municipality(
                    driver,
                    sale_url,
                    max_pages=MAX_PAGES_PER_MUNI,
                    start_page_url=start_page_url
                )
                # ✅ if a hard block happened during this municipality, reset driver/session
                ###   HARD_BLOCK_HIT = False
                #    driver = reset_driver(driver)
                    # don't mark municipality done (it likely didn't finish cleanly)
                #    continue

                append_done_muni(DONE_MUNI_FILE, sale_url)
                done.add(sale_url)

                time.sleep(SLEEP_BETWEEN_MUNICIPALITIES)
                jitter(JITTER_MED)

            except Exception as e:
                log_error(f"Municipality error (not marking done) for {sale_url} :: {e}")
                # ✅ if exception came after a hard block, still reset driver
                # recover cleanly
                driver = reset_driver(driver)
                time.sleep(5)
                jitter(JITTER_LONG)

    finally:
        try:
            driver.quit()
        except:
            pass

        if PIPELINE is not None:
            PIPELINE.close_spider(DummySpider())

    print(f"\n✅ DONE — Results appended to {OUTPUT_FILE}")
    print(f"✅ Done municipalities: {DONE_MUNI_FILE}")
    print(f"✅ Checkpoint file: {CHECKPOINT_FILE}")
    print(f"🧾 Errors log: {LOG_FILE}")


if __name__ == "__main__":
    main()
