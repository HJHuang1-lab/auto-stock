import json
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import market_funnel
import stock_agent
import weekly_evaluator


class TestPlanAAndPlanB(unittest.TestCase):
    def test_unified_default_weights(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_w = os.path.join(tmp, "missing_weights.json")
            with mock.patch.object(stock_agent, "WEIGHTS_FILE", missing_w):
                w = stock_agent.load_recommendation_weights()
            self.assertEqual(w, stock_agent.DEFAULT_WEIGHTS)
            self.assertAlmostEqual(sum(w.values()), 1.0, places=6)

    def test_dedup_and_top20_liquidity_normalization(self):
        cats = {
            "semiconductor_foundry": (
                [{"symbol": "2344", "name": "華邦電"}, {"symbol": "2449", "name": "京元電"}]
                + [{"symbol": f"20{i:02d}", "name": f"Semi{i}"} for i in range(25)]
            ),
            "memory_storage": [
                {"symbol": "2344", "name": "華邦電"},
                {"symbol": "2449", "name": "京元電"},
                {"symbol": "1609", "name": "大亞"},
                {"symbol": "2337", "name": "旺宏"},
            ],
            "ic_design": [
                {"symbol": "2337", "name": "旺宏"},
                {"symbol": "2454", "name": "聯發科"},
            ],
            "green_energy_power": [
                {"symbol": "1609", "name": "大亞"},
                {"symbol": "2308", "name": "台達電"},
            ],
        }
        cache = {}
        for i in range(25):
            sym = f"20{i:02d}"
            cache[sym] = {"price": "100.0", "volume_raw": f"{(i + 1) * 1000} 張", "trade_value": (i + 1) * 1e8}
        cache["2344"] = {"price": "30", "volume_raw": "50000 張", "trade_value": 1.5e9}
        cache["2449"] = {"price": "120", "volume_raw": "20000 張", "trade_value": 2.4e9}
        cache["2337"] = {"price": "25", "volume_raw": "40000 張", "trade_value": 1.0e9}
        cache["1609"] = {"price": "50", "volume_raw": "10000 張", "trade_value": 5.0e8}
        cache["2454"] = {"price": "1400", "volume_raw": "5000 張", "trade_value": 7.0e9}
        cache["2308"] = {"price": "400", "volume_raw": "8000 張", "trade_value": 3.2e9}

        norm = stock_agent.normalize_sector_universe(cats, cache, top_n=20)
        self.assertEqual(len(norm["semiconductor_foundry"]), 20)

        all_syms = [s["symbol"] for lst in norm.values() for s in lst]
        self.assertEqual(len(all_syms), len(set(all_syms)), "Cross-sector duplicates must be excluded")
        self.assertIn("2344", [s["symbol"] for s in norm["memory_storage"]])
        self.assertIn("2449", [s["symbol"] for s in norm["semiconductor_foundry"]])
        self.assertIn("2337", [s["symbol"] for s in norm["memory_storage"]])
        self.assertIn("1609", [s["symbol"] for s in norm["green_energy_power"]])
        # Highest liquidity stocks must rank first
        self.assertEqual(norm["semiconductor_foundry"][0]["symbol"], "2024")

    def test_select_prior_recommendation_date_no_same_day_leak(self):
        logs = {
            "2026-11-27": {"semiconductor_foundry": ["2330"]},
            "2026-12-04": {"semiconductor_foundry": ["2330"]},
            "2026-12-10": {"semiconductor_foundry": ["2303"]},
            "2026-12-11": {"semiconductor_foundry": ["3711"]},
        }
        # Evaluating on Friday 2026-12-11 must pick 2026-12-04 (~7d ago), never 12-11 or 12-10
        picked = weekly_evaluator.select_prior_recommendation_date(logs, "2026-12-11", history_logs=[])
        self.assertEqual(picked, "2026-12-04")

        # If 2026-12-04 was already evaluated on 2026-12-11, evaluating on 2026-12-12 shouldn't reuse 12-04
        hist = [{"date": "2026-12-11", "recommendation_date": "2026-12-04"}]
        picked2 = weekly_evaluator.select_prior_recommendation_date(logs, "2026-12-12", history_logs=hist)
        self.assertEqual(picked2, "2026-11-27")

        # Only today's log -> must return None
        only_today = {"2026-12-11": {"semiconductor_foundry": ["2330"]}}
        self.assertIsNone(weekly_evaluator.select_prior_recommendation_date(only_today, "2026-12-11"))

    def test_aligned_period_return(self):
        cache_item = {
            "history": [
                {"date": "2026-12-02", "price": 98.0},
                {"date": "2026-12-04", "price": 100.0},
                {"date": "2026-12-07", "price": 104.0},
                {"date": "2026-12-11", "price": 110.0},
                {"date": "2026-12-15", "price": 200.0},  # future date after eval_date must be ignored
            ]
        }
        sym, ret = weekly_evaluator.get_aligned_period_return(
            "2330", "2026-12-04", "2026-12-11", cache_item=cache_item, fetch_online=False
        )
        self.assertEqual(sym, "2330")
        self.assertIsNotNone(ret)
        self.assertEqual(ret["start_date"], "2026-12-04")
        self.assertEqual(ret["end_date"], "2026-12-11")
        self.assertAlmostEqual(ret["weekly_return"], 10.0, places=2)

    def test_fit_weights_trailing_precision_and_floor(self):
        # Construct 1 completed trailing week where:
        # - stock_hi_prec (8 picks across cats if duplicated across weeks) has high technical, hits Top 5
        # - stock_low_prec has high financial, misses Top 5 except 1
        # Specifically: 2 weeks, each with 8 sectors of 5 stocks:
        # If weight favors technical (0.70), picks 4 per week (8 total >= floor 8) with 6/8 = 75% precision.
        # If weight favors financial (0.70), picks 12 per week (24 total) with 7/24 = 29.2% precision (higher raw hits, MUCH lower precision!).
        # If weight favors news (0.70), picks 1 total (< floor 8) with 1/1 = 100% precision.
        snaps = []
        for wk_date in ("2026-11-20", "2026-11-27"):
            features = {}
            labels = {}
            for s_idx in range(4):
                cat = f"cat_{s_idx}"
                rows = [
                    # Hits when technical is high (2 picks per cat -> 8 per week, 16 over 2 weeks; 12 hits = 75%)
                    {"symbol": "A", "technical": 9.5, "financial": 4.0, "institutional": 5.5, "news_sentiment": 9.2 if (wk_date == "2026-11-20" and s_idx == 0) else 4.0, "volume_momentum": 5.5},
                    {"symbol": "B", "technical": 9.2, "financial": 4.0, "institutional": 5.5, "news_sentiment": 4.0, "volume_momentum": 5.5},
                    # Non-hit that scores high when financial is dominant
                    {"symbol": "C", "technical": 4.0, "financial": 9.8, "institutional": 5.5, "news_sentiment": 4.0, "volume_momentum": 5.5},
                    {"symbol": "D", "technical": 4.0, "financial": 9.6, "institutional": 5.5, "news_sentiment": 4.0, "volume_momentum": 5.5},
                    {"symbol": "E", "technical": 3.0, "financial": 9.5, "institutional": 5.5, "news_sentiment": 4.0, "volume_momentum": 5.5},
                ]
                features[cat] = rows
                labels[cat] = ["A", "B"] if s_idx < 3 else ["A", "E"]
            snaps.append({"date": wk_date, "regime_mode": "trend", "features": features, "labels": labels})

        start_w = {"technical": 0.10, "financial": 0.60, "institutional": 0.10, "news_sentiment": 0.10, "volume_momentum": 0.10}
        best_w, best_h, best_p, weeks_used, _ = weekly_evaluator.fit_weights_trailing(
            snaps, start_w, min_rating=7.0, max_per_sector=2, min_picks_floor=8, top_quantile=0.50, min_weeks=2, shrink_alpha=1.0
        )
        self.assertEqual(weeks_used, 2)
        self.assertGreater(best_w["technical"], best_w["financial"])
        self.assertGreaterEqual(best_p, 8)
        self.assertGreater(best_h / best_p, 0.70)

        # Verify shrinkage helper dampens step size vs unshrunk optimum
        sw = weekly_evaluator._shrink_weights(start_w, best_w, alpha=0.50)
        self.assertGreater(sw["technical"], start_w["technical"])
        self.assertLess(sw["technical"], best_w["technical"])
        self.assertAlmostEqual(sum(sw.values()), 1.0, places=2)

    def test_fit_weights_rejects_1week_random_noise(self):
        import random
        rng = random.Random(42)
        features = {}
        labels = {}
        for s_idx in range(8):
            cat = f"cat_{s_idx}"
            syms = [f"S{s_idx}_{i}" for i in range(20)]
            features[cat] = [
                {
                    "symbol": sym,
                    "technical": round(rng.uniform(3.0, 9.5), 2),
                    "financial": round(rng.uniform(3.0, 9.5), 2),
                    "institutional": round(rng.uniform(3.0, 9.5), 2),
                    "news_sentiment": round(rng.uniform(3.0, 9.5), 2),
                    "volume_momentum": round(rng.uniform(3.0, 9.5), 2),
                }
                for sym in syms
            ]
            labels[cat] = rng.sample(syms, 5)
        snaps = [{"date": "2026-12-04", "regime_mode": "trend", "features": features, "labels": labels}]
        cur_w = dict(stock_agent.DEFAULT_WEIGHTS)
        best_w, _, _, weeks_used, note = weekly_evaluator.fit_weights_trailing(snaps, cur_w, min_rating=7.0)
        self.assertEqual(weeks_used, 1)
        self.assertEqual(best_w, cur_w)
        self.assertIn("過擬合", note)

    def test_holiday_and_stale_date_guards(self):
        self.assertEqual(market_funnel._parse_tw_api_date("1151211"), "2026-12-11")
        self.assertEqual(market_funnel._parse_tw_api_date("20261211"), "2026-12-11")

        prev_item = {
            "history": [{"date": "2026-12-10", "price": 100.0}, {"date": "2026-12-11", "price": 102.0}],
            "inst_history": [{"date": "2026-12-11", "inst_lots": 500, "foreign_lots": 400, "trust_lots": 100, "vol_units": 2000}],
        }
        # Stale/holiday trade_date <= last_date must NOT append duplicate row
        snap_stale = {"price_num": 102.0, "inst_total_lots": 0, "foreign_net_lots": 0, "trust_net_lots": 0, "volume_units": 2000, "inst_stale": True}
        h_after = market_funnel._build_price_series(snap_stale, prev_item, "2026-12-11")
        self.assertEqual(len(h_after), 2)
        ih_after = market_funnel._build_inst_history(snap_stale, prev_item, "2026-12-12")
        self.assertEqual(len(ih_after), 1)  # inst_stale=True must skip append

        # _align_close_pair rejects <3d span and stale >4d end_date
        too_short = [("2026-12-04", 100.0), ("2026-12-05", 102.0)]
        self.assertIsNone(weekly_evaluator._align_close_pair(too_short, "2026-12-04", "2026-12-11"))
        too_stale = [("2026-12-01", 100.0), ("2026-12-05", 105.0)]
        self.assertIsNone(weekly_evaluator._align_close_pair(too_stale, "2026-12-04", "2026-12-11"))

    def test_snapshot_retention_preserves_labelled_weeks(self):
        with tempfile.TemporaryDirectory() as tmp:
            snaps_file = os.path.join(tmp, "weekly_snapshots.json")
            with mock.patch.object(weekly_evaluator, "WEEKLY_SNAPSHOTS_FILE", snaps_file):
                # Save 5 labelled weekly snapshots first
                for w in range(5):
                    d = f"2026-11-{1 + w * 7:02d}"
                    weekly_evaluator.save_weekly_snapshot({
                        "date": d,
                        "features": {"semiconductor_foundry": [{"symbol": "2330"}]},
                        "labels": {"semiconductor_foundry": ["2330"]},
                    })
                # Now save 18 daily pending (unlabelled) snapshots
                for day in range(1, 19):
                    d = f"2026-12-{day:02d}"
                    weekly_evaluator.save_weekly_snapshot({
                        "date": d,
                        "features": {"semiconductor_foundry": [{"symbol": "2330"}]},
                        "labels": {},
                    }, preserve_existing_labels=True)
                loaded = weekly_evaluator.load_weekly_snapshots()
                labelled = [s for s in loaded if s.get("labels")]
                self.assertEqual(len(labelled), 5, "Pending daily snapshots must never evict labelled weekly snapshots")

    def test_dedup_override_never_drops_missing_target(self):
        cats = {
            "semiconductor_foundry": [{"symbol": "2344", "name": "華邦電"}],
            "memory_storage": [{"symbol": "8299", "name": "群聯"}],  # 2344 missing here!
        }
        dedup = stock_agent.deduplicate_categories(cats)
        all_syms = [s["symbol"] for lst in dedup.values() for s in lst]
        self.assertIn("2344", all_syms)
        self.assertIn("2344", [s["symbol"] for s in dedup["memory_storage"]])

    def test_frozen_t_rec_universe_and_zero_pick_week(self):
        with tempfile.TemporaryDirectory() as tmp:
            cats_file = os.path.join(tmp, "dynamic_categories.json")
            cache_file = os.path.join(tmp, "stock_cache.json")
            weights_file = os.path.join(tmp, "optimization_weights.json")
            recom_file = os.path.join(tmp, "recommendations_log.json")
            details_file = os.path.join(tmp, "recommendation_details_log.json")
            snaps_file = os.path.join(tmp, "weekly_snapshots.json")
            verif_file = os.path.join(tmp, "verification_history.json")

            # At T_rec = 2026-12-04, frozen pool had OLD0..OLD4 (5 stocks); NEW_MOVER surged later at T_eval!
            cats = {"semiconductor_foundry": [{"symbol": f"OLD{i}", "name": f"Old{i}"} for i in range(5)] + [{"symbol": "NEW_MOVER", "name": "NewMover"}]}
            cache = {}
            for i in range(5):
                sym = f"OLD{i}"
                cache[sym] = {
                    "symbol": sym, "name": f"Old{i}", "price": "105.0", "volume": "1000張", "trade_value": 1e8,
                    "history": [{"date": "2026-12-04", "price": 100.0}, {"date": "2026-12-11", "price": 105.0}],
                    "radar": {"technical": 5.5, "financial": 5.5, "institutional": 5.5, "news_sentiment": 5.5, "volume_momentum": 5.5, "overall": 5.5},
                    "recommendation_rating": 5.5,
                }
            cache["NEW_MOVER"] = {
                "symbol": "NEW_MOVER", "name": "NewMover", "price": "150.0", "volume": "50000張", "trade_value": 9e9,
                "history": [{"date": "2026-12-04", "price": 100.0}, {"date": "2026-12-11", "price": 150.0}],
                "radar": {"technical": 6.0, "financial": 6.0, "institutional": 6.0, "news_sentiment": 6.0, "volume_momentum": 6.0, "overall": 6.0},
                "recommendation_rating": 6.0,
            }
            for path, data in [
                (cats_file, cats), (cache_file, cache), (weights_file, stock_agent.DEFAULT_WEIGHTS),
                (recom_file, {"2026-12-04": {"semiconductor_foundry": []}}),  # 0-pick week!
                (details_file, {"2026-12-04": {"semiconductor_foundry": []}}),
                (snaps_file, [{
                    "date": "2026-12-04",
                    "features": {"semiconductor_foundry": [{"symbol": f"OLD{i}", "technical": 5.5, "financial": 5.5, "institutional": 5.5, "news_sentiment": 5.5, "volume_momentum": 5.5} for i in range(5)]},
                    "labels": {},
                }]),
                (verif_file, []),
            ]:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f)

            with mock.patch.object(stock_agent, "DYNAMIC_CATEGORIES_FILE", cats_file), \
                 mock.patch.object(stock_agent, "MOCK_CACHE_FILE", cache_file), \
                 mock.patch.object(stock_agent, "WEIGHTS_FILE", weights_file), \
                 mock.patch.object(weekly_evaluator, "WEIGHTS_FILE", weights_file), \
                 mock.patch.object(weekly_evaluator, "RECOMMENDATIONS_LOG_FILE", recom_file), \
                 mock.patch.object(weekly_evaluator, "DETAILS_LOG_FILE", details_file), \
                 mock.patch.object(weekly_evaluator, "WEEKLY_SNAPSHOTS_FILE", snaps_file), \
                 mock.patch.object(weekly_evaluator, "VERIFICATION_HISTORY_FILE", verif_file):
                res = weekly_evaluator.run_weekly_verification_and_optimize(today_str="2026-12-11", fetch_online=False)

            self.assertEqual(res["universe_source"], "t_rec_snapshot")
            top5_syms = [x["symbol"] for x in res["category_results"]["semiconductor_foundry"]["actual_top5"]]
            self.assertNotIn("NEW_MOVER", top5_syms, "T_eval surge stock must not leak into T_rec evaluation universe")
            self.assertTrue(res["no_picks"])
            self.assertIsNone(res["hit_rate"])
            self.assertIsNone(res["target_met"])
            self.assertTrue(res["dual_track_metrics"]["no_picks"])

    def test_taiex_regime_gate(self):
        # Smooth uptrend above 20MA -> trend mode
        uptrend = [20000 + i * 80 for i in range(25)]
        reg_up = market_funnel.compute_taiex_regime(uptrend)
        self.assertEqual(reg_up["mode"], "trend")
        self.assertTrue(reg_up["above_ma20"])
        self.assertEqual(reg_up["momentum_weight"], 1.0)
        self.assertEqual(reg_up["confidence_scale"], 1.0)

        # Sharp drop & high volatility below 20MA -> choppy mode
        choppy = [22000] * 15 + [21500, 20800, 21400, 20200, 19800, 20500, 19600, 19300, 19900, 19200]
        reg_ch = market_funnel.compute_taiex_regime(choppy)
        self.assertEqual(reg_ch["mode"], "choppy")
        self.assertFalse(reg_ch["above_ma20"])
        self.assertGreater(reg_ch["reversion_weight"], reg_ch["momentum_weight"])
        self.assertLess(reg_ch["confidence_scale"], 1.0)
        self.assertEqual(reg_ch["top_quantile"], stock_agent.CHOPPY_TOP_QUANTILE)

    def test_continuous_features_no_saturation_and_overheat_inst(self):
        snapshots = {}
        prev_cache = {}
        dates = [f"2026-11-{d:02d}" for d in range(1, 31)]
        for i in range(40):
            sym = f"3{i:03d}"
            # Smooth uptrend for i=0..38, extreme 1D overheat spike for i=39
            if i == 39:
                prices = [100.0 + k * 0.3 for k in range(29)] + [118.0]  # huge 1D spike
                chg_pct = 9.5
            else:
                prices = [100.0 * ((1.0 + 0.002 + i * 0.0005) ** k) for k in range(30)]
                chg_pct = 0.8 + (i % 5) * 0.2
            prev_cache[sym] = {
                "history": [{"date": d, "price": round(p, 2)} for d, p in zip(dates[:-1], prices[:-1])],
                "inst_history": [
                    {"date": d, "inst_lots": (500 if i == 10 else -50), "foreign_lots": 300, "trust_lots": 200, "vol_units": 2000}
                    for d in dates[-6:-1]
                ],
            }
            snapshots[sym] = {
                "symbol": sym,
                "name": f"Stock{i}",
                "market": "TWSE",
                "price_num": prices[-1],
                "change_num": 1.0,
                "change_pct_num": chg_pct,
                "high_num": prices[-1] * 1.01,
                "low_num": prices[-1] * 0.99,
                "volume_units": 2000.0 + i * 250.0,
                "trade_value": prices[-1] * (2000.0 + i * 250.0) * 1000.0,
                "transactions_num": 1000 + i * 120,
                "pe": 10.0 + i * 1.5,
                "pb": 1.2 + i * 0.05,
                "dividend_yield": 6.0 - i * 0.1,
                "inst_total_lots": 1200 if i == 10 else (-200 + i * 15),
                "foreign_net_lots": 800 if i == 10 else (-100 + i * 10),
                "trust_net_lots": 400 if i == 10 else (i * 3),
            }

        reg = {"mode": "trend", "momentum_weight": 1.0, "reversion_weight": 0.0, "confidence_scale": 1.0}
        scores, _, _ = market_funnel.compute_universe_plan_b_scores(snapshots, prev_cache, regime_info=reg, today_date="2026-11-30")
        tech_vals = {v["technical"] for v in scores.values()}
        fin_vals = {v["financial"] for v in scores.values()}
        inst_vals = {v["institutional"] for v in scores.values()}
        news_vals = {v["news_sentiment"] for v in scores.values()}
        vol_vals = {v["volume_momentum"] for v in scores.values()}
        for s_set in (tech_vals, fin_vals, inst_vals, news_vals, vol_vals):
            self.assertGreater(len(s_set), 25, "Continuous z-score dimensions must eliminate discrete tie saturation")

        # Consecutive institutional buyer (3010) must rank high on institutional
        self.assertGreater(scores["3010"]["institutional"], 7.5)
        # Overheated 1D spike stock (3039) must suffer overheat penalty compared to non-overheated leader
        self.assertGreater(scores["3039"]["features"]["overheat_1d_pct"], 5.0)

    def test_strict_selection_0_to_2_and_empty_sector(self):
        cats = {
            "hot_sector": [{"symbol": "S1", "name": "S1"}, {"symbol": "S2", "name": "S2"}, {"symbol": "S3", "name": "S3"}],
            "weak_sector": [{"symbol": "W1", "name": "W1"}, {"symbol": "W2", "name": "W2"}],
            "mid_sector": [{"symbol": "M1", "name": "M1"}, {"symbol": "M2", "name": "M2"}, {"symbol": "M3", "name": "M3"}],
        }
        cache = {
            "S1": {"recommendation_rating": 8.6, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "S2": {"recommendation_rating": 8.2, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "S3": {"recommendation_rating": 7.8, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "W1": {"recommendation_rating": 5.4, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "W2": {"recommendation_rating": 4.9, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "M1": {"recommendation_rating": 7.4, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "M2": {"recommendation_rating": 6.1, "price": "100", "volume": "5000張", "regime_mode": "trend"},
            "M3": {"recommendation_rating": 5.5, "price": "100", "volume": "5000張", "regime_mode": "trend"},
        }
        picks, _, meta = stock_agent.select_strict_picks_by_sector(cats, cache, max_per_sector=2, min_rating=7.0, top_quantile=0.55)
        self.assertEqual(picks["hot_sector"], ["S1", "S2"])  # capped at 2 despite 3 > 7.0
        self.assertEqual(picks["weak_sector"], [])           # empty sector allowed, no backfill
        self.assertEqual(picks["mid_sector"], ["M1"])
        self.assertIn("weak_sector", meta["empty_sectors"])

        # Stricter top_quantile=0.70 (cutoff ~7.76) filters out mid_sector's 7.4 as well
        picks_strict, _, _ = stock_agent.select_strict_picks_by_sector(cats, cache, max_per_sector=2, min_rating=7.0, top_quantile=0.70)
        self.assertEqual(picks_strict["mid_sector"], [])

    def test_weekly_evaluator_e2e_no_lookahead_and_dual_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            cats_file = os.path.join(tmp, "dynamic_categories.json")
            cache_file = os.path.join(tmp, "stock_cache.json")
            weights_file = os.path.join(tmp, "optimization_weights.json")
            recom_file = os.path.join(tmp, "recommendations_log.json")
            details_file = os.path.join(tmp, "recommendation_details_log.json")
            snaps_file = os.path.join(tmp, "weekly_snapshots.json")
            verif_file = os.path.join(tmp, "verification_history.json")

            # Build 1 sector with 10 stocks:
            # T_rec = 2026-12-04, T_eval = 2026-12-11
            # Picks logged on 2026-12-04: ["STK0", "STK1"]
            # STK0 returns +15% (Top 5, beats median+0.6%, beats top25%)
            # STK1 returns +3% (rank 6 -> misses Top 5, median is +4% -> misses median+cost)
            # Also log 2026-12-11 recommendation ["STK9"] to verify evaluator ignores today's picks!
            cats = {"semiconductor_foundry": [{"symbol": f"STK{i}", "name": f"N{i}"} for i in range(10)]}
            rets_pct = [15.0, 3.0, 12.0, 10.0, 8.0, 6.0, 2.0, 1.0, 0.0, -2.0]
            cache = {}
            for i, rp in enumerate(rets_pct):
                sym = f"STK{i}"
                cache[sym] = {
                    "symbol": sym,
                    "name": f"N{i}",
                    "price": f"{100.0 * (1 + rp / 100):.2f}",
                    "volume": "5000張",
                    "volume_raw": "5000 張",
                    "trade_value": 5e8 - i * 1e6,
                    "trend": "bullish" if rp > 0 else "bearish",
                    "regime_mode": "trend",
                    "history": [
                        {"date": "2026-12-04", "price": 100.0},
                        {"date": "2026-12-11", "price": round(100.0 * (1 + rp / 100), 2)},
                    ],
                    "radar": {"technical": 7.5 if i < 2 else 5.0, "financial": 6.0, "institutional": 6.0, "news_sentiment": 6.0, "volume_momentum": 6.0, "overall": 6.5},
                    "recommendation_rating": 6.5,
                }

            with open(cats_file, "w", encoding="utf-8") as f:
                json.dump(cats, f)
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(cache, f)
            with open(weights_file, "w", encoding="utf-8") as f:
                json.dump(stock_agent.DEFAULT_WEIGHTS, f)
            with open(recom_file, "w", encoding="utf-8") as f:
                json.dump({
                    "2026-12-04": {"semiconductor_foundry": ["STK0", "STK1"]},
                    "2026-12-11": {"semiconductor_foundry": ["STK9"]},
                }, f)
            with open(details_file, "w", encoding="utf-8") as f:
                json.dump({"2026-12-04": {"semiconductor_foundry": [{"symbol": "STK0", "rating": 7.8, "picked": True}, {"symbol": "STK1", "rating": 7.4, "picked": True}]}}, f)
            # Prior pending snapshot at T_rec = 2026-12-04 with empty labels
            with open(snaps_file, "w", encoding="utf-8") as f:
                json.dump([{
                    "date": "2026-12-04",
                    "regime_mode": "trend",
                    "weights_in_force": stock_agent.DEFAULT_WEIGHTS,
                    "features": {"semiconductor_foundry": [
                        {"symbol": f"STK{i}", "technical": 7.5 if i < 2 else 5.0, "financial": 6.0, "institutional": 6.0, "news_sentiment": 6.0, "volume_momentum": 6.0}
                        for i in range(10)
                    ]},
                    "labels": {},
                }], f)
            with open(verif_file, "w", encoding="utf-8") as f:
                json.dump([], f)

            with mock.patch.object(stock_agent, "DYNAMIC_CATEGORIES_FILE", cats_file), \
                 mock.patch.object(stock_agent, "MOCK_CACHE_FILE", cache_file), \
                 mock.patch.object(stock_agent, "WEIGHTS_FILE", weights_file), \
                 mock.patch.object(weekly_evaluator, "WEIGHTS_FILE", weights_file), \
                 mock.patch.object(weekly_evaluator, "RECOMMENDATIONS_LOG_FILE", recom_file), \
                 mock.patch.object(weekly_evaluator, "DETAILS_LOG_FILE", details_file), \
                 mock.patch.object(weekly_evaluator, "WEEKLY_SNAPSHOTS_FILE", snaps_file), \
                 mock.patch.object(weekly_evaluator, "VERIFICATION_HISTORY_FILE", verif_file):
                res = weekly_evaluator.run_weekly_verification_and_optimize(today_str="2026-12-11", fetch_online=False)

            self.assertEqual(res["status"], "success")
            self.assertEqual(res["recommendation_date"], "2026-12-04")
            self.assertEqual(res["category_results"]["semiconductor_foundry"]["recommended"], ["STK0", "STK1"])
            # 1 of 2 picks (STK0) hit Top 5 -> 50.0% honest hit rate, target_met False
            self.assertEqual(res["hit_rate"], 50.0)
            self.assertFalse(res["target_met"])
            # Dual-track metrics computed cleanly
            dt = res["dual_track_metrics"]
            self.assertEqual(dt["beat_median_plus_cost_hits"], 1)
            self.assertEqual(dt["beat_median_plus_cost_rate"], 50.0)
            self.assertEqual(dt["beat_top25_hits"], 1)
            self.assertEqual(dt["beat_top25_rate"], 50.0)

            # Check snapshots: 2026-12-04 got forward labels; 2026-12-11 pending has empty labels
            with open(snaps_file, "r", encoding="utf-8") as f:
                snaps_after = {s["date"]: s for s in json.load(f)}
            self.assertTrue(bool(snaps_after["2026-12-04"]["labels"]["semiconductor_foundry"]))
            self.assertEqual(snaps_after["2026-12-11"]["labels"], {})


if __name__ == "__main__":
    unittest.main()
