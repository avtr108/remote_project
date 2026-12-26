#!/usr/bin/env python3
"""Load and validate config/models.yaml and compare it with hermes-overlay.yaml.

Stdlib + PyYAML only. Import it or run `python3 scripts/models_config.py` for a report.
"""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "config" / "models.yaml"
OVERLAY = ROOT / "hermes-overlay.yaml"
TIERS = ("default", "lightweight", "reasoning")


def load(path=MODELS):
    return yaml.safe_load(Path(path).read_text()) or {}


def tier_id(cfg, tier):
    """Model id for a tier. Unknown tier raises KeyError so a typo never picks a model silently."""
    return cfg["tiers"][tier]["id"]


def blended_price(entry, in_share=0.8):
    """USD per 1M tokens, assuming in_share of tokens are input."""
    return in_share * entry["price_in"] + (1 - in_share) * entry["price_out"]


def validate(cfg):
    errors = []
    if cfg.get("provider") != "openrouter":
        errors.append("provider must be openrouter")
    key_env = cfg.get("key_env", "")
    if not key_env.isupper() or "KEY" not in key_env:
        errors.append("key_env must be an env var name like OPENROUTER_API_KEY, never a key value")
    tiers = cfg.get("tiers") or {}
    for t in TIERS:
        e = tiers.get(t)
        if not isinstance(e, dict) or not e.get("id"):
            errors.append(f"tiers.{t}.id missing")
            continue
        for f in ("price_in", "price_out", "context"):
            if not isinstance(e.get(f), (int, float)) or e[f] <= 0:
                errors.append(f"tiers.{t}.{f} must be a positive number")
    if not errors:
        if blended_price(tiers["lightweight"]) > blended_price(tiers["default"]):
            errors.append("lightweight tier must not cost more than default")
        if blended_price(tiers["default"]) > blended_price(tiers["reasoning"]):
            errors.append("default tier must not cost more than reasoning")
    fb = cfg.get("fallback") or {}
    if fb.get("allow_costlier"):
        errors.append("fallback.allow_costlier must stay false (no silent escalation)")
    if fb.get("enabled") and not fb.get("same_model_only"):
        errors.append("an enabled fallback must be same_model_only")
    lim = cfg.get("limits") or {}
    if not 0 <= lim.get("max_retries", -1) <= 3:
        errors.append("limits.max_retries must be 0..3")
    if not 1 <= lim.get("timeout_seconds", 0) <= 600:
        errors.append("limits.timeout_seconds must be 1..600")
    b = cfg.get("budget") or {}
    if not 0 < b.get("monthly_usd", 0) <= 10:
        errors.append("budget.monthly_usd must be in (0, 10]")
    if not 0 < b.get("warn_ratio", 0) < b.get("hard_stop_ratio", 0) <= 1.0:
        errors.append("budget needs 0 < warn_ratio < hard_stop_ratio <= 1")
    for name, usd in (b.get("per_job_monthly_usd") or {}).items():
        if usd > b.get("monthly_usd", 0):
            errors.append(f"per_job_monthly_usd.{name} exceeds the monthly total")
    for c in cfg.get("candidates") or []:
        if not c.get("tools"):
            errors.append(f"candidate {c.get('id')} has no tool calling, Hermes needs it")
    return errors


def overlay_drift(cfg, overlay):
    """Differences between models.yaml and the live overlay model block. Empty list = in sync."""
    drift = []
    model = overlay.get("model") or {}
    deleg = overlay.get("delegation") or {}
    if model.get("provider") != cfg["provider"]:
        drift.append(f"overlay model.provider {model.get('provider')!r} != {cfg['provider']!r}")
    if model.get("default") != tier_id(cfg, "default"):
        drift.append(f"overlay model.default {model.get('default')!r} != tiers.default {tier_id(cfg, 'default')!r}")
    if deleg.get("model") != tier_id(cfg, "reasoning"):
        drift.append(f"overlay delegation.model {deleg.get('model')!r} != tiers.reasoning {tier_id(cfg, 'reasoning')!r}")
    chain = (overlay.get("fallback_providers") or []) + (
        overlay.get("fallback_model") if isinstance(overlay.get("fallback_model"), list) else []
    )
    fb = cfg.get("fallback") or {}
    if fb.get("enabled") and not chain:
        drift.append("models.yaml says fallback enabled, overlay has none")
    if not fb.get("enabled") and chain:
        drift.append("models.yaml says fallback off, overlay still has a chain")
    direct = (cfg.get("direct_anthropic") or {}).get("default")
    for e in chain:
        if e.get("provider") == "anthropic" and e.get("model") != direct:
            drift.append(f"overlay fallback {e.get('model')!r} is not the direct default {direct!r}")
        reasoning = (cfg.get("direct_anthropic") or {}).get("reasoning")
        if e.get("model") == reasoning and reasoning != direct:
            drift.append("overlay fallback escalates to the reasoning model")
    return drift


def main():
    cfg = load()
    problems = validate(cfg) + overlay_drift(cfg, yaml.safe_load(OVERLAY.read_text()) or {})
    for p in problems:
        print("-", p)
    print("models.yaml OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
