from datetime import datetime, timezone
import unittest

from ems_gpt_hp.telemetry import Quarter, quality


def quarter(mode, **values):
    fields = {
        "outdoor": None, "inlet": None, "outlet": None, "flow": None,
        "freq": None, "heat": None, "electric": None, "dhw": None,
        "cool": None, "room": None, "rh": None, "garden": None,
        "pv": None, "wind": None, "signed_water_proxy_kw": None,
    }
    fields.update(values)
    return Quarter(start=datetime(2026, 12, 31, tzinfo=timezone.utc),
                   mode=mode, **fields)


class ModeChannelQualityTests(unittest.TestCase):
    def test_dhw_coverage_does_not_require_co_only_channels(self):
        report = quality([quarter("DHW", electric=0.0, dhw=0.0)])
        dhw = report["mode_channel_coverage"]["by_mode"]["DHW"]
        self.assertEqual(dhw["quarters"], 1)
        self.assertEqual(dhw["channels"]["dhw"]["complete_quarters"], 1)
        self.assertEqual(dhw["channels"]["dhw"]["incomplete_quarters"], 0)
        self.assertEqual(report["numeric_complete"]["heat"], 0)
        self.assertEqual(report["numeric_complete"]["garden"], 0)

    def test_defrost_electric_coverage_is_separate_from_signed_proxy(self):
        report = quality([quarter("DEFROST", electric=0.25)])
        defrost = report["mode_channel_coverage"]["by_mode"]["DEFROST"]
        self.assertEqual(defrost["channels"]["defrost_electric"]["complete_quarters"], 1)
        self.assertEqual(report["defrost_quarters_with_signed_proxy"], 0)
        self.assertEqual(report["defrost_missing_signed_proxy_quarters"], 1)
        self.assertIsNone(report["defrost_negative_net_proxy_kwh"])

    def test_co_channel_reports_missing_heat_without_filling_it(self):
        row = quarter("HEAT", electric=0.4)
        report = quality([row])
        co = report["mode_channel_coverage"]["by_mode"]["HEAT"]["channels"]["co"]
        self.assertEqual(co["incomplete_quarters"], 1)
        self.assertEqual(co["missing_by_field"], {"electric": 0, "heat": 1})
        self.assertIsNone(row.heat)

    def test_unknown_mode_is_unclassified(self):
        report = quality([quarter("UNKNOWN")])
        coverage = report["mode_channel_coverage"]
        self.assertEqual(coverage["unclassified_quarters"], 1)
        self.assertEqual(coverage["by_mode"]["UNKNOWN"]["channels"], {})

    def test_mixed_mode_reports_each_channel_independently(self):
        report = quality([quarter("MIXED", electric=0.3, heat=1.2, dhw=0.0)])
        channels = report["mode_channel_coverage"]["by_mode"]["MIXED"]["channels"]
        self.assertEqual(channels["co"]["complete_quarters"], 1)
        self.assertEqual(channels["dhw"]["complete_quarters"], 1)
        self.assertEqual(channels["cooling"]["incomplete_quarters"], 1)


if __name__ == "__main__":
    unittest.main()
