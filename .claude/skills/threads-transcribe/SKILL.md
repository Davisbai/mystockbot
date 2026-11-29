---
name: threads-transcribe
description: 抓取 Threads 貼文（threads.com/share/… 或 /@帳號/post/…）的文字、留言與影片，用 Gemini 轉成繁中逐字稿（旁白＋畫面文字），整理重點，存到 Google 雲端硬碟「Threads 影片逐字稿」資料夾，並可接 handdrawn-notes 做手繪筆記圖。使用者只貼一個 Threads 連結、或說「抓取逐字稿」「轉逐字稿」「整理這支影片」時使用。
---

# Threads 貼文 → 逐字稿 → 雲端硬碟

使用者只貼 Threads 連結時，預設就是要：**逐字稿＋重點整理＋存雲端硬碟**，最後一句詢問要不要做手繪筆記圖。

## 流程

1. **抓貼文與影片**（WebFetch／curl 拿不到內文，一定要用瀏覽器）：
   ```bash
   node <skill>/scripts/fetch_threads.js "<連結>" "$SCRATCH/pN"
   ```
   - 輸出 `pN.json`（正式網址、作者、貼文與留言文字、影片網址、被擋主機），有影片就存 `pN.mp4`。
   - `restricted: true`（"This content isn't available to everyone"）：需要登入才看得到，雲端瀏覽器沒登入，**不要反覆重試**；請使用者截圖或存影片上傳。
   - 影片下載失敗且 `failed_hosts` 有 `scontent-xxx.cdninstagram.com`：影片放在新的 CDN 主機，用 update_environment 把**該主機**加入允許清單（不可用萬用字元），等 ~20 秒重跑。
   - 沒有影片：只整理貼文文字（和留言）即可。
2. **轉寫**：
   ```bash
   python3 -I <skill>/scripts/transcribe.py "$SCRATCH/pN.mp4" "$SCRATCH/pN_transcript.md" --title "@作者 — 標題（時長）" --url "<正式網址>" --mode full|cards
   ```
   - `full`：語錄／歌曲／字卡型影片（畫面文字逐字抄）。`cards`：口播型（字幕不重複，只抄字卡與指令）。
   - 時長用 `ffprobe -v error -show_entries format=duration -of csv=p=0 pN.mp4`。
3. **校對**：看一遍，明顯錯字直接修（例：熟惡→熟悉），不確定處在檔頭註明；講者沒字幕標名就不寫名字；歌詞辨識差要註明「僅供參考」。
4. **存雲端硬碟**：資料夾「Threads 影片逐字稿」（`1pDOxLrk-EOxvWXyVQ5W4yWN3yv-gJowx`，不存在就先建）。
   - 逐字稿：`create_file`，`contentMimeType: text/markdown`，`base64Content: sha256:<sha256sum>:<絕對路徑>`（檔案參照，不要自己貼 base64）→ 會轉成 Google 文件。
   - 圖片：同上但 `image/jpeg` 並加 `disableConversionToGoogleType: true`，否則會被轉成文件。
5. **回覆格式**（繁中、精簡）：一行說明完成與文件連結 → `## @作者：標題（時長）` → 影片類型一行 → 重點（條列或表格，保留原句金句）→ 轉寫注意事項 → 與先前內容的關聯（有才寫）→ 一行詢問是否做手繪筆記圖（建議 cards 或 rich）。

## 環境需求
- 允許主機：`www.threads.com`、`threads.com`、`static.cdninstagram.com`、`scontent-ord5-1.cdninstagram.com`、`scontent-ord5-2.cdninstagram.com`（遇到新的 scontent 主機再加）。
- Gemini：`generativelanguage.googleapis.com` 金鑰由環境的網路密鑰注入（header `x-goog-api-key`）；沒有就用 request_credential 請使用者存，或設 `GEMINI_API_KEY`。
- 工具：Playwright＋Chromium（雲端環境預裝）、ffmpeg。
- 已知限制：限定觀眾／需登入的貼文、YouTube 參考影片（googlevideo 主機不固定）抓不到。
