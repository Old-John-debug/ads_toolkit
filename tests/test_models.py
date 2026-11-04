"""adstk.models 的单元测试（不依赖 ADS 与网络）。"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adstk import models  # noqa: E402

SPICE = ('.model BAT15 D (IS=2.05E-7 N=1.085 RS=5.57 CJO=0.35P VJ=0.6 M=0.5 '
         'FC=0.5 BV=4 IBV=10U EG=0.69 XTI=3 TLEV=?)')


class ParseTests(unittest.TestCase):
    def test_spice_line_maps_to_ads_names_and_keeps_text(self):
        params, unmapped, name = models.parse_model_line(SPICE, "BAT15")
        self.assertEqual(name, "BAT15")
        self.assertEqual(params["Is"], "2.05E-7")
        self.assertEqual(params["Cjo"], "0.35P")
        self.assertEqual(params["Xti"], "3")
        self.assertIn("TLEV=?", unmapped[0])

    def test_missing_required_params_is_a_hard_error(self):
        with self.assertRaises(ValueError) as ctx:
            models.parse_model_line(".model X D (IS=1E-9 N=1.0)")
        self.assertIn("必需参数缺失", str(ctx.exception))
        self.assertIn("不猜参数", str(ctx.exception))

    def test_duplicate_param_is_rejected(self):
        with self.assertRaises(ValueError):
            models.parse_model_line(".model X D (IS=1E-9 IS=2E-9 N=1 RS=1 CJO=1P VJ=1 M=0.5)")

    def test_space_separated_unit_stays_with_its_value(self):
        """`CJO=0.35 pF` 不能解析成 0.35 法拉——单位丢了仿真不报错但结果全错。"""
        params, _, _ = models.parse_model_line(
            ".model X D (IS=2E-7 N=1.05 RS=6 CJO=0.35 pF VJ=0.6 M=0.5)")
        self.assertEqual(params["Cjo"], "0.35pF")
        params, _, _ = models.parse_model_line(
            "model Y Diode Is=2E-7 N=1.05 Rs=6 Cjo=0.672533 pF Vj=0.6 M=1.0 Ibv=10 uA")
        self.assertEqual(params["Cjo"], "0.672533pF")
        self.assertEqual(params["Ibv"], "10uA")

    def test_value_without_unit_is_untouched(self):
        params, _, _ = models.parse_model_line(
            ".model X D (IS=2E-7 N=1.05 RS=6 CJO=0.35P VJ=0.6 M=0.5 FC=0.5)")
        self.assertEqual(params["Cjo"], "0.35P")
        self.assertEqual(params["N"], "1.05")
        self.assertEqual(params["Fc"], "0.5")

    def test_find_model_lines_ignores_other_text(self):
        text = "* comment\n.model A D (IS=1)\nR1 1 2 50\nmodel B Diode Is=2\n"
        hits = models.find_model_lines(text)
        self.assertEqual(len(hits), 2)


class CardTests(unittest.TestCase):
    def _card(self):
        params, unmapped, name = models.parse_model_line(SPICE, "BAT15")
        return models.make_card("BAT15", params, unmapped,
                                {"origin": "file.lib", "sha256": "ab" * 32}, name)

    def test_card_without_provenance_is_refused(self):
        params, unmapped, name = models.parse_model_line(SPICE, "BAT15")
        with self.assertRaises(ValueError):
            models.make_card("BAT15", params, unmapped, {}, name)

    def test_card_records_optional_gaps_not_defaults(self):
        card = self._card()
        self.assertEqual(card["status"], "imported")
        self.assertIn("Tt", card["optional_params_missing"])
        self.assertNotIn("Tt", card["params"])

    def test_roundtrip_save_load(self):
        card = self._card()
        with tempfile.TemporaryDirectory() as tmp:
            path = models.save_card(card, os.path.join(tmp, "sub", "BAT15.json"))
            back = models.load_card(path)
        self.assertEqual(back["params"], card["params"])
        self.assertEqual(back["provenance"]["sha256"], card["provenance"]["sha256"])

    def test_load_rejects_incomplete_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"kind": "diode", "params": {"Is": "1"}}, fh)
            with self.assertRaises(ValueError):
                models.load_card(path)


class EmitTests(unittest.TestCase):
    def _card(self):
        params, unmapped, name = models.parse_model_line(SPICE, "BAT15")
        return models.make_card("BAT15", params, unmapped,
                                {"origin": "file.lib", "sha256": "cd" * 32}, name)

    def test_emit_requires_checked_status(self):
        card = self._card()
        with self.assertRaises(ValueError) as ctx:
            models.emit(card)
        self.assertIn("model check", str(ctx.exception))
        lines = models.emit(card, require_checked=False)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("D1 | ads_rflib | Diode | Model=DM1"))
        self.assertIn("器件类型 = Diode, Diode_Model", lines[2])

    def test_emit_v1_keeps_model_reference_to_instance_name(self):
        card = self._card()
        lines = models.emit(card, fmt="v1", require_checked=False, inst="D2",
                            card_inst="DM7")
        self.assertIn("Model=DM7", lines[0])
        self.assertTrue(lines[1].startswith("DM7 | ads_rflib | Diode_Model |"))

    def test_unknown_format_is_rejected(self):
        card = self._card()
        with self.assertRaises(ValueError):
            models.emit(card, fmt="spice", require_checked=False)


class ProbeNetlistTests(unittest.TestCase):
    def _card(self):
        params, unmapped, name = models.parse_model_line(SPICE, "BAT15")
        return models.make_card("BAT15", params, unmapped,
                                {"origin": "file.lib", "sha256": "ef" * 32}, name)

    def test_dc_probe_has_model_card_and_sweep(self):
        text = models.dc_probe_netlist(self._card(), start=-0.5, stop=0.5, step=0.05)
        self.assertIn('"BAT15":D1  a 0', text)
        self.assertIn("model BAT15 Diode Is=2.05E-7", text)
        self.assertIn("SweepPlan: DC1_stim Start=-0.5 Stop=0.5 Step=0.05", text)
        self.assertIn('SweepVar="vsw"', text)

    def test_cv_probe_uses_one_bias_point_per_instance(self):
        text, biases = models.cv_probe_netlist(self._card(), freq_hz=900e6,
                                               biases=[-0.5, 0.0])
        self.assertEqual(biases, [-0.5, 0.0])
        self.assertEqual(text.count('"BAT15":D'), 2)
        # 模型卡行必须出现，否则实例引用不到模型，hpeesofsim 直接报错
        self.assertIn("model BAT15 Diode Is=2.05E-7", text)
        self.assertIn("n_B00_a 0", text)
        self.assertIn("Start=900000000.0 Hz", text)
        # 每个偏置点都要有自己的电流源，否则读不到分点电容
        self.assertEqual(text.count('Type="I_AC"'), 2)

    def test_capacitance_is_positive_and_frequency_scaled(self):
        import math
        f = 889e6
        c_target = 0.35e-12
        v = -1j / (2 * math.pi * f * c_target)
        self.assertAlmostEqual(models.capacitance_from_voltage(v, f), c_target,
                               delta=1e-18)


class ResidualTests(unittest.TestCase):
    def test_residual_flags_only_beyond_tolerance(self):
        curves = {"iv": [{"v": 0.1, "i_ua": 3.0}, {"v": 0.2, "i_ua": 9.0}],
                  "cv": [{"v": -0.5, "c_pf": 0.30}]}
        ref = {"iv": [{"v": 0.1, "i_ua": 3.2}, {"v": 0.2, "i_ua": 20.0},
                      {"v": 0.3, "i_ua": 1.0}],
               "cv": [{"v": -0.5, "c_pf": 0.28}]}
        res = models.residuals(curves, ref)
        self.assertEqual(res["iv"]["compared"], 2)
        self.assertEqual(res["iv"]["unmatched"], 1)
        self.assertTrue(res["iv"]["over_tolerance"])
        self.assertFalse(res["cv"]["over_tolerance"])

    def test_empty_reference_gives_no_claim(self):
        res = models.residuals({"iv": [], "cv": []}, {"iv": [], "cv": []})
        self.assertIsNone(res["iv"]["max"])
        self.assertFalse(res["iv"]["over_tolerance"])


class LookupTests(unittest.TestCase):
    def test_candidates_are_pending_and_carry_no_params(self):
        cands = models.candidate_urls("BAT15", ("infineon",))
        self.assertTrue(cands)
        for c in cands:
            self.assertEqual(c["decision"], "pending_human")
            self.assertNotIn("params", c)
            self.assertIn("query", c)

    def test_guess_urls_are_marked_and_blank_patterns_survive(self):
        cands = models.candidate_urls("BAT15", ("infineon",))
        guessed = [c for c in cands if c["url_is_guess"]]
        blank = [c for c in cands if not c["url"]]
        self.assertTrue(guessed and blank)
        for c in blank:
            self.assertFalse(c["url_is_guess"])

    def test_fetch_refuses_non_http(self):
        with self.assertRaises(ValueError):
            models.fetch("file:///c:/windows/win.ini")


if __name__ == "__main__":
    unittest.main()
