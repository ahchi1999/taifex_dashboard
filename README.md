# 台指期看盤儀表板

網頁在 `docs/`（GitHub Pages：main 分支的 /docs）。資料由 GitHub Actions「每日更新儀表板」每天台北 16:50、06:40 自動抓公開網站更新，存在 `docs/data/`。

- `collector/collect.py`：抓期交所、證交所、Yahoo Finance、FRED、Google 新聞，算 13 項多空訊號和回測選出的三個訊號。
- `collector/events.csv`：手動維護的事件（結算日會自動推算）。
- 只讀公開資料，不登入、不下單，也沒有任何個人持股。
