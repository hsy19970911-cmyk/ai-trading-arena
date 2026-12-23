# 專案總覽：台股看盤與模擬交易程式

> 盤點時間：2026-12-24 03:00（台北）。盤點方式：讀電腦上的程式、資料檔和執行紀錄，沒有修改程式。
> 程式本體在使用者的 Windows 電腦，**不在這個 repo**。以下路徑都以程式資料夾 `元件\x86\` 為根目錄。

**驗證標記（六份文件共用）**

| 標記 | 意思 |
|---|---|
| ✅ 已驗證 | 有真實盤中資料、執行紀錄或資料檔可以佐證 |
| 🟡 部分驗證 | 讀過程式，或用模擬資料測過；真實盤中還沒確認 |
| ⚪ 未驗證 | 沒有證據，或只有使用者／註解的說法 |

## 1. 用途與界線

- 看台指期、大盤、族群和個股，同時跑多個策略的**模擬**交易，用成績決定哪些策略值得繼續。
- 只看報價、只記帳。✅ 全部 `.py` 搜尋不到群益下單元件（`SKOrderLib`）或送單函式。
- 目前規模：23 個 Python 檔、約 8,800 行，加上共用圖表 `ta.js`。

## 2. 技術環境

| 項目 | 內容 | 狀態 |
|---|---|---|
| 作業系統 | Windows | ✅ |
| Python | 3.14，**32 位元**（群益 x86 元件需要） | ✅ |
| 券商元件 | 群益 API 2.13.59，`SKCOM.dll`（COM） | ✅ |
| Python 套件 | `comtypes`、`pywin32`（`pythoncom`）；其他用標準函式庫，沒有 `requirements.txt` | ✅ |
| 網頁 | `ThreadingHTTPServer`，連接埠 8000；前端是純 JavaScript | ✅ |
| 手機 | 瀏覽器開網頁（要密鑰），外出走 Tailscale；推播用 ntfy | ✅ |
| 版本控制 | 沒有 Git，只有 `backup\` 自動備份 | ✅ |

## 3. 架構

```text
群益 API ──► watch_tx.py（主程式、報價分派、網頁伺服器）──► 瀏覽器／手機
                 │
                 ├─► automtx / luf / dispturn / 處置大跌買（模擬策略）──► CSV、JSON
證交所快照 ─► misfeed.py ─► limitup.py ─► luf.py
                  └─► sentilog.py（情緒歷史，只記錄）
Yahoo 等網站 ─► market.py / groups.py / bottomlight.py
CSV 帳本 ─► summary.py（模擬總覽）
Claude 排程 ─► claude_模擬帳.csv、claude_筆記\ ─► summary.py
```

啟動順序：`開啟看盤.pyw` → `watch_tx.py --gui` → `run_live()` → 登入 → `start_web()` → 訂報價與補歷史 K 線。

## 4. 目錄結構

| 路徑 | 內容 |
|---|---|
| `*.py`、`ta.js` | 程式本體 |
| `*.json` | 程式狀態、設定、快取 |
| `automtx_trades.csv`、`paper_*.csv`、`claude_*帳.csv` | 模擬帳本 |
| `精選族群.csv`、`族群修正.csv` | 使用者可以自己編輯的族群名單 |
| `kdata\` | 歷史 K 線（約 370 MB） |
| `twse_5sec\`、`broker\` | 5 秒委託統計、券商分點 |
| `bl_cache\`、`disp_cache\` | 落底燈號、處置回測的快取 |
| `claude_筆記\` | 每日筆記、`成績總表.md` |
| `logs\` | 每日執行紀錄、抓資料紀錄 |
| `backup\` | 程式舊版，最多自動留 60 個 `.py` |
| `抓資料\`、`舊檔\` | 抓資料用的 `.bat`、已停用的檔案 |

## 5. 功能模組

| 功能 | 網址 | 檔案 | 主要函式 |
|---|---|---|---|
| 台指期看盤、手動模擬 | `/` | `watch_tx.py` | `on_tick()`、`on_snapshot()`、`paper_check()`、`paper_action()` |
| 大盤、個股 | `/market`、`/market/stock` | `market.py` | `scan()`、`sentiment()`、`fetch_chips()`、`stock()` |
| 指數走勢（六格） | `/ixline` | `market.py`、`ta.js` | `ta()`、`twchart()` |
| 族群 | `/groups` | `groups.py` | `best()`、`groups()`、`data()`、`fetch_inst()`、`fetch_rev()` |
| 模擬總覽、明細 | `/sum`、`/sum/book` | `summary.py` | `trades_x()`、`view()`、`detail()`、`bars()`、`status()` |
| 處置股、大跌買 | `/chuzhi` | `watch_tx.py` | `fetch_lg()`、`lg_check()`、`on_lg_quote()` |
| 處置股轉折 | `/chuzhi` | `dispturn.py` | `on_quote()`、`_trade()` |
| 漲停資料收集 | `/limitup` | `limitup.py`、`misfeed.py` | `on_quote()`、`fetch()`、`closed_ready()` |
| 漲停隔夜股期 | `/luf` | `luf.py` | `tick()`、`on_quote()`、`wanted_symbols()` |
| 微台自動模擬 | `/auto` | `automtx.py` | `on_price()`、`_step()`、`_close()` |
| 落底燈號 | `/bottom` | `bottomlight.py` | `run_once()`、`compute()`、`fetch_taifex()` |
| 抓資料 | `/fetch` | `fetchjob.py` | `start_web()`、`start_k()`、`k_step()`、`save_tx()` |
| 手機連線 | `/phone`（限電腦本機） | `watch_tx.py` | `phone_urls()`、`push()` |
| 監控、備份 | 無 | `health.py` | `backup()`、`day_summary()`、`is_trading_day()` |
| 登入、狀態視窗 | 無 | `gui.py` | `login()`、`StatusWindow` |
| 五檔上限測試 | 無 | `limittest.py` | `pick()`、`step()` |

「首日放空」的程式還在 `watch_tx.py`，由 `DISP_SHORT_ON` 關閉。

## 6. 程式自己的 HTTP 介面

處理位置：`watch_tx.py` 的 `Handler`（`_auth()`、`_net()`、`do_GET()`、`do_POST()`）。

| 類型 | 路徑 |
|---|---|
| 讀資料（GET） | `/data`、`/bars`、`/ta/data`、`/market/data`、`/market/chart`、`/market/stockdata`、`/groups/data`、`/groups/spark`、`/sum/data`、`/sum/trades`、`/sum/bars`、`/auto/data`、`/luf/data`、`/limitup/data`、`/turn/data`、`/bottom/data`、`/fetch/data` |
| 改設定、操作模擬（POST） | 開頭為 `/paper`、`/disp`、`/lg`、`/tp`、`/lu`、`/luf`、`/am`、`/bt`、`/fetch` |

`/ta/data`、`/market/chart`、`/market/stockdata`、`/groups/spark` 會上網抓資料，走 `_net()`，不佔報價用的鎖。

## 7. 外部資料來源

| 來源 | 用途 | 使用位置 |
|---|---|---|
| 群益 API | 台指逐筆與 K 線、第 1 頁即時報價 | `watch_tx.py`、`fetchjob.py`、`fetch_*.py` |
| 證交所 MIS | 全市場快照、五檔 | `misfeed.py`、`market.py` |
| 證交所、櫃買 | 公司清單、三大法人、處置名單、休市日 | `market.py`、`groups.py`、`watch_tx.py`、`health.py` |
| 期交所 | 股期標的、法人未平倉 | `watch_tx.py`、`market.py`、`bottomlight.py` |
| Yahoo、新浪 | 個股與指數 K 線、國外指數 | `market.py`、`groups.py` |
| 股島數據、CMoney | 族群分類 | `groups.py` |
| 公開資訊觀測站 | 月營收 | `groups.py` |
| ntfy（Telegram 可選） | 手機推播 | `watch_tx.py` |

多數是公開網頁，沒有服務保證，改版或限流就可能中斷。

## 8. 資源清冊

| 資源 | 現況 |
|---|---|
| `kdata\min_TX00.csv` | 台指 1 分 K，約 27.6 萬根，2025-12-19 起，沒有重複列 ✅ |
| `kdata\daily_*.csv` | 253 檔日 K，另有加權指數 |
| `kdata\min_*.csv` | 253 檔現股 1 分 K（**只有部分日子**） |
| `kdata\fmin_*.csv` | 192 檔股期 1 分 K（約 237 MB，部分日子） |
| `kdata\taiex_1min_*.csv` | 加權指數 1 分 K，12 個檔 |
| `twse_5sec\` | 5 秒委託統計，2025-12-19～2026-12-18（休市日是空檔） |
| `broker\` | 分點進出，超過 2,000 檔 |
| 股期標的清單 `sf_list.json` | 253 檔 |

**Claude 排程**（平日，需要電腦上的 Claude 桌面程式連線）：盤前計畫 08:19、收盤隔夜單 13:35、晚上檢討 19:49。

**機密設定（只列位置，不列內容）**：`push.json` 存有推播頻道與手機連線密鑰，不可上傳。`logs\` 也會印出推播頻道，不可原檔上傳。群益帳密每次手動輸入，程式沒有寫入檔案的動作 ✅。
