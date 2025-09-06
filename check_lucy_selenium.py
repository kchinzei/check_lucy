#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#    The MIT License (MIT)
#    Copyright (c) Kiyo Chinzei (kchinzei@gmail.com)
#    Permission is hereby granted, free of charge, to any person obtaining a copy
#    of this software and associated documentation files (the "Software"), to deal
#    in the Software without restriction, including without limitation the rights
#    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
#    copies of the Software, and to permit persons to whom the Software is
#    furnished to do so, subject to the following conditions:
#    The above copyright notice and this permission notice shall be included in
#    all copies or substantial portions of the Software.
#    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
#    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
#    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
#    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
#    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
#    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
#    THE SOFTWARE.
"""
Check Lucy 空室監視（Raspberry Pi / Selenium + Chromium）
- 画面テキストから「日付の直後が価格(¥xx,xxx)」を空きあり日として検出
- 指定日の空きが見つかったら MQTT でモーション(1→0)パルス → Homebridge(mqttthing) で通知
- 同じ日についての重複通知は /var/tmp/lucy_avail_state.json で抑止
- ★ 新機能: RENOTIFY_INTERVAL_MIN（既定=60分）ごとに“抑止状態を自動クリア”し、同じ空きでも再通知
- ★ 追加: “No new availability.” のログを NO_NEW_LOG_INTERVAL_MIN（既定=60分）でレート制御

事前準備:
  sudo apt update
  sudo apt install -y chromium chromium-driver
  pip3 install --upgrade selenium paho-mqtt python-dotenv tenacity

環境変数（.env 例）:
  TARGET_DATES=2025-09-05,2025-09-08,2025-09-24
  WAIT_SEC=25
  SUPPRESS_DUPLICATES=true
  RENOTIFY_INTERVAL_MIN=60           # ← これが“1時間ごとに再通知”の設定（分単位）
  NO_NEW_LOG_INTERVAL_MIN=60         # ← “No new ...” ログを1時間に1度だけ出す
  MQTT_HOST=127.0.0.1
  MQTT_PORT=1883
  MQTT_USERNAME=youruser
  MQTT_PASSWORD=yourpass
  MQTT_TOPIC=home/lucy/availability
  CHROMIUM_PATH=/usr/bin/chromium
  CHROMEDRIVER_PATH=/usr/bin/chromedriver

cron（10分おき）:
  */10 * * * * CHROMIUM_PATH=/usr/bin/chromium CHROMEDRIVER_PATH=/usr/bin/chromedriver /usr/bin/python3 /home/pi/lucy_watch_selenium.py >> /home/pi/lucy_watch.log 2>&1
"""

import os
import re
import sys
import json
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Set, Tuple, Any

from tenacity import retry, stop_after_attempt, wait_fixed

# ---- .env 読み込み ----
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

HOTEL_URL = "https://hoshinoresorts.com/ja/hotels/lucyozehatomachi/roomsearch/"

# デバッグダンプ & 状態ファイル
STATE_PATH = Path("/var/tmp/lucy_avail_state.json")
DUMP_HTML = Path("/var/tmp/lucy_watch_last.html")
DUMP_TXT  = Path("/var/tmp/lucy_watch_last.txt")

# 監視対象設定
TARGET_DATES = [d.strip() for d in os.getenv("TARGET_DATES", "").split(",") if d.strip()]
WAIT_SEC = int(os.getenv("WAIT_SEC", "25"))
SUPPRESS_DUP = os.getenv("SUPPRESS_DUPLICATES", "true").lower() == "true"

# ★ 再通知/ログのレート制御
RENOTIFY_INTERVAL_MIN = int(os.getenv("RENOTIFY_INTERVAL_MIN", "60"))           # 分
NO_NEW_LOG_INTERVAL_MIN = int(os.getenv("NO_NEW_LOG_INTERVAL_MIN", "60"))       # 分

# MQTT 設定
MQTT_HOST = os.getenv("MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USERNAME") or os.getenv("MQTT_USER")
MQTT_PASS = os.getenv("MQTT_PASSWORD") or os.getenv("MQTT_PASS")
MQTT_TOPIC = os.getenv("MQTT_TOPIC", "home/lucy/availability")

# ---- MQTT ----
try:
    import paho.mqtt.client as mqtt
except Exception as e:
    print("ERROR: paho-mqtt が必要です: pip3 install paho-mqtt", file=sys.stderr)
    raise

def publish_motion_pulse(payload_on="1", payload_off="0", hold_sec=3) -> None:
    """Homebridge mqttthing の motionSensor を想定: 1→(hold)→0 を送る（timeout未使用の構成向け）"""
    c = mqtt.Client(protocol=mqtt.MQTTv5,
                    callback_api_version=getattr(mqtt, "CallbackAPIVersion").VERSION2)
    if MQTT_USER:
        c.username_pw_set(MQTT_USER, MQTT_PASS)
    c.connect(MQTT_HOST, MQTT_PORT, 60)
    c.publish(MQTT_TOPIC, payload_on, qos=1, retain=False)
    time.sleep(hold_sec)
    c.publish(MQTT_TOPIC, payload_off, qos=1, retain=False)
    c.disconnect()

# ---- Selenium ----
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
except Exception:
    print("ERROR: selenium が必要です: pip3 install selenium", file=sys.stderr)
    raise

def _find_exec(cands) -> str | None:
    for p in cands:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None

def _new_driver():
    """Chromium / chromedriver を環境・代表パスから探し、ヘッドレスで起動"""
    chromium = os.getenv("CHROMIUM_PATH") or _find_exec(["/usr/bin/chromium", "/usr/bin/chromium-browser"])
    chromedriver = os.getenv("CHROMEDRIVER_PATH") or _find_exec([
        "/usr/bin/chromedriver",
        "/usr/lib/chromium/chromedriver",
        "/usr/lib/chromium-browser/chromedriver",
    ])
    if not chromedriver:
        raise RuntimeError("chromedriver が見つかりません。`sudo apt install chromium-driver` を実行してください。")

    def _opts(headless_flag: str) -> Options:
        o = Options()
        o.add_argument(headless_flag)      # "--headless=new" or "--headless"
        o.add_argument("--no-sandbox")
        o.add_argument("--disable-dev-shm-usage")
        o.add_argument("--disable-gpu")
        o.add_argument("--lang=ja-JP")
        if chromium:
            o.binary_location = chromium
        return o

    # 新旧 headless を順に試す
    for flag in ["--headless=new", "--headless"]:
        try:
            return webdriver.Chrome(service=Service(chromedriver), options=_opts(flag))
        except Exception as e:
            print(f"[selenium] try {flag} failed: {e}")
            continue
    raise RuntimeError("Chromium がヘッドレスで起動できませんでした。")

@retry(stop=stop_after_attempt(3), wait=wait_fixed(3))
def fetch_page() -> Tuple[str, str]:
    """Seleniumでページを開き、HTML/innerText を返す（ダンプも保存）"""
    driver = _new_driver()
    try:
        driver.set_page_load_timeout(60)
        driver.get(HOTEL_URL)
        time.sleep(WAIT_SEC)  # JS描画待ち
        html = driver.page_source
        # innerText の方が人間可視の並びに近い
        text = driver.find_element(By.TAG_NAME, "body").get_attribute("innerText") or ""
        DUMP_HTML.write_text(html, encoding="utf-8")
        DUMP_TXT.write_text(text, encoding="utf-8")
        return html, text
    finally:
        driver.quit()

# ---- 状態管理（互換 & 拡張: per-date に last_notified を持つ）----
def _now_iso() -> str:
    # JST で良ければ timezone(timedelta(hours=9))。ここではローカルタイムを ISO で（tz情報付）
    return datetime.now(timezone.utc).astimezone().isoformat()

def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except Exception:
        return None

def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            st = {}
    else:
        st = {}

    # 旧フォーマット（bool）→ 新フォーマットに移行
    migrated = False
    for k, v in list(st.items()):
        if isinstance(v, bool):
            st[k] = {"available": v, "last_notified": None}
            migrated = True
    if "__meta__" not in st:
        st["__meta__"] = {"last_no_new_log": None}
        migrated = True
    if migrated:
        save_state(st)
    return st

def save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

# ---- テキスト解析（空き日抽出）----
MONTH_HDR = re.compile(r'^\s*(\d{4})年\s*(\d{1,2})月\s*$')
# 例: "¥24,640" / "¥ 24,640" / "¥24,640円〜" などを許容
PRICE_LINE = re.compile(r'^\s*¥\s*[\d,]+(?:円)?(?:.*)?$')

def extract_available_dates_from_text(fulltext: str) -> Set[str]:
    """
    画面テキストから「空きあり日(=日付の次の非空行が価格)」を YYYY-MM-DD の集合で返す。
    - 「YYYY年M月」見出しで年・月を切替
    - 日付(1〜31)の直後に価格行があればその日は予約可
    """
    lines = [ln.strip() for ln in fulltext.splitlines()]
    y, m = None, None
    avail: Set[str] = set()

    i = 0
    while i < len(lines):
        ln = lines[i]

        # 月見出し（例: "2025年9月"）
        mh = MONTH_HDR.match(ln)
        if mh:
            y, m = int(mh.group(1)), int(mh.group(2))
            i += 1
            continue

        # 日付（1〜31）
        if ln.isdigit():
            d = int(ln)
            if 1 <= d <= 31 and y and m:
                # 次の非空行を拾い、価格なら空きあり
                j = i + 1
                while j < len(lines) and lines[j] == "":
                    j += 1
                if j < len(lines) and PRICE_LINE.match(lines[j]):
                    avail.add(f"{y:04d}-{m:02d}-{d:02d}")
        i += 1
    return avail

# ---- メイン ----
def main() -> int:
    if not TARGET_DATES:
        print("ERROR: TARGET_DATES 未設定（例: 2025-09-05,2025-09-08）", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc).astimezone()
    # print(f"[{now.isoformat()}] Check {', '.join(TARGET_DATES)}")

    try:
        html, text = fetch_page()
    except Exception as e:
        print(f"ERROR: ページ取得失敗: {e}", file=sys.stderr)
        return 3

    # 空きあり日を抽出
    avail_dates = extract_available_dates_from_text(text)
    print(f"[{now.isoformat()}] Detected available dates:", ", ".join(sorted(avail_dates)) or "(none)")

    state = load_state()
    meta = state.get("__meta__", {"last_no_new_log": None})
    any_new = False
    renotify_td = timedelta(minutes=RENOTIFY_INTERVAL_MIN)

    for d in TARGET_DATES:
        ok_now = d in avail_dates

        entry: dict[str, Any] = state.get(d) or {"available": False, "last_notified": None}
        prev_ok = bool(entry.get("available"))
        last_notified_ts = _parse_iso(entry.get("last_notified"))
        should_notify = False

        if ok_now:
            if not SUPPRESS_DUP:
                should_notify = True
            else:
                # 新規で空きになった / 以前は空きじゃなかった
                if not prev_ok:
                    should_notify = True
                else:
                    # ★ 前回通知から RENOTIFY_INTERVAL_MIN を超えたら再通知
                    if last_notified_ts is None or (now - last_notified_ts) >= renotify_td:
                        should_notify = True

        if should_notify:
            try:
                publish_motion_pulse("1", "0", hold_sec=3)  # timeout 方式なら ON だけ送る関数に差し替えてOK
                print(f"[{d}] MQTT pulsed to {MQTT_TOPIC}")
            except Exception as e:
                print(f"[{d}] MQTT 送信失敗: {e}", file=sys.stderr)
            entry["last_notified"] = _now_iso()
            any_new = True

        entry["available"] = ok_now
        state[d] = entry

    # “No new ...” ログは 1時間に1回まで
    if not any_new:
        last_log = _parse_iso(meta.get("last_no_new_log"))
        if (last_log is None) or (now - last_log >= timedelta(minutes=NO_NEW_LOG_INTERVAL_MIN)):
            print("No new availability.")
            meta["last_no_new_log"] = _now_iso()
            state["__meta__"] = meta
        else:
            # 静かに終了（レート制御）
            pass
    else:
        # 通知があった場合も meta は保存（last_no_new_log はそのまま）
        state["__meta__"] = meta

    try:
        save_state(state)
    except Exception as e:
        print(f"状態保存失敗: {e}", file=sys.stderr)

    return 0

if __name__ == "__main__":
    sys.exit(main())
