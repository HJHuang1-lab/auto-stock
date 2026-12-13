import datetime
import json
import math
import os
import statistics
from concurrent.futures import ThreadPoolExecutor

from stock_agent import (
    CHOPPY_TOP_QUANTILE,
    DEFAULT_TOP_QUANTILE,
    DEFAULT_WEIGHTS,
    MAX_PICKS_PER_SECTOR,
    MIN_PICK_RATING,
    RECOMMENDATIONS_LOG_FILE,
    SECTOR_EVAL_TOP_N,
    TX_COST_PCT,
    WEIGHTS_FILE,
    _linear_quantile,
    compute_liquidity_value,
    compute_weighted_rating,
    load_active_categories,
    load_cached_data,
    load_recommendation_weights,
    normalize_sector_universe,
    parse_volume_to_units,
    save_cached_data,
    select_strict_picks_by_sector,
    tw_today_str,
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
    "stock_pool": "TWSE/TPEx Top 400 熱門池排除跨板塊重複後，各板塊依流動性（成交值）正規化為 Top 20 評比母體",
    "pick_rule": "Plan B 30 日連續 Z-Score 特徵＋TAIEX 20MA/波動率體制閘門，僅選評分達 7.0 且居全池前段分位者，每板塊 0–2 支（週合計約 6–12 支）",
    "formula": "綜合評分 S = 技術走勢×W技術 + 公司營利×W營利 + 法人籌碼×W籌碼 + 輿情情緒×W輿情 + 量能動能×W量能",
    "volume_rule": "連續跨截面 Z-Score（成交值規模＋相對前 5 日量能擴張比），取代離散 [5..10] 整數飽和",
    "hit_definition": "【雙軌評估】主標尺維持誠實前瞻驗證（上週推薦 T-1w → T 對齊交易日報酬進入正規化板塊 Top 20 實際前 5 名，Gate ≥ 70%）；副指標並列「擊敗板塊中位數＋0.60%往返成本」與「擊敗板塊前 25% 分位」",
    "evolution_engine": "無未來洩漏歷史快照樣本外擬合（最大化精準率 hits/picks，含最低推薦支數下限）",
    "honesty_note": "本紀錄之 hit_rate 為真實前瞻 Top-5 命中率；dual_track_metrics 為並列超額報酬副指標；evolved_hit_rate 為同週回測模擬值，非真實命中率。"
}


def _percentile_75(values: list) -> float:
    """回傳序列之第 75 百分位數（即前 25% 分位門檻）。"""
    if not values:
        return 0.0
    return _linear_quantile(sorted(float(v) for v in values), 0.75)


def _align_close_pair(points: list, start_date_str: str, end_date_str: str) -> tuple:
    """從排序後的 [(date, price), ...] 中對齊 T_rec (<= start_date) 與 T_eval (<= end_date)，兼顧時效與最短週距。"""
    if not points:
        return None
    dedup = {}
    for d, p in points:
        if d and p is not None and float(p) > 0:
            dedup[d] = float(p)
    ordered = sorted(dedup.items(), key=lambda x: x[0])
    if len(ordered) < 2:
        return None

    start_dt = datetime.datetime.strptime(start_date_str, "%Y-%m-%d").date()
    end_dt_limit = datetime.datetime.strptime(end_date_str, "%Y-%m-%d").date()
    start_cand = None
    for d, p in ordered:
        if d <= start_date_str:
            d_dt = datetime.datetime.strptime(d, "%Y-%m-%d").date()
            if (start_dt - d_dt).days <= 7:
                start_cand = (d, p)
    if start_cand is None:
        return None

    start_used_dt = datetime.datetime.strptime(start_cand[0], "%Y-%m-%d").date()
    end_cand = None
    for d, p in ordered:
        if start_cand[0] < d <= end_date_str:
            d_dt = datetime.datetime.strptime(d, "%Y-%m-%d").date()
            if (end_dt_limit - d_dt).days <= 4 and (d_dt - start_used_dt).days >= 3:
                end_cand = (d, p)
    if end_cand is None:
        return None

    return start_cand, end_cand


def get_aligned_period_return(
    symbol: str,
    start_date_str: str = None,
    end_date_str: str = None,
    cache_item: dict = None,
    fetch_online: bool = True,
) -> tuple:
    """
    獲取單檔股票精確對齊 [start_date_str → end_date_str] 交易日區間的前瞻漲跌幅；
    優先以 Yahoo Finance 1mo 日線對齊日期，失敗或離線時回退本地 stocks_cache history。
    """
    if start_date_str and end_date_str and fetch_online:
        import requests
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        }
        for suffix in ['.TW', '.TWO']:
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}{suffix}?range=1mo&interval=1d"
                r = requests.get(url, headers=headers, timeout=5)
                if r.status_code == 200:
                    res = r.json().get('chart', {}).get('result')
                    if res and 'timestamp' in res[0]:
                        ts_list = res[0].get('timestamp', [])
                        closes = res[0].get('indicators', {}).get('quote', [{}])[0].get('close', [])
                        pts = []
                        for t, c in zip(ts_list, closes):
                            if c is not None and not (isinstance(c, float) and (math.isnan(c) or math.isinf(c))) and float(c) > 0:
                                dt = (datetime.datetime.fromtimestamp(t, datetime.timezone.utc) + datetime.timedelta(hours=8)).strftime("%Y-%m-%d")
                                pts.append((dt, float(c)))
                        aligned = _align_close_pair(pts, start_date_str, end_date_str)
                        if aligned:
                            (d0, p0), (d1, p1) = aligned
                            ret = (p1 - p0) / p0 * 100.0
                            return symbol, {
                                "weekly_return": round(ret, 2),
                                "start_date": d0,
                                "end_date": d1,
                                "start_price": round(p0, 2),
                                "end_price": round(p1, 2),
                                "prices": [round(p0, 2), round(p1, 2)],
                                "final_price": round(p1, 2),
                            }
            except Exception:
                pass

    if cache_item and start_date_str and end_date_str:
        pts = [
            (h.get("date"), h.get("price"))
            for h in cache_item.get("history", [])
            if h.get("date") and h.get("price")
        ]
        aligned = _align_close_pair(pts, start_date_str, end_date_str)
        if aligned:
            (d0, p0), (d1, p1) = aligned
            ret = (p1 - p0) / p0 * 100.0
            return symbol, {
                "weekly_return": round(ret, 2),
                "start_date": d0,
                "end_date": d1,
                "start_price": round(p0, 2),
                "end_price": round(p1, 2),
                "prices": [round(p0, 2), round(p1, 2)],
                "final_price": round(p1, 2),
            }

    if not start_date_str or not end_date_str:
        return get_weekly_return(symbol)
    return symbol, None


def get_weekly_return(symbol):
    """
    相容保留接口：獲取單隻股票近 5 日 K 線收盤價並計算區間漲跌幅。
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
                    prices = res[0]['indicators']['quote'][0]['close']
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


def fetch_all_weekly_returns(
    active_categories=None,
    stocks_cache=None,
    start_date: str = None,
    end_date: str = None,
    extra_symbols=None,
    fetch_online: bool = True,
):
    """
    ThreadPool 並行撈取正規化評比母體之精確交易日對齊前瞻週漲幅；
    若遇 Yahoo 限流或離線環境，自動以本地收盤價歷史對齊 (start_date → end_date)。
    """
    if active_categories is None:
        active_categories = load_active_categories()
    if stocks_cache is None:
        stocks_cache = load_cached_data()

    sym_set = {
        st["symbol"]
        for stocks in active_categories.values()
        for st in stocks
    }
    if extra_symbols:
        sym_set.update(extra_symbols)
    unique_symbols = sorted(sym_set)

    print(f"🚀 [週漲幅撈取] 正在獲取 {len(unique_symbols)} 檔標的於 {start_date or '5d'} → {end_date or 'latest'} 的對齊交易日報酬...")
    returns_map = {}

    def _worker(sym):
        return get_aligned_period_return(
            sym,
            start_date_str=start_date,
            end_date_str=end_date,
            cache_item=stocks_cache.get(sym),
            fetch_online=fetch_online,
        )

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(_worker, unique_symbols))
        for sym, data in results:
            if data:
                returns_map[sym] = data

    print(f"✅ [週漲幅撈取] 成功取得 {len(returns_map)}/{len(unique_symbols)} 檔對齊報酬率！")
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
PENDING_DAYS_KEPT = 20
TRAIL_WINDOW_WEEKS = 4
MIN_FIT_WEEKS = 3


def compute_volume_score_from_display(volume_display, trend):
    """與 stock_agent.compute_weighted_rating 相同的量能量化規則（舊快照相容備援用）。"""
    vol_units = parse_volume_to_units(volume_display)
    if vol_units > 20000 and trend == "bullish":
        return 10
    return min(10, max(5, int(vol_units / 5000) + 5))


def build_feature_snapshot(active_categories, stocks_cache, weights_in_force, date_str, regime_mode: str = "trend"):
    """快照當下正規化 Top 20 母體之誠實特徵（labels 留空，待未來 T+1w 結算後補入，絕不使用當週回視標籤）。"""
    eval_universe = normalize_sector_universe(active_categories, stocks_cache, top_n=SECTOR_EVAL_TOP_N)
    features = {}
    for cat, stocks in eval_universe.items():
        rows = []
        for st in stocks:
            sym = st["symbol"]
            ci = stocks_cache.get(sym)
            if not ci or "radar" not in ci:
                continue
            radar = ci["radar"]
            vol_score = radar.get("volume_momentum")
            if vol_score is None:
                vol_score = compute_volume_score_from_display(
                    ci.get("volume", "15000張"), ci.get("trend", "neutral")
                )
            rows.append({
                "symbol": sym,
                "technical": float(radar.get("technical", 5.5)),
                "financial": float(radar.get("financial", 5.5)),
                "institutional": float(radar.get("institutional", 5.5)),
                "news_sentiment": float(radar.get("news_sentiment", 5.5)),
                "volume_momentum": float(vol_score),
            })
        features[cat] = rows
    return {
        "date": date_str,
        "regime_mode": regime_mode,
        "weights_in_force": dict(weights_in_force),
        "features": features,
        "labels": {},
    }


def load_weekly_snapshots():
    try:
        with open(WEEKLY_SNAPSHOTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_weekly_snapshot(snapshot, preserve_existing_labels: bool = False):
    snaps = load_weekly_snapshots()
    existing = next((s for s in snaps if s.get("date") == snapshot.get("date")), None)
    if preserve_existing_labels and existing and existing.get("labels"):
        return
    snaps = [s for s in snaps if s.get("date") != snapshot.get("date")]
    snaps.append(snapshot)
    snaps.sort(key=lambda s: s.get("date", ""))
    # 分開保留已標記週快照 (SNAPSHOT_WEEKS_KEPT 週) 與未標記每日待驗證快照 (PENDING_DAYS_KEPT 日)，防止每日快照擠掉歷史週快照
    labelled = [s for s in snaps if s.get("labels")][-SNAPSHOT_WEEKS_KEPT:]
    labelled_dates = {s.get("date") for s in labelled}
    pending = [s for s in snaps if not s.get("labels") and s.get("date") not in labelled_dates][-PENDING_DAYS_KEPT:]
    merged = sorted(labelled + pending, key=lambda s: s.get("date", ""))
    with open(WEEKLY_SNAPSHOTS_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)


def save_pending_feature_snapshot(active_categories, stocks_cache, weights_in_force, date_str, regime_mode: str = "trend"):
    """每日盤後存入尚無未來標籤之特徵快照（若當日已有結算標籤則不覆寫），供下週無洩漏擬合使用。"""
    snap = build_feature_snapshot(active_categories, stocks_cache, weights_in_force, date_str, regime_mode=regime_mode)
    save_weekly_snapshot(snap, preserve_existing_labels=True)
    return snap


def attach_forward_labels_to_snapshot(recom_date_str: str, eval_date_str: str, labels_by_cat: dict):
    """僅於下週結算日把 T_rec → T_eval 真實前瞻 Top 5 標籤補入 T_rec 快照，確保特徵與標籤嚴格跨期對應。"""
    snaps = load_weekly_snapshots()
    updated = False
    for s in snaps:
        if s.get("date") == recom_date_str:
            s["labels"] = labels_by_cat
            s["evaluated_on"] = eval_date_str
            updated = True
            break
    if updated:
        with open(WEEKLY_SNAPSHOTS_FILE, "w", encoding="utf-8") as f:
            json.dump(snaps, f, ensure_ascii=False, indent=2)
    return updated


def select_prior_recommendation_date(recom_logs: dict, eval_date_str: str, history_logs: list = None):
    """
    選擇真正屬於上週的前瞻推薦日期 T_rec（嚴格早於 eval_date_str 至少 4 個日曆天），
    避免同日或前一日推薦拿來與過去 5 天核對；並排除已於其他驗收日結算過之推薦日期。
    """
    if not recom_logs:
        return None
    eval_dt = datetime.datetime.strptime(eval_date_str, "%Y-%m-%d").date()
    already_evaluated = set()
    for rec in (history_logs or []):
        if rec.get("date") != eval_date_str and rec.get("recommendation_date"):
            already_evaluated.add(rec["recommendation_date"])

    candidates = []
    for d_str in sorted(recom_logs.keys()):
        if d_str >= eval_date_str or d_str in already_evaluated:
            continue
        try:
            d_dt = datetime.datetime.strptime(d_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        delta = (eval_dt - d_dt).days
        if delta >= 4:
            candidates.append((d_str, delta))

    if not candidates:
        return None

    in_week_window = [c for c in candidates if 4 <= c[1] <= 14]
    pool = in_week_window if in_week_window else candidates
    best_date, _ = min(pool, key=lambda x: (abs(x[1] - 7), x[1]))
    return best_date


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
    """把已完成前瞻標籤的快照預處理成純數字結構，供網格搜尋快速評估。"""
    weeks = []
    for snap in snapshots:
        labels = snap.get("labels", {})
        if not labels:
            continue
        cats = []
        for cat, rows in snap.get("features", {}).items():
            top5 = set(labels.get(cat, []))
            if not top5 or not rows:
                continue
            feats = [(float(r["technical"]), float(r["financial"]), float(r["institutional"]),
                      float(r["news_sentiment"]), float(r["volume_momentum"]),
                      1 if r["symbol"] in top5 else 0) for r in rows]
            cats.append(feats)
        if cats:
            weeks.append({
                "regime_mode": snap.get("regime_mode", "trend"),
                "cats": cats,
            })
    return weeks


def _eval_weights_on_weeks(weights, weeks, min_rating, max_per_sector=MAX_PICKS_PER_SECTOR, top_quantile=None):
    """在已預處理的樣本外歷史週上評估一組權重，套用 Plan B 嚴格分位＋上限 2 支規則，回傳 (總命中, 總推薦)。"""
    wt = weights["technical"]
    wf = weights["financial"]
    wi = weights["institutional"]
    wn = weights["news_sentiment"]
    wv = weights["volume_momentum"]
    total_hits = 0
    total_picks = 0
    for wk in weeks:
        cats = wk["cats"] if isinstance(wk, dict) else wk
        q_val = top_quantile
        if q_val is None:
            mode = wk.get("regime_mode", "trend") if isinstance(wk, dict) else "trend"
            q_val = CHOPPY_TOP_QUANTILE if mode == "choppy" else DEFAULT_TOP_QUANTILE
        all_scores = []
        per_cat_scored = []
        for feats in cats:
            scored = sorted(
                ((wt * r[0] + wf * r[1] + wi * r[2] + wn * r[3] + wv * r[4], r[5])
                 for r in feats),
                key=lambda x: x[0], reverse=True)
            per_cat_scored.append(scored)
            for sc, _ in scored:
                all_scores.append(sc)
        if not all_scores:
            continue
        q_cut = _linear_quantile(sorted(all_scores), q_val)
        for scored in per_cat_scored:
            picks = [hit for score, hit in scored if score >= min_rating and score >= q_cut][:max_per_sector]
            total_hits += sum(picks)
            total_picks += len(picks)
    return total_hits, total_picks


def _shrink_weights(current_weights: dict, cand_weights: dict, alpha: float = 0.30) -> dict:
    """向現有權重收縮並正規化總和為 1.0，防止單次擬合劇烈跳變。"""
    keys = ("technical", "financial", "institutional", "news_sentiment", "volume_momentum")
    raw = {
        k: (1.0 - alpha) * float(current_weights.get(k, DEFAULT_WEIGHTS[k])) + alpha * float(cand_weights.get(k, DEFAULT_WEIGHTS[k]))
        for k in keys
    }
    total = sum(raw.values()) or 1.0
    rounded = {k: round(raw[k] / total, 2) for k in keys[:-1]}
    rounded["volume_momentum"] = round(max(0.0, 1.0 - sum(rounded.values())), 2)
    return rounded


def fit_weights_trailing(
    snapshots,
    current_weights,
    min_rating,
    max_per_sector=MAX_PICKS_PER_SECTOR,
    min_picks_floor=None,
    top_quantile=None,
    min_weeks=MIN_FIT_WEEKS,
    min_improvement=0.05,
    shrink_alpha=0.50,
):
    """
    在過去已完成前瞻驗證之快照上做粗＋細兩階段網格搜尋：
    - 要求至少 min_weeks 週已標記樣本外資料與 min_picks_floor 最低推薦支數，防止少樣本/隨機噪音過擬合
    - 最大化精準率 (hits/picks)，並加入向現有權重收縮與 +5pp 顯著改善門檻
    """
    weeks = _prep_snapshot_weeks(snapshots or [])
    if len(weeks) < min_weeks:
        return dict(current_weights), 0, 0, len(weeks), (
            f"已完成前瞻驗證快照僅 {len(weeks)} 週（門檻 ≥ {min_weeks} 週），暫不調整權重以防過擬合"
        )

    if min_picks_floor is None:
        min_picks_floor = max(15, 5 * len(weeks))

    cur_hits, cur_picks = _eval_weights_on_weeks(
        current_weights, weeks, min_rating, max_per_sector=max_per_sector, top_quantile=top_quantile
    )
    cur_prec = (cur_hits / cur_picks) if cur_picks > 0 else 0.0
    keys = ("technical", "financial", "institutional", "news_sentiment", "volume_momentum")

    def dist(w):
        return sum((w[k] - current_weights.get(k, DEFAULT_WEIGHTS[k])) ** 2 for k in keys)

    def is_better(cand_h, cand_p, cand_w, best_h, best_p, best_w):
        if cand_p < min_picks_floor:
            return False
        if best_p < min_picks_floor:
            return True
        cand_prec = cand_h / cand_p
        best_prec = best_h / best_p
        if cand_prec > best_prec + 1e-9:
            return True
        if abs(cand_prec - best_prec) <= 1e-9:
            if cand_h > best_h:
                return True
            if cand_h == best_h and dist(cand_w) < dist(best_w):
                return True
        return False

    best_w, best_h, best_p = dict(current_weights), cur_hits, cur_picks
    for w in generate_weight_combinations(step=0.05, min_val=0.05, max_val=0.70):
        h, p = _eval_weights_on_weeks(w, weeks, min_rating, max_per_sector=max_per_sector, top_quantile=top_quantile)
        if is_better(h, p, w, best_h, best_p, best_w):
            best_w, best_h, best_p = w, h, p

    # 細粒度搜尋步長 2%（範圍 ±8%），兼顧精細度與執行速度
    bt = {k: int(round(best_w[k] * 100)) for k in keys[:4]}
    bv = int(round(best_w["volume_momentum"] * 100))
    for tech in range(max(0, bt["technical"] - 8), min(80, bt["technical"] + 9), 2):
        for fin in range(max(0, bt["financial"] - 8), min(80, bt["financial"] + 9), 2):
            for inst in range(max(0, bt["institutional"] - 8), min(80, bt["institutional"] + 9), 2):
                for news in range(max(0, bt["news_sentiment"] - 8), min(80, bt["news_sentiment"] + 9), 2):
                    vol = 100 - (tech + fin + inst + news)
                    if 0 <= vol <= 80 and abs(vol - bv) <= 8:
                        w = {"technical": tech / 100.0, "financial": fin / 100.0,
                             "institutional": inst / 100.0, "news_sentiment": news / 100.0,
                             "volume_momentum": vol / 100.0}
                        h, p = _eval_weights_on_weeks(
                            w, weeks, min_rating, max_per_sector=max_per_sector, top_quantile=top_quantile
                        )
                        if is_better(h, p, w, best_h, best_p, best_w):
                            best_w, best_h, best_p = w, h, p

    if best_p < min_picks_floor:
        return dict(current_weights), cur_hits, cur_picks, len(weeks), (
            f"無候選權重達最低推薦數下限（{min_picks_floor} 支），沿用現有權重"
        )

    shrunk_w = _shrink_weights(current_weights, best_w, alpha=shrink_alpha)
    sh_h, sh_p = _eval_weights_on_weeks(
        shrunk_w, weeks, min_rating, max_per_sector=max_per_sector, top_quantile=top_quantile
    )
    sh_prec = (sh_h / sh_p) if sh_p > 0 else 0.0
    if sh_p < min_picks_floor or (cur_picks >= min_picks_floor and sh_prec < cur_prec + min_improvement):
        return dict(current_weights), cur_hits, cur_picks, len(weeks), (
            f"收縮後候選權重未顯著勝出現有權重（現有 {cur_prec*100:.1f}% vs 收縮 {sh_prec*100:.1f}%，需 +{min_improvement*100:.0f}% 改善），沿用現有權重"
        )

    return shrunk_w, sh_h, sh_p, len(weeks), (
        f"樣本外精準率擬合（收縮 α={shrink_alpha:.2f}）：過去 {len(weeks)} 週，{cur_prec*100:.1f}% ({cur_hits}/{cur_picks}) → {sh_prec*100:.1f}% ({sh_h}/{sh_p})"
    )


def _resolve_eval_universe(recom_date: str, active_categories: dict, stocks_cache: dict) -> tuple[dict, str]:
    """凍結並還原 T_rec 當日之評比母體，避免以今日 (T_eval) 成交量決定本週評估母體造成前視偏差。"""
    name_lookup = {}
    for stocks in active_categories.values():
        for st in stocks:
            name_lookup[st["symbol"]] = st.get("name", st["symbol"])
    for sym, ci in stocks_cache.items():
        if isinstance(ci, dict) and ci.get("name"):
            name_lookup.setdefault(sym, ci["name"])

    snaps = load_weekly_snapshots()
    recom_snap = next((s for s in snaps if s.get("date") == recom_date and s.get("features")), None)
    if recom_snap:
        frozen = {}
        for cat, rows in recom_snap["features"].items():
            frozen[cat] = [
                {"symbol": r["symbol"], "name": name_lookup.get(r["symbol"], r["symbol"])}
                for r in rows if isinstance(r, dict) and r.get("symbol")
            ]
        if any(frozen.values()):
            return frozen, "t_rec_snapshot"

    return normalize_sector_universe(active_categories, stocks_cache, top_n=SECTOR_EVAL_TOP_N), "fallback_current_top20"


def _evaluate_sectors(eval_universe: dict, week_recoms: dict, returns_map: dict, stocks_cache: dict) -> tuple:
    """逐板塊計算實際漲幅排名、中位數、前 25% 分位與雙軌命中統計。"""
    category_results = {}
    cat_perf_lookup = {}
    total_recommended = 0
    total_hits = 0
    beat_median_hits = 0
    beat_top25_hits = 0
    all_pick_returns = []
    all_pick_medians = []
    all_net_excess = []

    for cat, stocks in eval_universe.items():
        cat_performance = [
            {"symbol": st["symbol"], "name": st["name"], "weekly_return": returns_map[st["symbol"]]["weekly_return"]}
            for st in stocks if st["symbol"] in returns_map
        ]
        cat_performance.sort(key=lambda x: (-x["weekly_return"], x["symbol"]))
        cat_perf_lookup[cat] = {
            x["symbol"]: {"rank": idx + 1, "weekly_return": x["weekly_return"], "name": x["name"]}
            for idx, x in enumerate(cat_performance)
        }

        recommended_picks = list(week_recoms.get(cat, []))
        for sym in recommended_picks:
            if sym not in cat_perf_lookup[cat] and sym in returns_map:
                cat_perf_lookup[cat][sym] = {
                    "rank": None,
                    "weekly_return": returns_map[sym]["weekly_return"],
                    "name": stocks_cache.get(sym, {}).get("name", sym),
                }

        evaluated = len(cat_performance) >= 5
        if not evaluated:
            category_results[cat] = {
                "evaluated": False,
                "pool_size": len(cat_performance),
                "recommended": recommended_picks,
                "raw_recommended": recommended_picks,
                "actual_top5": [],
                "hits": [],
                "raw_hits": [],
                "hit_rate": None,
                "sector_median_return": None,
                "sector_top25_cutoff": None,
                "beat_median_hits": 0,
                "beat_median_rate": None,
                "beat_top25_hits": 0,
                "beat_top25_rate": None,
            }
            continue

        cat_returns = [x["weekly_return"] for x in cat_performance]
        sector_median = round(statistics.median(cat_returns), 2)
        sector_top25_cutoff = round(_percentile_75(cat_returns), 2)
        actual_top5 = cat_performance[:5]
        actual_top5_symbols = [x["symbol"] for x in actual_top5]
        hits = [sym for sym in recommended_picks if sym in actual_top5_symbols]

        cat_beat_med = 0
        cat_beat_top25 = 0
        for sym in recommended_picks:
            if sym in cat_perf_lookup[cat]:
                ret_v = cat_perf_lookup[cat][sym]["weekly_return"]
                all_pick_returns.append(ret_v)
                all_pick_medians.append(sector_median)
                all_net_excess.append(ret_v - sector_median - TX_COST_PCT)
                if ret_v > sector_median + TX_COST_PCT:
                    cat_beat_med += 1
                    beat_median_hits += 1
                if ret_v >= sector_top25_cutoff:
                    cat_beat_top25 += 1
                    beat_top25_hits += 1

        category_results[cat] = {
            "evaluated": True,
            "pool_size": len(cat_performance),
            "recommended": recommended_picks,
            "raw_recommended": recommended_picks,
            "actual_top5": [
                {
                    "rank": idx + 1,
                    "symbol": x["symbol"],
                    "name": x["name"],
                    "weekly_return": f"{x['weekly_return']:.2f}%",
                    "is_hit": x["symbol"] in recommended_picks,
                }
                for idx, x in enumerate(actual_top5)
            ],
            "hits": hits,
            "raw_hits": hits,
            "hit_rate": round(len(hits) / len(recommended_picks) * 100, 1) if recommended_picks else None,
            "sector_median_return": sector_median,
            "sector_top25_cutoff": sector_top25_cutoff,
            "beat_median_hits": cat_beat_med,
            "beat_median_rate": round(cat_beat_med / len(recommended_picks) * 100, 1) if recommended_picks else None,
            "beat_top25_hits": cat_beat_top25,
            "beat_top25_rate": round(cat_beat_top25 / len(recommended_picks) * 100, 1) if recommended_picks else None,
        }
        total_recommended += len(recommended_picks)
        total_hits += len(hits)

    no_picks = (total_recommended == 0)
    overall_hit_rate = None if no_picks else round(total_hits / total_recommended * 100, 1)
    beat_median_rate = None if no_picks else round(beat_median_hits / total_recommended * 100, 1)
    beat_top25_rate = None if no_picks else round(beat_top25_hits / total_recommended * 100, 1)
    dual_track_metrics = {
        "no_picks": no_picks,
        "primary_top5_hit_rate": overall_hit_rate,
        "primary_top5_hits": total_hits,
        "total_recommended": total_recommended,
        "beat_median_plus_cost_hits": beat_median_hits,
        "beat_median_plus_cost_rate": beat_median_rate,
        "beat_top25_hits": beat_top25_hits,
        "beat_top25_rate": beat_top25_rate,
        "transaction_cost_pct": TX_COST_PCT,
        "avg_pick_return_pct": round(statistics.mean(all_pick_returns), 2) if all_pick_returns else None,
        "avg_sector_median_return_pct": round(statistics.mean(all_pick_medians), 2) if all_pick_medians else None,
        "avg_net_excess_return_pct": round(statistics.mean(all_net_excess), 2) if all_net_excess else None,
    }
    return category_results, cat_perf_lookup, total_recommended, total_hits, overall_hit_rate, dual_track_metrics


def _build_detail_item(sym, pick_idx, weights, stocks, stocks_cache, feat_rows, logged_entries, perf_map, actual_top5_syms, sector_med, sector_q25, use_logged_scores=False):
    logged = logged_entries.get(sym, {}) if use_logged_scores else {}
    row = feat_rows.get(sym, {})
    ci = stocks_cache.get(sym, {})
    if logged.get("scores"):
        scores = dict(logged["scores"])
    else:
        scores = {
            "technical": row.get("technical", 5.5),
            "financial": row.get("financial", 5.5),
            "institutional": row.get("institutional", 5.5),
            "news_sentiment": row.get("news_sentiment", 5.5),
            "volume_momentum": row.get("volume_momentum", 5.5),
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
    has_ret = "weekly_return" in p_info
    ret_val = p_info.get("weekly_return", 0.0)
    wk_ret = f"{ret_val:.2f}%" if has_ret else "---"
    act_rank = p_info.get("rank") if is_hit else None
    excess_net = round(ret_val - sector_med - TX_COST_PCT, 2) if (has_ret and sector_med is not None) else None
    return {
        "pick_rank": pick_idx + 1,
        "symbol": sym,
        "name": next((s["name"] for s in stocks if s["symbol"] == sym), ci.get("name", sym)),
        "weighted_score": round(ws, 2),
        "scores": scores,
        "volume": logged.get("volume") or ci.get("volume", "15000張"),
        "trend": logged.get("trend") or ci.get("trend", "neutral"),
        "weekly_return": wk_ret,
        "is_hit": is_hit,
        "actual_rank": act_rank,
        "sector_rank": act_rank,
        "excess_vs_median_net": excess_net,
        "beat_median_plus_cost": bool(has_ret and sector_med is not None and ret_val > sector_median_val(sector_med) + TX_COST_PCT),
        "beat_top25": bool(has_ret and sector_q25 is not None and ret_val >= sector_q25),
    }


def sector_median_val(val):
    return float(val) if val is not None else 0.0


def _compute_threshold_suppressed(recom_details_log: dict, category_results: dict) -> tuple[int, int]:
    suppressed = 0
    suppressed_hits = 0
    for cat, entries in (recom_details_log or {}).items():
        if not isinstance(entries, list):
            continue
        ranked = sorted(entries, key=lambda e: e.get("rating", 0), reverse=True)[:MAX_PICKS_PER_SECTOR]
        res = category_results.get(cat)
        top5_syms = {x["symbol"] for x in res.get("actual_top5", [])} if res else set()
        for e in ranked:
            if not e.get("picked"):
                suppressed += 1
                if e.get("symbol") in top5_syms:
                    suppressed_hits += 1
    return suppressed, suppressed_hits


def _refresh_cache_after_fit(stocks_cache: dict, current_universe: dict, best_weights: dict):
    for symbol, item in stocks_cache.items():
        if "radar" in item:
            vol_units = parse_volume_to_units(item.get("volume", "15000張"))
            radar = item["radar"]
            new_rating = compute_weighted_rating({
                "technical": radar.get("technical", 5.5),
                "financial": radar.get("financial", 5.5),
                "institutional": radar.get("institutional", 5.5),
                "news_sentiment": radar.get("news_sentiment", 5.5),
                "volume_momentum": radar.get("volume_momentum"),
            }, vol_units, item.get("trend", "neutral"), weights=best_weights)
            item["recommendation_rating"] = new_rating
            item["radar"]["overall"] = new_rating

    picks_now, _, _ = select_strict_picks_by_sector(current_universe, stocks_cache)
    top20_syms = {st["symbol"] for stocks in current_universe.values() for st in stocks}
    picked_now_syms = {sym for syms in picks_now.values() for sym in syms}
    for symbol, item in stocks_cache.items():
        if isinstance(item, dict):
            item["in_sector_top20"] = symbol in top20_syms
            item["plan_b_picked"] = symbol in picked_now_syms
    save_cached_data(stocks_cache)


def run_weekly_verification_and_optimize(today_str: str = None, fetch_online: bool = True):
    """
    每週收盤後的總驗收與決策權重自我優化主程序：
    - 嚴格評估「上週推薦 T_rec → 本週收盤 T_eval」真實前瞻表現（凍結 T_rec 母體，絕不核對同日推薦）
    - 雙軌指標並陳：主 Gate 維持誠實 Top-5 命中率 ≥ 70%（0 推薦週標為 no_picks），副指標報告擊敗板塊中位數+成本 與 板塊前 25% 分位
    - 權重擬合僅以 ≥3 週已完成前瞻標籤之歷史快照樣本外擬合，最大化精準率並向現有權重收縮
    """
    if today_str is None:
        today_str = tw_today_str()
    active_categories = load_active_categories()
    stocks_cache = load_cached_data()
    current_universe = normalize_sector_universe(active_categories, stocks_cache, top_n=SECTOR_EVAL_TOP_N)
    current_weights = load_recommendation_weights()

    try:
        with open(VERIFICATION_HISTORY_FILE, "r", encoding="utf-8") as f:
            history_logs = json.load(f)
        if not isinstance(history_logs, list):
            history_logs = []
    except Exception:
        history_logs = []

    try:
        with open(RECOMMENDATIONS_LOG_FILE, "r", encoding="utf-8") as f:
            recom_logs = json.load(f)
    except Exception:
        recom_logs = {}

    recom_date = select_prior_recommendation_date(recom_logs, today_str, history_logs=history_logs)
    regime_votes = [
        item.get("regime_mode")
        for item in stocks_cache.values()
        if isinstance(item, dict) and item.get("regime_mode")
    ]
    today_regime = "choppy" if regime_votes and regime_votes.count("choppy") > len(regime_votes) / 2 else "trend"

    if not recom_date:
        save_pending_feature_snapshot(current_universe, stocks_cache, current_weights, today_str, regime_mode=today_regime)
        msg = f"找不到至少 4 天前之未結算上週推薦日誌（今日 {today_str}），已跳過同日回視驗收並保存今日待驗證快照。"
        print(f"⚠️ [週驗收] {msg}")
        return {"status": "skipped", "date": today_str, "message": msg}

    eval_universe, universe_source = _resolve_eval_universe(recom_date, active_categories, stocks_cache)
    week_recoms = recom_logs.get(recom_date, {}) or {}
    extra_recom_syms = {sym for syms in week_recoms.values() for sym in (syms or [])}

    returns_map = fetch_all_weekly_returns(
        eval_universe,
        stocks_cache,
        start_date=recom_date,
        end_date=today_str,
        extra_symbols=extra_recom_syms,
        fetch_online=fetch_online,
    )
    if not returns_map:
        print("❌ [自我優化] 抓取前瞻週漲跌幅失敗，無法進行本週驗收與進化。")
        return {"status": "error", "message": "抓取對齊週漲跌幅失敗，請確認網路連線或歷史資料"}

    category_results, cat_perf_lookup, total_recommended, total_hits, overall_hit_rate, dual_track_metrics = _evaluate_sectors(
        eval_universe, week_recoms, returns_map, stocks_cache
    )
    no_picks = dual_track_metrics["no_picks"]
    hit_rate_disp = "N/A (0 支推薦)" if no_picks else f"{overall_hit_rate}% ({total_hits}/{total_recommended})"
    print(
        f"📊 [週驗收 {recom_date} → {today_str} | {universe_source}] 主指標 Top-5: {hit_rate_disp} | "
        f"副指標 >中位數+成本({TX_COST_PCT}%): {dual_track_metrics['beat_median_plus_cost_rate']}% | "
        f"前25%分位: {dual_track_metrics['beat_top25_rate']}%"
    )

    forward_labels = {
        cat: [x["symbol"] for x in res.get("actual_top5", [])]
        for cat, res in category_results.items() if res.get("evaluated")
    }
    attach_forward_labels_to_snapshot(recom_date, today_str, forward_labels)

    target_met = None if no_picks else (overall_hit_rate >= 70.0)
    trailing_snaps = [
        s for s in load_weekly_snapshots()
        if s.get("date", "") < today_str and s.get("labels")
    ][-TRAIL_WINDOW_WEEKS:]

    best_weights, fit_trailing_hits, fit_trailing_picks, fit_weeks_used, fit_note = fit_weights_trailing(
        trailing_snaps, current_weights, MIN_PICK_RATING
    )
    if trailing_snaps:
        _prep_weeks = _prep_snapshot_weeks(trailing_snaps)
        fit_current_trailing_hits, _ = _eval_weights_on_weeks(current_weights, _prep_weeks, MIN_PICK_RATING)
    else:
        fit_current_trailing_hits = 0

    save_pending_feature_snapshot(current_universe, stocks_cache, best_weights, today_str, regime_mode=today_regime)

    old_weights = dict(current_weights)
    with open(WEIGHTS_FILE, "w", encoding="utf-8") as f:
        json.dump(best_weights, f, ensure_ascii=False, indent=4)
    print(f"🎉 [AI 自我進化] 權重擬合完畢！{fit_note}；生效權重：{best_weights}")

    recom_details_log = get_daily_recommendation_details(recom_date)
    today_snapshot = build_feature_snapshot(eval_universe, stocks_cache, best_weights, today_str, regime_mode=today_regime)
    snap_features = today_snapshot.get("features", {})
    evolved_q_val = CHOPPY_TOP_QUANTILE if today_regime == "choppy" else DEFAULT_TOP_QUANTILE
    evolved_pool_scores = [
        best_weights["technical"] * r.get("technical", 5.5) +
        best_weights["financial"] * r.get("financial", 5.5) +
        best_weights["institutional"] * r.get("institutional", 5.5) +
        best_weights["news_sentiment"] * r.get("news_sentiment", 5.5) +
        best_weights["volume_momentum"] * r.get("volume_momentum", 5.5)
        for rows in snap_features.values()
        for r in rows
    ]
    evolved_q_cut = _linear_quantile(sorted(evolved_pool_scores), evolved_q_val) if evolved_pool_scores else MIN_PICK_RATING

    hit_stocks_summary = []
    evolved_hit_stocks_summary = []
    evolved_total_hits = 0
    evolved_total_picks = 0

    for cat, stocks in eval_universe.items():
        cat_res = category_results[cat]
        actual_top5_syms = {x["symbol"] for x in cat_res["actual_top5"]}
        perf_map = cat_perf_lookup.get(cat, {})
        feat_rows = {r["symbol"]: r for r in snap_features.get(cat, [])}
        logged_entries = {e.get("symbol"): e for e in (recom_details_log.get(cat) or []) if isinstance(e, dict)}
        sector_med = cat_res["sector_median_return"]
        sector_q25 = cat_res["sector_top25_cutoff"]

        recommended_details = []
        hit_details = []
        for pick_idx, sym in enumerate(cat_res["recommended"]):
            d = _build_detail_item(
                sym, pick_idx, old_weights, stocks, stocks_cache, feat_rows, logged_entries,
                perf_map, actual_top5_syms, sector_med, sector_q25, use_logged_scores=True,
            )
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

        scored = sorted(
            ((best_weights["technical"] * r.get("technical", 5.5) +
              best_weights["financial"] * r.get("financial", 5.5) +
              best_weights["institutional"] * r.get("institutional", 5.5) +
              best_weights["news_sentiment"] * r.get("news_sentiment", 5.5) +
              best_weights["volume_momentum"] * r.get("volume_momentum", 5.5), r["symbol"])
             for r in snap_features.get(cat, [])),
            key=lambda x: x[0], reverse=True)
        evolved_picks = [
            sym for score, sym in scored
            if score >= MIN_PICK_RATING and score >= evolved_q_cut
        ][:MAX_PICKS_PER_SECTOR]
        evolved_details = []
        evolved_hits = []
        evolved_hit_details = []
        for pick_idx, sym in enumerate(evolved_picks):
            d = _build_detail_item(
                sym, pick_idx, best_weights, stocks, stocks_cache, feat_rows, logged_entries,
                perf_map, actual_top5_syms, sector_med, sector_q25, use_logged_scores=False,
            )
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
        cat_res["evolved_hit_rate"] = round(len(evolved_hits) / len(evolved_picks) * 100, 1) if evolved_picks else None
        evolved_total_hits += len(evolved_hits)
        evolved_total_picks += len(evolved_picks)

    evolved_hit_rate = round(evolved_total_hits / evolved_total_picks * 100, 1) if evolved_total_picks else None
    print(f"📊 [進化模擬] 同週回測模擬命中率：{evolved_hit_rate if evolved_hit_rate is not None else 'N/A'}%（{evolved_total_hits}/{evolved_total_picks}，同週模擬，非真實）")

    threshold_suppressed, threshold_suppressed_hits = _compute_threshold_suppressed(recom_details_log, category_results)

    _baseline_num = 0.0
    for _cat, _stocks in eval_universe.items():
        if not category_results.get(_cat, {}).get("evaluated", True):
            continue
        _n = len(category_results.get(_cat, {}).get("recommended", []))
        _pool_sz = max(1, category_results.get(_cat, {}).get("pool_size") or len(_stocks))
        _baseline_num += _n * min(5, _pool_sz) / _pool_sz
    random_baseline_rate = round(100.0 * _baseline_num / total_recommended, 1) if total_recommended else None

    history_record = {
        "date": today_str,
        "recommendation_date": recom_date,
        "evaluation_date": today_str,
        "universe_mode": "normalized_top20_dedup",
        "universe_source": universe_source,
        "regime_mode": today_regime,
        "no_picks": no_picks,
        "hit_rate": overall_hit_rate,
        "total_hits": total_hits,
        "total_recommended": total_recommended,
        "raw_total_hits": total_hits,
        "raw_hit_rate": overall_hit_rate,
        "target_met": target_met,
        "dual_track_metrics": dual_track_metrics,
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
        history_logs = [rec for rec in history_logs if rec.get("date") != today_str]
        history_logs.append(history_record)
        if len(history_logs) > 12:
            history_logs = history_logs[-12:]

        with open(VERIFICATION_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history_logs, f, ensure_ascii=False, indent=4)
        print("💾 [自我優化] 驗收歷史記錄已寫入 verification_history.json")
    except Exception as e:
        print(f"❌ [自我優化] 寫入驗收歷史失敗: {e}")

    _refresh_cache_after_fit(stocks_cache, current_universe, best_weights)
    print("⚡ [自我優化] 已全面重新計算股票資料庫評分與 Top 20 嚴選標記！")

    return {
        "status": "success",
        "date": today_str,
        "recommendation_date": recom_date,
        "evaluation_date": today_str,
        "universe_source": universe_source,
        "regime_mode": today_regime,
        "no_picks": no_picks,
        "hit_rate": overall_hit_rate,
        "total_hits": total_hits,
        "total_recommended": total_recommended,
        "raw_total_hits": total_hits,
        "raw_hit_rate": overall_hit_rate,
        "target_met": target_met,
        "dual_track_metrics": dual_track_metrics,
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
