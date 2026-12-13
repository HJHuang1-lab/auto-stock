"""
market_funnel.py
================
免金鑰 TWSE (證交所) + TPEx (櫃買中心) 全市場熱門股三層漏斗引擎：
- L1 全市場廣度掃描 (0 Token, 免費官方 OpenAPI, <6 秒掃描上市櫃 ~2,200 檔)
- L2 熱門股池篩選與冷熱快取量化評估 (預設鎖定成交量 + 成交值雙指標 Top 400 熱門股)
- L3 各板塊 Top 5 批次新聞採集與 Gemini Batch Prompt 精析 (每日僅需 ~8 次 API 呼叫)
"""

import datetime
import json
import math
import os
import re
import statistics
from concurrent.futures import ThreadPoolExecutor

import requests
import urllib3

from stock_agent import (
    CANONICAL_SECTOR_OVERRIDES,
    CHOPPY_TOP_QUANTILE,
    DEFAULT_TOP_QUANTILE,
    SECTOR_EVAL_TOP_N,
    compute_liquidity_value,
    deduplicate_categories,
    load_recommendation_weights,
    normalize_sector_universe,
    select_strict_picks_by_sector,
    tw_now,
)

urllib3.disable_warnings()

LAST_REGIME_INFO = {}
LAST_UNIVERSE_TRADE_DATE = None
LAST_PIPELINE_OK = True


def _parse_tw_api_date(raw_val) -> str | None:
    """將證交所/櫃買民國日期 (1151211) 或西元日期 (20261211 / 2026-12-11) 轉成 YYYY-MM-DD。"""
    if raw_val is None:
        return None
    s = str(raw_val).strip().replace("/", "-")
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    digits = re.sub(r"\D", "", s)
    if len(digits) == 7:
        year = int(digits[:3]) + 1911
        return f"{year:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None

DYNAMIC_CATEGORIES_FILE = "dynamic_categories.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

SECTOR_LABELS = {
    "semiconductor_foundry": "半導體製造與設備",
    "ic_design": "IC 設計與晶片",
    "memory_storage": "記憶體與 AI 儲存 / HBM",
    "ai_server_thermal": "AI 伺服器與散熱",
    "cpo_networking": "光通訊 CPO 與網通光電",
    "finance_shipping": "金融與航運巨頭",
    "etf": "人氣高息與市值 ETF",
    "green_energy_power": "綠能重電與傳產熱門",
}

# 細分半導體子領域關鍵字（區分 IC 設計 / 記憶體儲存 / 晶圓封測設備）
IC_DESIGN_KEYWORDS = (
    "聯發科", "聯詠", "瑞昱", "創意", "世芯", "力旺", "矽力", "智原", "威盛", "驊訊",
    "新唐", "天鈺", "矽創", "敦泰", "原相", "創惟", "盛群", "信驊", "祥碩", "譜瑞",
    "愛普", "神盾", "義隆", "致新", "茂達", "钰太", "鈺太", "晶心科", "M31", "巨有",
    "凌陽", "偉詮電", "通嘉", "松翰", "笙科", "九齊", "杰力", "富鼎", "大中", "尼克森",
    "威鋒", "安國", "芯鼎", "揚智", "太欣", "沛亨", "矽統", "聯傑", "亞信", "達發"
)

MEMORY_STORAGE_KEYWORDS = (
    "南亞科", "華邦電", "旺宏", "群聯", "威剛", "十銓", "創見", "宜鼎", "力成", "至上",
    "鈺創", "晶豪科", "欣興", "南電", "景碩", "同欣電", "宇瞻", "品安", "商丞", "點序",
    "廣穎", "華東", "福懋科", "南茂"
)

CPO_OPTICAL_KEYWORDS = (
    "智邦", "上詮", "波若威", "華星光", "光聖", "聯亞", "聯鈞", "眾達", "前鼎", "光環",
    "統新", "東典", "創威", "正基", "中磊", "啟碁", "神準", "明泰", "正文", "合勤控",
    "昇達科", "台揚", "建漢", "仲琦", "耀登", "全新", "穩懋", "宏捷科", "環宇", "IET",
    "大立光", "玉晶光", "亞光", "佳能", "今國光", "先進光", "中光電", "友達", "群創", "彩晶"
)


def _safe_float(val, default=None):
    import math
    if val is None:
        return default
    if isinstance(val, (int, float)):
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    s = str(val).strip().replace(",", "").replace("+", "").replace("%", "")
    if not s or s in ("---", "--", "-", "N/A", "nan", "NaN", "None", "inf", "-inf"):
        return default
    try:
        f = float(s)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return default


def _safe_int(val, default=0):
    f = _safe_float(val, None)
    return int(round(f)) if f is not None else default


def _is_valid_tw_symbol(code: str) -> bool:
    """
    僅保留標準 4 碼上市櫃普通股 (1101~9999) 與原型/槓反/主動型 ETF (00xxxx)，
    自動排除 6 碼認購售權證 (03~08xxxx, 7xxxxx)、可轉債與 TDR。
    """
    if not code:
        return False
    code = code.strip()
    return bool(re.match(r"^([1-9]\d{3}|00\d{2,4}[A-Z]?)$", code))


def fetch_twse_tpex_snapshot() -> dict:
    """
    並行擷取證交所 (TWSE) 與櫃買中心 (TPEx) 8 張官方免費公開總表。
    回傳 dict: symbol -> 統一結構化行情、三大法人籌碼、估值與產業代碼。
    """
    urls = {
        "twse_day": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
        "twse_pe": "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL",
        "twse_info": "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
        "twse_inst": "https://www.twse.com.tw/rwd/zh/fund/T86?selectType=ALLBUT0999&response=json",
        "tpex_day": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
        "tpex_pe": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis",
        "tpex_info": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
        "tpex_inst": "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&id=&response=json",
    }

    def _get_json(item):
        key, url = item
        try:
            r = requests.get(url, headers=HEADERS, timeout=10, verify=False)
            if r.status_code == 200:
                return key, r.json()
        except Exception as e:
            print(f"⚠️ [L1 漏斗] 讀取 {key} 異常: {e}")
        return key, None

    print("🚀 [L1 全市場掃描] 正在並行擷取證交所 TWSE 與櫃買 TPEx 官方免費公開總表...")
    raw_map = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        for k, data in executor.map(_get_json, urls.items()):
            raw_map[k] = data

    universe = {}
    global LAST_UNIVERSE_TRADE_DATE

    twse_day_rows = raw_map.get("twse_day") or []
    tpex_day_rows = raw_map.get("tpex_day") or []
    twse_trade_date = next((_parse_tw_api_date(r.get("Date")) for r in twse_day_rows if r.get("Date")), None)
    tpex_trade_date = next((_parse_tw_api_date(r.get("Date")) for r in tpex_day_rows if r.get("Date")), None)
    market_trade_date = twse_trade_date or tpex_trade_date or tw_now().strftime("%Y-%m-%d")
    LAST_UNIVERSE_TRADE_DATE = market_trade_date

    # 1. 解析上市每日收盤行情 (TWSE STOCK_DAY_ALL)
    for row in twse_day_rows:
        code = str(row.get("Code", "")).strip()
        if not _is_valid_tw_symbol(code):
            continue
        close_p = _safe_float(row.get("ClosingPrice"))
        if close_p is None or close_p <= 0:
            continue
        vol_shares = _safe_int(row.get("TradeVolume"), 0)
        trade_val = _safe_float(row.get("TradeValue"), 0.0) or 0.0
        trans = _safe_int(row.get("Transaction"), 0)
        raw_chg_str = str(row.get("Change", "0")).strip()
        chg = _safe_float(raw_chg_str, 0.0) or 0.0
        if "-" in raw_chg_str and chg > 0:
            chg = -chg
        prev_p = close_p - chg
        chg_pct = (chg / prev_p * 100.0) if prev_p > 0 else 0.0

        universe[code] = {
            "symbol": code,
            "name": str(row.get("Name", code)).strip(),
            "market": "TWSE",
            "trade_date": twse_trade_date or market_trade_date,
            "price_num": close_p,
            "change_num": round(chg, 2),
            "change_pct_num": round(chg_pct, 2),
            "open_num": _safe_float(row.get("OpeningPrice"), close_p),
            "high_num": _safe_float(row.get("HighestPrice"), close_p),
            "low_num": _safe_float(row.get("LowestPrice"), close_p),
            "volume_shares": vol_shares,
            "volume_units": round(vol_shares / 1000.0, 1),
            "trade_value": trade_val,
            "transactions_num": trans,
            "industry_code": "",
            "pe": None,
            "pb": None,
            "dividend_yield": None,
            "foreign_net_lots": 0,
            "trust_net_lots": 0,
            "dealer_net_lots": 0,
            "inst_total_lots": 0,
            "inst_stale": False,
        }

    # 2. 解析上櫃每日收盤行情 (TPEx Daily Close)
    for row in tpex_day_rows:
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        if not _is_valid_tw_symbol(code) or code in universe:
            continue
        close_p = _safe_float(row.get("Close"))
        if close_p is None or close_p <= 0:
            continue
        vol_shares = _safe_int(row.get("TradingShares"), 0)
        trade_val = _safe_float(row.get("TransactionAmount"), 0.0) or 0.0
        trans = _safe_int(row.get("TransactionNumber"), 0)
        raw_chg_str = str(row.get("Change", "0")).strip()
        chg = _safe_float(raw_chg_str, 0.0) or 0.0
        if "-" in raw_chg_str and chg > 0:
            chg = -chg
        prev_p = close_p - chg
        chg_pct = (chg / prev_p * 100.0) if prev_p > 0 else 0.0

        universe[code] = {
            "symbol": code,
            "name": str(row.get("CompanyName", code)).strip(),
            "market": "TPEx",
            "trade_date": tpex_trade_date or market_trade_date,
            "price_num": close_p,
            "change_num": round(chg, 2),
            "change_pct_num": round(chg_pct, 2),
            "open_num": _safe_float(row.get("Open"), close_p),
            "high_num": _safe_float(row.get("High"), close_p),
            "low_num": _safe_float(row.get("Low"), close_p),
            "volume_shares": vol_shares,
            "volume_units": round(vol_shares / 1000.0, 1),
            "trade_value": trade_val,
            "transactions_num": trans,
            "industry_code": "",
            "pe": None,
            "pb": None,
            "dividend_yield": None,
            "foreign_net_lots": 0,
            "trust_net_lots": 0,
            "dealer_net_lots": 0,
            "inst_total_lots": 0,
            "inst_stale": False,
        }

    # 3. 合併產業代碼 (TWSE & TPEx)
    for row in (raw_map.get("twse_info") or []):
        code = str(row.get("公司代號", "")).strip()
        if code in universe:
            universe[code]["industry_code"] = str(row.get("產業別", "")).strip().zfill(2)

    for row in (raw_map.get("tpex_info") or []):
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        if code in universe:
            universe[code]["industry_code"] = str(row.get("SecuritiesIndustryCode", "")).strip().zfill(2)

    # 4. 合併估值指標 PE / PB / 殖利率
    for row in (raw_map.get("twse_pe") or []):
        code = str(row.get("Code", "")).strip()
        if code in universe:
            universe[code]["pe"] = _safe_float(row.get("PEratio"))
            universe[code]["dividend_yield"] = _safe_float(row.get("DividendYield"))
            universe[code]["pb"] = _safe_float(row.get("PBratio"))

    for row in (raw_map.get("tpex_pe") or []):
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        if code in universe:
            universe[code]["pe"] = _safe_float(row.get("PriceEarningRatio"))
            universe[code]["dividend_yield"] = _safe_float(row.get("YieldRatio"))
            universe[code]["pb"] = _safe_float(row.get("PriceBookRatio"))

    # 5. 合併上市三大法人買賣超 (TWSE T86；需與盤後收盤日一致，否則標記 stale 並清零)
    twse_inst = raw_map.get("twse_inst")
    if isinstance(twse_inst, dict) and twse_inst.get("data"):
        twse_inst_date = _parse_tw_api_date(twse_inst.get("date"))
        if twse_inst_date and twse_trade_date and twse_inst_date != twse_trade_date:
            print(f"⚠️ [L1 法人日期不符] TWSE T86 日期 {twse_inst_date} != 收盤日 {twse_trade_date}，忽略過期上市法人籌碼！")
            for item in universe.values():
                if item.get("market") == "TWSE":
                    item["inst_stale"] = True
        else:
            for row in twse_inst["data"]:
                if not row or len(row) < 12:
                    continue
                code = str(row[0]).strip()
                if code in universe:
                    foreign_sh = _safe_int(row[4], 0) + _safe_int(row[7], 0)
                    trust_sh = _safe_int(row[10], 0)
                    dealer_sh = _safe_int(row[11], 0)
                    total_sh = _safe_int(row[-1], foreign_sh + trust_sh + dealer_sh)
                    universe[code]["foreign_net_lots"] = int(round(foreign_sh / 1000.0))
                    universe[code]["trust_net_lots"] = int(round(trust_sh / 1000.0))
                    universe[code]["dealer_net_lots"] = int(round(dealer_sh / 1000.0))
                    universe[code]["inst_total_lots"] = int(round(total_sh / 1000.0))

    # 6. 合併上櫃三大法人買賣超 (TPEx dailyTrade；同樣驗證交易日對齊)
    tpex_inst = raw_map.get("tpex_inst")
    if isinstance(tpex_inst, dict) and tpex_inst.get("tables"):
        tpex_inst_date = _parse_tw_api_date(tpex_inst.get("date"))
        if tpex_inst_date and tpex_trade_date and tpex_inst_date != tpex_trade_date:
            print(f"⚠️ [L1 法人日期不符] TPEx dailyTrade 日期 {tpex_inst_date} != 收盤日 {tpex_trade_date}，忽略過期上櫃法人籌碼！")
            for item in universe.values():
                if item.get("market") == "TPEx":
                    item["inst_stale"] = True
        else:
            t0 = tpex_inst["tables"][0]
            for row in (t0.get("data") or []):
                if not row or len(row) < 15:
                    continue
                code = str(row[0]).strip()
                if code in universe:
                    foreign_sh = _safe_int(row[4], 0)
                    trust_sh = _safe_int(row[13], 0)
                    total_sh = _safe_int(row[-1], 0)
                    dealer_sh = total_sh - foreign_sh - trust_sh
                    universe[code]["foreign_net_lots"] = int(round(foreign_sh / 1000.0))
                    universe[code]["trust_net_lots"] = int(round(trust_sh / 1000.0))
                    universe[code]["dealer_net_lots"] = int(round(dealer_sh / 1000.0))
                    universe[code]["inst_total_lots"] = int(round(total_sh / 1000.0))

    print(f"✅ [L1 全市場掃描] 成功建構 {len(universe)} 檔上市櫃普通股與 ETF 完整盤後快照（交易日 {market_trade_date}）！")
    return universe


def classify_stock_sector(symbol: str, name: str, industry_code: str, seed_sector_map: dict) -> str:
    """
    將任意台股智能歸類至 8 大核心觀察板塊。
    若為種子核心股，優先保留既定分類（確保歷史連續性）。
    """
    if symbol in seed_sector_map:
        return seed_sector_map[symbol]

    if symbol.startswith("00"):
        return "etf"

    # 關鍵字優先精準分流
    if any(kw in name for kw in IC_DESIGN_KEYWORDS):
        return "ic_design"
    if any(kw in name for kw in MEMORY_STORAGE_KEYWORDS):
        return "memory_storage"
    if any(kw in name for kw in CPO_OPTICAL_KEYWORDS):
        return "cpo_networking"

    # 依據證交所/櫃買官方產業別代碼分流
    if industry_code == "24":  # 半導體業
        return "semiconductor_foundry"
    if industry_code in ("26", "27"):  # 光電業、通信網路業
        return "cpo_networking"
    if industry_code in ("25", "28", "29", "30", "31", "36"):  # 電腦週邊、零組件、資服、其他電子、雲端
        return "ai_server_thermal"
    if industry_code in ("15", "17"):  # 航運業、金融保險業
        return "finance_shipping"

    # 電機機械(05)、電器電纜(06)、綠能環保(35)、油電(23) 及其他高成交量傳產/生技龍頭
    return "green_energy_power"


def select_top_hot_pool(universe: dict, default_categories: dict, target_size: int = 400) -> tuple[dict, list]:
    """
    從全市場 ~2,200 檔標的中，無成本篩選出「成交量/成交值前 400 大熱門股池」：
    1. 保留原有核心種子指標股，並嚴格排除跨板塊重複收錄（每檔僅歸屬單一主板塊）
    2. 納入全市場「成交金額 Top 80」高價權值與千金股
    3. 依「當日成交張數」補滿至 target_size (預設 400 檔)
    4. 各板塊內部依流動性（成交金額優先）降序排列，確保前 20 名即為流動性 Top 20 母體
    回傳: (dynamic_categories_dict, selected_symbols_list)
    """
    seed_sector_map = {}
    dynamic_cats = {k: [] for k in SECTOR_LABELS.keys()}
    selected_symbols = set()

    clean_defaults = deduplicate_categories(default_categories, CANONICAL_SECTOR_OVERRIDES)
    for cat, stocks in clean_defaults.items():
        if cat not in dynamic_cats:
            dynamic_cats[cat] = []
        for st in stocks:
            sym = st["symbol"]
            if sym in selected_symbols:
                continue
            target_cat = CANONICAL_SECTOR_OVERRIDES.get(sym, cat)
            if target_cat not in dynamic_cats:
                target_cat = cat
            nm = universe.get(sym, {}).get("name") or st["name"]
            seed_sector_map[sym] = target_cat
            dynamic_cats[target_cat].append({"symbol": sym, "name": nm})
            selected_symbols.add(sym)

    MAX_ETF_COUNT = 45
    by_value = sorted(universe.values(), key=lambda x: x.get("trade_value", 0.0), reverse=True)
    for item in by_value[:80]:
        if len(selected_symbols) >= target_size:
            break
        sym = item["symbol"]
        if sym not in selected_symbols:
            cat = classify_stock_sector(sym, item["name"], item["industry_code"], seed_sector_map)
            if cat == "etf" and len(dynamic_cats["etf"]) >= MAX_ETF_COUNT:
                continue
            dynamic_cats[cat].append({"symbol": sym, "name": item["name"]})
            selected_symbols.add(sym)

    by_volume = sorted(universe.values(), key=lambda x: x.get("volume_units", 0.0), reverse=True)
    for item in by_volume:
        if len(selected_symbols) >= target_size:
            break
        sym = item["symbol"]
        if sym not in selected_symbols:
            cat = classify_stock_sector(sym, item["name"], item["industry_code"], seed_sector_map)
            if cat == "etf" and len(dynamic_cats["etf"]) >= MAX_ETF_COUNT:
                continue
            dynamic_cats[cat].append({"symbol": sym, "name": item["name"]})
            selected_symbols.add(sym)

    for cat in dynamic_cats:
        dynamic_cats[cat].sort(
            key=lambda s: (
                -compute_liquidity_value(s["symbol"], universe_item=universe.get(s["symbol"])),
                -(universe.get(s["symbol"], {}).get("volume_units", 0.0)),
                s["symbol"],
            )
        )

    print(
        f"🎯 [L2 熱門股池鎖定] 已組建 {len(selected_symbols)} 檔不重複高流動性熱門股池 "
        f"({', '.join(f'{SECTOR_LABELS[k]}:{len(v)}' for k, v in dynamic_cats.items())})"
    )
    return dynamic_cats, list(selected_symbols)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _winsorized_zscores(values: list, clip_z: float = 3.0) -> list:
    """跨截面 Winsorized Z-Score；遺失值 (None) 給予中性 0.0。"""
    valid = [float(v) for v in values if v is not None]
    if len(valid) < 2:
        return [0.0 for _ in values]
    mu = statistics.mean(valid)
    sd = statistics.pstdev(valid)
    if sd < 1e-9:
        return [0.0 for _ in values]
    return [
        _clamp((float(v) - mu) / sd, -clip_z, clip_z) if v is not None else 0.0
        for v in values
    ]


def _percentile_ranks(values: list, missing_fill: float = 0.5) -> list:
    """跨截面百分位數 [0.0, 1.0]（同值採平均秩），遺失值填入中性分位。"""
    indexed = [(float(v), i) for i, v in enumerate(values) if v is not None]
    res = [missing_fill] * len(values)
    n = len(indexed)
    if n < 2:
        return res
    indexed.sort(key=lambda x: x[0])
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][0] == indexed[i][0]:
            j += 1
        avg_rank = (i + j) / 2.0
        pct = avg_rank / (n - 1)
        for k in range(i, j + 1):
            res[indexed[k][1]] = pct
        i = j + 1
    return res


def fetch_taiex_history(days_range: str = "2mo", cache: dict = None) -> list:
    """
    取得加權指數 (TAIEX / ^TWII) 近 2 個月收盤價序列，供 20MA / 波動率體制閘門使用；
    若 Yahoo 連線失敗，依序回退至 static/data/market_trends.json 或熱門股等權指數代理。
    """
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?range={days_range}&interval=1d"
        r = requests.get(url, headers=HEADERS, timeout=5)
        if r.status_code == 200:
            res = r.json().get("chart", {}).get("result")
            if res:
                closes = res[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
                clean = [round(float(c), 2) for c in closes if _safe_float(c) is not None and float(c) > 0]
                if len(clean) >= 10:
                    return clean[-35:]
    except Exception as e:
        print(f"⚠️ [體制閘門] 抓取 ^TWII 失敗，改用本地備援: {e}")

    trends_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "data", "market_trends.json")
    try:
        if os.path.exists(trends_path):
            with open(trends_path, "r", encoding="utf-8") as f:
                trends = json.load(f)
            hist = (trends.get("taiex") or {}).get("history", [])
            clean = [float(p) for p in hist if _safe_float(p) is not None and float(p) > 0]
            if len(clean) >= 10:
                print("⚠️ [體制閘門] 使用本地 static/data/market_trends.json TAIEX 歷史備援序列。")
                return clean
    except Exception as e:
        print(f"⚠️ [體制閘門] 讀取本地 market_trends.json 備援失敗: {e}")

    if isinstance(cache, dict) and cache:
        by_date = {}
        for item in cache.values():
            hist = item.get("history", [])
            if len(hist) < 2:
                continue
            for idx in range(1, len(hist)):
                p0 = _safe_float(hist[idx - 1].get("price"))
                p1 = _safe_float(hist[idx].get("price"))
                d = hist[idx].get("date")
                if d and p0 and p0 > 0 and p1 and p1 > 0:
                    by_date.setdefault(d, []).append(p1 / p0 - 1.0)
        if len(by_date) >= 5:
            proxy = [100.0]
            for d in sorted(by_date.keys()):
                proxy.append(proxy[-1] * (1.0 + statistics.mean(by_date[d])))
            print("⚠️ [體制閘門] ^TWII 與 market_trends 皆不可用，改採熱門股等權指數代理計算體制。")
            return proxy[-35:]
    print("⚠️ [體制閘門] 無任何可用指數序列，將使用預設趨勢模式。")
    return []


def compute_taiex_regime(taiex_prices: list) -> dict:
    """
    TAIEX 20MA / 波動率體制閘門：
    - 趨勢盤 (trend): 指數站上 20MA 且短期波動受控 → 採多日 Sharpe 動能主導
    - 震盪/偏空盤 (choppy): 指數跌破 20MA 或 10D 年化波動急升 → 降權重並轉向均值回歸
    """
    clean = [float(p) for p in (taiex_prices or []) if _safe_float(p) is not None and float(p) > 0]
    if len(clean) < 5:
        return {
            "mode": "trend",
            "above_ma20": True,
            "ma20": clean[-1] if clean else None,
            "last_close": clean[-1] if clean else None,
            "trend_dist_pct": 0.0,
            "ann_vol_10d_pct": 0.0,
            "momentum_weight": 1.0,
            "reversion_weight": 0.0,
            "confidence_scale": 1.0,
            "top_quantile": DEFAULT_TOP_QUANTILE,
            "reason": "TAIEX 歷史不足 5 日，預設趨勢動能模式",
        }

    ma_win = clean[-20:] if len(clean) >= 20 else clean
    ma20 = statistics.mean(ma_win)
    last = clean[-1]
    trend_dist = (last - ma20) / ma20 if ma20 > 0 else 0.0

    rets = [(clean[i] / clean[i - 1] - 1.0) for i in range(1, len(clean)) if clean[i - 1] > 0]
    vol_10d = statistics.pstdev(rets[-10:]) if len(rets) >= 2 else 0.01
    vol_20d = statistics.pstdev(rets[-20:]) if len(rets) >= 2 else vol_10d
    ann_vol_10d = vol_10d * math.sqrt(252.0)

    above_ma20 = last > ma20
    rel_vol_spike = (vol_20d > 0 and vol_10d > 1.35 * vol_20d)
    abs_vol_crisis = (ann_vol_10d >= 0.45 and trend_dist < 0.01)

    if above_ma20 and not rel_vol_spike and not abs_vol_crisis:
        mode = "trend"
        mom_w, rev_w, conf_scale = 1.0, 0.0, 1.0
        top_q = DEFAULT_TOP_QUANTILE
        reason = f"TAIEX 站上 20MA ({trend_dist*100:+.2f}%) 且短期波動無急升 ({ann_vol_10d*100:.1f}%) → 趨勢動能模式"
    elif (not above_ma20) and (rel_vol_spike or ann_vol_10d >= 0.30):
        mode = "choppy"
        mom_w, rev_w, conf_scale = 0.15, 0.85, 0.88
        top_q = CHOPPY_TOP_QUANTILE
        reason = f"TAIEX 跌破 20MA ({trend_dist*100:+.2f}%) 且高波動 ({ann_vol_10d*100:.1f}%) → 防禦降權＋均值回歸"
    else:
        mode = "choppy"
        mom_w, rev_w, conf_scale = 0.30, 0.70, 0.92
        top_q = CHOPPY_TOP_QUANTILE
        reason = f"TAIEX 震盪偏弱 (距 20MA {trend_dist*100:+.2f}%, 年化波動 {ann_vol_10d*100:.1f}%) → 降權＋均值回歸"

    return {
        "mode": mode,
        "above_ma20": above_ma20,
        "ma20": round(ma20, 2),
        "last_close": round(last, 2),
        "trend_dist_pct": round(trend_dist * 100.0, 2),
        "ann_vol_10d_pct": round(ann_vol_10d * 100.0, 2),
        "momentum_weight": mom_w,
        "reversion_weight": rev_w,
        "confidence_scale": conf_scale,
        "top_quantile": top_q,
        "reason": reason,
    }


def _build_price_series(snap: dict, prev_item: dict, trade_date: str) -> list:
    """組合既有 30 日收盤歷史與交易日收盤價（嚴格依交易日遞增，禁止假日/過期重複追加）。"""
    hist = [
        {"date": h["date"], "price": round(float(h["price"]), 2)}
        for h in (prev_item or {}).get("history", [])
        if h.get("date") and h.get("price") and float(h["price"]) > 0
    ]
    close_p = round(float(snap["price_num"]), 2)
    if not hist:
        return [{"date": trade_date, "price": close_p}]
    last_date = hist[-1]["date"]
    if trade_date > last_date:
        hist.append({"date": trade_date, "price": close_p})
    elif trade_date == last_date:
        hist[-1] = {"date": trade_date, "price": close_p}
    # 若 trade_date < last_date 代表抓取到舊日快照，保持既有歷史不動
    return hist[-30:]


def _build_inst_history(snap: dict, prev_item: dict, trade_date: str) -> list:
    """維護近 30 個交易日三大法人買賣超與成交張數序列；法人資料過期或日期倒退時不追加假序列。"""
    hist = list((prev_item or {}).get("inst_history", []))
    if snap.get("inst_stale"):
        return hist[-30:]
    entry = {
        "date": trade_date,
        "inst_lots": int(snap.get("inst_total_lots", 0) or 0),
        "foreign_lots": int(snap.get("foreign_net_lots", 0) or 0),
        "trust_lots": int(snap.get("trust_net_lots", 0) or 0),
        "vol_units": round(float(snap.get("volume_units", 0.0) or 0.0), 1),
    }
    if not hist:
        return [entry]
    last_date = hist[-1].get("date", "")
    if trade_date > last_date:
        hist.append(entry)
    elif trade_date == last_date:
        hist[-1] = entry
    return hist[-30:]


def compute_universe_plan_b_scores(
    snapshots_by_sym: dict,
    prev_cache: dict,
    regime_info: dict = None,
    today_date: str = None,
) -> tuple[dict, dict, dict]:
    """
    Plan B 連續跨截面 Z-Score 特徵工程：
    1. Technical: 30 日歷史 5D/10D Sharpe 動能 − 1D 過熱追高懲罰，結合 TAIEX 20MA/波動率體制閘門
    2. Financial: 本益比盈餘殖利率 (1/PE) / 現金殖利率 / PB 跨截面百分位
    3. Institutional: 法人連買天數比例 + 5D/1D 法人淨買超佔成交量比 + 投信佔比
    4. News/Microstructure: 成交熱度 + 均張大戶流向 + 土洋法人共識強度（消除整數 7 飽和）
    5. Volume Momentum: 成交值規模 + 相對前 5 日量能擴張比（消除離散 [5..10] 同分）
    回傳: (scores_by_sym, updated_histories_by_sym, updated_inst_histories_by_sym)
    """
    if today_date is None:
        today_date = tw_now().strftime("%Y-%m-%d")
    if regime_info is None:
        regime_info = compute_taiex_regime([])

    syms = list(snapshots_by_sym.keys())
    if not syms:
        return {}, {}, {}

    s5_raw, s10_raw, oh_raw, r1_raw, intraday_raw = [], [], [], [], []
    ey_raw, dy_raw, pby_raw, is_etf_flags = [], [], [], []
    inst1_raw, inst5_raw, consec_raw, trust1_raw, inst_hist_len = [], [], [], [], []
    log_trans_raw, lot_per_tx_raw, consensus_raw = [], [], []
    log_tv_raw, vol_exp_raw = [], []

    hist_map = {}
    inst_hist_map = {}

    for sym in syms:
        snap = snapshots_by_sym[sym]
        prev_item = (prev_cache or {}).get(sym, {})
        hist = _build_price_series(snap, prev_item, today_date)
        inst_hist = _build_inst_history(snap, prev_item, today_date)
        hist_map[sym] = hist
        inst_hist_map[sym] = inst_hist

        prices = [float(h["price"]) for h in hist if h.get("price") and float(h["price"]) > 0]
        close_p = float(snap["price_num"])
        high_p = float(snap.get("high_num") or close_p)
        low_p = float(snap.get("low_num") or close_p)
        intraday_pos = (close_p - low_p) / (high_p - low_p) if high_p > low_p else 0.5
        intraday_raw.append(intraday_pos)

        r1 = float(snap.get("change_pct_num", 0.0) or 0.0) / 100.0
        if len(prices) >= 2:
            rets = [(prices[i] / prices[i - 1] - 1.0) for i in range(1, len(prices)) if prices[i - 1] > 0]
        else:
            rets = [r1]
        if not rets:
            rets = [r1]

        r5 = (prices[-1] / prices[-6] - 1.0) if len(prices) >= 6 else (prices[-1] / prices[0] - 1.0 if len(prices) >= 2 else r1)
        r10 = (prices[-1] / prices[-11] - 1.0) if len(prices) >= 11 else r5
        v5 = max(statistics.pstdev(rets[-5:]) if len(rets) >= 2 else 0.02, 0.008)
        v10 = max(statistics.pstdev(rets[-10:]) if len(rets) >= 2 else 0.02, 0.008)
        n5 = min(len(rets), 5)
        n10 = min(len(rets), 10)

        s5_raw.append(r5 / (v5 * math.sqrt(max(n5, 1))))
        s10_raw.append(r10 / (v10 * math.sqrt(max(n10, 1))))
        oh_raw.append(max(0.0, r1 - 0.025))
        r1_raw.append(r1)

        # Financial valuation inputs
        pe = snap.get("pe")
        dy = snap.get("dividend_yield")
        pb = snap.get("pb")
        is_etf = sym.startswith("00")
        is_etf_flags.append(is_etf)
        if pe is not None:
            ey_raw.append(1.0 / pe if pe > 0 else 0.0)
        else:
            ey_raw.append(None)
        dy_raw.append(float(dy) if dy is not None else None)
        pby_raw.append(1.0 / pb if (pb is not None and pb > 0) else None)

        # Institutional flow & consecutive-buy ratio
        vol_units = max(float(snap.get("volume_units", 0.0) or 0.0), 1.0)
        inst_lots = float(snap.get("inst_total_lots", 0) or 0)
        trust_lots = float(snap.get("trust_net_lots", 0) or 0)
        foreign_lots = float(snap.get("foreign_net_lots", 0) or 0)

        inst1_raw.append(_clamp(inst_lots / vol_units, -1.0, 1.0))
        trust1_raw.append(_clamp(trust_lots / vol_units, -0.5, 0.5))

        consec_days = 0
        for row in reversed(inst_hist[-10:]):
            if (row.get("inst_lots") or 0) > 0:
                consec_days += 1
            else:
                break
        # 以固定 10 日分母縮放（冷啟動單日僅得 0.1，避免 1/1 = 1.0 與真正 10 連買同分）
        consec_raw.append(consec_days / 10.0)
        inst_5d_sum = sum(float(r.get("inst_lots") or 0) for r in inst_hist[-5:])
        vol_5d_sum = max(sum(float(r.get("vol_units") or 0) for r in inst_hist[-5:]), 1.0)
        inst5_raw.append(_clamp(inst_5d_sum / vol_5d_sum, -1.0, 1.0))
        inst_hist_len.append(len(inst_hist))

        # Market microstructure & consensus flow
        trans_num = max(float(snap.get("transactions_num", 0) or 0), 1.0)
        log_trans_raw.append(math.log1p(trans_num))
        lot_per_tx = _clamp(vol_units / trans_num, 0.0, 100.0)
        lot_sign = 1.0 if inst_lots > 0 else (-0.5 if inst_lots < 0 else 0.2)
        lot_per_tx_raw.append(lot_per_tx * lot_sign)
        f_term = math.copysign(math.log1p(abs(foreign_lots)), foreign_lots) if foreign_lots != 0 else 0.0
        t_term = math.copysign(math.log1p(abs(trust_lots)), trust_lots) if trust_lots != 0 else 0.0
        consensus_raw.append((f_term + t_term) / max(math.log1p(vol_units), 1.0))

        # Volume & liquidity expansion
        tv = float(snap.get("trade_value", 0.0) or 0.0)
        if tv <= 0:
            tv = close_p * vol_units * 1000.0
        log_tv_raw.append(math.log1p(max(tv, 0.0)))
        prev_vols = [float(r.get("vol_units") or 0.0) for r in inst_hist[:-1][-5:] if (r.get("vol_units") or 0.0) > 0]
        if prev_vols:
            vol_exp_raw.append(_clamp(math.log(vol_units / max(statistics.mean(prev_vols), 1.0)), -2.5, 2.5))
        else:
            vol_exp_raw.append(None)

    z_s5 = _winsorized_zscores(s5_raw)
    z_s10 = _winsorized_zscores(s10_raw)
    z_oh = _winsorized_zscores(oh_raw)
    z_r1 = _winsorized_zscores(r1_raw)

    mom_w = float(regime_info.get("momentum_weight", 1.0))
    rev_w = float(regime_info.get("reversion_weight", 0.0))
    conf_scale = float(regime_info.get("confidence_scale", 1.0))

    tech_raw_z = []
    for i in range(len(syms)):
        z_mom = 0.50 * z_s5[i] + 0.50 * z_s10[i] - 0.45 * z_oh[i]
        z_rev = -0.65 * z_s5[i] - 0.35 * z_r1[i]
        blended = (mom_w * z_mom + rev_w * z_rev) + 0.12 * (intraday_raw[i] - 0.5)
        tech_raw_z.append(blended)
    z_tech = [conf_scale * z for z in _winsorized_zscores(tech_raw_z)]

    # Financial percentiles -> Z-score
    ey_pct = _percentile_ranks(ey_raw, missing_fill=0.5)
    dy_pct = _percentile_ranks(dy_raw, missing_fill=0.5)
    pby_pct = _percentile_ranks(pby_raw, missing_fill=0.5)
    fin_blend = []
    for i in range(len(syms)):
        if is_etf_flags[i]:
            fin_blend.append(0.65 * dy_pct[i] + 0.35 * 0.55)
        else:
            fin_blend.append(0.50 * ey_pct[i] + 0.35 * dy_pct[i] + 0.15 * pby_pct[i])
    z_fin = _winsorized_zscores(fin_blend)

    # Institutional Z-score
    z_inst1 = _winsorized_zscores(inst1_raw)
    z_inst5 = _winsorized_zscores(inst5_raw)
    z_consec = _winsorized_zscores(consec_raw)
    z_trust1 = _winsorized_zscores(trust1_raw)
    inst_blend = []
    for i in range(len(syms)):
        if inst_hist_len[i] >= 2:
            inst_blend.append(0.45 * z_inst5[i] + 0.25 * z_inst1[i] + 0.20 * z_consec[i] + 0.10 * z_trust1[i])
        else:
            inst_blend.append(0.60 * z_inst1[i] + 0.25 * z_trust1[i] + 0.15 * z_consec[i])
    z_inst = _winsorized_zscores(inst_blend)

    # Microstructure / sentiment Z-score
    z_ltrans = _winsorized_zscores(log_trans_raw)
    z_lptx = _winsorized_zscores(lot_per_tx_raw)
    z_cons = _winsorized_zscores(consensus_raw)
    z_news = _winsorized_zscores([
        0.35 * z_ltrans[i] + 0.25 * z_lptx[i] + 0.40 * z_cons[i]
        for i in range(len(syms))
    ])

    # Volume momentum Z-score
    z_ltv = _winsorized_zscores(log_tv_raw)
    z_vexp = _winsorized_zscores(vol_exp_raw)
    vol_blend = []
    for i in range(len(syms)):
        if vol_exp_raw[i] is not None:
            raw_v = 0.55 * z_ltv[i] + 0.45 * z_vexp[i]
        else:
            raw_v = 0.85 * z_ltv[i] + 0.15 * (intraday_raw[i] - 0.5)
        vol_blend.append(raw_v)
    z_vol = [conf_scale * z for z in _winsorized_zscores(vol_blend)]

    scale = 2.2
    scores_by_sym = {}
    for i, sym in enumerate(syms):
        consec_days = int(round(consec_raw[i] * 10.0))
        scores_by_sym[sym] = {
            "technical": round(_clamp(5.5 + scale * z_tech[i], 1.0, 10.0), 2),
            "financial": round(_clamp(5.5 + scale * z_fin[i], 1.0, 10.0), 2),
            "institutional": round(_clamp(5.5 + scale * z_inst[i], 1.0, 10.0), 2),
            "news_sentiment": round(_clamp(5.5 + scale * z_news[i], 1.0, 10.0), 2),
            "volume_momentum": round(_clamp(5.5 + scale * z_vol[i], 1.0, 10.0), 2),
            "features": {
                "sharpe_5d": round(s5_raw[i], 3),
                "sharpe_10d": round(s10_raw[i], 3),
                "overheat_1d_pct": round(oh_raw[i] * 100.0, 2),
                "inst_consec_days": consec_days,
                "inst_ratio_1d": round(inst1_raw[i], 4),
                "ey_pct": round(ey_pct[i], 3),
                "dy_pct": round(dy_pct[i], 3),
            },
        }
    return scores_by_sym, hist_map, inst_hist_map


def build_l2_quantitative_report(snap: dict, scores: dict, regime_info: dict = None) -> dict:
    """
    零 Token 極速量化報告產生器：融合證交所/櫃買真實三大法人籌碼、30日多維Z-Score與體制資訊。
    """
    mkt_label = "上市" if snap["market"] == "TWSE" else "上櫃"
    pe_str = f"{snap['pe']:.1f} 倍" if snap.get("pe") else "N/A (或 ETF)"
    pb_str = f"{snap['pb']:.2f} 倍" if snap.get("pb") else "---"
    dy_str = f"{snap['dividend_yield']:.2f}%" if snap.get("dividend_yield") else "---"

    f_lots = snap.get("foreign_net_lots", 0)
    t_lots = snap.get("trust_net_lots", 0)
    d_lots = snap.get("dealer_net_lots", 0)
    tot_lots = snap.get("inst_total_lots", 0)

    def _fmt_lot(n):
        return f"買超 {n:,} 張" if n > 0 else (f"賣超 {abs(n):,} 張" if n < 0 else "持平 0 張")

    financials = (
        f"【{mkt_label}官方估值與營利指標】目前本益比 (PE) 為 {pe_str}，"
        f"股價淨值比 (PB) 為 {pb_str}，現金殖利率達 {dy_str}。"
        f"當日成交總金額約 {snap.get('trade_value', 0) / 1e8:.2f} 億元，流動性位居板塊前段班。"
    )

    vol_str = f"{snap['volume_units']:,.0f} 張"
    trans_str = f"{snap['transactions_num']:,} 筆"
    feat = scores.get("features") or {}
    consec_days = feat.get("inst_consec_days", 0)
    consec_note = f"（法人連買 {consec_days} 日）" if consec_days >= 2 else ""
    news = (
        f"1. 【三大法人籌碼實況】今日三大法人合計{_fmt_lot(tot_lots)}{consec_note}（外資{_fmt_lot(f_lots)}、投信{_fmt_lot(t_lots)}、自營商{_fmt_lot(d_lots)}）。\n"
        f"2. 【市場交投熱度】全場成交量達 {vol_str}、撮合筆數 {trans_str}，日內高低區間介於 {snap['low_num']:.2f} ~ {snap['high_num']:.2f} 元。\n"
        f"3. 【量化籌碼訊號】{'外資與投信同步偏多操作，籌碼安定度高' if (f_lots > 0 and t_lots > 0) else ('法人買盤積極進駐推升動能' if tot_lots > 200 else '短線以市場量能換手為主，留意法人動向轉折')}。"
    )

    conferences = (
        f"【殖利率與價值追蹤】官方最新公告現金殖利率基準為 {dy_str}（PB {pb_str}）。"
        f"建議持續追蹤每月 10 日前公告之單月合併營收年增率，以及季度法說會對毛利率與產能稼動率之最新展望。"
    )

    chg_pct = snap.get("change_pct_num", 0.0)
    action_desc = "價漲量增偏多格局" if chg_pct > 0.5 else ("震盪整理蓄勢" if chg_pct >= -0.8 else "短線回測支撐")
    regime_note = f"大盤體制為「{regime_info.get('mode', 'trend')}」" if regime_info else "量化體制濾網運行中"
    prediction_reason = (
        f"綜合{mkt_label}盤後數據，該股今日呈{action_desc}（單日 {chg_pct:+.2f}%），{regime_note}；"
        f"30 日多維連續評分：技術 {scores['technical']:.2f}/10、籌碼 {scores['institutional']:.2f}/10、估值 {scores['financial']:.2f}/10。"
    )

    return {
        "financials": financials,
        "news": news,
        "conferences": conferences,
        "prediction_reason": prediction_reason,
    }


def batch_enrich_category_top_picks_llm(
    category_name: str,
    picks_payload: list,
    gemini_key: str,
    call_gemini_fn,
) -> dict:
    """
    L3 批次 AI 深度精析：將同一板塊的 Top 5 強勢股打包為單一 Prompt，
    1 次 API Request 同時產出 5 檔股票的專業新聞結論與趨勢研判（節省 80%~94% API 配額）。
    回傳: {symbol: {financials, news, conferences, prediction_reason}}
    """
    if not gemini_key or not picks_payload:
        return {}

    stocks_block = json.dumps(picks_payload, ensure_ascii=False, indent=2)
    prompt = (
        f"你是一位頂尖台股量化與產業研究員。以下是「{category_name}」板塊今日綜合評分最高的前 {len(picks_payload)} 檔重點熱門股盤後真實數據（含證交所/櫃買中心三大法人買賣超、估值與最新 RSS 新聞標題）：\n"
        f"{stocks_block}\n\n"
        f"請以繁體中文為每一檔股票撰寫精煉、具數據支撐的專業分析，並回傳一個純 JSON 物件（Key 為股票代號 symbol）：\n"
        f"{{\n"
        f"  \"股票代號\": {{\n"
        f"    \"financials\": \"1~2句結合PE、PB、殖利率與成交金額的財務估值評價\",\n"
        f"    \"news\": \"3點編號摘要 (1., 2., 3.)，結合真實新聞標題連結 [標題](URL) 與三大法人買賣超張數解讀\",\n"
        f"    \"conferences\": \"1~2句針對產業趨勢、法說展望與配息殖利率之重點提示\",\n"
        f"    \"prediction_reason\": \"2句結合今日價量筆數與法人籌碼的明日/本週走勢研判\"\n"
        f"  }}\n"
        f"}}\n"
        f"請只輸出合法 JSON，不要加上 ```json 標記。"
    )

    raw_text = call_gemini_fn(gemini_key, prompt)
    if not raw_text:
        return {}
    try:
        clean = raw_text.strip()
        if clean.startswith("```"):
            clean = re.sub(r"^```(?:json)?\s*", "", clean)
            clean = re.sub(r"\s*```$", "", clean)
        parsed = json.loads(clean)
        return parsed if isinstance(parsed, dict) else {}
    except Exception as e:
        print(f"⚠️ [L3 批次精析] 解析 {category_name} Gemini 回應失敗: {e}")
        return {}


def fetch_short_history_yahoo(symbol: str, market: str = "TWSE") -> list:
    """
    僅針對「首次新進榜、本地尚無歷史 K 線」的熱門股，輕量抓取近 1 個月收盤價序列。
    """
    suffixes = [".TW", ".TWO"] if market == "TWSE" else [".TWO", ".TW"]
    for suffix in suffixes:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}{suffix}?range=1mo&interval=1d"
            r = requests.get(url, headers=HEADERS, timeout=4)
            if r.status_code == 200:
                res = r.json().get("chart", {}).get("result")
                if res and "timestamp" in res[0]:
                    ts_list = res[0].get("timestamp", [])
                    closes = res[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
                    hist = []
                    for t, c in zip(ts_list, closes):
                        cf = _safe_float(c)
                        if cf is not None and cf > 0:
                            dt = (datetime.datetime.fromtimestamp(t, datetime.timezone.utc) + datetime.timedelta(hours=8)).strftime("%Y-%m-%d")
                            hist.append({"date": dt, "price": round(cf, 2)})
                    if hist:
                        return hist[-30:]
        except Exception:
            pass
    return []


def run_top_hot_funnel_pipeline(
    default_categories: dict,
    cache: dict,
    compute_weighted_rating_fn,
    fetch_rss_fn,
    call_gemini_fn,
    target_pool_size: int = 400,
    taiex_history: list = None,
    weights: dict = None,
) -> tuple[dict, dict]:
    """
    執行完整 L1 -> L2 (Plan B 連續 Z-Score + 體制閘門) -> L3 熱門股漏斗管線，
    回傳 (dynamic_categories, updated_cache)。
    """
    global LAST_REGIME_INFO, LAST_PIPELINE_OK
    LAST_PIPELINE_OK = False
    universe = fetch_twse_tpex_snapshot()
    if not universe:
        raise RuntimeError("[漏斗引擎] TWSE/TPEx 官方 API 全部無法取得報價，中止分析以防止寫入過期數據。")

    dynamic_cats, selected_symbols = select_top_hot_pool(
        universe, default_categories, target_size=target_pool_size
    )

    now_tw = tw_now()
    trade_date = LAST_UNIVERSE_TRADE_DATE or now_tw.strftime("%Y-%m-%d")
    today_ts = now_tw.strftime("%Y-%m-%d %H:%M")

    # 找出首次進榜且無歷史走勢的新熱門股，並行補齊 1 個月迷你 K 線 (上限 30 筆收盤價，保持檔案輕量)
    missing_hist_syms = [
        sym for sym in selected_symbols
        if sym in universe and not (cache.get(sym, {}).get("history"))
    ]
    if missing_hist_syms:
        print(f"📈 [L2 冷熱快取] 為 {len(missing_hist_syms)} 檔新進榜熱門股並行補齊近 1 個月收盤走勢...")
        with ThreadPoolExecutor(max_workers=20) as ex:
            fetched_hists = list(ex.map(
                lambda s: (s, fetch_short_history_yahoo(s, universe[s]["market"])),
                missing_hist_syms
            ))
        for sym, h_list in fetched_hists:
            if h_list:
                cache.setdefault(sym, {})["history"] = h_list

    # TAIEX 20MA / 波動率體制閘門
    if taiex_history:
        taiex_prices = taiex_history
        regime_source = "live_taiex"
    else:
        taiex_prices = fetch_taiex_history(cache=cache)
        regime_source = "fallback_or_yahoo"
    regime_info = compute_taiex_regime(taiex_prices)
    regime_info["source"] = regime_source
    LAST_REGIME_INFO = dict(regime_info)
    print(f"🧭 [體制閘門] ({regime_source}) {regime_info['reason']}")

    # L2 Plan B: 跨截面連續 Z-Score 五維特徵計算（嚴格對齊官方 payload trade_date）
    snapshots_by_sym = {sym: universe[sym] for sym in selected_symbols if sym in universe}
    scores_map, hist_map, inst_hist_map = compute_universe_plan_b_scores(
        snapshots_by_sym, cache, regime_info=regime_info, today_date=trade_date
    )

    active_weights = weights if weights is not None else load_recommendation_weights()
    for sym in selected_symbols:
        snap = universe.get(sym)
        if not snap or sym not in scores_map:
            continue

        prev_item = cache.get(sym, {})
        price = snap["price_num"]
        chg = snap["change_num"]
        chg_pct = snap["change_pct_num"]
        vol_units = snap["volume_units"]
        trend = "bullish" if chg > 0 else ("bearish" if chg < 0 else "neutral")

        if vol_units >= 10000:
            vol_display = f"{vol_units / 10000:.1f}萬張"
        else:
            vol_display = f"{vol_units:,.0f}張"

        sc_entry = scores_map[sym]
        rating = compute_weighted_rating_fn(sc_entry, vol_units, trend, weights=active_weights)

        hist = hist_map.get(sym) or _build_price_series(snap, prev_item, trade_date)
        inst_hist = inst_hist_map.get(sym) or _build_inst_history(snap, prev_item, trade_date)

        already_llm_today = (
            trade_date in str(prev_item.get("update_time", ""))
            and prev_item.get("analysis_tier") == "L3_AI"
        )
        if already_llm_today:
            desc = {
                "financials": prev_item["financials"],
                "news": prev_item["news"],
                "conferences": prev_item["conferences"],
                "prediction_reason": prev_item["prediction_reason"],
            }
            tier = "L3_AI"
        else:
            desc = build_l2_quantitative_report(snap, sc_entry, regime_info=regime_info)
            tier = "L2_QUANT"

        cache[sym] = {
            "symbol": sym,
            "name": snap["name"],
            "market": snap["market"],
            "price": f"{price:.2f}",
            "change": f"{chg:+.2f}",
            "change_percent": f"{chg_pct:+.2f}%",
            "trend": trend,
            "volume": vol_display,
            "volume_raw": f"{vol_units:,.0f} 張",
            "trade_value": round(float(snap.get("trade_value", 0.0) or 0.0), 0),
            "transactions": f"{snap['transactions_num']:,} 筆",
            "inst_net_lots": snap["inst_total_lots"],
            "foreign_net_lots": snap["foreign_net_lots"],
            "trust_net_lots": snap["trust_net_lots"],
            "pe": snap["pe"],
            "pb": snap["pb"],
            "dividend_yield": snap["dividend_yield"],
            "history": hist,
            "inst_history": inst_hist,
            "regime_mode": regime_info["mode"],
            "plan_b_features": sc_entry.get("features", {}),
            "radar": {
                "technical": sc_entry["technical"],
                "financial": sc_entry["financial"],
                "institutional": sc_entry["institutional"],
                "news_sentiment": sc_entry["news_sentiment"],
                "volume_momentum": sc_entry["volume_momentum"],
                "overall": rating,
            },
            "financials": desc["financials"],
            "news": desc["news"],
            "conferences": desc["conferences"],
            "recommendation_rating": rating,
            "target_price": f"{price * 0.95:.1f} - {price * 1.10:.1f} 元",
            "prediction_reason": desc["prediction_reason"],
            "analysis_tier": tier,
            "update_time": f"{today_ts} 盤後分析",
        }

    # 僅保留當期活躍 Top 400 熱門股與核心種子股，防止長年運行後 JSON 無限膨脹
    keep_syms = set(selected_symbols)
    cache = {sym: item for sym, item in cache.items() if sym in keep_syms}
    for item in cache.values():
        if "history" in item and len(item["history"]) > 30:
            item["history"] = item["history"][-30:]
        if "inst_history" in item and len(item["inst_history"]) > 30:
            item["inst_history"] = item["inst_history"][-30:]

    # 在正規化 Liquidity Top 20 母體標記 in_sector_top20 與 plan_b_picked，並作為 L3 RSS/LLM 優先對象
    eval_universe = normalize_sector_universe(dynamic_cats, cache, top_n=SECTOR_EVAL_TOP_N)
    picks_by_cat, _, pick_meta = select_strict_picks_by_sector(eval_universe, cache)
    top20_syms = {st["symbol"] for stocks in eval_universe.values() for st in stocks}
    picked_syms = {sym for syms in picks_by_cat.values() for sym in syms}
    for sym, item in cache.items():
        item["in_sector_top20"] = sym in top20_syms
        item["plan_b_picked"] = sym in picked_syms
    LAST_REGIME_INFO["pick_summary"] = pick_meta

    # L3: 針對正規化 Top 20 板塊內評分最高之前 5 檔強勢股抓取最新 RSS 新聞，並啟動批次 Gemini 深度精析
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    disable_llm = os.environ.get("DISABLE_STOCK_LLM", "false").lower() == "true"

    top_candidates_by_cat = {}
    rss_targets = set()
    for cat, st_list in eval_universe.items():
        ranked = sorted(
            st_list,
            key=lambda s: cache.get(s["symbol"], {}).get("recommendation_rating", 0),
            reverse=True,
        )
        top5 = ranked[:5]
        top_candidates_by_cat[cat] = top5
        for s in top5:
            rss_targets.add(s["symbol"])

    print(f"📰 [L3 重點精析] 正在為各板塊 Top 20 母體領頭羊共 {len(rss_targets)} 檔並行抓取最新 RSS 新聞...")
    rss_map = {}
    with ThreadPoolExecutor(max_workers=12) as ex:
        for sym, arts in ex.map(lambda s: (s, fetch_rss_fn(s)), list(rss_targets)):
            rss_map[sym] = arts or []

    # 先將真實 RSS 新聞標題注入這 ~40 檔領頭羊（即使無 API Key 也能顯示即時新聞連結！）
    for sym, arts in rss_map.items():
        if arts and sym in cache and cache[sym].get("analysis_tier") != "L3_AI":
            existing_lines = cache[sym]["news"].split("\n")
            chip_line = existing_lines[0] if existing_lines else ""
            rss_lines = [chip_line] if chip_line else []
            for idx, art in enumerate(arts[:2], start=2):
                rss_lines.append(f"{idx}. 【焦點新聞】[{art['title']}]({art['link']})")
            cache[sym]["news"] = "\n".join(rss_lines)

    if gemini_key and not disable_llm:
        print(f"🧠 [L3 批次 AI 精析] 啟動 Gemini 批次研判（8 大板塊僅需 {len(top_candidates_by_cat)} 次 API 呼叫）...")
        for cat, top5 in top_candidates_by_cat.items():
            need_llm = [
                s for s in top5
                if cache.get(s["symbol"], {}).get("analysis_tier") != "L3_AI"
            ]
            if not need_llm:
                continue
            payload = []
            for s in need_llm:
                sym = s["symbol"]
                ci = cache.get(sym, {})
                arts = rss_map.get(sym, [])[:3]
                payload.append({
                    "symbol": sym,
                    "name": ci.get("name", s["name"]),
                    "price": ci.get("price"),
                    "change_percent": ci.get("change_percent"),
                    "volume": ci.get("volume_raw"),
                    "transactions": ci.get("transactions"),
                    "inst_net_lots": ci.get("inst_net_lots", 0),
                    "foreign_net_lots": ci.get("foreign_net_lots", 0),
                    "trust_net_lots": ci.get("trust_net_lots", 0),
                    "pe": ci.get("pe"),
                    "pb": ci.get("pb"),
                    "dividend_yield": ci.get("dividend_yield"),
                    "news_headlines": [{"title": a["title"], "link": a["link"]} for a in arts],
                })
            llm_results = batch_enrich_category_top_picks_llm(
                SECTOR_LABELS.get(cat, cat), payload, gemini_key, call_gemini_fn
            )
            for sym, enriched in llm_results.items():
                if sym in cache and isinstance(enriched, dict):
                    for k in ("financials", "news", "conferences", "prediction_reason"):
                        if enriched.get(k):
                            cache[sym][k] = enriched[k]
                    cache[sym]["analysis_tier"] = "L3_AI"
    else:
        print("ℹ️ [L3 批次 AI 精析] 未設定 GEMINI_API_KEY 或已停用 LLM，已使用官方三大法人籌碼 + 即時 RSS 量化引擎完成全池更新（0 Token）！")

    # 持久化儲存動態熱門股分類表
    with open(DYNAMIC_CATEGORIES_FILE, "w", encoding="utf-8") as f:
        json.dump(dynamic_cats, f, ensure_ascii=False, indent=2)

    LAST_REGIME_INFO["trade_date"] = trade_date
    LAST_PIPELINE_OK = True
    return dynamic_cats, cache
