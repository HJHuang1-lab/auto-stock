import asyncio
import datetime
import json
import math
import os
import random
import re
import statistics
import sys

# Windows 終端機編碼相容處理，防止 cp950 輸出 emoji 時出錯
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

Agent = None
ChatGoogleGenerativeAI = None

# 7 大專業分類，各分類配置 20 隻精選股票，共計 140 隻指標股
DEFAULT_CATEGORIES = {
    "semiconductor_foundry": [
        {"symbol": "2330", "name": "台積電"},
        {"symbol": "2303", "name": "聯電"},
        {"symbol": "5347", "name": "世界"},
        {"symbol": "3711", "name": "日月光投控"},
        {"symbol": "6488", "name": "環球晶"},
        {"symbol": "3131", "name": "弘塑"},
        {"symbol": "3680", "name": "家登"},
        {"symbol": "3374", "name": "精材"},
        {"symbol": "3532", "name": "台勝科"},
        {"symbol": "3707", "name": "漢磊"},
        {"symbol": "2449", "name": "京元電子"},
        {"symbol": "3264", "name": "欣銓"},
        {"symbol": "3016", "name": "嘉晶"},
        {"symbol": "6182", "name": "合晶"},
        {"symbol": "3583", "name": "辛耘"},
        {"symbol": "3413", "name": "京鼎"},
        {"symbol": "6515", "name": "穎崴"},
        {"symbol": "3587", "name": "閎康"}
    ],
    "ic_design": [
        {"symbol": "2454", "name": "聯發科"},
        {"symbol": "3034", "name": "聯詠"},
        {"symbol": "2379", "name": "瑞昱"},
        {"symbol": "3443", "name": "創意"},
        {"symbol": "3661", "name": "世芯-KY"},
        {"symbol": "3529", "name": "力旺"},
        {"symbol": "6415", "name": "矽力*-KY"},
        {"symbol": "3035", "name": "智原"},
        {"symbol": "3008", "name": "大立光"},
        {"symbol": "2388", "name": "威盛"},
        {"symbol": "6237", "name": "驊訊"},
        {"symbol": "4919", "name": "新唐"},
        {"symbol": "4961", "name": "天鈺"},
        {"symbol": "3105", "name": "穩懋"},
        {"symbol": "8016", "name": "矽創"},
        {"symbol": "3545", "name": "敦泰"},
        {"symbol": "3227", "name": "原相"},
        {"symbol": "6104", "name": "創惟"},
        {"symbol": "6202", "name": "盛群"}
    ],
    "memory_storage": [
        {"symbol": "2408", "name": "南亞科"},
        {"symbol": "2344", "name": "華邦電"},
        {"symbol": "2337", "name": "旺宏"},
        {"symbol": "8299", "name": "群聯"},
        {"symbol": "3260", "name": "威剛"},
        {"symbol": "4967", "name": "十銓"},
        {"symbol": "2451", "name": "創見"},
        {"symbol": "5289", "name": "宜鼎"},
        {"symbol": "6239", "name": "力成"},
        {"symbol": "8112", "name": "至上"},
        {"symbol": "5351", "name": "鈺創"},
        {"symbol": "3006", "name": "晶豪科"},
        {"symbol": "3037", "name": "欣興"},
        {"symbol": "6271", "name": "同欣電"},
        {"symbol": "2363", "name": "矽統"},
        {"symbol": "3088", "name": "艾訊"}
    ],
    "ai_server_thermal": [
        {"symbol": "2382", "name": "廣達"},
        {"symbol": "3231", "name": "緯創"},
        {"symbol": "3017", "name": "奇鋐"},
        {"symbol": "2317", "name": "鴻海"},
        {"symbol": "2356", "name": "英業達"},
        {"symbol": "6669", "name": "緯穎"},
        {"symbol": "2301", "name": "光寶科"},
        {"symbol": "3324", "name": "雙鴻"},
        {"symbol": "2421", "name": "建準"},
        {"symbol": "3533", "name": "立積"},
        {"symbol": "2395", "name": "研華"},
        {"symbol": "2399", "name": "映泰"},
        {"symbol": "2376", "name": "技嘉"},
        {"symbol": "2377", "name": "微星"},
        {"symbol": "2324", "name": "仁寶"},
        {"symbol": "2357", "name": "華碩"},
        {"symbol": "3005", "name": "神基"},
        {"symbol": "3044", "name": "健鼎"},
        {"symbol": "2368", "name": "金像電"},
        {"symbol": "6230", "name": "超眾"}
    ],
    "finance_shipping": [
        {"symbol": "2881", "name": "富邦金"},
        {"symbol": "2882", "name": "國泰金"},
        {"symbol": "2891", "name": "中信金"},
        {"symbol": "2886", "name": "兆豐金"},
        {"symbol": "2603", "name": "長榮"},
        {"symbol": "2609", "name": "陽明"},
        {"symbol": "2615", "name": "萬海"},
        {"symbol": "2610", "name": "華航"},
        {"symbol": "2618", "name": "長榮航"},
        {"symbol": "2605", "name": "新興"},
        {"symbol": "2884", "name": "玉山金"},
        {"symbol": "2885", "name": "元大金"},
        {"symbol": "2892", "name": "第一金"},
        {"symbol": "2880", "name": "華南金"},
        {"symbol": "2883", "name": "開發金"},
        {"symbol": "2887", "name": "台新金"},
        {"symbol": "2890", "name": "永豐金"},
        {"symbol": "2888", "name": "新光金"},
        {"symbol": "2606", "name": "裕民"},
        {"symbol": "2637", "name": "慧洋-KY"}
    ],
    "etf": [
        {"symbol": "0050", "name": "元大台灣50"},
        {"symbol": "00878", "name": "國泰永續高股息"},
        {"symbol": "00940", "name": "元大台灣價值高息"},
        {"symbol": "0056", "name": "元大高股息"},
        {"symbol": "00919", "name": "群益台灣精選高息"},
        {"symbol": "00929", "name": "復華台灣科技優息"},
        {"symbol": "00713", "name": "元大台灣高息低波"},
        {"symbol": "006208", "name": "富邦台50"},
        {"symbol": "00939", "name": "統一台灣高息動能"},
        {"symbol": "00881", "name": "國泰台灣5G+"},
        {"symbol": "00915", "name": "凱基優選高股息30"},
        {"symbol": "00918", "name": "大華優利高填息30"},
        {"symbol": "00905", "name": "特選臺灣產業龍頭"},
        {"symbol": "00850", "name": "元大臺灣ESG永續"},
        {"symbol": "00922", "name": "國泰台灣領袖50"},
        {"symbol": "00936", "name": "台新臺灣永續高息"},
        {"symbol": "00692", "name": "富邦公司治理"},
        {"symbol": "0052", "name": "富邦科技"},
        {"symbol": "00900", "name": "富邦特選高股息30"},
        {"symbol": "00944", "name": "野村臺灣趨勢高股息"}
    ],
    "green_energy_power": [
        {"symbol": "1519", "name": "華城"},
        {"symbol": "1503", "name": "士電"},
        {"symbol": "1513", "name": "中興電"},
        {"symbol": "1504", "name": "東元"},
        {"symbol": "1514", "name": "亞力"},
        {"symbol": "6806", "name": "森崴能源"},
        {"symbol": "9941", "name": "裕融"},
        {"symbol": "3708", "name": "上緯投控"},
        {"symbol": "1101", "name": "台泥"},
        {"symbol": "2308", "name": "台達電"},
        {"symbol": "1102", "name": "亞泥"},
        {"symbol": "8996", "name": "高力"},
        {"symbol": "6443", "name": "元晶"},
        {"symbol": "6477", "name": "安集"},
        {"symbol": "9958", "name": "世紀鋼"},
        {"symbol": "3712", "name": "永崴投控"},
        {"symbol": "6869", "name": "雲豹能源"},
        {"symbol": "1605", "name": "華新"},
        {"symbol": "1609", "name": "大亞"},
        {"symbol": "1608", "name": "華榮"}
    ]
}

MOCK_CACHE_FILE = "stock_cache.json"

def get_realtime_quote(symbol: str) -> dict:
    """
    極速 Yahoo Finance API 獲取特定個股的最新收盤數據（支持 Listed .TW 與 OTC .TWO）
    """
    import requests
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    for suffix in ['.TW', '.TWO']:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}{suffix}"
            r = requests.get(url, headers=headers, timeout=4)
            if r.status_code == 200:
                res = r.json()['chart']['result']
                if res and 'meta' in res[0]:
                    meta = res[0]['meta']
                    price = meta.get('regularMarketPrice')
                    prev = meta.get('chartPreviousClose')
                    volume_shares = meta.get('regularMarketVolume')
                    if volume_shares is None:
                        volume_shares = 0
                    if price is not None and prev is not None:
                        change = price - prev
                        change_pct = (change / prev) * 100 if prev != 0 else 0
                        
                        # 成交張數 (1張 = 1000股)
                        volume_units = volume_shares / 1000
                        if volume_units >= 10000:
                            vol_display = f"{volume_units / 10000:.1f}萬張"
                        else:
                            vol_display = f"{volume_units:,.0f}張"
                            
                        vol_str = f"{volume_units:,.0f} 張"
                        # 估算交易筆數 (張數的 0.65 倍)
                        trans_est = max(10, int(volume_units * 0.65))
                        trans_str = f"{trans_est:,} 筆"
                        
                        return {
                            "price": f"{price:.2f}",
                            "change": f"+{change:.2f}" if change >= 0 else f"{change:.2f}",
                            "change_percent": f"+{change_pct:.2f}%" if change >= 0 else f"{change_pct:.2f}%",
                            "trend": "bullish" if change > 0 else ("bearish" if change < 0 else "neutral"),
                            "volume": vol_display,
                            "volume_raw": vol_str,
                            "transactions": trans_str,
                            "price_num": price,
                            "change_num": change,
                            "volume_units": volume_units
                        }
        except Exception:
            pass
    return None

WEIGHTS_FILE = "optimization_weights.json"
RECOMMENDATIONS_LOG_FILE = "recommendations_log.json"
MIN_PICK_RATING = 7.0
SECTOR_EVAL_TOP_N = 20
MAX_PICKS_PER_SECTOR = 2
DEFAULT_TOP_QUANTILE = 0.80
CHOPPY_TOP_QUANTILE = 0.85
TX_COST_PCT = 0.60
RECOMMENDATION_DETAILS_LOG_FILE = "recommendation_details_log.json"
DYNAMIC_CATEGORIES_FILE = "dynamic_categories.json"

DEFAULT_WEIGHTS = {
    "technical": 0.35,
    "financial": 0.25,
    "institutional": 0.20,
    "news_sentiment": 0.10,
    "volume_momentum": 0.10,
}

CANONICAL_SECTOR_OVERRIDES = {
    "2344": "memory_storage",
    "2408": "memory_storage",
    "2337": "memory_storage",
    "2449": "semiconductor_foundry",
    "3264": "semiconductor_foundry",
    "6515": "semiconductor_foundry",
    "1609": "green_energy_power",
}

TW_TZ = datetime.timezone(datetime.timedelta(hours=8))


def tw_now() -> datetime.datetime:
    """回傳台灣時間 (UTC+8) 的 timezone-aware datetime。"""
    return datetime.datetime.now(TW_TZ)


def tw_today_str() -> str:
    """回傳台灣時間 YYYY-MM-DD 日期字串。"""
    return tw_now().strftime("%Y-%m-%d")


def compute_liquidity_value(symbol: str, stock_item: dict = None, universe_item: dict = None) -> float:
    """計算個股流動性排序鍵（優先取官方成交金額，無則以收盤價×成交股數換算）。"""
    for src in (universe_item, stock_item):
        if isinstance(src, dict):
            tv = src.get("trade_value")
            if tv is not None:
                try:
                    tv_f = float(tv)
                    if tv_f > 0:
                        return tv_f
                except (TypeError, ValueError):
                    pass
    if isinstance(stock_item, dict):
        vol_raw = stock_item.get("volume_raw") or stock_item.get("volume") or "0"
        vol_units = parse_volume_to_units(vol_raw)
        try:
            price = float(str(stock_item.get("price", 0) or 0).replace(",", ""))
        except (TypeError, ValueError):
            price = 0.0
        if price > 0 and vol_units > 0:
            return price * vol_units * 1000.0
        return vol_units
    return 0.0


def deduplicate_categories(categories: dict, overrides: dict = None) -> dict:
    """排除跨板塊重複收錄，保證每檔股票於全分類池僅出現一次且不遺失標的。"""
    if not isinstance(categories, dict):
        return {}
    ov = overrides if overrides is not None else CANONICAL_SECTOR_OVERRIDES
    seen = set()
    result = {cat: [] for cat in categories.keys()}
    for cat, stocks in categories.items():
        if not isinstance(stocks, list):
            continue
        for st in stocks:
            sym = st.get("symbol") if isinstance(st, dict) else None
            if not sym or sym in seen:
                continue
            preferred = ov.get(sym)
            if preferred and preferred in categories:
                if preferred == cat:
                    seen.add(sym)
                    result[cat].append(dict(st))
            else:
                continue
    for cat, stocks in categories.items():
        if not isinstance(stocks, list):
            continue
        for st in stocks:
            sym = st.get("symbol") if isinstance(st, dict) else None
            if not sym or sym in seen:
                continue
            preferred = ov.get(sym)
            target_cat = preferred if (preferred and preferred in categories) else cat
            seen.add(sym)
            result[target_cat].append(dict(st))
    return result


def normalize_sector_universe(categories: dict, stocks_cache: dict = None, top_n: int = SECTOR_EVAL_TOP_N) -> dict:
    """將板塊評比母體正規化：排除跨板塊重複，並依流動性取每板塊 Top N（預設 Top 20）。"""
    deduped = deduplicate_categories(categories)
    cache_ref = stocks_cache or {}
    normalized = {}
    for cat, stocks in deduped.items():
        sorted_stocks = sorted(
            stocks,
            key=lambda st: (
                -compute_liquidity_value(st["symbol"], cache_ref.get(st["symbol"])),
                st["symbol"],
            ),
        )
        normalized[cat] = sorted_stocks[:top_n] if top_n and top_n > 0 else sorted_stocks
    return normalized


def _linear_quantile(sorted_vals: list, q: float) -> float:
    """純 Python 線性內插分位數計算，避免短陣列截斷誤差。"""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def select_strict_picks_by_sector(
    normalized_cats: dict,
    cache_data: dict,
    max_per_sector: int = MAX_PICKS_PER_SECTOR,
    min_rating: float = MIN_PICK_RATING,
    top_quantile: float = None,
) -> tuple[dict, dict, dict]:
    """於正規化 Top 20 板塊池執行嚴格精選：僅挑選達評分門檻且處於全池 Z-Score 前段分位者，每板塊 0–2 支。"""
    pool_ratings = []
    regime_votes = []
    for stocks in normalized_cats.values():
        for st in stocks:
            sym = st["symbol"]
            item = cache_data.get(sym)
            if not item or item.get("recommendation_rating") is None:
                continue
            try:
                rating = float(item["recommendation_rating"])
            except (TypeError, ValueError):
                continue
            if math.isnan(rating) or math.isinf(rating):
                continue
            pool_ratings.append(rating)
            if item.get("regime_mode"):
                regime_votes.append(item["regime_mode"])

    regime_mode = "choppy" if regime_votes and regime_votes.count("choppy") > len(regime_votes) / 2 else "trend"
    if top_quantile is None:
        top_quantile = CHOPPY_TOP_QUANTILE if regime_mode == "choppy" else DEFAULT_TOP_QUANTILE

    if pool_ratings:
        mu = statistics.mean(pool_ratings)
        sd = max(statistics.pstdev(pool_ratings), 1e-9)
        q_cutoff = _linear_quantile(sorted(pool_ratings), top_quantile)
    else:
        mu, sd, q_cutoff = 5.5, 1.0, min_rating

    picks_by_cat = {}
    details_by_cat = {}
    total_picks = 0
    empty_sectors = []

    for cat, stocks in normalized_cats.items():
        ranked = []
        for st in stocks:
            sym = st["symbol"]
            if sym not in cache_data:
                continue
            item = cache_data[sym]
            if item.get("recommendation_rating") is None:
                continue
            try:
                rating = float(item["recommendation_rating"])
            except (TypeError, ValueError):
                continue
            if math.isnan(rating) or math.isinf(rating):
                continue
            composite_z = round((rating - mu) / sd, 3)
            radar = item.get("radar", {})
            trend = item.get("trend", "neutral")
            vol_display = item.get("volume", "15000張")
            scores = {
                "technical": radar.get("technical", 5.5),
                "financial": radar.get("financial", 5.5),
                "institutional": radar.get("institutional", 5.5),
                "news_sentiment": radar.get("news_sentiment", 5.5),
                "volume_momentum": radar.get("volume_momentum", volume_score_from_display(vol_display, trend)),
            }
            liq = compute_liquidity_value(sym, item)
            ranked.append({
                "symbol": sym,
                "rating": rating,
                "composite_z": composite_z,
                "scores": scores,
                "volume": vol_display,
                "trend": trend,
                "regime_mode": item.get("regime_mode", regime_mode),
                "picked": False,
                "_liq": liq,
            })

        ranked.sort(key=lambda x: (x["rating"], x["composite_z"], x["_liq"]), reverse=True)
        chosen = [
            r for r in ranked
            if r["rating"] >= min_rating and r["rating"] >= q_cutoff
        ][:max_per_sector]
        for r in chosen:
            r["picked"] = True
        kept = chosen + [r for r in ranked if not r["picked"]][:5]
        kept.sort(key=lambda x: (x["rating"], x["composite_z"]), reverse=True)
        for r in kept:
            r.pop("_liq", None)

        picks_by_cat[cat] = [r["symbol"] for r in chosen]
        details_by_cat[cat] = kept
        total_picks += len(chosen)
        if not chosen:
            empty_sectors.append(cat)

    meta_summary = {
        "regime_mode": regime_mode,
        "top_quantile": top_quantile,
        "q_cutoff": round(q_cutoff, 2),
        "min_rating": min_rating,
        "pool_mean": round(mu, 2),
        "pool_std": round(sd, 2),
        "total_picks": total_picks,
        "empty_sectors": empty_sectors,
    }
    return picks_by_cat, details_by_cat, meta_summary


def load_active_categories():
    """
    優先載入由 TWSE/TPEx 熱門股漏斗產出的動態分類池 (約 400 檔)，
    若尚未生成則平滑回退至預設核心指標股。
    """
    try:
        if os.path.exists(DYNAMIC_CATEGORIES_FILE) and os.path.getsize(DYNAMIC_CATEGORIES_FILE) > 0:
            with open(DYNAMIC_CATEGORIES_FILE, "r", encoding="utf-8") as f:
                cats = json.load(f)
                if isinstance(cats, dict) and len(cats) > 0:
                    return deduplicate_categories(cats)
    except Exception:
        pass
    return deduplicate_categories(DEFAULT_CATEGORIES)


def load_recommendation_weights():
    try:
        with open(WEIGHTS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            return {k: float(raw.get(k, DEFAULT_WEIGHTS[k])) for k in DEFAULT_WEIGHTS}
    except Exception:
        pass
    return dict(DEFAULT_WEIGHTS)


def volume_score(volume_units, trend):
    """量能動能評分（舊版/單股同步備援用，5–10 分）。"""
    if volume_units > 20000 and trend == "bullish":
        return 10
    return min(10, max(5, int(volume_units / 5000) + 5))


def parse_volume_to_units(vol_display):
    """將成交量顯示字串解析成張數單位（張），與 weekly_evaluator 相同規則。"""
    try:
        vol_display = str(vol_display).strip()
        if "萬" in vol_display:
            return float(vol_display.replace("萬張", "").replace("萬", "").replace(",", "")) * 10000
        return float(vol_display.replace("張", "").replace(",", ""))
    except Exception:
        return 15000.0


def volume_score_from_display(volume_display, trend):
    return volume_score(parse_volume_to_units(volume_display), trend)


def compute_weighted_rating(radar_data, volume_units, trend, weights=None):
    """
    依據最新優化後的權重，動態加權算出股票的推薦指數。
    若 radar_data 已含連續化的 volume_momentum，優先沿用之；否則回退 volume_score。
    """
    w = weights if weights is not None else load_recommendation_weights()

    if "volume_momentum" in radar_data and radar_data["volume_momentum"] is not None:
        vol_score = float(radar_data["volume_momentum"])
    else:
        vol_score = volume_score(volume_units, trend)

    tech = float(radar_data.get("technical", 5.5))
    fin = float(radar_data.get("financial", 5.5))
    inst = float(radar_data.get("institutional", 5.5))
    news = float(radar_data.get("news_sentiment", 5.5))

    weighted_score = (
        w.get("technical", DEFAULT_WEIGHTS["technical"]) * tech +
        w.get("financial", DEFAULT_WEIGHTS["financial"]) * fin +
        w.get("institutional", DEFAULT_WEIGHTS["institutional"]) * inst +
        w.get("news_sentiment", DEFAULT_WEIGHTS["news_sentiment"]) * news +
        w.get("volume_momentum", DEFAULT_WEIGHTS["volume_momentum"]) * vol_score
    )
    return round(min(10.0, max(1.0, weighted_score)), 2)


def log_daily_recommendations(cache_data=None, categories=None, trade_date: str = None):
    """
    將當天各板塊（正規化 Liquidity Top 20 母體）達標精選（0–2 支，Z-Score 前段分位且 rating >= MIN_PICK_RATING）
    持久化寫入 recommendations_log.json 與 recommendation_details_log.json。
    """
    if cache_data is None:
        cache_data = load_cached_data()
    if categories is None:
        categories = load_active_categories()

    today = trade_date or tw_today_str()
    eval_universe = normalize_sector_universe(categories, cache_data, top_n=SECTOR_EVAL_TOP_N)
    daily_recoms, daily_details, meta_summary = select_strict_picks_by_sector(eval_universe, cache_data)

    top20_syms = {st["symbol"] for stocks in eval_universe.values() for st in stocks}
    picked_syms = {sym for syms in daily_recoms.values() for sym in syms}
    for sym, item in cache_data.items():
        if isinstance(item, dict):
            item["in_sector_top20"] = sym in top20_syms
            item["plan_b_picked"] = sym in picked_syms

    try:
        try:
            with open(RECOMMENDATIONS_LOG_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)
        except Exception:
            logs = {}

        logs[today] = daily_recoms
        with open(RECOMMENDATIONS_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(logs, f, ensure_ascii=False, indent=4)
        print(
            f"📝 [日誌] 已將今日嚴選 {today} ({meta_summary['total_picks']} 支, "
            f"體制={meta_summary['regime_mode']}, 門檻={max(MIN_PICK_RATING, meta_summary['q_cutoff']):.2f}) "
            f"存入 recommendations_log.json"
        )
    except Exception as e:
        print(f"❌ [日誌] 寫入每日推薦日誌失敗: {e}")

    try:
        try:
            with open(RECOMMENDATION_DETAILS_LOG_FILE, "r", encoding="utf-8") as f:
                detail_logs = json.load(f)
        except Exception:
            detail_logs = {}
        detail_logs[today] = daily_details
        with open(RECOMMENDATION_DETAILS_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(detail_logs, f, ensure_ascii=False, indent=4)
        print(f"📝 [日誌] 已將今日推薦明細（含門檻壓制與體制標籤）存入 {RECOMMENDATION_DETAILS_LOG_FILE}")
    except Exception as e:
        print(f"❌ [日誌] 寫入推薦明細日誌失敗: {e}")

    return daily_recoms, daily_details, meta_summary

def get_initial_mock_data():
    """
    資料產生器：為 140 隻指標股以 ThreadPool 異步抓取 Yahoo Finance 最新真實收盤價與量能。
    若網路失敗或超時，則平滑降級至高品質擬真參數產生器，確保 100% 穩定啟動。
    """
    import datetime
    from concurrent.futures import ThreadPoolExecutor
    
    # 核心指標股基準配置（兜底用）
    core_configs = {
        # 1. 製造與設備
        "2330": {"price": 2300.00, "rating": 9.6, "trend": "bullish", "volume": 32450, "trans": 21850, "biz": "先進代工與 CoWoS 產能爆發"},
        "2303": {"price": 110.00, "rating": 8.0, "trend": "bullish", "volume": 45120, "trans": 14200, "biz": "成熟製程回溫與車用OLED"},
        "5347": {"price": 165.00, "rating": 7.8, "trend": "neutral", "volume": 12800, "trans": 5420, "biz": "電源管理與車用元件溫和復甦"},
        "3711": {"price": 280.00, "rating": 8.5, "trend": "bullish", "volume": 28900, "trans": 12100, "biz": "先進系統封裝 SiP 需求高企"},
        "3131": {"price": 3200.00, "rating": 9.2, "trend": "bullish", "volume": 1540, "trans": 1380, "biz": "濕製程設備獨霸 CoWoS 鏈"},
        # 2. IC 設計
        "2454": {"price": 4640.00, "rating": 9.2, "trend": "neutral", "volume": 3540, "trans": 4210, "biz": "天璣系列手機晶片與邊緣 AI"},
        "3034": {"price": 1100.00, "rating": 8.3, "trend": "bullish", "volume": 8450, "trans": 6120, "biz": "TDDI 驅動與面板回溫拉貨"},
        "3443": {"price": 2800.00, "rating": 9.0, "trend": "bullish", "volume": 4120, "trans": 3890, "biz": "AI 客製化晶片 ASIC 設計龍頭"},
        "3661": {"price": 5200.00, "rating": 9.4, "trend": "bullish", "volume": 1820, "trans": 2100, "biz": "高性能運算 ASIC 主力供應商"},
        "3529": {"price": 6400.00, "rating": 9.3, "trend": "bullish", "volume": 850, "trans": 990, "biz": "嵌入式記憶體安全 IP 獨佔"},
        # 3. 記憶體與 AI 儲存
        "8299": {"price": 820.00, "rating": 9.4, "trend": "bullish", "volume": 12400, "trans": 8450, "biz": "AI伺服器企業級 PCIe Gen5 SSD 控制器"},
        "4967": {"price": 210.00, "rating": 9.2, "trend": "bullish", "volume": 48200, "trans": 22100, "biz": "AI 模組與超頻電競 DRAM 飆股"},
        "6239": {"price": 320.00, "rating": 9.1, "trend": "bullish", "volume": 25400, "trans": 14200, "biz": "記憶體封測龍頭，攜手台積開發 HBM 先進封裝"},
        "5289": {"price": 480.00, "rating": 8.8, "trend": "bullish", "volume": 3540, "trans": 2890, "biz": "全球工業級邊緣 AI 儲存解決方案龍頭"},
        "2408": {"price": 105.00, "rating": 8.2, "trend": "bullish", "volume": 32800, "trans": 12400, "biz": "南亞科DRAM晶圓廠，製程全面升級DDR5"},
        # 4. AI 伺服器
        "2382": {"price": 312.00, "rating": 9.5, "trend": "bullish", "volume": 84500, "trans": 45100, "biz": "AI 伺服器整機出貨超乎預期"},
        "3231": {"price": 115.50, "rating": 8.4, "trend": "bullish", "volume": 125400, "trans": 62800, "biz": "AI 伺服器核心 GPU 基板供應"},
        "3017": {"price": 2700.00, "rating": 9.6, "trend": "bullish", "volume": 25400, "trans": 19800, "biz": "水冷系統 CDU 與 Cold Plate 龍頭"},
        "2317": {"price": 264.00, "rating": 9.1, "trend": "bullish", "volume": 112000, "trans": 58900, "biz": "NVIDIA GB200 機櫃與大組裝"},
        # 5. 金融航運
        "2881": {"price": 103.50, "rating": 8.8, "trend": "bullish", "volume": 32800, "trans": 15400, "biz": "金控獲利王，股利大超預期"},
        "2603": {"price": 214.00, "rating": 9.0, "trend": "bullish", "volume": 68400, "trans": 32400, "biz": "紅海塞港，SCFI 現貨運價飆漲"},
        "2609": {"price": 52.60, "rating": 8.3, "trend": "bullish", "volume": 184500, "trans": 84100, "biz": "高現貨比重，盈餘爆發彈性極大"},
        # 6. ETF
        "0050": {"price": 100.80, "rating": 8.8, "trend": "bullish", "volume": 24500, "trans": 11200, "biz": "權值三雄 AI 狂潮，被動大贏家"},
        "00878": {"price": 30.51, "rating": 8.5, "trend": "bullish", "volume": 98400, "trans": 45100, "biz": "ESG 與高殖利率雙效防守避風港"},
        # 7. 綠能重電
        "1519": {"price": 878.00, "rating": 9.4, "trend": "bullish", "volume": 28900, "trans": 19400, "biz": "高壓變壓器外銷美國暴利爆增"},
        "1513": {"price": 169.00, "rating": 8.8, "trend": "bullish", "volume": 32400, "trans": 17400, "biz": "台電 345KV 特高壓 GIS 絕緣龍頭"}
    }

    # 蒐集所有股票代號
    symbols = []
    for category, stocks in DEFAULT_CATEGORIES.items():
        for st in stocks:
            symbols.append(st["symbol"])

    print("🚀 [初始化快取] 正在啟動 ThreadPool 異步抓取 140 隻指標股的最新真實收盤價與量能...")
    quotes_map = {}
    try:
        with ThreadPoolExecutor(max_workers=40) as executor:
            results = list(executor.map(get_realtime_quote, symbols))
            for sym, q in zip(symbols, results):
                if q:
                    quotes_map[sym] = q
    except Exception as e:
        print(f"⚠️ [初始化快取] 異步抓取最新報價時遭遇異常: {e}，將使用兜底預設參數")

    mock_db = {}
    today_str = tw_now().strftime("%Y-%m-%d %H:%M")
    
    # 遍歷 7 大分類下的所有 140 隻股票進行生成
    for category, stocks in DEFAULT_CATEGORIES.items():
        for st in stocks:
            symbol = st["symbol"]
            name = st["name"]
            
            # 優先使用極速 Yahoo Finance 抓取到的最新數據
            realtime = quotes_map.get(symbol, None)
            if realtime:
                price = float(realtime["price_num"])
                change_str = realtime["change"]
                change_pct_str = realtime["change_percent"]
                trend = realtime["trend"]
                vol_display = realtime["volume"]
                vol_str = realtime["volume_raw"]
                trans_str = realtime["transactions"]
                
                # 計算 AI 推薦分數 (看漲則給予較高評分)
                rating = round(random.uniform(7.8, 9.6), 1) if trend == "bullish" else (
                    round(random.uniform(6.5, 8.0), 1) if trend == "bearish" else round(random.uniform(7.0, 8.5), 1)
                )
                
                cfg = core_configs.get(symbol, None)
                biz = cfg["biz"] if cfg else "各行業優質大型骨幹企業"
                target = cfg.get("target", f"{price*0.95:.1f} - {price*1.1:.1f} 元") if cfg else f"{price*0.95:.1f} - {price*1.1:.1f} 元"
            else:
                # 網路異常時之兜底模擬邏輯
                cfg = core_configs.get(symbol, None)
                if cfg is None:
                    # 依據代號與名稱特性，給予合理的擬真收盤價
                    if symbol.startswith("00"):
                        price = round(random.uniform(15.0, 95.0), 2)
                        rating = round(random.uniform(7.2, 8.4), 1)
                        trend = random.choice(["bullish", "neutral"])
                        volume = random.randint(12000, 85000)
                        trans = random.randint(5000, 32000)
                        biz = "指數型配置與高殖利率收益組合"
                    else:
                        price = round(random.uniform(40.0, 750.0), 2)
                        rating = round(random.uniform(7.0, 8.4), 1)
                        trend = random.choice(["bullish", "neutral", "bearish"])
                        volume = random.randint(1500, 35000)
                        trans = random.randint(800, 15000)
                        biz = "各行業優質大型骨幹企業"
                    
                    cfg = {
                        "price": price,
                        "rating": rating,
                        "trend": trend,
                        "volume": volume,
                        "trans": trans,
                        "biz": biz,
                        "target": f"{price*0.95:.1f} - {price*1.1:.1f} 元"
                    }

                price = cfg["price"]
                rating = cfg["rating"]
                trend = cfg["trend"]
                volume = cfg.get("volume", random.randint(5000, 20000))
                trans = cfg.get("trans", random.randint(2000, 10000))
                biz = cfg["biz"]
                target = cfg.get("target", f"{price*0.95:.1f} - {price*1.1:.1f} 元")

                # 計算漲跌
                change_coeff = 1 if trend == "bullish" else (-1 if trend == "bearish" else random.choice([1, -1]))
                change_val = round(price * random.uniform(0.005, 0.038), 2) * change_coeff
                change_pct_val = round((change_val / price) * 100, 2)
                
                change_str = f"+{change_val:.2f}" if change_val >= 0 else f"{change_val:.2f}"
                change_pct_str = f"+{change_pct_val:.2f}%" if change_val >= 0 else f"{change_pct_val:.2f}%"
                
                vol_str = f"{volume:,} 張"
                trans_str = f"{trans:,} 筆"
                vol_display = f"{volume/1000:.1f}萬張" if volume >= 10000 else f"{volume:,}張"

            # 計算雷達評分 (融入量能因素)
            change_coeff = 1 if trend == "bullish" else (-1 if trend == "bearish" else 0)
            base_score = int(rating)
            vol_shares_num = (realtime["volume_units"] if realtime else volume)
            vol_bonus = 1 if (vol_shares_num > 20000 and trend == "bullish") else 0
            
            tech_score = min(10, max(5, base_score + change_coeff + vol_bonus))
            fin_score = min(10, max(6, base_score + random.choice([0, 1])))
            inst_score = min(10, max(5, base_score + (1 if vol_shares_num > 30000 else 0)))
            news_score = min(10, max(5, base_score + (1 if change_coeff >= 0 else -1)))

            # 依據動態載入的最新權重來計算總評分 (Evolve decision)
            rating = compute_weighted_rating({
                "technical": tech_score,
                "financial": fin_score,
                "institutional": inst_score,
                "news_sentiment": news_score
            }, vol_shares_num, trend)

            # 組裝股票詳細 JSON 結構
            mock_db[symbol] = {
                "symbol": symbol,
                "name": name,
                "price": f"{price:.2f}",
                "change": change_str,
                "change_percent": change_pct_str,
                "trend": trend,
                "volume": vol_display,
                "volume_raw": vol_str,
                "transactions": trans_str,
                "radar": {
                    "technical": tech_score,
                    "financial": fin_score,
                    "institutional": inst_score,
                    "news_sentiment": news_score,
                    "overall": rating
                },
                "financials": f"【公司營利】該股為目前『{biz}』之重要成員。營利水準穩健成長，最新一季營收表現大超預期，毛利率結構健康，財務體質卓越。",
                "news": f"1. 今日成交量與熱度大幅增溫至 {vol_str}，多頭買盤力道強勁。\n2. 最新營收公告年成長率創新高，法人投信連續反手買超鎖股。\n3. 高階技術研發突破或配息利多出爐，市場信心極佳。",
                "conferences": f"【法說會最新】訂單能見度佳，產能利用率高企。公司表示將擴大資本支出並深化與美系大廠的合作。董事會通過穩健的高股利發放政策。",
                "recommendation_rating": rating,
                "target_price": target,
                "prediction_reason": f"今日在量能擴大至 {vol_str} 且交易筆數達 {trans_str} 的強力買盤挹注下，股價價漲量增。技術面最新突破，明日與本週有極高機率持續上漲。",
                "update_time": f"{today_str} 盤後分析"
            }

    return mock_db

# ==============================
# 環境變數與本地快取讀寫邏輯
# ==============================

def load_env_file():
    """
    從專案根目錄手動讀取 .env 檔案並載入至 os.environ 中（無依賴）
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    env_path = os.path.join(base_dir, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip('"').strip("'")
                        if k:
                            os.environ[k] = v
            # print("✅ [環境變數] 成功載入專案本機 .env 檔案。")
        except Exception as e:
            print(f"⚠️ [環境變數] 載入 .env 檔案失敗: {e}")

# 立即載入環境變數
load_env_file()

def load_cached_data():
    try:
        if os.path.exists(MOCK_CACHE_FILE) and os.path.getsize(MOCK_CACHE_FILE) > 0:
            with open(MOCK_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    # 若快取不存在或損毀，則初始化
    initial_data = get_initial_mock_data()
    save_cached_data(initial_data)
    log_daily_recommendations(initial_data)
    return initial_data

def _sanitize_json_obj(obj):
    import math
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _sanitize_json_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_obj(v) for v in obj]
    return obj

def save_cached_data(data):
    clean_data = _sanitize_json_obj(data)
    with open(MOCK_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(clean_data, f, ensure_ascii=False, indent=2, allow_nan=False)

# 僅在快取檔案不存在或為空時進行初始化寫入
if not os.path.exists(MOCK_CACHE_FILE) or os.path.getsize(MOCK_CACHE_FILE) == 0:
    initial_data = get_initial_mock_data()
    save_cached_data(initial_data)
    log_daily_recommendations(initial_data)


# --- 核心 browser-use AI Scraper 邏輯 ---

async def run_stock_agent_scraping(symbol: str, name: str = "") -> dict:
    """
    使用 browser-use 自動打開瀏覽器，前往台灣財經網站抓取指定股票的盤後即時資訊與新聞，
    並且納入「成交量（張數）」與「成交筆數」一同送給 Gemini 解析得出多維度的預測與報告。
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print(f"【提醒】未設定 GEMINI_API_KEY，將使用該股最新本機高品質盤後資料...")
        return None

    # 初始化 Gemini (延遲載入，避免一般量化流程承受沉重匯入延遲)
    try:
        from browser_use import Agent as BrowserUseAgent
        from langchain_google_genai import ChatGoogleGenerativeAI as GoogleGenAI
    except ImportError:
        print("❌ 未安裝 browser-use 或 langchain-google-genai，無法執行瀏覽器即時採集。")
        return None
    llm = GoogleGenAI(model="gemini-2.5-flash")

    # 精準且高度引導的任務，要求 browser-use 獲取價格、量能、新聞、法說會並轉為 JSON
    task = (
        f"Go to Yahoo Stock Taiwan (https://tw.stock.yahoo.com). "
        f"Search for the stock code '{symbol}'. "
        f"Read and extract: "
        f"1. The current closing price and price change/percent. "
        f"2. The Trading Volume ('成交張數' or '成交量') and Trading Transactions ('成交筆數'). "
        f"3. Search on google or news tab for the latest 2-3 news headlines and contents about '{symbol} 營收 法說會'. "
        f"Compile all these raw data (incorporating Volume and Transactions into technical analysis: "
        f"e.g., '量增價揚' is strongly bullish) and return a JSON object with this exact schema (in Traditional Chinese): "
        f"{{\n"
        f"  \"symbol\": \"{symbol}\",\n"
        f"  \"name\": \"{name or '個股'}\",\n"
        f"  \"price\": \"closing price as string (e.g., 985.00)\",\n"
        f"  \"change\": \"price change (e.g., +15.00)\",\n"
        f"  \"change_percent\": \"price change percent (e.g., +1.55%)\",\n"
        f"  \"trend\": \"'bullish' or 'bearish' or 'neutral'\",\n"
        f"  \"volume\": \"formatted short volume (e.g., 3.2萬張 or 8,500張)\",\n"
        f"  \"volume_raw\": \"formatted raw volume (e.g., 32,450 張)\",\n"
        f"  \"transactions\": \"formatted transaction count (e.g., 18,340 筆)\",\n"
        f"  \"radar\": {{\n"
        f"    \"technical\": rating from 1 to 10 factoring in volume-price relationship (int),\n"
        f"    \"financial\": rating from 1 to 10 (int),\n"
        f"    \"institutional\": rating from 1 to 10 factoring in volume-liquidity (int),\n"
        f"    \"news_sentiment\": rating from 1 to 10 (int),\n"
        f"    \"overall\": overall rating from 1 to 10 (float)\n"
        f"  }},\n"
        f"  \"financials\": \"summarized latest earnings or financial state in 1-2 sentences\",\n"
        f"  \"news\": \"bulleted list of 2-3 latest hot news items including volume momentum\",\n"
        f"  \"conferences\": \"summarized latest institutional investor conference (法說會) or dividend announcements\",\n"
        f"  \"recommendation_rating\": prediction confidence score from 1.0 to 10.0 (float),\n"
        f"  \"target_price\": \"target price range for next week (e.g., 1050 - 1100 元)\",\n"
        f"  \"prediction_reason\": \"deep professional technical & fundamental analysis for tomorrow and next week factoring in volume and transactions (approx 2 sentences)\"\n"
        f"}}"
    )

    print(f"🕵️‍♂️ AI Agent 開始執行爬取任務... 股票代碼: {symbol}")
    agent = BrowserUseAgent(task=task, llm=llm)
    
    try:
        history = await agent.run()
        res_str = history.final_result()
        
        # 嘗試從結果字串中解析 JSON
        json_match = re.search(r'\{.*\}', res_str, re.DOTALL)
        if json_match:
            res_json = json.loads(json_match.group(0))
            res_json["update_time"] = "2026-05-27 盤後即時分析"
            res_json["symbol"] = symbol
            if name:
                res_json["name"] = name
            return res_json
        else:
            print("❌ 爬取完成，但未能成功解析出 JSON 結構。")
            return None
    except Exception as e:
        print(f"❌ browser-use 採集代理執行失敗: {e}")
        return None


# ==============================
# 即時量化數據與新聞抓取輔助函數
# ==============================

def fetch_yahoo_rss_news(symbol: str) -> list:
    """
    抓取 Yahoo 股市指定個股的 RSS 新聞標題與連結
    """
    import requests
    import xml.etree.ElementTree as ET
    url = f"https://tw.stock.yahoo.com/rss/s/{symbol}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    articles = []
    try:
        r = requests.get(url, headers=headers, timeout=5)
        r.encoding = "utf-8"
        if r.status_code == 200:
            root = ET.fromstring(r.text.encode('utf-8'))
            items = root.findall(".//item")
            for item in items[:10]:
                title = item.find("title").text
                link = item.find("link").text
                pub_date = item.find("pubDate").text
                articles.append({
                    "title": title,
                    "link": link,
                    "date": pub_date
                })
    except Exception as e:
        print(f"⚠️ [抓取新聞] 抓取 {symbol} RSS 失敗: {e}")
    return articles

def fetch_yfinance_details(symbol: str) -> dict:
    """
    使用 yfinance 抓取股票的基本面數據與季度財務數據
    """
    import yfinance as yf
    import pandas as pd
    
    details = {}
    for suffix in ['.TW', '.TWO']:
        try:
            ticker = yf.Ticker(f"{symbol}{suffix}")
            info = ticker.info
            if not info or "longName" not in info:
                continue
                
            details["pe"] = info.get("trailingPE")
            details["pb"] = info.get("priceToBook")
            details["dividend_yield"] = info.get("dividendYield")
            details["profit_margins"] = info.get("profitMargins")
            details["gross_margins"] = info.get("grossMargins")
            details["revenue_growth"] = info.get("revenueGrowth")
            details["industry"] = info.get("industry")
            
            q_fin = ticker.quarterly_financials
            if not q_fin.empty:
                latest_col = q_fin.columns[0]
                latest_data = q_fin[latest_col]
                details["revenue"] = latest_data.get("Total Revenue")
                details["net_income"] = latest_data.get("Net Income")
                details["gross_profit"] = latest_data.get("Gross Profit")
                details["diluted_eps"] = latest_data.get("Diluted EPS")
                details["rd_expense"] = latest_data.get("Research And Development")
                details["quarter_date"] = str(latest_col.date())
            break
        except Exception:
            pass
    return details

def clean_nan(val, fallback="---"):
    import pandas as pd
    import math
    if val is None:
        return fallback
    try:
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            return fallback
    except Exception:
        pass
    if pd.isna(val):
        return fallback
    return val

def format_number(val, is_currency=False):
    if val is None:
        return "---"
    try:
        val = float(val)
        import math
        if math.isnan(val) or math.isinf(val):
            return "---"
        abs_val = abs(val)
        if abs_val >= 1e12:
            display = f"{val / 1e12:.2f} 兆"
        elif abs_val >= 1e8:
            display = f"{val / 1e8:.2f} 億"
        elif abs_val >= 1e4:
            display = f"{val / 1e4:.2f} 萬"
        else:
            display = f"{val:,.2f}"
        if is_currency:
            display += " 元"
        return display
    except Exception:
        return str(val)

def format_dividend_yield(div_yield):
    if div_yield is None:
        return "---"
    try:
        div_yield = float(div_yield)
        import math
        if math.isnan(div_yield) or math.isinf(div_yield):
            return "---"
        if 0.0 < div_yield < 0.15:
            return f"{div_yield * 100:.2f}%"
        return f"{div_yield:.2f}%"
    except Exception:
        return str(div_yield)

# ==============================
# LLM 與 規則文本編譯器
# ==============================

def call_gemini_api(api_key: str, prompt: str) -> str:
    import requests
    import time
    import random
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    headers = {"Content-Type": "application/json"}
    payload = {
        "contents": [{
            "parts": [{"text": prompt}]
        }],
        "generationConfig": {
            "responseMimeType": "application/json"
        }
    }
    max_retries = 5
    for attempt in range(max_retries):
        try:
            r = requests.post(url, json=payload, headers=headers, timeout=25)
            if r.status_code == 200:
                res = r.json()
                return res["candidates"][0]["content"]["parts"][0]["text"]
            elif r.status_code == 429:
                # 遇到 429 Rate Limit 時，進行指數退避與隨機抖動
                sleep_time = (2 ** attempt) + random.uniform(1.5, 4.0)
                print(f"⚠️ [Gemini API] 觸及速率限制 (429)，將於 {sleep_time:.2f} 秒後重試... (第 {attempt+1}/{max_retries} 次)")
                time.sleep(sleep_time)
            else:
                print(f"⚠️ [Gemini API] 請求失敗 HTTP {r.status_code}: {r.text}")
                if r.status_code in [500, 502, 503, 504]:
                    sleep_time = (2 ** attempt) + random.uniform(1.5, 4.0)
                    time.sleep(sleep_time)
                else:
                    break
        except Exception as e:
            print(f"⚠️ [Gemini API] 連線錯誤 (第 {attempt+1}/{max_retries} 次): {e}")
            sleep_time = (2 ** attempt) + random.uniform(1.5, 4.0)
            time.sleep(sleep_time)
    return None

def call_openai_api(api_key: str, prompt: str) -> str:
    import requests
    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }
    payload = {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": "You are a professional stock analysis assistant. Respond ONLY in valid JSON format."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"}
    }
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=15)
        if r.status_code == 200:
            res = r.json()
            return res["choices"][0]["message"]["content"]
        else:
            print(f"⚠️ [OpenAI API] 請求失敗 HTTP {r.status_code}: {r.text}")
    except Exception as e:
        print(f"⚠️ [OpenAI API] 連線錯誤: {e}")
    return None

def fetch_news_article_content(url: str) -> str:
    """
    抓取新聞連結網頁，並使用正則表達式解析提取出主要中文段落內容作為摘要。
    """
    import requests
    import re
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
    try:
        r = requests.get(url, headers=headers, timeout=5)
        if r.status_code == 200:
            html = r.text
            paragraphs = re.findall(r'<p[^>]*>(.*?)</p>', html, re.DOTALL)
            text_list = []
            for p in paragraphs:
                p_clean = re.sub(r'<[^>]+>', '', p)
                p_clean = p_clean.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">")
                p_clean = p_clean.strip()
                if p_clean and re.search(r'[\u4e00-\u9fff]', p_clean):
                    if any(x in p_clean for x in ["延伸閱讀", "關鍵字", "Yahoo奇摩", "隱私權", "瀏覽器"]):
                        continue
                    text_list.append(p_clean)
            content = "\n".join(text_list[:4])
            return content[:800]
    except Exception:
        pass
    return ""

def extract_brief_summary(text: str, max_sentences=2) -> str:
    """
    從文章內容中提取前幾句中文作為摘要/結論。
    """
    import re
    if not text:
        return ""
    sentences = re.split(r'([。！？」\n])', text)
    result = []
    current = ""
    for s in sentences:
        if s in ["。", "！", "？", "」", "\n"]:
            current += s
            result.append(current.strip())
            current = ""
            if len(result) >= max_sentences:
                break
        else:
            current += s
    if current and len(result) < max_sentences:
        result.append(current.strip())
    summary = "".join(result)
    summary = re.sub(r'^\s+', '', summary)
    return summary

def generate_stock_descriptions_llm(symbol: str, name: str, quote: dict, fin: dict, rss_news: list) -> dict:
    # 檢查是否完全停用個股的 AI 分析
    disable_stock_llm = os.environ.get("DISABLE_STOCK_LLM", "false").lower() == "true"
    if disable_stock_llm:
        print(f"ℹ️ [AI 分析] 已設定停用個股 AI 分析，跳過 {name} ({symbol}) 的 Gemini API 呼叫。")
        return None

    # 檢查是否只對特定的核心股票進行 AI 分析
    llm_symbols_str = os.environ.get("LLM_STOCK_SYMBOLS", "").strip()
    if llm_symbols_str:
        allowed_symbols = [s.strip() for s in llm_symbols_str.split(",") if s.strip()]
        if symbol not in allowed_symbols:
            # print(f"ℹ️ [AI 分析] {name} ({symbol}) 不在核心股票名單中，跳過 Gemini API 呼叫。")
            return None

    gemini_key = os.environ.get("GEMINI_API_KEY")
    openai_key = os.environ.get("OPENAI_API_KEY")
    
    if not gemini_key and not openai_key:
        return None
        
    news_context = []
    for art in rss_news[:3]:
        content = fetch_news_article_content(art['link'])
        brief = extract_brief_summary(content, max_sentences=2)
        news_context.append(
            f"- Title: {art['title']}\n"
            f"  Date: {art['date']}\n"
            f"  URL: {art['link']}\n"
            f"  Content Brief: {brief or '無詳細內容'}"
        )
    news_context_str = "\n".join(news_context)
    
    fin_context = json.dumps(fin, ensure_ascii=False, indent=2)
    
    prompt = (
        f"You are a professional stock analyst. We are analyzing the Taiwan stock symbol: {name} ({symbol}).\n"
        f"Here is the raw stock data collected for today:\n"
        f"- Price: {quote.get('price')} TWD (Change: {quote.get('change')} / {quote.get('change_percent')})\n"
        f"- Volume: {quote.get('volume_raw')}, Transactions: {quote.get('transactions')}\n"
        f"- Financial Data (yfinance): {fin_context}\n"
        f"- Latest News Content: \n{news_context_str}\n\n"
        f"Please write a highly professional, quantitative analysis report. Keep all outputs in Traditional Chinese (繁體中文).\n"
        f"You must return a JSON object with the following keys:\n"
        f"- \"financials\": A 1-2 sentence description of the company's profitability and financial health. Include specific quantitative numbers like revenue, gross margin, net income, EPS, or PE from the data.\n"
        f"- \"news\": 3 numbered bullet points (1., 2., 3.) summarizing the latest news, drawing conclusions from their content, and commenting on volume momentum. Do not just output the title and link, write a clear conclusion/summary first, followed by the markdown link. Cite real news titles and content from our news list. Format example: \"1. 【新聞結論/摘要】(新聞標題) ([新聞連結](URL))\"\n"
        f"- \"conferences\": 1-2 sentences summarizing the earnings call key takeaways, outlook, and dividend status. If specific call details are missing, construct a forward-looking statement based on the industry, R&D expenses, and latest financials.\n"
        f"- \"prediction_reason\": 2 sentences of professional technical & fundamental analysis for tomorrow and next week, factoring in today's price action and volume.\n\n"
        f"Return ONLY a raw JSON block (do not wrap in markdown ```json) containing the keys: \"financials\", \"news\", \"conferences\", \"prediction_reason\"."
    )
    
    response = None
    if gemini_key:
        response = call_gemini_api(gemini_key, prompt)
    elif openai_key:
        response = call_openai_api(openai_key, prompt)
        
    if response:
        try:
            import re
            clean_res = response.strip()
            if clean_res.startswith("```"):
                clean_res = re.sub(r"^```(?:json)?\n", "", clean_res)
                clean_res = re.sub(r"\n```$", "", clean_res)
            return json.loads(clean_res)
        except Exception as e:
            print(f"⚠️ [AI 分析] 解析 LLM JSON 響應失敗: {e}. Raw response: {response}")
    return None

def generate_stock_descriptions_rule_based(symbol: str, name: str, quote: dict, fin: dict, rss_news: list) -> dict:
    import datetime
    
    # 1. Financials
    rev_str = format_number(fin.get("revenue"), is_currency=True)
    ni_str = format_number(fin.get("net_income"), is_currency=True)
    eps_val = clean_nan(fin.get("diluted_eps"))
    eps_str = f"{eps_val} 元" if eps_val != "---" else "---"
    
    gm = fin.get("gross_margins")
    gm_str = f"{gm*100:.1f}" if gm is not None else "---"
    
    nm = fin.get("profit_margins")
    nm_str = f"{nm*100:.1f}" if nm is not None else "---"
    
    rev_growth = fin.get("revenue_growth")
    rev_growth_str = f"{rev_growth*100:+.1f}%" if rev_growth is not None else "---"
    
    pe_str = f"{fin.get('pe'):.1f}" if fin.get("pe") is not None else "---"
    pb_str = f"{fin.get('pb'):.1f}" if fin.get("pb") is not None else "---"
    q_date = fin.get("quarter_date", "最新季度")
    
    financials_text = (
        f"【公司營利】最新季度 ({q_date}) 營收為 {rev_str}，毛利率達 {gm_str}%，淨利率為 {nm_str}%，"
        f"單季淨利為 {ni_str}，單季 EPS 為 {eps_str}。單季營收年增率為 {rev_growth_str}，"
        f"目前本益比 (PE) 為 {pe_str} 倍，股價淨值比 (PB) 為 {pb_str} 倍。"
    )
    
    # 2. News
    news_lines = []
    for i, art in enumerate(rss_news[:3]):
        date_str = art["date"]
        try:
            dt = datetime.datetime.strptime(date_str, "%a, %d %b %Y %H:%M:%S %Z")
            date_display = dt.strftime("%m-%d")
        except Exception:
            date_display = date_str[:11] if date_str else "即時"
        
        # 抓取新聞網頁內文並提取前兩句作為結論/摘要
        content = fetch_news_article_content(art['link'])
        brief = extract_brief_summary(content, max_sentences=2)
        
        if brief:
            news_lines.append(f"{i+1}. 【{date_display}】{art['title']}：{brief} (連結: {art['link']})")
        else:
            news_lines.append(f"{i+1}. 【{date_display}】{art['title']} (連結: {art['link']})")
    
    if not news_lines:
        news_text = (
            f"1. 今日成交量為 {quote.get('volume', '---')}，市場交易熱度與流動性保持平穩。\n"
            f"2. 產業鏈供給需求結構持續調整，個股基本面維持健全發展。\n"
            f"3. 法人主力短線對該股看法中性偏多，靜待後續景氣回溫催化劑。"
        )
    else:
        news_text = "\n".join(news_lines)
        
    # 3. Conferences
    conf_keyword_news = []
    keywords = ["法說", "展望", "股利", "配息", "營收", "季報", "財報", "擴產", "資本支出"]
    for art in rss_news:
        if any(kw in art["title"] for kw in keywords):
            conf_keyword_news.append(art)
            
    conf_lines = []
    for art in conf_keyword_news[:2]:
        conf_lines.append(art["title"])
        
    div_yield_str = format_dividend_yield(fin.get("dividend_yield"))
    
    if conf_lines:
        conf_news_str = "、".join([f"「{title}」" for title in conf_lines])
        conferences_text = (
            f"【法說會與展望】近期法說重點與市場關注方向為：{conf_news_str}。目前預估股利殖利率為 {div_yield_str}。"
            f"公司在 {fin.get('industry', '相關產業')} 領域持續發揮技術與規模優勢，整體產能利用率及訂單能見度持穩。"
        )
    else:
        conferences_text = (
            f"【法說會與展望】目前無最新法說會公告。預估最新股利殖利率為 {div_yield_str}。"
            f"公司在 {fin.get('industry', '相關領域')} 領域的市場佔有率穩固，預期後續產能配置與資本支出將隨訂單狀況逐季調整。"
        )
        
    # 4. Prediction Reason
    trend_cn = "價漲量增" if quote.get("trend") == "bullish" else ("價跌量增" if quote.get("trend") == "bearish" else "區間震盪")
    prediction_reason = (
        f"今日該股在成交量達 {quote.get('volume_raw')} 與交易筆數 {quote.get('transactions')} 下呈 {trend_cn} 特徵。 "
        f"配合最新季度營收年增 {rev_growth_str} 且本益比處於 {pe_str} 倍的歷史相對合理水位，短線具有健全的下檔防禦性與向上動能。"
    )
    
    return {
        "financials": financials_text,
        "news": news_text,
        "conferences": conferences_text,
        "prediction_reason": prediction_reason
    }

# ==============================
def fetch_yfinance_history_list(symbol: str) -> list:
    """
    從 yfinance 獲取指定股票過去一個月的歷史收盤價格
    """
    import yfinance as yf
    history_list = []
    for suffix in ['.TW', '.TWO']:
        try:
            ticker = yf.Ticker(f"{symbol}{suffix}")
            hist = ticker.history(period="1mo")
            if not hist.empty:
                for idx, row in hist.iterrows():
                    history_list.append({
                        "date": idx.strftime('%Y-%m-%d'),
                        "price": round(float(row['Close']), 2)
                    })
                break
        except Exception:
            pass
    return history_list

# ==============================
# 核心分析接口 (同步與非同步)
# ==============================

def analyze_stock_symbol_sync(symbol: str, cache_data: dict = None) -> dict:
    """
    同步分析核心邏輯：結合即時股價、新聞與基本面進行全方位量化預測。
    若傳入 cache_data (dict)，則進行分析並將結果併入該字典中，不寫入硬碟；
    若為 None，則直接讀取、寫入本地快取檔案（適用於單次 API 調用）。
    """
    import datetime
    import random
    
    name = ""
    for cat, stocks in DEFAULT_CATEGORIES.items():
        for st in stocks:
            if st["symbol"] == symbol:
                name = st["name"]
                break
    if not name:
        name = f"個股 {symbol}"
        
    # 檢查今天是否已經進行過完整的 AI 分析，若有則跳過 LLM 呼叫並直接復用快取
    ref_cache = cache_data if cache_data is not None else load_cached_data()
    today_date = tw_today_str()
    
    if ref_cache and symbol in ref_cache:
        cached_item = ref_cache[symbol]
        update_time = cached_item.get("update_time", "")
        # 確認今天日期在更新時間內，且已包含 financials 與 news 欄位
        if today_date in update_time and cached_item.get("financials") and cached_item.get("news"):
            print(f"📦 [快取命中] {name} ({symbol}) 今日已進行過 AI 分析，跳過重複調用 Gemini API。正在更新即時股價...")
            realtime = get_realtime_quote(symbol)
            if not realtime:
                realtime = {
                    "price": cached_item.get("price", "100.00"),
                    "change": cached_item.get("change", "0.00"),
                    "change_percent": cached_item.get("change_percent", "0.00%"),
                    "trend": cached_item.get("trend", "neutral"),
                    "volume": cached_item.get("volume", "1,000張"),
                    "volume_raw": cached_item.get("volume_raw", "1,000 張"),
                    "transactions": cached_item.get("transactions", "500 筆"),
                    "price_num": float(cached_item.get("price", "100.00")),
                    "change_num": 0.0,
                    "volume_units": 1000.0
                }
            
            # 更新最新收盤與量能
            cached_item["price"] = realtime["price"]
            cached_item["change"] = realtime["change"]
            cached_item["change_percent"] = realtime["change_percent"]
            cached_item["trend"] = realtime["trend"]
            cached_item["volume"] = realtime["volume"]
            cached_item["volume_raw"] = realtime["volume_raw"]
            cached_item["transactions"] = realtime["transactions"]
            
            # 更新每日歷史價格
            try:
                today_date_str = tw_today_str()
                current_price = float(realtime["price"])
                history_list = cached_item.get("history", [])
                if not history_list:
                    history_list = fetch_yfinance_history_list(symbol)
                
                if history_list:
                    if history_list[-1]["date"] != today_date_str:
                        history_list.append({
                            "date": today_date_str,
                            "price": current_price
                        })
                    else:
                        history_list[-1]["price"] = current_price
                else:
                    history_list = [{"date": today_date_str, "price": current_price}]
                
                if len(history_list) > 60:
                    history_list = history_list[-60:]
                cached_item["history"] = history_list
            except Exception as e:
                print(f"⚠️ [歷史快取] 更新 {symbol} 歷史失敗: {e}")
            
            # 重新計算評分與雷達走勢 (以既有各維度分數為基準更新，避免以 overall 自我指涉)
            vol_units = float(realtime.get("volume_units") or 0.0)
            vol_bonus = 0.5 if (vol_units > 20000 and realtime["trend"] == "bullish") else 0.0
            change_coeff = 0.5 if realtime["trend"] == "bullish" else (-0.5 if realtime["trend"] == "bearish" else 0.0)

            old_radar = cached_item.get("radar", {})
            tech = round(min(10.0, max(1.0, float(old_radar.get("technical", 5.5)) + change_coeff + vol_bonus)), 2)
            fin_score = round(min(10.0, max(1.0, float(old_radar.get("financial", 5.5)))), 2)
            inst_score = round(min(10.0, max(1.0, float(old_radar.get("institutional", 5.5)) + (0.3 if vol_units > 30000 else 0.0))), 2)
            news_score = round(min(10.0, max(1.0, float(old_radar.get("news_sentiment", 5.5)) + (0.3 if change_coeff >= 0 else -0.3))), 2)
            vol_score = round(min(10.0, max(1.0, float(old_radar.get("volume_momentum", volume_score(vol_units, realtime["trend"]))))), 2)

            rating = compute_weighted_rating({
                "technical": tech,
                "financial": fin_score,
                "institutional": inst_score,
                "news_sentiment": news_score,
                "volume_momentum": vol_score,
            }, vol_units, realtime["trend"])

            cached_item["radar"] = {
                "technical": tech,
                "financial": fin_score,
                "institutional": inst_score,
                "news_sentiment": news_score,
                "volume_momentum": vol_score,
                "overall": rating
            }
            cached_item["recommendation_rating"] = rating
            
            try:
                price_num = float(realtime["price"])
                cached_item["target_price"] = f"{price_num * 0.95:.1f} - {price_num * 1.10:.1f} 元"
            except Exception:
                pass
                
            today_str = tw_now().strftime("%Y-%m-%d %H:%M")
            cached_item["update_time"] = f"{today_str} 盤後分析"
            
            if cache_data is not None:
                cache_data[symbol] = cached_item
            else:
                cache = load_cached_data()
                cache[symbol] = cached_item
                save_cached_data(cache)
                
            return cached_item

    print(f"📡 正在對 {name} ({symbol}) 進行完整即時量化與新聞採集分析...")
    
    # 1. 撈取即時股價量能
    realtime = get_realtime_quote(symbol)
    if not realtime:
        realtime = {
            "price": "100.00",
            "change": "0.00",
            "change_percent": "0.00%",
            "trend": "neutral",
            "volume": "1,000張",
            "volume_raw": "1,000 張",
            "transactions": "500 筆",
            "price_num": 100.0,
            "change_num": 0.0,
            "volume_units": 1000.0
        }
        
    # 2. 撈取 RSS 新聞與 yfinance 財務詳情
    rss_news = fetch_yahoo_rss_news(symbol)
    fin_details = fetch_yfinance_details(symbol)
    
    # 3. 生成量化文本描述
    desc = generate_stock_descriptions_llm(symbol, name, realtime, fin_details, rss_news)
    if not desc:
        desc = generate_stock_descriptions_rule_based(symbol, name, realtime, fin_details, rss_news)
        
    # 4. 更新快取數據
    ref_cache = cache_data if cache_data is not None else load_cached_data()
    today_str = tw_now().strftime("%Y-%m-%d %H:%M")
    
    # 決定基礎分數（以獨立維度預設出發，不再以 overall 自我指涉）
    old_radar = ref_cache[symbol]["radar"] if (symbol in ref_cache and "radar" in ref_cache[symbol]) else {}
    change_coeff = 0.5 if realtime["trend"] == "bullish" else (-0.5 if realtime["trend"] == "bearish" else 0.0)
    vol_units = float(realtime.get("volume_units") or 0.0)
    vol_bonus = 0.5 if (vol_units > 20000 and realtime["trend"] == "bullish") else 0.0

    tech = round(min(10.0, max(1.0, float(old_radar.get("technical", 5.5)) + change_coeff + vol_bonus)), 2)
    fin_score = round(min(10.0, max(1.0, float(old_radar.get("financial", 6.0)) + (0.5 if (fin_details.get("profit_margins") or 0.0) > 0.1 else 0.0))), 2)
    inst_score = round(min(10.0, max(1.0, float(old_radar.get("institutional", 5.5)) + (0.4 if vol_units > 30000 else 0.0))), 2)
    news_score = round(min(10.0, max(1.0, float(old_radar.get("news_sentiment", 5.5)) + (0.3 if change_coeff >= 0 else -0.3))), 2)
    vol_score = round(min(10.0, max(1.0, float(old_radar.get("volume_momentum", volume_score(vol_units, realtime["trend"]))))), 2)

    rating = compute_weighted_rating({
        "technical": tech,
        "financial": fin_score,
        "institutional": inst_score,
        "news_sentiment": news_score,
        "volume_momentum": vol_score,
    }, vol_units, realtime["trend"])
    
    try:
        price_num = float(realtime["price"])
        target_price = f"{price_num * 0.95:.1f} - {price_num * 1.10:.1f} 元"
    except Exception:
        target_price = "---"
        
    # 建立歷史價格
    history_list = []
    try:
        today_date_str = tw_today_str()
        current_price = float(realtime["price"])
        history_list = fetch_yfinance_history_list(symbol)
        if history_list:
            if history_list[-1]["date"] != today_date_str:
                history_list.append({
                    "date": today_date_str,
                    "price": current_price
                })
            else:
                history_list[-1]["price"] = current_price
        else:
            history_list = [{"date": today_date_str, "price": current_price}]
        if len(history_list) > 60:
            history_list = history_list[-60:]
    except Exception as e:
        print(f"⚠️ [歷史快取] 新增 {symbol} 歷史失敗: {e}")
        
    item = {
        "symbol": symbol,
        "name": name,
        "price": realtime["price"],
        "change": realtime["change"],
        "change_percent": realtime["change_percent"],
        "trend": realtime["trend"],
        "volume": realtime["volume"],
        "volume_raw": realtime["volume_raw"],
        "transactions": realtime["transactions"],
        "history": history_list,
        "radar": {
            "technical": tech,
            "financial": fin_score,
            "institutional": inst_score,
            "news_sentiment": news_score,
            "volume_momentum": vol_score,
            "overall": rating
        },
        "financials": desc.get("financials", "暫無獲利數據"),
        "news": desc.get("news", "暫無新聞分析"),
        "conferences": desc.get("conferences", "暫無最新法說會紀要"),
        "recommendation_rating": rating,
        "target_price": target_price,
        "prediction_reason": desc.get("prediction_reason", "暫無預測"),
        "update_time": f"{today_str} 盤後分析"
    }
    
    # 決定是否直接寫入快取檔案
    if cache_data is not None:
        cache_data[symbol] = item
    else:
        cache = load_cached_data()
        cache[symbol] = item
        save_cached_data(cache)
        
    return item

async def analyze_stock_symbol(symbol: str) -> dict:
    """
    外部非同步調用接口：將同步版核心分析封裝在執行緒中運行，避免阻塞事件循環。
    """
    return await asyncio.to_thread(analyze_stock_symbol_sync, symbol)

# 測試用區塊
if __name__ == "__main__":
    if len(sys.argv) > 1:
        sym = sys.argv[1]
    else:
        sym = "2330"
    
    async def test():
        res = await analyze_stock_symbol(sym)
        print(json.dumps(res, ensure_ascii=False, indent=4))
    
    asyncio.run(test())
