#!/usr/bin/env python3
import os, time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By

# 手動で上書きしたい場合は環境変数で：
#   CHROMIUM_PATH=/usr/bin/chromium CHROMEDRIVER_PATH=/usr/lib/chromium/chromedriver python3 selenium_probe.py

def find_exec(cands):
    for p in cands:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None

def new_driver():
    chromium_env = os.getenv("CHROMIUM_PATH")
    driver_env   = os.getenv("CHROMEDRIVER_PATH")

    chromium = chromium_env or find_exec([
        "/usr/bin/chromium", "/usr/bin/chromium-browser"
    ])
    chromedriver = driver_env or find_exec([
        "/usr/bin/chromedriver",
        "/usr/lib/chromium/chromedriver",
        "/usr/lib/chromium-browser/chromedriver",
    ])

    print("[probe] chromium =", chromium)
    print("[probe] chromedriver =", chromedriver)

    if not chromedriver:
        raise RuntimeError("chromedriver が見つかりません。apt で chromium-driver を入れてください。")

    opts = Options()
    # 旧いChromiumでは --headless=new 非対応 → フォールバック
    for headless_flag in ["--headless=new", "--headless"]:
        try:
            o = Options()
            o.add_argument(headless_flag)
            o.add_argument("--no-sandbox")
            o.add_argument("--disable-dev-shm-usage")
            o.add_argument("--disable-gpu")
            o.add_argument("--lang=ja-JP")
            if chromium:
                o.binary_location = chromium
            drv = webdriver.Chrome(service=Service(chromedriver), options=o)
            print("[probe] launched with", headless_flag)
            return drv
        except Exception as e:
            print(f"[probe] failed with {headless_flag}: {e}")
            continue
    raise RuntimeError("Chromium のヘッドレス起動に失敗しました。")

def main():
    drv = new_driver()
    try:
        url = "https://example.com"
        drv.set_page_load_timeout(60)
        drv.get(url)
        time.sleep(2)
        print("[probe] title:", drv.title)
        Path("/var/tmp/selenium_probe.html").write_text(drv.page_source, encoding="utf-8")
        print("[probe] saved /var/tmp/selenium_probe.html")
    finally:
        drv.quit()

if __name__ == "__main__":
    main()

