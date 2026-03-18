import os
import time
import random
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import WebDriverException
from selenium_stealth import stealth
from webdriver_manager.chrome import ChromeDriverManager


BASE = "https://www.idealista.com"
MAPS_URL = "https://www.idealista.com/maps/"

SALE_OUT_FILE = "municipality_sale_urls.txt"
DONE_MUNI_FILE = "municipalities_done.txt"
LOG_FILE = "url_lister_errors.log"

# Testing knobs (set None for full run)
MAX_PROVINCES = None
MAX_MUNICIPALITIES = None

# Speed knobs (tune gently)
GET_RETRIES = 3
JITTER_SHORT = (0.35, 0.9)
JITTER_MED = (0.8, 1.8)


def jitter(rng):
    time.sleep(random.uniform(rng[0], rng[1]))


def log_error(msg: str):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}\n"
    print("   ⚠️", msg)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line)

def is_rate_limited(driver) -> bool:
    html = (driver.page_source or "").lower()
    # idealista message you saw + common captcha words
    return (
        "muchas peticiones" in html
        or "recibiendo muchas peticiones" in html
        or "vaya! parece que estamos" in html
        or "captcha" in html
    )


def safe_get(driver, url: str, retries=GET_RETRIES) -> bool:
    """
    Navigate with retries. Returns True if navigation succeeded, else False.
    Handles transient DNS/network issues and pauses on rate-limit/captcha.
    """
    for attempt in range(1, retries + 1):
        try:
            driver.get(url)

            # ✅ If rate-limited / captcha page appears, pause for manual solve
            if is_rate_limited(driver):
                print("\n🧩 Idealista rate-limit / captcha detected.")
                print(f"URL: {url}")
                print("Solve the captcha in the opened browser window.")
                input("Then press ENTER here to continue... ")

                # After solve, give a cooldown so you don't instantly hit it again
                cooldown = random.uniform(60, 180)  # 1–3 minutes
                print(f"⏳ Cooling down for {int(cooldown)}s...")
                time.sleep(cooldown)
            return True
        
        except WebDriverException as e:
            err0 = str(e).splitlines()[0] if str(e) else "WebDriverException"
            log_error(f"GET failed ({attempt}/{retries}) for {url} :: {err0}")
            time.sleep(1.2 * attempt + random.uniform(0.0, 1.0))
        





def soup(driver):
    return BeautifulSoup(driver.page_source, "lxml")


def extract_maps_links(bs: BeautifulSoup):
    links = []
    for a in bs.select("a[href]"):
        href = (a.get("href", "") or "").strip()
        if not href:
            continue
        if href.startswith("/maps/"):
            links.append(urljoin(BASE, href))

    # de-dup preserve order
    seen = set()
    out = []
    for u in links:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def looks_like_province(url: str) -> bool:
    return re.search(r"/maps/[^/]+/?$", url) is not None


def extract_sale_link_from_municipality(bs: BeautifulSoup) -> str:
    """
    Municipality page contains a link like:
    https://www.idealista.com/venta-viviendas/abegondo-a-coruna/
    href might be absolute or relative.
    """
    for a in bs.select("a[href]"):
        href = (a.get("href", "") or "").strip()
        if not href:
            continue

        if "/venta-viviendas/" in href or "/geo/venta-viviendas/" in href:
            return href if href.startswith("http") else urljoin(BASE, href)

    return ""


def load_set(path: str) -> set:
    if not os.path.exists(path):
        return set()
    out = set()
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                out.add(s)
    return out


def append_line(path: str, line: str):
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def light_scroll(driver, steps=2):
    # much lighter than full scroll
    for _ in range(steps):
        driver.execute_script("window.scrollBy(0, 1200);")
        jitter(JITTER_SHORT)


def run():
    # Resume support
    seen_sale_urls = load_set(SALE_OUT_FILE)
    done_munis = load_set(DONE_MUNI_FILE)

    print(f"Resume: loaded {len(seen_sale_urls)} sale URLs already saved")
    print(f"Resume: loaded {len(done_munis)} municipalities already processed")

    options = Options()
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--start-maximized")

    # ✅ speed: don't wait for every subresource
    options.page_load_strategy = "eager"

    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()),
        options=options
    )

    stealth(driver,
        languages=["es-ES", "es", "en-US", "en"],
        vendor="Google Inc.",
        platform="Win32",
        webgl_vendor="Intel Inc.",
        renderer="Intel Iris OpenGL Engine",
        fix_hairline=True,
    )

    try:
        print("Opening:", MAPS_URL)
        if not safe_get(driver, MAPS_URL):
            raise RuntimeError("Could not open maps root page.")

        jitter(JITTER_MED)
        # small scroll to ensure province list loads
        light_scroll(driver, steps=3)

        bs_root = soup(driver)
        root_links = extract_maps_links(bs_root)

        province_urls = []
        for u in root_links:
            if u.rstrip("/") == MAPS_URL.rstrip("/"):
                continue
            if looks_like_province(u):
                province_urls.append(u)

        # de-dup
        seen = set()
        province_urls = [u for u in province_urls if not (u in seen or seen.add(u))]

        if MAX_PROVINCES:
            province_urls = province_urls[:MAX_PROVINCES]

        print("Provinces found:", len(province_urls))

        for pi, prov in enumerate(province_urls, 1):
            print(f"\n[{pi}/{len(province_urls)}] Province: {prov}")

            if not safe_get(driver, prov):
                log_error(f"Skipping province (unreachable): {prov}")
                continue

            jitter(JITTER_MED)
            # province pages might load munis as you scroll a bit
            light_scroll(driver, steps=2)

            bs_prov = soup(driver)
            muni_links = extract_maps_links(bs_prov)
            muni_links = [u for u in muni_links if u.rstrip("/") != prov.rstrip("/")]

            # de-dup
            seen2 = set()
            muni_links = [u for u in muni_links if not (u in seen2 or seen2.add(u))]

            if MAX_MUNICIPALITIES:
                muni_links = muni_links[:MAX_MUNICIPALITIES]

            print("  Municipalities (raw):", len(muni_links))

            new_saved_this_province = 0
            processed_this_province = 0

            for mi, muni in enumerate(muni_links, 1):
                # ✅ checkpoint skip
                if muni in done_munis:
                    continue

                print(f"   - [{mi}/{len(muni_links)}] {muni}")

                if not safe_get(driver, muni):
                    log_error(f"Skipping municipality (unreachable): {muni}")
                    # mark as done? NO (so it can be retried next run)
                    continue

                jitter(JITTER_MED)

                bs_m = soup(driver)
                sale = extract_sale_link_from_municipality(bs_m)

                # If not found quickly, do a small scroll + retry once (fast + robust)
                if not sale:
                    light_scroll(driver, steps=2)
                    bs_m = soup(driver)
                    sale = extract_sale_link_from_municipality(bs_m)

                if sale:
                    if sale not in seen_sale_urls:
                        append_line(SALE_OUT_FILE, sale)
                        seen_sale_urls.add(sale)
                        new_saved_this_province += 1
                        print("     ✔ sale:", sale)
                    else:
                        print("     ↺ already saved")
                else:
                    log_error(f"No sale link found for municipality: {muni}")

                # ✅ mark municipality done and persist immediately
                append_line(DONE_MUNI_FILE, muni)
                done_munis.add(muni)

                processed_this_province += 1
                jitter(JITTER_SHORT)

            print(f"✅ Province done. Processed munis: {processed_this_province}. Newly saved sale URLs: {new_saved_this_province}. Total sale URLs: {len(seen_sale_urls)}")

        print(f"\n✅ DONE — Total sale URLs saved: {len(seen_sale_urls)}")
        print(f"Sale URLs file: {SALE_OUT_FILE}")
        print(f"Done municipalities file: {DONE_MUNI_FILE}")
        print(f"Errors log: {LOG_FILE}")

    finally:
        driver.quit()


if __name__ == "__main__":
    run()
