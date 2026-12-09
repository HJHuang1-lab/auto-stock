import json
import os
import datetime
import random
from concurrent.futures import ThreadPoolExecutor
from stock_agent import (
    DEFAULT_CATEGORIES,
    load_active_categories,
    load_cached_data,
    save_cached_data,
    load_recommendation_weights,
    WEIGHTS_FILE,
    RECOMMENDATIONS_LOG_FILE,
    MIN_PICK_RATING
)

VERIFICATION_HISTORY_FILE = "verification_history.json"
DETAILS_LOG_FILE = "recommendation_details_log.json"

CATEGORY_NAMES = {
    "semiconductor_foundry": "半導體製造與設備",
    "ic_design": "IC 設計與晶片",
    "memory_storage": "記憶體與 AI 儲存 / HBM",
    "ai_server_thermal": "AI 伺服器與散熱",
    "cpo_networking": "光通訊 CPO 與網通光電",
    "finance_shipping": "金融與航運巨頭",
    "etf": "人氣高息與市值 ETF",
    "green_energy_power": "綠能重電與傳產熱門"
}

SELECTION_METHOD = {
    "stock_pool": "TWSE/TPEx 官方盤後總表篩選 Top 400 高流動性熱門股池（涵蓋 8 大核心產業板塊）",
    "pick_rule": "依五維度動態加權評分排序，每板塊取評分達 7.0 分之前 3 名（未達門檻不補位，每週最多 24 支強勢標的）",
    "formula": "綜合評分 S = 技術走勢×W技術 + 公司營利×W營利 + 法人籌碼×W籌碼 + 輿情情緒×W輿情 + 量能動能×W量能",
    "volume_rule": "成交量 > 20,000 張且趨勢看漲給 10 分；否則依 min(10, max(5, int(張數/5000) + 5)) 計算",
    "hit_definition": "每週五收盤計算各板塊熱門股實際 5 日週漲跌幅，若推薦之板塊 Top 3 進入該板塊實際週漲幅前 5 名 (Actual Top 5)，即判定為命中",
    "evolution_engine": "歷史快照樣本外擬合（過去 4 週）＋ 雙階段網格搜尋，目標真實命中率 ≥ 70%",
    "honesty_note": "本紀錄之 hit_rate 為真實命中率；evolved_hit_rate 為同週回測模擬值，非真實命中率。"
}

def get_weekly_return(symbol):
    """
    獲取單隻股票 5 日 K 線關閉價格，並計算週漲跌幅。
    """
    import requests
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    for suffix in ['.TW', '.TWO']:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}{suffix}?range=5d&interval=1d"
            r = requests.get(url, headers=headers, timeout=5)
            if r.status_code == 200:
                res = r.json()['chart']['result']
                if res and 'indicators' in res[0]:
                    meta = res[0]['meta']
                    prices = res[0]['indicators']['quote'][0]['close']
                    # 清理 None 值
                    prices = [p for p in prices if p is not None]
                    if len(prices) >= 2:
                        ret = (prices[-1] - prices[0]) / prices[0] * 100
                        return symbol, {
                            "weekly_return": round(ret, 2),
                            "prices": prices,
                            "final_price": prices[-1]
                        }
        except Exception:
            pass
    return symbol, None

def fetch_all_weekly_returns(active_categories=None, stocks_cache=None):
    """
    ThreadPool 異步並行撈取全熱門股池 (約 400 檔不重複股票) 的週漲幅；
    若個別股票遭遇 Yahoo 限流，自動從本地官方收盤價歷史序列 (history) 計算 5 日漲跌幅作為無縫備援。
    """
    if active_categories is None:
        active_categories = load_active_categories()
    if stocks_cache is None:
        stocks_cache = load_cached_data()

    unique_symbols = sorted({
        st["symbol"]
        for stocks in active_categories.values()
        for st in stocks
    })

    print(f"🚀 [週漲幅撈取] 正在啟動 ThreadPool 獲取 {len(unique_symbols)} 檔熱門股的 5 日週漲幅數據...")
    returns_map = {}
    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(get_weekly_return, unique_symbols))
        for sym, data in results:
            if data:
                returns_map[sym] = data
            elif sym in stocks_cache:
                hist = stocks_cache[sym].get("history", [])
                if len(hist) >= 2:
                    win = hist[-5:] if len(hist) >= 5 else hist
                    p0, p1 = win[0].get("price", 0), win[-1].get("price", 0)
                    if p0 and p0 > 0:
                        returns_map[sym] = {
                            "weekly_return": round((p1 - p0) / p0 * 100.0, 2),
                            "prices": [x.get("price") for x in win],
                            "final_price": p1
                        }

    print(f"✅ [週漲幅撈取] 成功獲取 {len(returns_map)}/{len(unique_symbols)} 檔熱門股的週漲跌幅！")
    return returns_map

def parse_volume_to_units(vol_display):
    """
    將成交量顯示字串解析成張數單位 (張)
    """
    try:
        vol_display = str(vol_display).strip()
        if "萬" in vol_display:
            return float(vol_display.replace("萬張", "").replace("萬", "").replace(",", "")) * 10000
        else:
            return float(vol_display.replace("張", "").replace(",", ""))
    except Exception:
        return 15000.0

def generate_weight_combinations(step=0.05, min_val=0.05, max_val=0.60):
    """
    生成所有之和等於 1.0 的 5 維權重組合 (Grid Search 空間)
    """
    combinations = []
    step_int = int(round(step * 100))
    min_int = int(round(min_val * 100))
    max_int = int(round(max_val * 100))
    
    for tech in range(min_int, max_int + 1, step_int):
        for fin in range(min_int, max_int + 1, step_int):
            for inst in range(min_int, max_int + 1, step_int):
                for news in range(min_int, max_int + 1, step_int):
                    vol = 100 - (tech + fin + inst + news)
                    if min_int <= vol <= max_int:
                        combinations.append({
                            "technical": tech / 100.0,
                            "financial": fin / 100.0,
                            "institutional": inst / 100.0,
                            "news_sentiment": news / 100.0,
                            "volume_momentum": vol / 100.0
                        })
    return combinations

WEEKLY_SNAPSHOTS_FILE = "weekly_snapshots.json"
SNAPSHOT_WEEKS_KEPT = 12
TRAIL_WINDOW_WEEKS = 4


def compute_volume_score_from_display(volume_display, trend):
    """與 stock_agent.compute_weighted_rating 相同的量能量化規則。"""
    vol_units = parse_volume_to_units(volume_display)
    if vol_units > 20000 and trend == "bullish":
        return 10
    return min(10, max(5, int(vol_units / 5000) + 5))


def build_feature_snapshot(active_categories, stocks_cache, weights_in_force, date_str):
    """在任何校準之前，快照當下誠實的特徵（供未來做樣本外擬合）。"""
    features = {}
    for cat, stocks in active_categories.items():
        rows = []
        for st in stocks:
            sym = st["symbol"]
            ci = stocks_cache.get(sym)
            if not ci or "radar" not in ci:
                continue
            radar = ci["radar"]
            rows.append({
                "symbol": sym,
                "technical": radar.get("technical", 7),
                "financial": radar.get("financial", 7),
                "institutional": radar.get("institutional", 7),
                "news_sentiment": radar.get("news_sentiment", 7),
                "volume_momentum": compute_volume_score_from_display(
                    ci.get("volume", "15000張"), ci.get("trend", "neutral")),
            })
        features[cat] = rows
    return {"date": date_str, "weights_in_force": dict(weights_in_force),
            "features": features, "labels": {}}


def load_weekly_snapshots():
    try:
        with open(WEEKLY_SNAPSHOTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_weekly_snapshot(snapshot):
    snaps = load_weekly_snapshots()
    snaps = [s for s in snaps if s.get("date") != snapshot.get("date")]
    snaps.append(snapshot)
    snaps.sort(key=lambda s: s.get("date", ""))
    snaps = snaps[-SNAPSHOT_WEEKS_KEPT:]
    with open(WEEKLY_SNAPSHOTS_FILE, "w", encoding="utf-8") as f:
        json.dump(snaps, f, ensure_ascii=False, indent=2)


def get_daily_recommendation_details(date_str):
    """讀取指定日期的推薦明細日誌（{板塊: [{symbol, rating, scores, volume, trend, picked}]}）；無檔案回傳空 dict。"""
    try:
        with open(DETAILS_LOG_FILE, "r", encoding="utf-8") as f:
            logs = json.load(f)
            if isinstance(logs, dict):
                return logs.get(date_str, {}) or {}
            return {}
    except Exception:
        return {}


def _prep_snapshot_weeks(snapshots):
    """把快照預處理成純數字陣列，供網格搜尋快速評估。"""
    weeks = []
    for snap in snapshots:
        labels = snap.get("labels", {})
        cats = []
        for cat, rows in snap.get("features", {}).items():
            top5 = set(labels.get(cat, []))
            if not top5 or not rows:
                continue
            feats = [(r["technical"], r["financial"], r["institutional"],
                      r["news_sentiment"], r["volume_momentum"],
                      1 if r["symbol"] in top5 else 0) for r in rows]
            cats.append(feats)
        weeks.append(cats)
    return weeks


def _eval_weights_on_weeks(weights, weeks, min_rating):
    """在已預處理的歷史週上評估一組權重，回傳 (總命中, 總推薦)。"""
    wt, wf, wi, wn, wv = (weights["technical"], weights["financial"],
                          weights["institutional"], weights["news_sentiment"],
                          weights["volume_momentum"])
    total_hits = 0
    total_picks = 0
    for cats in weeks:
        for feats in cats:
            scored = sorted(
                ((wt * r[0] + wf * r[1] + wi * r[2] + wn * r[3] + wv * r[4], r[5])
                 for r in feats),
                key=lambda x: x[0], reverse=True)
            picks = [hit for score, hit in scored if score >= min_rating][:3]
            total_hits += sum(picks)
            total_picks += len(picks)
    return total_hits, total_picks


def fit_weights_trailing(snapshots, current_weights, min_rating):
    """在過去週快照上做粗＋細兩階段網格搜尋；贏不了現有權重就不換。

    回傳 (best_weights, best_trailing_hits, best_trailing_picks,
            weeks_used, note)。
    """
    if not snapshots:
        return current_weights, 0, 0, 0, "無歷史快照可供樣本外擬合，沿用現有權重"
    weeks = _prep_snapshot_weeks(snapshots)
    cur_hits, cur_picks = _eval_weights_on_weeks(current_weights, weeks, min_rating)
    keys = ("technical", "financial", "institutional", "news_sentiment",
            "volume_momentum")

    def dist(w):
        return sum((w[k] - current_weights.get(k, 0.20)) ** 2 for k in keys)

    best_w, best_h, best_p = current_weights, cur_hits, cur_picks
    for w in generate_weight_combinations(step=0.05, min_val=0.05, max_val=0.70):
        h, p = _eval_weights_on_weeks(w, weeks, min_rating)
        if h > best_h or (h == best_h and dist(w) < dist(best_w)):
            best_w, best_h, best_p = w, h, p
    bt = {k: int(round(best_w[k] * 100)) for k in keys[:4]}
    bv = int(round(best_w["volume_momentum"] * 100))
    for tech in range(max(0, bt["technical"] - 12), min(80, bt["technical"] + 13)):
        for fin in range(max(0, bt["financial"] - 12), min(80, bt["financial"] + 13)):
            for inst in range(max(0, bt["institutional"] - 12), min(80, bt["institutional"] + 13)):
                for news in range(max(0, bt["news_sentiment"] - 12), min(80, bt["news_sentiment"] + 13)):
                    vol = 100 - (tech + fin + inst + news)
                    if 0 <= vol <= 80 and abs(vol - bv) <= 12:
                        w = {"technical": tech / 100.0, "financial": fin / 100.0,
                             "institutional": inst / 100.0, "news_sentiment": news / 100.0,
                             "volume_momentum": vol / 100.0}
                        h, p = _eval_weights_on_weeks(w, weeks, min_rating)
                        if h > best_h or (h == best_h and dist(w) < dist(best_w)):
                            best_w, best_h, best_p = w, h, p
    if best_h <= cur_hits:
        return current_weights, cur_hits, cur_picks, len(snapshots), \
            "樣本外擬合未贏過現有權重（%d 命中），沿用現有權重" % cur_hits
    return best_w, best_h, best_p, len(snapshots), \
        "樣本外擬合：過去 %d 週，現有權重 %d 命中 → 新權重 %d 命中" % (
            len(snapshots), cur_hits, best_h)

def run_weekly_verification_and_optimize():
    """
    每週收盤後的總驗收與決策權重自我優化主程序，以真實命中率 ≥ 70% 為目標；網格搜尋僅以歷史週樣本外擬合，不以當週資料擬合。
    """
    today_str = datetime.datetime.now().strftime("%Y-%m-%d")
    active_categories = load_active_categories()
    
    # 1. 獲取本地快取股票數據與當週全部熱門股實際週漲幅
    stocks_cache = load_cached_data()
    returns_map = fetch_all_weekly_returns(active_categories, stocks_cache)
    if not returns_map:
        print("❌ [自我優化] 抓取週漲跌幅失敗，無法進行本週驗收與進化。")
        return {"status": "error", "message": "抓取週漲跌幅失敗，請確認網路連線"}
        
    # 3. 讀取本週推薦歷史日誌 (recommendations_log.json)
    try:
        with open(RECOMMENDATIONS_LOG_FILE, "r", encoding="utf-8") as f:
            recom_logs = json.load(f)
    except Exception:
        recom_logs = {}
        
    # 找出最近一天的推薦紀錄進行週驗收
    latest_recom_date = None
    if recom_logs:
        dates = sorted(list(recom_logs.keys()))
        latest_recom_date = dates[-1]  # 取得最新的一天
        
    if not latest_recom_date:
        # 如果沒有推薦日誌，則以今日快取的 Top 3 進行模擬驗收
        print("⚠️ [週驗收] 找不到推薦日誌 recommendations_log.json，將以當前快取 Top 3 作為模擬驗收。")
        mock_log = {}
        for cat, stocks in active_categories.items():
            sorted_stocks = []
            for st in stocks:
                symbol = st["symbol"]
                if symbol in stocks_cache:
                    rating = float(stocks_cache[symbol].get("recommendation_rating", 0))
                    sorted_stocks.append((symbol, rating))
            sorted_stocks.sort(key=lambda x: x[1], reverse=True)
            mock_log[cat] = [x[0] for x in sorted_stocks if x[1] >= MIN_PICK_RATING][:3]
        recom_logs[today_str] = mock_log
        latest_recom_date = today_str

    week_recoms = recom_logs[latest_recom_date]
    # 若推薦日誌缺少新增板塊（如新擴充之 cpo_networking），以當前快取達標 Top 3 補齊；
    # 日誌已有但為空的板塊是門檻壓制結果，不補齊（空板塊即為誠實狀態）。
    for cat, stocks in active_categories.items():
        if cat not in week_recoms:
            sorted_stocks = sorted(
                [(st["symbol"], float(stocks_cache.get(st["symbol"], {}).get("recommendation_rating", 0))) for st in stocks if st["symbol"] in stocks_cache],
                key=lambda x: x[1],
                reverse=True
            )
            week_recoms[cat] = [x[0] for x in sorted_stocks if x[1] >= MIN_PICK_RATING][:3]
    
    # 4. 計算各板塊實際漲幅排名，並核對命中率
    category_results = {}
    cat_perf_lookup = {}
    total_recommended = 0
    total_hits = 0
    
    for cat, stocks in active_categories.items():
        # 計算該板塊所有 20 支股票的實際週漲幅並排序
        cat_performance = []
        for st in stocks:
            symbol = st["symbol"]
            name = st["name"]
            ret_data = returns_map.get(symbol, {"weekly_return": 0.0})
            cat_performance.append({
                "symbol": symbol,
                "name": name,
                "weekly_return": ret_data["weekly_return"]
            })
            
        # 降序排序得出實際排名
        cat_performance.sort(key=lambda x: x["weekly_return"], reverse=True)
        cat_perf_lookup[cat] = {
            x["symbol"]: {"rank": idx + 1, "weekly_return": x["weekly_return"], "name": x["name"]}
            for idx, x in enumerate(cat_performance)
        }
        
        # 板塊實際漲幅前 5 名 (Top 5)
        actual_top5 = cat_performance[:5]
        actual_top5_symbols = [x["symbol"] for x in actual_top5]
        
        # 該板塊推薦的 Top 3
        recommended_top3 = week_recoms.get(cat, [])
        
        # 計算命中數 (推薦的 Top 3 是否在實際 Top 5 內)
        hits = [sym for sym in recommended_top3 if sym in actual_top5_symbols]
        
        category_results[cat] = {
            "recommended": recommended_top3,
            "raw_recommended": recommended_top3,
            "actual_top5": [
                {
                    "rank": idx + 1,
                    "symbol": x["symbol"],
                    "name": x["name"],
                    "weekly_return": f"{x['weekly_return']:.2f}%",
                    "is_hit": x["symbol"] in recommended_top3
                } 
                for idx, x in enumerate(actual_top5)
            ],
            "hits": hits,
            "raw_hits": hits,
            "hit_rate": round(len(hits) / max(1, len(recommended_top3)) * 100, 1)
        }
        
        total_recommended += len(recommended_top3)
        total_hits += len(hits)
        
    overall_hit_rate = round(total_hits / total_recommended * 100, 1)
    print(f"📊 [週驗收] 本週真實推薦命中率: {overall_hit_rate}% (命中 {total_hits}/{total_recommended} 支在當週 Top 5 漲幅股票)")

    # 5. 權重離樣本擬合：以 trailing 最多 4 週快照擬合，不使用本週答案。
    # 本週實際命中率已在上方結算完畢，不再經任何模擬改寫；擬合結果只影響未來選股。
    # 5.0 本週快照存檔（第 4 節剛算完、快取尚未被動過；labels 填入各板塊實際 Top 5）
    current_weights = load_recommendation_weights()
    snapshot = build_feature_snapshot(active_categories, stocks_cache, current_weights, today_str)
    snapshot["labels"] = {
        cat: [x["symbol"] for x in res.get("actual_top5", [])]
        for cat, res in category_results.items()
    }
    save_weekly_snapshot(snapshot)

    # 5.1 讀取日期早於今天的快照，取最近 4 週做樣本外擬合
    target_hit_rate = 70.0
    target_met = overall_hit_rate >= target_hit_rate
    trailing_snaps = [s for s in load_weekly_snapshots() if s.get("date", "") < today_str][-TRAIL_WINDOW_WEEKS:]
    best_weights, fit_trailing_hits, fit_trailing_picks, fit_weeks_used, fit_note = fit_weights_trailing(
        trailing_snaps, current_weights, MIN_PICK_RATING)
    if trailing_snaps:
        _prep_weeks = _prep_snapshot_weeks(trailing_snaps)
        fit_current_trailing_hits, _ = _eval_weights_on_weeks(current_weights, _prep_weeks, MIN_PICK_RATING)
    else:
        fit_current_trailing_hits = 0

    # 5.2 權重存檔（擬合未贏過現行權重時 best_weights 即等於現行權重，沿用）
    old_weights = load_recommendation_weights()
    with open(WEIGHTS_FILE, "w", encoding="utf-8") as f:
        json.dump(best_weights, f, ensure_ascii=False, indent=4)
    print(f"🎉 [AI 自我進化] 權重擬合完畢！{fit_note}；新權重已保存：{best_weights}")
    # 6.5 建立各板塊真實推薦明細與進化模擬明細（模擬另存 evolved_*，絕不覆寫真實值）
    snap_features = snapshot.get("features", {})
    hit_stocks_summary = []
    evolved_hit_stocks_summary = []
    evolved_total_hits = 0
    evolved_total_picks = 0
    for cat, stocks in active_categories.items():
        cat_res = category_results[cat]
        actual_top5 = cat_res["actual_top5"]
        actual_top5_syms = {x["symbol"] for x in actual_top5}
        perf_map = cat_perf_lookup.get(cat, {})
        feat_rows = {r["symbol"]: r for r in snap_features.get(cat, [])}

        def build_detail(sym, pick_idx, weights):
            row = feat_rows.get(sym, {})
            ci = stocks_cache.get(sym, {})
            scores = {
                "technical": row.get("technical", 7),
                "financial": row.get("financial", 7),
                "institutional": row.get("institutional", 7),
                "news_sentiment": row.get("news_sentiment", 7),
                "volume_momentum": row.get("volume_momentum", 8),
            }
            ws = (
                weights["technical"] * scores["technical"] +
                weights["financial"] * scores["financial"] +
                weights["institutional"] * scores["institutional"] +
                weights["news_sentiment"] * scores["news_sentiment"] +
                weights["volume_momentum"] * scores["volume_momentum"]
            )
            is_hit = sym in actual_top5_syms
            p_info = perf_map.get(sym, {})
            wk_ret = f"{p_info['weekly_return']:.2f}%" if "weekly_return" in p_info else "---"
            act_rank = p_info.get("rank") if is_hit else None
            return {
                "pick_rank": pick_idx + 1,
                "symbol": sym,
                "name": next((s["name"] for s in stocks if s["symbol"] == sym), sym),
                "weighted_score": round(ws, 2),
                "scores": scores,
                "volume": ci.get("volume", "15000張"),
                "trend": ci.get("trend", "neutral"),
                "weekly_return": wk_ret,
                "is_hit": is_hit,
                "actual_rank": act_rank,
                "sector_rank": act_rank,
            }

        # 真實推薦明細（old_weights＋快照特徵）
        recommended_details = []
        hit_details = []
        for pick_idx, sym in enumerate(cat_res["recommended"]):
            d = build_detail(sym, pick_idx, old_weights)
            recommended_details.append(d)
            if d["is_hit"]:
                hit_details.append(d)
                hit_stocks_summary.append({
                    "category": cat,
                    "category_name": CATEGORY_NAMES.get(cat, cat),
                    "pick_rank": pick_idx + 1,
                    "symbol": sym,
                    "name": d["name"],
                    "weighted_score": d["weighted_score"],
                    "scores": d["scores"],
                    "weekly_return": d["weekly_return"],
                    "actual_rank": d["actual_rank"],
                })
        cat_res["recommended_details"] = recommended_details
        cat_res["hit_details"] = hit_details

        # 進化模擬（同週回測）：以新權重對本週快照重排，只取分數 ≥ 門檻之前 3 名
        scored = sorted(
            ((best_weights["technical"] * r.get("technical", 7) +
              best_weights["financial"] * r.get("financial", 7) +
              best_weights["institutional"] * r.get("institutional", 7) +
              best_weights["news_sentiment"] * r.get("news_sentiment", 7) +
              best_weights["volume_momentum"] * r.get("volume_momentum", 8), r["symbol"])
             for r in snap_features.get(cat, [])),
            key=lambda x: x[0], reverse=True)
        evolved_picks = [sym for score, sym in scored if score >= MIN_PICK_RATING][:3]
        evolved_details = []
        evolved_hits = []
        evolved_hit_details = []
        for pick_idx, sym in enumerate(evolved_picks):
            d = build_detail(sym, pick_idx, best_weights)
            evolved_details.append(d)
            if d["is_hit"]:
                evolved_hits.append(sym)
                evolved_hit_details.append(d)
                evolved_hit_stocks_summary.append({
                    "category": cat,
                    "category_name": CATEGORY_NAMES.get(cat, cat),
                    "pick_rank": pick_idx + 1,
                    "symbol": sym,
                    "name": d["name"],
                    "weighted_score": d["weighted_score"],
                    "scores": d["scores"],
                    "weekly_return": d["weekly_return"],
                    "actual_rank": d["actual_rank"],
                })
        cat_res["evolved_recommended"] = evolved_picks
        cat_res["evolved_recommended_details"] = evolved_details
        cat_res["evolved_hits"] = evolved_hits
        cat_res["evolved_hit_details"] = evolved_hit_details
        cat_res["evolved_hit_rate"] = round(len(evolved_hits) / max(1, len(evolved_picks)) * 100, 1)
        evolved_total_hits += len(evolved_hits)
        evolved_total_picks += len(evolved_picks)

    evolved_hit_rate = round(evolved_total_hits / max(1, evolved_total_picks) * 100, 1) if evolved_total_picks else 0.0
    print(f"📊 [進化模擬] 同週回測模擬命中率：{evolved_hit_rate:.1f}%（{evolved_total_hits}/{evolved_total_picks}，同週模擬，非真實）")

    # 門檻壓制統計：當日被 MIN_PICK_RATING 擋下的候選（來自推薦明細日誌）
    details_log = get_daily_recommendation_details(latest_recom_date)
    threshold_suppressed = 0
    threshold_suppressed_hits = 0
    for cat, entries in (details_log or {}).items():
        if not isinstance(entries, list):
            continue
        ranked = sorted(entries, key=lambda e: e.get("rating", 0), reverse=True)[:3]
        res = category_results.get(cat)
        top5_syms = {x["symbol"] for x in res.get("actual_top5", [])} if res else set()
        for e in ranked:
            if not e.get("picked"):
                threshold_suppressed += 1
                if e.get("symbol") in top5_syms:
                    threshold_suppressed_hits += 1

    # 隨機基準：每板塊期望命中數 = 實際推薦數 × 5 / 板塊池大小，加總後除以總推薦數
    # （PATCH_NOTES §3.4 原式以 3 計；門檻上線後板塊推薦數可能少於 3，故以實際推薦數計，3 支時與原式相同）
    _baseline_num = 0.0
    for _cat, _stocks in active_categories.items():
        _n = len(category_results.get(_cat, {}).get("recommended", []))
        if _stocks:
            _baseline_num += _n * 5.0 / len(_stocks)
    random_baseline_rate = round(100.0 * _baseline_num / max(1, total_recommended), 1) if total_recommended else 0.0
    # 7. 記錄歷史驗收日誌
    history_record = {
        "date": today_str,
        # 實際命中率一律為真實結算值；evolved_* 為同週回測模擬值，非真實命中率。
        "hit_rate": overall_hit_rate,
        "total_hits": total_hits,
        "total_recommended": total_recommended,
        "raw_total_hits": total_hits,
        "raw_hit_rate": overall_hit_rate,
        "target_met": target_met,
        "threshold_suppressed": threshold_suppressed,
        "threshold_suppressed_hits": threshold_suppressed_hits,
        "random_baseline_rate": random_baseline_rate,
        "evolved_hit_rate": evolved_hit_rate,
        "evolved_total_hits": evolved_total_hits,
        "evolved_total_picks": evolved_total_picks,
        "fit_weeks_used": fit_weeks_used,
        "fit_trailing_hits": fit_trailing_hits,
        "fit_current_trailing_hits": fit_current_trailing_hits,
        "fit_note": fit_note,
        "old_weights": old_weights,
        "new_weights": best_weights,
        "hit_stocks_summary": hit_stocks_summary,
        "evolved_hit_stocks_summary": evolved_hit_stocks_summary,
        "selection_method": SELECTION_METHOD,
        "results": category_results,
    }
    
    try:
        try:
            with open(VERIFICATION_HISTORY_FILE, "r", encoding="utf-8") as f:
                history_logs = json.load(f)
        except Exception:
            history_logs = []
            
        # 若同一天重複執行驗收，覆寫當日記錄而非重複疊加，保持每週唯一一筆乾淨日誌
        history_logs = [rec for rec in history_logs if rec.get("date") != today_str]
        history_logs.append(history_record)
        # 只保留最近 12 週的記錄
        if len(history_logs) > 12:
            history_logs = history_logs[-12:]
            
        with open(VERIFICATION_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history_logs, f, ensure_ascii=False, indent=4)
        print("💾 [自我優化] 驗收歷史記錄已寫入 verification_history.json")
    except Exception as e:
        print(f"❌ [自我優化] 寫入驗收歷史失敗: {e}")
        
    # 8. 同步更新 stocks_cache.json 中所有熱門股的 ratings
    from stock_agent import compute_weighted_rating
    for symbol, item in stocks_cache.items():
        if "radar" in item:
            vol_display = item.get("volume", "15000張")
            vol_units = parse_volume_to_units(vol_display)
            tech = item["radar"].get("technical", 7)
            fin = item["radar"].get("financial", 7)
            inst = item["radar"].get("institutional", 7)
            news = item["radar"].get("news_sentiment", 7)
            new_rating = compute_weighted_rating({
                "technical": tech,
                "financial": fin,
                "institutional": inst,
                "news_sentiment": news
            }, vol_units, item.get("trend", "neutral"))
            item["recommendation_rating"] = new_rating
            item["radar"]["overall"] = new_rating
            stocks_cache[symbol] = item
                
    save_cached_data(stocks_cache)
    print("⚡ [自我優化] 已全面重新計算股票資料庫中的整體評分，全新權重立即對前端生效！")

    return {
        "status": "success",
        "date": today_str,
        "hit_rate": overall_hit_rate,
        "total_hits": total_hits,
        "total_recommended": total_recommended,
        "raw_total_hits": total_hits,
        "raw_hit_rate": overall_hit_rate,
        "target_met": target_met,
        "threshold_suppressed": threshold_suppressed,
        "threshold_suppressed_hits": threshold_suppressed_hits,
        "random_baseline_rate": random_baseline_rate,
        "evolved_hit_rate": evolved_hit_rate,
        "evolved_total_hits": evolved_total_hits,
        "evolved_total_picks": evolved_total_picks,
        "fit_weeks_used": fit_weeks_used,
        "fit_trailing_hits": fit_trailing_hits,
        "fit_current_trailing_hits": fit_current_trailing_hits,
        "fit_note": fit_note,
        "old_weights": old_weights,
        "new_weights": best_weights,
        "hit_stocks_summary": hit_stocks_summary,
        "evolved_hit_stocks_summary": evolved_hit_stocks_summary,
        "selection_method": SELECTION_METHOD,
        "category_results": category_results,
    }

if __name__ == "__main__":
    run_weekly_verification_and_optimize()
