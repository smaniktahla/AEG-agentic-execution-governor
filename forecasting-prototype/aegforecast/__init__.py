"""AEG deterministic forecasting prototype (Phase C).

Author: Ralf (Hermes/Qwen4-35B-A3B). Synthetic fixtures only. No inference,
no network, no randomness: every function is pure over its inputs.
"""

from .types import (Availability, ContinuityOp, Observation,
                    QuotaWindow, Recommendation, TaskAllocation)
from .engine import (Advise, allocatable, apply_continuity_op, advise,
                     classify_field, classify_resource,
                     concurrent_claims, continuity_reserve,
                     effective_confidence, estimate_rate,
                     shared_pool_remaining, time_to_exhaustion,
                     window_remaining, completion_probability)

__all__ = [
    "Availability", "ContinuityOp", "Observation", "QuotaWindow",
    "Recommendation", "TaskAllocation", "Advise",
    "allocatable", "apply_continuity_op", "advise", "classify_field",
    "classify_resource", "concurrent_claims", "continuity_reserve",
    "effective_confidence", "estimate_rate", "shared_pool_remaining",
    "time_to_exhaustion", "window_remaining", "completion_probability",
]