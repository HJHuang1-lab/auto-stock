"""
data_exporter.py
================
GitHub Actions 雲端執行腳本。
每天 15:07 台灣時間（UTC 07:07）由 GitHub Actions 呼叫。
- 週一~週五：執行盤後分析，將結果輸出到 static/data/ 供 Firebase 部署。
- 週五額外：執行每週驗收與 AI 自我進化優化。
"""

import os
import sys
import json
import shutil
import datetime

# 設定編碼
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

# ==============================
# 路徑設定
# ==============================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(STATIC_DIR, "data")

# 確保 data 目錄存在
os.makedirs(DATA_DIR, exist_ok=True)

# ==============================
# 來源 JSON 路徑
# ==============================
STOCK_CACHE_SRC = os.path.join(BASE_DIR, "stock_cache.json")
OPT_WEIGHTS_SRC = os.path.join(BASE_DIR, "optimization_weights.json")
VERIFY_HISTORY_SRC = os.path.join(BASE_DIR, "verification_history.json")
RECO_LOG_SRC = os.path.join(BASE_DIR, "recommendations_log.json")

# ==============================
# 目標 JSON 路徑（供前端讀取）
# ==============================
STOCK_CACHE_DEST = os.path.join(DATA_DIR, "stock_cache.json")
CATEGORIES_DEST = os.path.join(DATA_DIR, "categories.json")
OPT_WEIGHTS_DEST = os.path.join(DATA_DIR, "optimization_weights.json")
VERIFY_HISTORY_DEST = os.path.join(DATA_DIR, "verification_history.json")
META_DEST = os.path.join(DATA_DIR, "meta.json")
MARKET_TRENDS_DEST = os.path.join(DATA_DIR, "market_trends.json")


def run_analysis(taiex_history=None, defer_logging: bool = False):
    """執行 TWSE/TPEx 免金鑰 Top 400 熱門股三層漏斗盤後分析 (Plan B 連續特徵 + 體制閘門)"""
    print("📊 [data_exporter] 啟動免金鑰 TWSE/TPEx 熱門股三層漏斗分析引擎 (Plan B)...")

    from stock_agent import (
        DEFAULT_CATEGORIES,
        SECTOR_EVAL_TOP_N,
        load_cached_data,
        save_cached_data,
        compute_weighted_rating,
        fetch_yahoo_rss_news,
        call_gemini_api,
        load_env_file,
        load_recommendation_weights,
        log_daily_recommendations,
        normalize_sector_universe,
        tw_today_str,
    )
    import market_funnel
    from weekly_evaluator import save_pending_feature_snapshot

    load_env_file()

    cache = load_cached_data()
    print(f"✅ [data_exporter] 已載入 {len(cache)} 支既有股票快取資料。")

    pool_size_env = os.environ.get("HOT_POOL_SIZE", "400").strip()
    target_pool_size = int(pool_size_env) if pool_size_env.isdigit() else 400
    active_weights = load_recommendation_weights()

    dynamic_categories, cache = market_funnel.run_top_hot_funnel_pipeline(
        default_categories=DEFAULT_CATEGORIES,
        cache=cache,
        compute_weighted_rating_fn=compute_weighted_rating,
        fetch_rss_fn=fetch_yahoo_rss_news,
        call_gemini_fn=call_gemini_api,
        target_pool_size=target_pool_size,
        taiex_history=taiex_history,
        weights=active_weights,
    )

    trade_date = getattr(market_funnel, "LAST_UNIVERSE_TRADE_DATE", None) or tw_today_str()
    today_tw = tw_today_str()
    is_trading_day = (trade_date == today_tw)

    save_cached_data(cache)
    if not is_trading_day:
        print(f"⚠️ [data_exporter] 官方最新交易日為 {trade_date} ≠ 今日 {today_tw}（休市/假日/尚未開盤），略過推薦日誌與待驗證快照寫入。")
    elif not defer_logging:
        log_daily_recommendations(cache, dynamic_categories, trade_date=trade_date)
        save_cached_data(cache)
        regime_info = getattr(market_funnel, "LAST_REGIME_INFO", {}) or {}
        eval_universe = normalize_sector_universe(dynamic_categories, cache, top_n=SECTOR_EVAL_TOP_N)
        save_pending_feature_snapshot(
            eval_universe,
            cache,
            active_weights,
            trade_date,
            regime_mode=regime_info.get("mode", "trend"),
        )
        print("💾 [data_exporter] Top 400 熱門股行情、三大法人籌碼、嚴選推薦與待驗證特徵快照已寫入。")
    else:
        print("⏳ [data_exporter] 週五模式：先完成最新收盤價與特徵計算，待週驗收權重進化後再寫入今日推薦日誌。")

    return dynamic_categories, cache


def run_weekly_evaluation(today_str: str = None):
    """執行週五的每週驗收與 AI 自我進化（僅在週五呼叫）"""
    print("🔄 [data_exporter] 執行每週驗收與 AI 自我進化...")
    from weekly_evaluator import run_weekly_verification_and_optimize
    result = run_weekly_verification_and_optimize(today_str=today_str)
    print(f"✅ [data_exporter] 週驗收完成！狀態: {result.get('status')} | 主指標命中率: {result.get('hit_rate', 'N/A')}%")
    return result


def export_categories(categories):
    """將股票分類資料輸出到 static/data/categories.json"""
    try:
        if categories is None:
            from stock_agent import DEFAULT_CATEGORIES
            categories = DEFAULT_CATEGORIES
        
        with open(CATEGORIES_DEST, "w", encoding="utf-8") as f:
            json.dump(categories, f, ensure_ascii=False, indent=2)
        print(f"✅ [data_exporter] 已輸出 categories.json ({len(categories)} 個板塊)")
    except Exception as e:
        print(f"❌ [data_exporter] 輸出 categories.json 失敗: {e}")


def copy_json_files():
    """將所有 JSON 資料檔案複製到 static/data/ 目錄"""
    files_to_copy = [
        (STOCK_CACHE_SRC, STOCK_CACHE_DEST, "stock_cache.json"),
        (OPT_WEIGHTS_SRC, OPT_WEIGHTS_DEST, "optimization_weights.json"),
        (VERIFY_HISTORY_SRC, VERIFY_HISTORY_DEST, "verification_history.json"),
    ]
    
    for src, dest, name in files_to_copy:
        if os.path.exists(src):
            shutil.copy2(src, dest)
            print(f"✅ [data_exporter] 已複製 {name}")
        else:
            print(f"⚠️  [data_exporter] 找不到 {name}，跳過。")
            # 建立空的預設檔案
            if "verification_history" in name:
                with open(dest, "w", encoding="utf-8") as f:
                    json.dump([], f)
            elif "optimization_weights" in name:
                from stock_agent import DEFAULT_WEIGHTS
                with open(dest, "w", encoding="utf-8") as f:
                    json.dump(dict(DEFAULT_WEIGHTS), f, ensure_ascii=False, indent=2)


def scrape_wtx_night():
    """抓取台指期貨近 (WTX&) 即時夜盤/日盤報價"""
    print("📊 [data_exporter] 正在從 Yahoo 奇摩股市抓取台指期貨近 (WTX&) 即時數據...")
    import requests
    from bs4 import BeautifulSoup
    import re
    
    url = "https://tw.stock.yahoo.com/quote/WTX%26"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    
    try:
        r = requests.get(url, headers=headers, timeout=10)
        if r.status_code != 200:
            print(f"❌ [data_exporter] 抓取 WTX& 失敗，HTTP {r.status_code}")
            return None
            
        soup = BeautifulSoup(r.text, 'html.parser')
        container = soup.find('div', class_=lambda x: x and 'Ai(fe)' in x and 'Mb(4px)' in x)
        if not container:
            print("❌ [data_exporter] 找不到 WTX& 價格 container")
            return None
            
        spans = container.find_all('span', recursive=False)
        if len(spans) < 3:
            print(f"❌ [data_exporter] WTX& container 中的 span 數量少於 3 ({len(spans)})")
            return None
            
        price_text = spans[0].get_text(strip=True).replace(',', '')
        price = float(price_text)
        
        change_text = spans[1].get_text(strip=True).replace(',', '')
        change = float(change_text)
        
        pct_text = spans[2].get_text(strip=True)
        pct_match = re.search(r'([\d\.]+)', pct_text)
        pct = float(pct_match.group(1)) if pct_match else 0.0
        
        # 決定正負號
        is_down = False
        for span in spans:
            classes = span.get('class', [])
            if any('down' in c.lower() for c in classes):
                is_down = True
                break
                
        if is_down:
            change = -change
            pct = -pct
            
        return {
            "price": price,
            "change": change,
            "change_percent": pct
        }
    except Exception as e:
        print(f"❌ [data_exporter] 抓取 WTX& 拋出異常: {e}")
        return None


def get_market_trends():
    """抓取全球與台股核心指數近一個月的每日收盤價，並加入台指期近夜盤數據"""
    print("📊 [data_exporter] 開始抓取全球與台股核心指數近 1 個月走勢數據...")
    import requests
    import time
    
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    symbols_map = {
        "taiex": "^TWII",
        "us_market": "^GSPC",
        "usdtwd": "USDTWD=X",
        "gold": "GC=F",
        "oil": "CL=F"
    }
    
    trends_data = {}
    
    for key, symbol in symbols_map.items():
        try:
            # taiex 取 2mo 確保穩定覆蓋 >= 20 個交易日供 20MA / 波動率體制閘門使用
            rng = "2mo" if key == "taiex" else "1mo"
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={rng}&interval=1d"
            r = requests.get(url, headers=headers, timeout=5)
            if r.status_code == 200:
                res = r.json()['chart']['result']
                if res and 'meta' in res[0]:
                    meta = res[0]['meta']
                    timestamp = res[0].get('timestamp', [])
                    indicators = res[0].get('indicators', {}).get('quote', [{}])[0]
                    close = indicators.get('close', [])
                    
                    # 過濾 None 值與對齊日期
                    valid_history = []
                    valid_labels = []
                    
                    # 決定小數點精度 (匯率 4 位，其他 2 位)
                    precision = 4 if key == "usdtwd" else 2
                    
                    import math
                    for t, c in zip(timestamp, close):
                        if c is not None and not (isinstance(c, float) and (math.isnan(c) or math.isinf(c))):
                            # 統一以 UTC+8 台灣時間轉換日期簡寫 MM-DD
                            dt = datetime.datetime.fromtimestamp(t, datetime.timezone.utc) + datetime.timedelta(hours=8)
                            valid_labels.append(dt.strftime("%m-%d"))
                            valid_history.append(round(float(c), precision))
                    if key == "taiex" and len(valid_history) > 30:
                        valid_history = valid_history[-30:]
                        valid_labels = valid_labels[-30:]
                    
                    if valid_history:
                        price = valid_history[-1]
                        prev_price = valid_history[-2] if len(valid_history) >= 2 else price
                        change = price - prev_price
                        change_percent = (change / prev_price) * 100 if prev_price != 0 else 0
                        
                        # 中文名稱映射
                        names = {
                            "taiex": "大盤加權指數",
                            "us_market": "美股大盤 (S&P500)",
                            "usdtwd": "美元兌台幣",
                            "gold": "黃金期貨",
                            "oil": "輕原油期貨"
                        }
                        
                        trends_data[key] = {
                            "name": names.get(key, key),
                            "symbol": symbol,
                            "price": round(price, precision),
                            "change": round(change, precision),
                            "change_percent": round(change_percent, 2), # 百分比仍維持 2 位
                            "history": valid_history,
                            "labels": valid_labels
                        }
                        price_str = f"{price:.4f}" if key == "usdtwd" else f"{price:.2f}"
                        print(f"✅ [data_exporter] 成功抓取 {key} ({symbol}): {price_str}")
                    else:
                        print(f"⚠️  [data_exporter] {key} 無有效歷史數據。")
            else:
                print(f"❌ [data_exporter] 抓取 {key} 失敗，HTTP {r.status_code}")
        except Exception as e:
            print(f"❌ [data_exporter] 抓取 {key} 拋出異常: {e}")
            
    # 抓取台指期貨近 (WTX&) 夜盤數據，並將大盤歷史走勢等比縮放作為其歷史
    wtx_data = scrape_wtx_night()
    if wtx_data and "taiex" in trends_data:
        try:
            taiex_ref = trends_data["taiex"]
            if taiex_ref["history"]:
                last_taiex_price = taiex_ref["history"][-1]
                scale_factor = wtx_data["price"] / last_taiex_price if last_taiex_price != 0 else 1.0
                history_scaled = [round(val * scale_factor, 2) for val in taiex_ref["history"]]
                
                trends_data["taiex_night"] = {
                    "name": "台指期貨近",
                    "symbol": "WTX&",
                    "price": wtx_data["price"],
                    "change": wtx_data["change"],
                    "change_percent": wtx_data["change_percent"],
                    "history": history_scaled,
                    "labels": taiex_ref["labels"]
                }
                print(f"✅ [data_exporter] 成功產出 taiex_night (WTX&): {wtx_data['price']}")
        except Exception as e:
            print(f"❌ [data_exporter] 處理 WTX& 歷史走勢縮放時發生錯誤: {e}")
            
    return trends_data


def write_meta(categories=None, regime_info=None):
    """寫入 meta.json，包含最後更新時間、策略常數、體制閘門與熱門股池規模等元數據（供前端讀取，單一來源）"""
    from stock_agent import (
        CHOPPY_TOP_QUANTILE,
        DEFAULT_TOP_QUANTILE,
        MAX_PICKS_PER_SECTOR,
        MIN_PICK_RATING,
        SECTOR_EVAL_TOP_N,
        TX_COST_PCT,
    )
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_tw = now_utc + datetime.timedelta(hours=8)
    unique_syms = set()
    if categories:
        for st_list in categories.values():
            for st in st_list:
                unique_syms.add(st["symbol"])

    meta = {
        "last_updated": now_tw.strftime("%Y-%m-%d %H:%M"),
        "last_updated_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "update_date": now_tw.strftime("%Y-%m-%d"),
        "trade_date": (regime_info or {}).get("trade_date") or now_tw.strftime("%Y-%m-%d"),
        "pool_size": len(unique_syms) if unique_syms else 400,
        "sector_count": len(categories) if categories else 8,
        "eval_universe_top_n": SECTOR_EVAL_TOP_N,
        "min_pick_rating": MIN_PICK_RATING,
        "max_picks_per_sector": MAX_PICKS_PER_SECTOR,
        "default_top_quantile": DEFAULT_TOP_QUANTILE,
        "choppy_top_quantile": CHOPPY_TOP_QUANTILE,
        "tx_cost_pct": TX_COST_PCT,
        "strategy_version": "plan_b_v1",
        "dual_track_metrics_enabled": True,
        "regime_info": regime_info or {},
        "data_source": "TWSE/TPEx 官方公開總表 + Plan B 連續因子與體制漏斗引擎",
        "next_update": "下一個工作日 15:07"
    }

    with open(META_DEST, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f"✅ [data_exporter] 已寫入 meta.json (更新時間: {now_tw.strftime('%Y-%m-%d %H:%M')} 台灣時間)")


def export_obsidian_report(categories, cache, trends):
    """
    將今日所有資料導出為 Obsidian 專屬 Markdown 日誌筆記。
    支援從環境變數或 .env 檔案讀取 OBSIDIAN_VAULT_PATH。
    """
    print("\n📝 [data_exporter] 開始導出 Obsidian 每日分析筆記...")
    
    # 1. 取得日期與時間資訊 (台灣時間)
    from stock_agent import tw_now
    now_tw = tw_now()
    today_str = now_tw.strftime("%Y-%m-%d")
    time_str = now_tw.strftime("%Y-%m-%d %H:%M")
    
    # 2. 構建 YAML Frontmatter 屬性
    frontmatter = [
        "---",
        f"date: {today_str}",
        "type: stock-analysis",
        "tags: [stock, ai-analysis, daily-report]",
    ]
    
    # 3. 提取市場指數數據填入屬性
    if trends:
        for key in ["taiex", "taiex_night", "us_market", "usdtwd", "gold", "oil"]:
            if key in trends:
                p = trends[key]["price"]
                c = trends[key]["change"]
                cp = trends[key]["change_percent"]
                sign = "+" if c >= 0 else ""
                frontmatter.append(f"{key}_price: {p}")
                frontmatter.append(f'{key}_change: "{sign}{c} ({sign}{cp}%)"')
    frontmatter.append("---")
    
    # 4. 構建筆記主體內容
    content = []
    content.extend(frontmatter)
    content.append("")
    content.append(f"# 📈 AI 盤後股票智能分析報告 - {today_str}")
    content.append(f"> [!NOTE]")
    content.append(f"> 本報告由 AI 盤後股票智能分析儀表板於 `{time_str}` 自動生成。")
    content.append("")
    
    # 5. 指數表格
    content.append("## 🌐 核心大盤與商品數據")
    content.append("")
    content.append("| 指標名稱 | 代號 | 最新價格 | 單日漲跌 | 漲跌幅 |")
    content.append("| :--- | :--- | :--- | :--- | :--- |")
    
    if trends:
        for key in ["taiex", "taiex_night", "us_market", "usdtwd", "gold", "oil"]:
            if key in trends:
                t = trends[key]
                p = t["price"]
                c = t["change"]
                cp = t["change_percent"]
                sign = "+" if c >= 0 else ""
                content.append(f"| **{t['name']}** | `{t['symbol']}` | {p} | {sign}{c} | {sign}{cp}% |")
    else:
        content.append("| 暫無數據 | - | - | - | - |")
    content.append("")
    content.append("---")
    content.append("")
    
    # 6. 明日之星 (Top 3)
    content.append("## 🌟 明日/本週潛力飆股 (Top 3)")
    content.append("")
    
    # 根據 AI 推薦指數排序，找出前 3 名
    stars = []
    for symbol, st in cache.items():
        rating = st.get("recommendation_rating", 0)
        stars.append((symbol, rating, st))
    # 降序排序
    stars.sort(key=lambda x: x[1], reverse=True)
    top_3 = stars[:3]
    
    medals = ["🥇 NO.1", "🥈 NO.2", "🥉 NO.3"]
    for i, (symbol, rating, st) in enumerate(top_3):
        if i < len(medals):
            medal = medals[i]
            price = st.get("price", "---")
            change = st.get("change", "0.00")
            pct = st.get("change_percent", "0.00%")
            volume = st.get("volume", "---")
            trans = st.get("transactions", "---")
            target = st.get("target_price", "---")
            reason = st.get("prediction_reason", "暫無分析")
            
            # 判斷技術走勢，做足容錯
            is_bullish = True
            if "看跌" in reason:
                is_bullish = False
            elif "看漲" in reason:
                is_bullish = True
            else:
                try:
                    change_val = float(change.replace("%", "").replace("+", ""))
                    is_bullish = change_val >= 0
                except Exception:
                    is_bullish = True
            trend_icon = "看漲 📈" if is_bullish else "看跌 📉"
            
            content.append(f"### {medal} - {st.get('name', symbol)} ({symbol})")
            content.append(f"- **最新收盤價**：{price} 元 (`{change} / {pct}`)")
            content.append(f"- **AI 推薦指數**：`{rating} / 10`")
            content.append(f"- **技術走勢**：{trend_icon} (成交量: {volume}, 交易筆數: {trans})")
            content.append(f"- **目標預估區間**：`{target}`")
            content.append(f"- **AI 預測研判**：{reason}")
            content.append("")
            
    content.append("---")
    content.append("")
    
    # 7. 7 大分類個股清單 (折疊式 Callout)
    content.append("## 📂 板塊個股清單與深度分析")
    content.append("")
    content.append("> [!TIP]")
    content.append("> 點擊個股右側的展開按鈕即可閱讀由 browser-use 深度採集的基本面、最新新聞、法說會紀要與趨勢研判！")
    content.append("")
    
    if categories is None:
        from stock_agent import DEFAULT_CATEGORIES
        categories = DEFAULT_CATEGORIES
        
    for cat_name, stocks in categories.items():
        content.append(f"### 📦 {cat_name}")
        content.append("")
        
        for st_meta in stocks:
            sym = st_meta["symbol"]
            name = st_meta["name"]
            
            st = cache.get(sym, {})
            price = st.get("price", "---")
            change = st.get("change", "0.00")
            pct = st.get("change_percent", "0.00%")
            volume = st.get("volume", "---")
            rating = st.get("recommendation_rating", 5.0)
            trend_str = "看漲 📈" if "bullish" in st.get("trend", "neutral") else ("看跌 📉" if "bearish" in st.get("trend", "neutral") else "盤整 ➡️")
            target = st.get("target_price", "---")
            reason = st.get("prediction_reason", "無")
            financials = st.get("financials", "暫無獲利數據")
            news = st.get("news", "暫無新聞分析")
            conf = st.get("conferences", "暫無最新法說會紀要")
            
            # Obsidian Callout
            content.append(f"> [!INFO]- {sym} {name} (AI 推薦分數: {rating}/10)")
            content.append(f"> - **行情走勢**：**{price}** 元 ({change} / {pct}, {trend_str}) | 成交量: {volume}")
            content.append(f"> - **目標預估**：`{target}`")
            content.append(f"> - **預測研判**：{reason}")
            content.append(f"> - **公司營利**：{financials}")
            content.append(f"> - **最新新聞**：")
            # 新聞有分行，需要加上 Obsidian callout 的引導符號
            if isinstance(news, list):
                news_lines = [str(x) for x in news]
            else:
                news_lines = str(news).split("\n")
            for line in news_lines:
                if line.strip():
                    content.append(f">   {line}")
            content.append(f"> - **法說要點**：{conf}")
            content.append("")
            
    # 8. 寫入檔案
    md_content = "\n".join(content)
    file_name = f"{today_str}_盤後股票AI分析.md"
    
    # 預設儲存於專案內 obsidian/ 目錄
    local_obsidian_dir = os.path.join(BASE_DIR, "obsidian")
    os.makedirs(local_obsidian_dir, exist_ok=True)
    local_path = os.path.join(local_obsidian_dir, file_name)
    
    try:
        with open(local_path, "w", encoding="utf-8") as f:
            f.write(md_content)
        print(f"✅ [data_exporter] 專案本地 Obsidian 筆記已生成: obsidian/{file_name}")
    except Exception as e:
        print(f"❌ [data_exporter] 寫入本地 Obsidian 筆記失敗: {e}")
        
    # 支援 OBSIDIAN_VAULT_PATH 環境變數雙重寫入
    # 嘗試讀取 .env 檔案 (如果有的話)
    dotenv_vault = None
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("OBSIDIAN_VAULT_PATH="):
                        dotenv_vault = line.strip().split("=", 1)[1].strip().strip('"').strip("'")
                        break
        except Exception as e:
            print(f"⚠️  [data_exporter] 讀取 .env 失敗: {e}")
            
    vault_path = os.environ.get("OBSIDIAN_VAULT_PATH") or dotenv_vault
    if vault_path:
        if os.path.exists(vault_path):
            try:
                dest_path = os.path.join(vault_path, file_name)
                with open(dest_path, "w", encoding="utf-8") as f:
                    f.write(md_content)
                print(f"🔥 [data_exporter] 已同步寫入您的 Obsidian 筆記庫: {dest_path}")
            except Exception as e:
                print(f"❌ [data_exporter] 同步寫入 Obsidian 筆記庫失敗: {e}")
        else:
            print(f"⚠️  [data_exporter] 設定的 Obsidian 筆記庫路徑不存在: {vault_path}")


def main():
    from stock_agent import log_daily_recommendations, tw_now, tw_today_str
    import market_funnel

    now = tw_now()
    weekday = now.weekday()  # 0=周一, 4=週五
    is_friday = (weekday == 4) or (os.environ.get("FORCE_WEEKLY") == "true")

    print("=" * 60)
    print(f"🚀 [data_exporter] 開始執行 | 台灣時間: {now.strftime('%Y-%m-%d %H:%M')} {'(週五)' if is_friday else ''}")
    print("=" * 60)

    # 1. 先抓取全球與台股大盤趨勢，提供 TAIEX 20MA / 波動率體制閘門使用
    trends = None
    taiex_history = None
    try:
        trends = get_market_trends()
        if trends:
            with open(MARKET_TRENDS_DEST, "w", encoding="utf-8") as f:
                json.dump(trends, f, ensure_ascii=False, indent=2)
            print("✅ [data_exporter] 已輸出 market_trends.json")
            taiex_history = (trends.get("taiex") or {}).get("history")
    except Exception as e:
        print(f"❌ [data_exporter] 輸出 market_trends.json 錯誤: {e}")

    # 2. 執行盤後分析 (Fail Loud：失敗直接中止不寫過期資料；週五先更新價量特徵，待週驗收進化權重後再寫推薦日誌)
    categories, cache = run_analysis(taiex_history=taiex_history, defer_logging=is_friday)
    trade_date = getattr(market_funnel, "LAST_UNIVERSE_TRADE_DATE", None) or tw_today_str()
    today_tw = tw_today_str()
    is_trading_day = (trade_date == today_tw)

    # 3. 若是週五（或手動強制週驗收且為有效交易日），先完成上週驗收與權重演化，再以新權重寫入今日推薦日誌
    if is_friday:
        if is_trading_day or os.environ.get("FORCE_WEEKLY") == "true":
            print("\n📅 [data_exporter] 啟動每週前瞻驗收與權重進化...")
            run_weekly_evaluation(today_str=trade_date)
            from stock_agent import load_cached_data, save_cached_data
            cache = load_cached_data()
            if is_trading_day:
                log_daily_recommendations(cache, categories, trade_date=trade_date)
                save_cached_data(cache)
        else:
            print(f"⚠️ [data_exporter] 今日 {today_tw} 非交易日（官方資料停在 {trade_date}），略過週五驗收與推薦寫入。")

    # 4. 輸出分類資料
    export_categories(categories)

    # 5. 複製所有 JSON 到 static/data/
    copy_json_files()

    # 6. 寫入元數據（含體制閘門狀態）
    try:
        import market_funnel
        regime_info = getattr(market_funnel, "LAST_REGIME_INFO", None)
    except Exception:
        regime_info = None
    write_meta(categories, regime_info=regime_info)

    # 7. 導出為 Obsidian 筆記
    try:
        export_obsidian_report(categories, cache, trends)
    except Exception as e:
        print(f"❌ [data_exporter] 導出 Obsidian 筆記錯誤: {e}")

    print("\n" + "=" * 60)
    print("🎉 [data_exporter] 所有資料已成功輸出到 static/data/，準備部署至 Firebase！")
    print("=" * 60)



if __name__ == "__main__":
    main()
