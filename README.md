# Check Lucy 空室ウォッチャー (Raspberry Pi / Selenium + MQTT)

Raspberry Pi 上で某リゾートの**空室カレンダー**を定期チェックし、指定日の空きが見つかったら **MQTT 経由**で Homebridge（例：mqttthing）に通知するスクリプトです。  
ページは JS で描画されるため **Selenium + Chromium (headless)** を使用します。検知は「**日付の直後に価格（¥xx,xxx）が表示されている日＝空きあり**」というルールで行います。

---

## 要約

- **監視対象**: 施設の空室検索ページ  
- **検知**: カレンダーの `日付` の次行が `価格(¥xx,xxx)` → その日を “空きあり”  
- **通知**: MQTT publish → Homebridge/mqttthing の Motion Sensor で通知  
- **重複抑止＋再通知**: 同じ日でも `RENOTIFY_INTERVAL_MIN`（既定60分）ごとに再通知  
- **デバッグ**: 直近の HTML/TXT を `/var/tmp/lucy_watch_last.html` / `/var/tmp/lucy_watch_last.txt` に保存

---

## 前提条件（インストール）

> Raspberry Pi OS (Debian 12 “bookworm”) を想定

### APT パッケージ

```bash
sudo apt update
sudo apt install -y chromium chromium-driver        # Selenium 用
sudo apt install -y mosquitto-clients               # (任意) MQTT動作確認用
```

### Python 仮想環境（推奨） & pip モジュール

> APT の Python ライブラリと pip の混在を避けるため **venv を推奨**。

```bash
python3 -m venv /home/pi/.venvs/lucy
source /home/pi/.venvs/lucy/bin/activate
pip install -U pip setuptools wheel
pip install selenium paho-mqtt python-dotenv tenacity
```

---

## テスト

### ① Selenium の動作確認（`selenium_probe.py`）

リポジトリに置いた `selenium_probe.py` を使います（Chromium/ChromeDriver の headless 起動確認）。

```bash
# うまくいかないときはパスを明示
CHROMIUM_PATH=/usr/bin/chromium CHROMEDRIVER_PATH=/usr/bin/chromedriver /home/pi/.venvs/lucy/bin/python selenium_probe.py
```

期待結果：
- 標準出力に `title: Example Domain`
- `/var/tmp/selenium_probe.html` が作成

### ② MQTT の疎通確認

受信監視：
```bash
mosquitto_sub -h 127.0.0.1 -t home/lucy/availability -v
```

送信テスト（mqttthing を `"timeout": 5000` にしているなら **"1" だけ**でOK）：
```bash
mosquitto_pub -h 127.0.0.1 -t home/lucy/availability -m 1
```

### ③ スクリプト実行テスト

```bash
export CHROMIUM_PATH=/usr/bin/chromium
export CHROMEDRIVER_PATH=/usr/bin/chromedriver
export TARGET_DATES=2025-09-05,2025-09-08,2025-09-24
export MQTT_HOST=127.0.0.1
export MQTT_TOPIC=home/lucy/availability

/home/pi/.venvs/lucy/bin/python lucy_watch_selenium.py
```

期待結果：
- `/var/tmp/lucy_watch_last.html` / `…txt` が更新  
- ログに `Detected available dates: ...` が表示  
- 該当日で `MQTT pulsed to ...` が出力

---

## インストール（常時運用 / cron）

10分ごとに実行する例：

```bash
crontab -e
```

```cron
# venv + headless 実行。PATH が細いので実行ファイルは環境変数で指定
*/10 * * * * CHROMIUM_PATH=/usr/bin/chromium CHROMEDRIVER_PATH=/usr/bin/chromedriver /home/pi/.venvs/lucy/bin/python /home/pi/src/check_lucy/lucy_watch_selenium.py >> /home/pi/lucy_watch.log 2>&1
```

> Home アプリ側で、このセンサーの**通知をON**にしてください。  
> mqttthing を `"timeout": 5000` にしておくと、スクリプトは **"1" だけ publish** すれば自動で false に戻ります（取りこぼし減）。

---

## `.env` の例

プロジェクト直下に `.env` を作成（`python-dotenv` が読み込みます）：

```env
# --- 監視対象 ---
TARGET_DATES=2025-09-05,2025-09-08,2025-09-24

# --- Selenium 待機 ---
WAIT_SEC=25

# --- 通知の抑止・再通知 ---
SUPPRESS_DUPLICATES=true
RENOTIFY_INTERVAL_MIN=60
NO_NEW_LOG_INTERVAL_MIN=60

# --- MQTT ---
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_USERNAME=youruser
MQTT_PASSWORD=yourpass
MQTT_TOPIC=home/lucy/availability

# --- 実行ファイルの明示（cron用に推奨） ---
CHROMIUM_PATH=/usr/bin/chromium
CHROMEDRIVER_PATH=/usr/bin/chromedriver
```

---

## Homebridge (mqttthing) 設定例（任意）

```json
{
  "accessory": "mqttthing",
  "type": "motionSensor",
  "name": "LUCY 空室",
  "url": "mqtt://127.0.0.1:1883",
  "username": "youruser",
  "password": "yourpass",
  "topics": {
    "getMotionDetected": "home/lucy/availability"
  },
  "onValue": "1",
  "offValue": "0",
  "integerValue": true,
  "timeout": 5000
}
```

---

## トラブルシュート（要点のみ）

- **Selenium が起動しない / NoSuchDriver**  
  `chromium --version` と `chromedriver --version` が出るか確認。cron では `CHROMIUM_PATH` と `CHROMEDRIVER_PATH` を環境で指定。  
- **Homebridge が反応しない**  
  トピック・値（"1"/"0"）・認証を確認。`mosquitto_sub/pub` でブローカー疎通を先に確認。  
- **`RequestsDependencyWarning`**  
  venv 内で実行（本READMEの手順通り）にすれば解消。  
- **paho-mqtt の DeprecationWarning**  
  コード側で paho-mqtt 2.x の `callback_api_version=VERSION2` を使う実装にしてあります。必要に応じて MQTTv311 に変更してください。

---

Happy monitoring! 🎛️📣

(Almost as-is ChatGPT output!)
