"""Tunable behaviour, with defaults suited to a sensor node that reports about once a second."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    confirm_count: int = 3             # consecutive fault readings before an incident opens (filters glitches)
    resolve_count: int = 5             # consecutive healthy readings before open incidents are resolved
    cooldown_s: int = 600              # a fault that returns within this time reopens the old incident
    flap_page: int = 3                 # page once more when an incident has flapped this many times
    model_calls_per_hour: int = 20     # hard cap on agent runs per hour, across all feeders
    healthy_sample_every: int = 10     # store one healthy reading in this many (faulty ones are always stored)

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        env = os.environ if env is None else env
        defaults = cls()

        def pick(name: str, default: int, low: int, high: int) -> int:
            raw = env.get(name)
            if raw is None or str(raw).strip() == "":
                return default
            try:
                value = int(raw)
            except ValueError:
                raise ValueError(f"{name} must be a whole number") from None
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high}")
            return value

        return cls(
            confirm_count=pick("CONFIRM_COUNT", defaults.confirm_count, 1, 100),
            resolve_count=pick("RESOLVE_COUNT", defaults.resolve_count, 1, 1000),
            cooldown_s=pick("COOLDOWN_S", defaults.cooldown_s, 0, 86_400),
            flap_page=pick("FLAP_PAGE", defaults.flap_page, 2, 100),
            model_calls_per_hour=pick("MODEL_CALLS_PER_HOUR", defaults.model_calls_per_hour, 0, 10_000),
            healthy_sample_every=pick("HEALTHY_SAMPLE_EVERY", defaults.healthy_sample_every, 1, 10_000),
        )
