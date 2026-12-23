# 資料格式與流向

> 更新：2026-12-24。欄位是從程式寫檔的位置和實際檔案核對的；標 ⚪ 的檔案還沒產生過，欄位只依程式確認。
> CSV 編碼：交易帳本是 `utf-8-sig`，`kdata\` 是 `utf-8`。金額單位是新台幣元。

## 1. 資料流向

```text
群益逐筆／報價 ─► watch_tx.on_tick、on_snapshot ─► 記憶體 1 分 K ─► fetchjob.save_tx ─► kdata\min_TX00.csv
                    ├─► automtx.on_price ─► automtx_trades.csv
                    ├─► on_lg_quote ─► paper_disp_long.csv
                    ├─► dispturn.on_quote ─► disp_auctions.csv、paper_disp_turn.csv
                    └─► luf.on_quote ─► paper_luf.csv
證交所快照 ─► misfeed.feed ─► limitup.on_quote ─► limitup_touches.csv ─► luf.tick（定候選）
Claude 排程 ─► claude_模擬帳.csv
以上帳本（手動模擬除外）─► summary.trades_x ─► 模擬總覽
```

## 2. 交易帳本

### `automtx_trades.csv`：微台自動模擬（一列＝一筆完整交易）
寫入：`automtx._csv()`

| 欄位 | 說明 |
|---|---|
| 日期 | 盤的日期，`YYYY-MM-DD`；半夜出場的夜盤單算開盤那天 |
| 進場時間、出場時間 | `HH:MM:SS` |
| 方向、口數 | 多／空；1 口 |
| 進場價、出場價 | 指數點 |
| 點數 | **已扣 8 點成本** |
| 損益(元) | 點數 × 10 × 口數，**已扣成本** |
| 出場原因 | 停損、到目標停利、收盤前平倉、盤別結束平倉 |
| 版本 | `v2-ORB20-D`、`v4-ROOM-D`、`v2-ORB20-N`、`v2-ORB20-N0200` |

### `paper_luf.csv`：漲停隔夜股期 ⚪
寫入：`luf._write()`。一列＝一筆完整交易。
欄位：買進日、賣出日、股票、股期、口數、每口股數、買進價、賣出價、報酬%、損益(元)、本金級距、備註。
損益**已扣**手續費和期交稅。

### `paper_disp_long.csv`：處置股大跌買 ⚪
寫入：`watch_tx._lg_trade()`。買、賣各一列。
欄位：日期、時間、股票、組別、腿、動作、張數、成交價、損益(元)、手續費+稅、原因。
損益只在賣出列，**沒扣成本**。

### `paper_disp_turn.csv`：處置股轉折
寫入：`dispturn._trade()`。買、賣各一列。
欄位：日期、時間、股票、訊號、動作、口數、價格、損益(元)、費用、原因。
損益只在賣出列，**沒扣成本**；費用是單邊。訊號有：收盤確認、盤中跌停打開、2分盤爆量、跌停賣壓縮小。

### `paper_disp_long_notp.csv`、`paper_disp_turn_notp.csv`：不停利對照 ⚪
寫入：`watch_tx._lg_notp()`、`dispturn._notp_close()`。
共同欄位：日期、時間、股票、買進日、買進價、賣出價、報酬%、扣成本後%、原本規則是否已停利、原因。大跌買多「組別、腿」，轉折多「訊號」。

### `paper_trades.csv`：台指手動模擬
寫入：`watch_tx._paper_write()`。每次成交一列。
欄位：日期、時間、商品、動作、口數、成交價、平倉損益(元)、手續費+稅、原因。
損益**沒扣成本**；沒有列入模擬總覽。

### `claude_模擬帳.csv`、`claude_實驗帳.csv`
寫入：Claude 排程，只追加、不改舊列。

| 欄位 | 說明 |
|---|---|
| 日期、排程、商品、代號、方向、口數 | 前後兩列要一致，用來配對同一筆單 |
| 觸發條件、停損、目標、最晚出場 | 計畫內容 |
| 進場時間、進場價、出場時間、出場價 | 實際成交 |
| 點數或% | 文字或數字 |
| 損益(元) | **沒扣成本** |
| 成本(元) | 來回合計 |
| 狀態 | 計畫、持有中、已出場-停損／停利／時間到／隔天開盤、未觸發、取消 |
| 理由 | 開頭放假設代號，例如 `[H1]` |
| 假設 | 只有實驗帳有 |

排程、觸發條件、狀態、理由等欄位含「測試」的列，總覽不計算（`summary.TEST_KEYS`）。

### 成本口徑

| 帳本 | 損益欄 | 總覽怎麼算 |
|---|---|---|
| `automtx_trades.csv`、`paper_luf.csv` | 已扣 | 直接用 |
| `paper_disp_long.csv`、`paper_disp_turn.csv` | 沒扣 | 減兩次單邊費用 |
| `claude_*帳.csv` | 沒扣 | 減「成本(元)」 |

## 3. 模擬總覽的統一格式

`summary.trades_x()` 把各帳本轉成同一種紀錄：

| 欄位 | 說明 |
|---|---|
| `b` | 帳本名稱 |
| `d` | 損益算在哪天。股票類與 Claude 帳用出場日，微台用帳上的盤日期 |
| `net` | 扣成本後損益 |
| `side` | 多／空 |
| `kind` | 微台／股期 |
| `hold` | 當沖／留倉 |
| `name` | 商品或股票名稱 |
| `o` | 當天排序用的分鐘數 |
| `dup` | 1＝跟另一個策略的單完全相同，總計不重複算 |

## 4. 訊號與觀察資料

| 檔案 | 寫入 | 主要欄位 |
|---|---|---|
| `limitup_touches.csv` | `limitup.save()` | 日期、代號、名稱、參考價、漲停價、首次碰到、碰到時委買張／委賣張、碰到時量/昨量、鎖住時最大委買張、打開次數、碰到後最低、13:00鎖住、收盤價、收盤鎖住、隔天開盤、A／B／C 做法的結果 |
| `disp_auctions.csv` | `dispturn._log_auction()` | 日期、時間、代號、名稱、處置起、處置迄、基準價、昨收、撮合價、這盤量(張)、累計量、買一張數、賣一張數、在跌停 |
| `bottom_lights.csv` | `bottomlight.run_once()` | 日期、收盤、距60日高、亮燈數、階段、10 個燈、有資料燈數。12/24 新版起，沒資料會寫「無資料」 |
| `bottom_lights_修正前_20261224.csv` | 新版第一次執行時另存 | 修正前的原始內容，不再更動 |
| `senti_log\bottom_signals.csv` | `bottomlight._log_signal()` | 每次算出的燈號，只增不改 |
| `senti_log\sentiment_日期.csv` | `sentilog.sample()` | 每分鐘：A、B、C 情緒、品質欄位、台指期價格與起算價 |
| `senti_log\groups_日期.csv` | `sentilog.group_rows()` | 每分鐘各大類、細族群分數 |
| `senti_log\stocks_日期.csv` | `sentilog.sample()` | 前 50 大每檔委買、委賣張數 |
| `senti_log\returns_日期.csv` | `sentilog.make_returns()` | 13:46 後計算的 1、5、15、30 分鐘報酬 |
| `senti_log\basket_日期.json` | `sentilog.basket()` | 當天固定的名單與權重 |
| `disp_events.csv` | `disp_backtest.py` | 市場、代號、名稱、處置起、處置迄、天數、第幾次、類型、入關前6日漲跌、條件 |

## 5. 行情資料

| 檔案 | 欄位 | 注意 |
|---|---|---|
| `kdata\min_TX00.csv`、`min_代號.csv`、`fmin_代號.csv` | `date,time,open,high,low,close,volume` | `date` 是 `YYYYMMDD`；**`time` 是該根的結束時間** |
| `kdata\daily_代號.csv` | `date,open,high,low,close,volume` | 日 K |
| `kdata\taiex_1min_年份.csv` | `date,time,open,high,low,close` | 沒有成交量；依程式註解 🟡 |
| `twse_5sec\日期.csv` | `time,buy_cnt,buy_qty,sell_cnt,sell_qty,deal_cnt,deal_qty,deal_amt` | 休市日是空檔 |

`fmin_` 的代號是**現股代號**，內容是股期。程式記憶體裡的 1 分 K 用**開始時間**，存檔時才轉成結束時間。

## 6. 狀態與設定檔

| 檔案 | 重要內容 | 負責程式 |
|---|---|---|
| `automtx_state.json` | `ver`、`cfg`、`book`（已平倉）、`st`（各帳現況）、`hist`（近 30 天日盤高低收） | `automtx.py` |
| `luf_state.json` | `cfg`、`pos`、`closed`、`cands`、`day`、`realized`、`peak` | `luf.py` |
| `limitup_state.json` | `cfg`、`events` | `limitup.py` |
| `dispturn_state.json` | `pos`、`closed`、`realized`、`fees`、`wins`、`shadow` | `dispturn.py` |
| `disposal_long.json` | `cfg`、`acct`、`cands`（含每一腿 `legs`） | `watch_tx.lg_save()` |
| `sf_list.json` | `codes`：代號 → `name`、`otc`、`std`、`mini`、`fc`；`day`、`only` | `watch_tx.fetch_sf()` |
| `market_quotes.json` | `day`、`t`、`q`：代號 → `y` 昨收、`z` 現價、`v` 量（張） | `market.scan()` |
| `market_groups.json` | `island` 股島、`theme` 題材、`fine` 細產業 | `groups.py` |
| `mis_yvol.json` | `day`、`vol`、`yvol`（昨量） | `misfeed.py` |
| `精選族群.csv` | 大類、族群、股票（空白隔開） | 使用者編輯，`groups.best()` 讀取 |
| `族群修正.csv` | 類型、族群、動作、股票代號 | 使用者編輯，`groups._fixes()` 讀取 |
| `push.json` | **機密，內容不列** | `watch_tx.push_load()` |

## 7. 資料品質提醒

- `market_quotes.json` 的價格可能是舊的（12/23 有兩檔留著收盤前的價格 ✅），結算不要只靠它。
- 股期沒有歷史報價時，Claude 帳用現股價代替，會有誤差。
- 個股 1 分 K 只有部分日子，不能當成完整的回測母體。
- 日期格式有 `YYYY-MM-DD`、`YYYY/MM/DD`、`YYYYMMDD` 三種，讀取要統一轉換（`summary._day()`）。
