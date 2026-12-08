"""Configuration: TOML loading, defaults, validation (spec sections 15, 21.1)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


MAX_PRIOR = 1_000_000


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    source_kind: str = "os_entropy"
    hold_bits: int = 200
    bits_per_second: int = 20
    max_lateness_ms: int = 40
    release_settle_ms: int = 30
    input_modes: list[str] = field(default_factory=lambda: ["mouse", "space"])
    target_hi: int = 50
    target_lo: int = 50
    baseline: int = 20
    feedback: str = "none"
    prior_alpha: int = 100
    prior_beta: int = 100

    def validate(self) -> "Config":
        def int_in(name: str, lo: int, hi: int) -> None:
            v = getattr(self, name)
            if not isinstance(v, int) or isinstance(v, bool):
                raise ConfigError(f"{name} must be an integer")
            if not lo <= v <= hi:
                raise ConfigError(f"{name} must be between {lo} and {hi}, got {v}")

        if self.source_kind != "os_entropy":
            raise ConfigError("source.kind must be 'os_entropy' in Phase 0")
        int_in("hold_bits", 1, 10_000)
        int_in("bits_per_second", 1, 500)
        period_ms = 1000 // self.bits_per_second
        int_in("max_lateness_ms", 1, period_ms - 1)
        int_in("release_settle_ms", 1, 200)
        for n in ("target_hi", "target_lo", "baseline"):
            int_in(n, 0, 10_000)
        if self.target_hi + self.target_lo + self.baseline < 1:
            raise ConfigError("a plan needs at least one slot")
        if self.feedback not in ("none", "delayed"):
            raise ConfigError("feedback must be 'none' or 'delayed'")
        for name in ("prior_alpha", "prior_beta"):
            int_in(name, 1, MAX_PRIOR)
        if not isinstance(self.input_modes, list):
            raise ConfigError("input_modes must be a list")
        if not self.input_modes or any(m not in ("mouse", "space") for m in self.input_modes):
            raise ConfigError("input_modes must be a non-empty subset of ['mouse', 'space']")
        if len(set(self.input_modes)) != len(self.input_modes):
            raise ConfigError("input_modes has duplicates")
        return self


_MAP = {
    ("source", "kind"): "source_kind",
    ("hold", "hold_bits"): "hold_bits",
    ("hold", "bits_per_second"): "bits_per_second",
    ("hold", "max_lateness_ms"): "max_lateness_ms",
    ("hold", "release_settle_ms"): "release_settle_ms",
    ("hold", "input_modes"): "input_modes",
    ("plan", "target_hi"): "target_hi",
    ("plan", "target_lo"): "target_lo",
    ("plan", "baseline"): "baseline",
    ("plan", "feedback"): "feedback",
    ("channel", "prior_alpha"): "prior_alpha",
    ("channel", "prior_beta"): "prior_beta",
}

_LATER_SECTIONS = {"speller", "llm"}


def load_config(path: Path | None) -> Config:
    cfg = Config()
    if path is None or not path.exists():
        return cfg.validate()
    if not path.is_file():
        raise ConfigError(f"{path}: not a file")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: cannot read config ({type(exc).__name__}: {exc})") from exc
    for section, values in data.items():
        if section in _LATER_SECTIONS:
            continue
        if not isinstance(values, dict):
            raise ConfigError(f"[{section}] must be a table")
        for key, value in values.items():
            attr = _MAP.get((section, key))
            if attr is None:
                raise ConfigError(f"unknown config key {section}.{key}")
            setattr(cfg, attr, value)
    return cfg.validate()
