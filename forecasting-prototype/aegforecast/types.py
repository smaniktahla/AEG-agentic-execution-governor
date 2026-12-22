"""AEG forecasting prototype — resource and quota model types.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype (Phase C), synthetic data only, deterministic, stdlib-only.

Core modelling rule (owner directive 2026-12-19): resource availability is
never a bare number. Every resource attribute carries an Availability class,
a confidence in [0,1], and a freshness timestamp. UNKNOWN means "no usable
information" — it is never treated as zero and never silently assumed away.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Availability(str, Enum):
    """Epistemic status of a resource value."""

    MEASURED = "measured"   # direct observation from a trusted source, fresh
    INFERRED = "inferred"   # derived, stale-but-usable, or contradictory evidence
    UNKNOWN = "unknown"     # no usable information; do not assume zero


@dataclass(frozen=True)
class Observation:
    """One dated claim about one resource attribute."""

    value: Optional[float]        # None => the source reported "no value"
    availability: Availability
    confidence: float             # 0..1, source trust before freshness decay
    observed_at: float            # epoch seconds
    source: str                   # adapter / agent name
    field: str = "used"           # attribute described (used, limit, rate, ...)
    unit: str = "tokens"


class BillingMode(str, Enum):
    """How a provider bills consumption — determines how usage is read.

    Owner schema requirement (2026-12-21): API-key billing is continuously
    token-metered with NO reset window; Pro-plan billing is a fixed rolling
    window (5h/7d) on a clock. These are different models, not just different
    numbers, so windows carry an explicit billing_mode rather than letting a
    consumer guess.

    TOKEN_METERED  — per-token metering, no quota reset (API-key accounts).
                     "used" is derivable from accumulated tokens.
    ROLLING_WINDOW — fixed-size window that resets on a clock (subscription /
                     Pro-plan). The provider tracks used% against the window;
                     absent a statusline-equivalent call, used% is only
                     inferable, never ground truth.
    """

    TOKEN_METERED = "token_metered"
    ROLLING_WINDOW = "rolling_window"


@dataclass(frozen=True)
class QuotaWindow:
    """A consumption window on a provider (5h, 7d, monthly, spend, GPU time).

    limit and used are Optional: a source that reports only, e.g., a reset
    epoch without usage yields a window of UNKNOWN capacity — represented
    honestly, never zero-filled.

    billing_mode is Optional[BillingMode]: None means the source did not
    declare a billing model (honest UNKNOWN), never assumed. Subscription
    quota windows (Codex rate_limits, Claude quotaLimits) are ROLLING_WINDOW.
    """

    window_id: str
    provider: str
    kind: str                     # "5h" | "7d" | "monthly" | "api_spend" | "gpu_time" | "context"
    limit: Optional[float] = None
    used: Optional[float] = None
    reset_at: Optional[float] = None   # epoch seconds; None => unknown reset
    pool: Optional[str] = None        # shared-pool id; same pool => shared capacity
    observed_at: Optional[float] = None  # epoch of the SOURCE record; None => ingest time
    billing_mode: Optional[BillingMode] = None  # None => undeclared (honest unknown)


@dataclass(frozen=True)
class TaskAllocation:
    """A task's claim against a resource, with its cost model."""

    task_id: str
    provider: str
    model: str
    estimated_cost: float         # total remaining cost (tokens or seconds)
    eta_seconds: Optional[float] = None
    reasoning: str = ""


@dataclass(frozen=True)
class ContinuityOp:
    """An operation the protected reserve exists to guarantee.

    Reserves are NOT a task-execution throttle in the first instance: they
    preserve an agent's ability to checkpoint, recover, communicate and hand
    off work. Any of these may run even when new task work cannot.
    """

    kind: str                     # "checkpoint" | "recovery" | "communicate" | "handoff" | "validate"
    estimated_cost: float
    note: str = ""


@dataclass(frozen=True)
class Recommendation:
    """Deterministic advisory output (AEG-06 graduated ladder)."""

    action: str                   # see engine.Advise
    severity: int                 # 0=continue .. 7=checkpoint_and_resume
    reason: str
    details: dict = field(default_factory=dict)