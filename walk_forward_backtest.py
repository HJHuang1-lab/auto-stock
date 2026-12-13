"""
walk_forward_backtest.py
========================
嚴格唯讀・Walk-Forward 檢核腳本：
- 使用 stock_cache.json 內涵蓋 2026-10-28 ~ 2026-12-09 的真實 30 日收盤序列
- 使用 static/data/market_trends.json 內涵蓋之 TAIEX 歷史（早於 11-09 時以截至當期之等權指數代理）
- 【誠實揭露限制】：
  1. 本歷史回測中之「Plan B 代理訊號」僅涵蓋【30D 5D/10D Sharpe − 1D 過熱 ＋ TAIEX 體制閘門】純價量技術訊號；
     歷史快取未保存逐日 PE/殖利率與三大法人連買序列，故非完整五維生產模型。
  2. 成分池與流動性 Top 20 母體來自 2026-12-09 快照（歷史逐日流動性與下市股未留存，屬靜態母體上界參照）。
  3. 嚴格以不重疊視窗與 95% Wilson 信賴區間呈現，避免小樣本過度解讀。
"""

import datetime
import json
import math
import os
import statistics
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import market_funnel
import stock_agent
import weekly_evaluator


def _load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_taiex_by_date(trends_path, clean_dates):
    if not os.path.exists(trends_path) or not clean_dates:
        return {}
    trends = _load_json(trends_path)
    taiex = trends.get("taiex") or {}
    end_year = int(clean_dates[-1][:4])
    end_month = int(clean_dates[-1][5:7])
    out = {}
    for lbl, val in zip(taiex.get("labels", []), taiex.get("history", [])):
        mm = int(lbl[:2])
        yr = end_year - 1 if (end_month <= 2 and mm >= 11) else end_year
        out[f"{yr:04d}-{lbl}"] = float(val)
    return out


def _build_price_lookup(stock_cache):
    price_map = {}
    date_counts = {}
    for sym, item in stock_cache.items():
        pm = {}
        for h in item.get("history", []):
            d = h.get("date")
            p = h.get("price")
            if not d or not p or float(p) <= 0:
                continue
            try:
                if datetime.datetime.strptime(d, "%Y-%m-%d").weekday() >= 5:
                    continue
            except ValueError:
                continue
            pm[d] = float(p)
            date_counts[d] = date_counts.get(d, 0) + 1
        price_map[sym] = pm
    clean_dates = sorted(d for d, cnt in date_counts.items() if cnt >= 300)
    return price_map, clean_dates


def _wilson_ci(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score confidence interval (percentages)."""
    if n <= 0:
        return 0.0, 0.0
    p = hits / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return round(max(0.0, center - half) * 100.0, 1), round(min(1.0, center + half) * 100.0, 1)


def _compute_metrics_for_picks(picks_by_cat, eval_cats, fwd_returns):
    total_picks = 0
    top5_hits = 0
    beat_med_hits = 0
    beat_top25_hits = 0
    net_excess_list = []

    for cat, stocks in eval_cats.items():
        cat_items = [
            (fwd_returns[s["symbol"]], s["symbol"])
            for s in stocks if s["symbol"] in fwd_returns
        ]
        if len(cat_items) < 5:
            continue
        cat_items.sort(key=lambda x: (-x[0], x[1]))
        top5_syms = {sym for _, sym in cat_items[:5]}
        cat_rets = [r for r, _ in cat_items]
        med = statistics.median(cat_rets)
        top25_cut = weekly_evaluator._percentile_75(cat_rets)

        for sym in picks_by_cat.get(cat, []):
            if sym not in fwd_returns:
                continue
            r = fwd_returns[sym]
            total_picks += 1
            if sym in top5_syms:
                top5_hits += 1
            if r > med + stock_agent.TX_COST_PCT:
                beat_med_hits += 1
            if r >= top25_cut:
                beat_top25_hits += 1
            net_excess_list.append(r - med - stock_agent.TX_COST_PCT)

    return {
        "picks": total_picks,
        "top5_hits": top5_hits,
        "beat_med_hits": beat_med_hits,
        "beat_top25_hits": beat_top25_hits,
        "net_excess_list": net_excess_list,
    }


def _build_pit_snapshots_up_to(t_idx, clean_dates, price_map, raw_cats, taiex_by_date):
    """建立截止日期 t_date（無未來價位洩漏）的純技術＋體制特徵。"""
    t_date = clean_dates[t_idx]
    hist_dates = clean_dates[: t_idx + 1]

    eq_series = [100.0]
    for k in range(1, len(hist_dates)):
        d_prev, d_cur = hist_dates[k - 1], hist_dates[k]
        day_rs = [
            pm[d_cur] / pm[d_prev] - 1.0
            for pm in price_map.values()
            if d_prev in pm and d_cur in pm and pm[d_prev] > 0
        ]
        eq_series.append(eq_series[-1] * (1.0 + (statistics.mean(day_rs) if day_rs else 0.0)))

    taiex_series = [taiex_by_date[d] for d in hist_dates if d in taiex_by_date]
    regime_series = taiex_series if len(taiex_series) >= 10 else eq_series
    regime_info = market_funnel.compute_taiex_regime(regime_series)

    all_syms = sorted({st["symbol"] for lst in raw_cats.values() for st in lst})
    s5_raw, s10_raw, oh_raw, r1_raw, vol_stab_raw, valid_syms = [], [], [], [], [], []
    for sym in all_syms:
        pm = price_map.get(sym, {})
        ps = [pm[d] for d in hist_dates if d in pm]
        if len(ps) < 11 or t_date not in pm:
            continue
        rets = [ps[j] / ps[j - 1] - 1.0 for j in range(1, len(ps)) if ps[j - 1] > 0]
        if len(rets) < 10:
            continue
        r1 = rets[-1]
        r5 = ps[-1] / ps[-6] - 1.0
        r10 = ps[-1] / ps[-11] - 1.0
        v5 = max(statistics.pstdev(rets[-5:]), 0.008)
        v10 = max(statistics.pstdev(rets[-10:]), 0.008)
        s5_raw.append(r5 / (v5 * math.sqrt(5.0)))
        s10_raw.append(r10 / (v10 * math.sqrt(10.0)))
        oh_raw.append(max(0.0, r1 - 0.025))
        r1_raw.append(r1)
        vol_stab_raw.append(-v10)
        valid_syms.append(sym)

    z_s5 = market_funnel._winsorized_zscores(s5_raw)
    z_s10 = market_funnel._winsorized_zscores(s10_raw)
    z_oh = market_funnel._winsorized_zscores(oh_raw)
    z_r1 = market_funnel._winsorized_zscores(r1_raw)
    z_stab = market_funnel._winsorized_zscores(vol_stab_raw)

    mom_w = regime_info["momentum_weight"]
    rev_w = regime_info["reversion_weight"]
    conf_scale = regime_info["confidence_scale"]

    tech_raw_list = [
        mom_w * (0.50 * z_s5[i] + 0.50 * z_s10[i] - 0.45 * z_oh[i])
        + rev_w * (-0.65 * z_s5[i] - 0.35 * z_r1[i])
        for i in range(len(valid_syms))
    ]
    z_tech_unit = market_funnel._winsorized_zscores(tech_raw_list)

    base_1d_scores = {}
    pit_cache = {}
    for i, sym in enumerate(valid_syms):
        z_tech = conf_scale * z_tech_unit[i]
        tech_sc = round(market_funnel._clamp(5.5 + 2.2 * z_tech, 1.0, 10.0), 2)
        stab_sc = round(market_funnel._clamp(5.5 + 2.2 * z_stab[i], 1.0, 10.0), 2)
        r1_pct = r1_raw[i] * 100.0
        old_1d = 10 if r1_pct >= 5.0 else (9 if r1_pct >= 2.5 else (8 if r1_pct >= 0.5 else (7 if r1_pct >= -0.8 else (6 if r1_pct >= -3.0 else 5))))
        base_1d_scores[sym] = old_1d
        pit_cache[sym] = {
            "symbol": sym,
            "recommendation_rating": tech_sc,
            "regime_mode": regime_info["mode"],
            "price": str(price_map[sym][t_date]),
            "volume": "10000張",
            "trend": "bullish" if r1_raw[i] > 0 else "bearish",
            "radar": {
                "technical": tech_sc,
                "financial": stab_sc,
                "institutional": 5.5,
                "news_sentiment": 5.5,
                "volume_momentum": stab_sc,
                "overall": tech_sc,
            },
        }

    return regime_info, base_1d_scores, pit_cache


def run_walk_forward_backtest(print_report: bool = True) -> dict:
    stock_cache = _load_json(os.path.join(BASE_DIR, "stock_cache.json"))
    raw_cats = _load_json(os.path.join(BASE_DIR, "dynamic_categories.json"))
    price_map, clean_dates = _build_price_lookup(stock_cache)
    taiex_by_date = _load_taiex_by_date(os.path.join(BASE_DIR, "static", "data", "market_trends.json"), clean_dates)

    norm_top20 = stock_agent.normalize_sector_universe(raw_cats, stock_cache, top_n=20)

    # 嚴格不重疊前瞻區間：10->15, 15->20, 20->25, 25->28 (最後一段為 12-03->12-09 跨 6 日曆天)
    last_idx = len(clean_dates) - 1
    window_pairs = []
    for s in (10, 15, 20):
        if s + 5 <= last_idx:
            window_pairs.append((s, s + 5))
    if 25 < last_idx:
        window_pairs.append((25, last_idx))

    agg = {
        "baseline_raw_1d": {"picks": 0, "top5_hits": 0, "beat_med_hits": 0, "beat_top25_hits": 0, "net_excess_list": []},
        "plan_a_top20_1d": {"picks": 0, "top5_hits": 0, "beat_med_hits": 0, "beat_top25_hits": 0, "net_excess_list": []},
        "plan_b_tech_proxy": {"picks": 0, "top5_hits": 0, "beat_med_hits": 0, "beat_top25_hits": 0, "net_excess_list": []},
    }
    window_rows = []
    pit_snaps_for_fit = []

    for idx, f_idx in window_pairs:
        t_date = clean_dates[idx]
        f_date = clean_dates[f_idx]
        regime_info, base_1d_scores, pit_cache = _build_pit_snapshots_up_to(
            idx, clean_dates, price_map, raw_cats, taiex_by_date
        )

        fwd_returns = {}
        for sym, pm in price_map.items():
            if t_date in pm and f_date in pm and pm[t_date] > 0:
                fwd_returns[sym] = (pm[f_date] / pm[t_date] - 1.0) * 100.0

        picks_raw_1d = {}
        for cat, stocks in raw_cats.items():
            cands = sorted(
                [(base_1d_scores[s["symbol"]], s["symbol"]) for s in stocks if s["symbol"] in base_1d_scores and s["symbol"] in fwd_returns],
                key=lambda x: x[0], reverse=True,
            )
            picks_raw_1d[cat] = [sym for sc, sym in cands if sc >= 7.0][:3]
        m_base = _compute_metrics_for_picks(picks_raw_1d, raw_cats, fwd_returns)

        picks_plan_a = {}
        for cat, stocks in norm_top20.items():
            cands = sorted(
                [(base_1d_scores[s["symbol"]], s["symbol"]) for s in stocks if s["symbol"] in base_1d_scores and s["symbol"] in fwd_returns],
                key=lambda x: x[0], reverse=True,
            )
            picks_plan_a[cat] = [sym for sc, sym in cands if sc >= 7.0][:3]
        m_a = _compute_metrics_for_picks(picks_plan_a, norm_top20, fwd_returns)

        pit_valid_cats = {
            cat: [s for s in stocks if s["symbol"] in pit_cache and s["symbol"] in fwd_returns]
            for cat, stocks in norm_top20.items()
        }
        picks_plan_b, _, _ = stock_agent.select_strict_picks_by_sector(
            pit_valid_cats, pit_cache, max_per_sector=2, min_rating=7.0, top_quantile=regime_info["top_quantile"]
        )
        m_b = _compute_metrics_for_picks(picks_plan_b, norm_top20, fwd_returns)

        for key, m in (("baseline_raw_1d", m_base), ("plan_a_top20_1d", m_a), ("plan_b_tech_proxy", m_b)):
            agg[key]["picks"] += m["picks"]
            agg[key]["top5_hits"] += m["top5_hits"]
            agg[key]["beat_med_hits"] += m["beat_med_hits"]
            agg[key]["beat_top25_hits"] += m["beat_top25_hits"]
            agg[key]["net_excess_list"].extend(m["net_excess_list"])

        # 留存供真實樣本外擬合測試
        feats, lbls = {}, {}
        for cat, stocks in norm_top20.items():
            rows, perf = [], []
            for s in stocks:
                sym = s["symbol"]
                if sym in pit_cache and sym in fwd_returns:
                    r = pit_cache[sym]["radar"]
                    rows.append({
                        "symbol": sym,
                        "technical": r["technical"], "financial": r["financial"],
                        "institutional": r["institutional"], "news_sentiment": r["news_sentiment"],
                        "volume_momentum": r["volume_momentum"],
                    })
                    perf.append((fwd_returns[sym], sym))
            perf.sort(key=lambda x: (-x[0], x[1]))
            feats[cat] = rows
            lbls[cat] = [sym for _, sym in perf[:5]]
        pit_snaps_for_fit.append({"date": t_date, "regime_mode": regime_info["mode"], "features": feats, "labels": lbls})

        window_rows.append({
            "window": f"{t_date} -> {f_date}",
            "regime": regime_info["mode"],
            "baseline": m_base,
            "plan_a": m_a,
            "plan_b": m_b,
        })

    # 真實樣本外權重擬合檢驗：僅用前 3 週擬合權重，評估未見過之第 4 週真實表現
    oos_eval_msg = "樣本視窗不足 4 週"
    if len(pit_snaps_for_fit) >= 4:
        init_w = {"technical": 0.55, "financial": 0.15, "institutional": 0.10, "news_sentiment": 0.10, "volume_momentum": 0.10}
        fitted_w, _, _, _, fit_note = weekly_evaluator.fit_weights_trailing(
            pit_snaps_for_fit[:3], init_w, min_rating=6.8, min_weeks=3, min_picks_floor=12
        )
        unseen_wk = weekly_evaluator._prep_snapshot_weeks([pit_snaps_for_fit[3]])
        h_init, p_init = weekly_evaluator._eval_weights_on_weeks(init_w, unseen_wk, 6.8)
        h_fit, p_fit = weekly_evaluator._eval_weights_on_weeks(fitted_w, unseen_wk, 6.8)
        oos_eval_msg = (
            f"前 3 週擬合 ({fit_note}) → 第 4 週未見過樣本外實測: "
            f"原權重 {h_init}/{p_init} ({h_init/max(1,p_init)*100:.1f}%) vs 擬合權重 {h_fit}/{p_fit} ({h_fit/max(1,p_fit)*100:.1f}%)"
        )

    def _summarize(bucket):
        p = bucket["picks"]
        ci_lo, ci_hi = _wilson_ci(bucket["top5_hits"], p)
        return {
            "picks": p,
            "top5_hits": bucket["top5_hits"],
            "top5_hit_rate": round(bucket["top5_hits"] / p * 100.0, 1) if p else 0.0,
            "top5_ci95": [ci_lo, ci_hi],
            "beat_median_cost_hits": bucket["beat_med_hits"],
            "beat_median_cost_rate": round(bucket["beat_med_hits"] / p * 100.0, 1) if p else 0.0,
            "beat_top25_hits": bucket["beat_top25_hits"],
            "beat_top25_rate": round(bucket["beat_top25_hits"] / p * 100.0, 1) if p else 0.0,
            "avg_net_excess_pct": round(statistics.mean(bucket["net_excess_list"]), 2) if bucket["net_excess_list"] else 0.0,
        }

    summary = {k: _summarize(v) for k, v in agg.items()}

    if print_report:
        print("=" * 96)
        print("Walk-Forward Sanity Check (2026-10-28 ~ 2026-12-09 Non-Overlapping Windows)")
        print("DISCLOSURE: Technical-only Plan B proxy (no PIT PE/Inst history in cache) & static 12-09 Top-20 pool.")
        print("=" * 96)
        for row in window_rows:
            b0, ba, bb = row["baseline"], row["plan_a"], row["plan_b"]
            print(
                f"{row['window']} [{row['regime']:6s}] | "
                f"Before(1D Raw): {b0['top5_hits']:2d}/{b0['picks']:2d} ({b0['top5_hits']/max(1,b0['picks'])*100:4.1f}%) | "
                f"PlanA(1D Top20): {ba['top5_hits']:2d}/{ba['picks']:2d} ({ba['top5_hits']/max(1,ba['picks'])*100:4.1f}%) | "
                f"PlanB-TechProxy(0-2): Top5={bb['top5_hits']:2d}/{bb['picks']:2d} ({bb['top5_hits']/max(1,bb['picks'])*100:4.1f}%), "
                f">Med+Cost={bb['beat_med_hits']:2d}/{bb['picks']:2d} ({bb['beat_med_hits']/max(1,bb['picks'])*100:4.1f}%), "
                f"Top25%={bb['beat_top25_hits']:2d}/{bb['picks']:2d} ({bb['beat_top25_hits']/max(1,bb['picks'])*100:4.1f}%)"
            )
        print("-" * 96)
        for label, key in (
            ("Before (Old 1D Raw Top 3)", "baseline_raw_1d"),
            ("Plan A (Old 1D Top20 Top 3)", "plan_a_top20_1d"),
            ("Plan B Tech Proxy (Z+Regime 0-2)", "plan_b_tech_proxy"),
        ):
            s = summary[key]
            print(
                f"{label:34s} -> Picks={s['picks']:3d} | "
                f"Top-5={s['top5_hits']:2d}/{s['picks']:3d} ({s['top5_hit_rate']:5.1f}%, 95%CI {s['top5_ci95'][0]:.1f}-{s['top5_ci95'][1]:.1f}%) | "
                f">Med+0.6%={s['beat_median_cost_hits']:2d}/{s['picks']:3d} ({s['beat_median_cost_rate']:5.1f}%) | "
                f"Top25%={s['beat_top25_hits']:2d}/{s['picks']:3d} ({s['beat_top25_rate']:5.1f}%) | "
                f"NetExcess={s['avg_net_excess_pct']:+.2f}%"
            )
        print(f"True OOS Unseen-Week Fit Check: {oos_eval_msg}")
        print("=" * 96)

    return {"windows": window_rows, "summary": summary, "oos_eval_msg": oos_eval_msg}


if __name__ == "__main__":
    run_walk_forward_backtest(print_report=True)
