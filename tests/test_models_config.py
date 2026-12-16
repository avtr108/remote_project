import copy
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import models_config as mc  # noqa: E402


def good():
    return mc.load()


class ModelsConfig(unittest.TestCase):
    def test_repo_config_is_valid_and_matches_overlay(self):
        cfg = good()
        self.assertEqual(mc.validate(cfg), [])
        overlay = yaml.safe_load(mc.OVERLAY.read_text())
        self.assertEqual(mc.overlay_drift(cfg, overlay), [])

    def test_tier_lookup_and_unknown_tier(self):
        cfg = good()
        self.assertEqual(mc.tier_id(cfg, "reasoning"), cfg["tiers"]["reasoning"]["id"])
        with self.assertRaises(KeyError):
            mc.tier_id(cfg, "reasonin")  # a typo must never pick a model silently

    def test_model_switching_changes_only_the_tier(self):
        cfg = good()
        before = mc.tier_id(cfg, "default")
        cfg["tiers"]["lightweight"]["id"] = "qwen/qwen3.7-flash"
        self.assertEqual(mc.tier_id(cfg, "default"), before)
        self.assertEqual(mc.tier_id(cfg, "lightweight"), "qwen/qwen3.7-flash")

    def test_rejects_key_value_instead_of_name(self):
        cfg = good()
        cfg["key_env"] = "sk-or-v1-abcdef"
        self.assertTrue(any("key_env" in e for e in mc.validate(cfg)))

    def test_rejects_costlier_lightweight_and_inverted_tiers(self):
        cfg = good()
        cfg["tiers"]["lightweight"]["price_in"] = 5.0
        self.assertTrue(any("lightweight" in e for e in mc.validate(cfg)))
        cfg = good()
        cfg["tiers"]["default"]["price_in"] = 9.0
        self.assertTrue(any("default tier" in e for e in mc.validate(cfg)))

    def test_rejects_silent_escalation_fallback(self):
        cfg = good()
        cfg["fallback"]["allow_costlier"] = True
        self.assertTrue(any("allow_costlier" in e for e in mc.validate(cfg)))
        cfg = good()
        cfg["fallback"]["same_model_only"] = False
        self.assertTrue(any("same_model_only" in e for e in mc.validate(cfg)))

    def test_limits_and_budget_bounds(self):
        for path, value in (("limits.max_retries", 9), ("limits.timeout_seconds", 0),
                            ("budget.monthly_usd", 50), ("budget.warn_ratio", 1.0)):
            cfg = good()
            section, key = path.split(".")
            cfg[section][key] = value
            self.assertTrue(mc.validate(cfg), path)

    def test_candidate_without_tools_is_rejected(self):
        cfg = good()
        cfg["candidates"].append({"id": "x/y", "tier": "lightweight", "tools": False})
        self.assertTrue(any("tool calling" in e for e in mc.validate(cfg)))

    def test_drift_detects_sonnet_fallback_and_provider_change(self):
        cfg = good()
        overlay = copy.deepcopy(yaml.safe_load(mc.OVERLAY.read_text()))
        overlay["fallback_providers"] = [{"provider": "anthropic", "model": "claude-sonnet-5-5"}]
        self.assertTrue(any("escalates" in d or "not the direct default" in d for d in mc.overlay_drift(cfg, overlay)))
        overlay = copy.deepcopy(yaml.safe_load(mc.OVERLAY.read_text()))
        overlay["model"]["provider"] = "anthropic"
        self.assertTrue(any("provider" in d for d in mc.overlay_drift(cfg, overlay)))

    def test_drift_fallback_off_must_match(self):
        cfg = good()
        cfg["fallback"]["enabled"] = False
        overlay = yaml.safe_load(mc.OVERLAY.read_text())
        self.assertTrue(any("fallback off" in d for d in mc.overlay_drift(cfg, overlay)))


if __name__ == "__main__":
    unittest.main()
