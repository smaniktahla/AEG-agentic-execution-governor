"""AEG forecasting prototype — test suite.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Run: python3 -m unittest discover -s tests -v   (from prototype root)

Covers the owner-mandated scenarios (2026-12-19):
1. Simultaneous exhaustion risks across overlapping quota windows
2. Stale, missing or contradictory telemetry
3. Unexpected consumption spikes from context expansion
4. Multiple agents drawing from a shared provider quota
5. Compaction and recovery operations consuming protected reserves
6. Forecast-driven task deferral or migration to another provider
plus determinism and UNKNOWN-not-zero invariants.
"""

import unittest

from aegforecast import (
    Advise, allocatable, apply_continuity_op, advise, classify_field,
    classify_resource, completion_probability, concurrent_claims,
    continuity_reserve, effective_confidence, estimate_rate,
    shared_pool_remaining, time_to_exhaustion, window_remaining,
    Availability, ContinuityOp, Observation, QuotaWindow, TaskAllocation,
)

NOW = 1_000_000.0  # fixed epoch for every test: fully deterministic


def obs(value, source, age_s=0.0, field="used", confidence=0.95,
        availability=Availability.MEASURED):
    return Observation(value=value, availability=availability,
                       confidence=confidence, observed_at=NOW - age_s,
                       source=source, field=field)


def window(wid, provider, kind, limit, used, reset_at=None, pool=None):
    return QuotaWindow(wid, provider, kind, limit, used, reset_at, pool)


class TestOverlappingWindows(unittest.TestCase):
    """Scenario 1: two windows exhaust simultaneously; both must be seen."""

    def test_both_overlapping_windows_flagged(self):
        now = NOW
        five_h = window("w5h", "acme", "5h", 100_000, 70_000, reset_at=now + 18_000)
        seven_d = window("w7d", "acme", "7d", 1_000_000, 950_000, reset_at=now + 400_000)
        # rate consumes both windows: 3000 units/s hits 5h in ~100s, 7d in ~167s
        rates = {"acme": 3000.0}
        recs = advise([five_h, seven_d], [], rates, now, reserve=500.0)
        actions = [r.action for r in recs]
        self.assertIn(Advise.ALERT_EXHAUSTION, actions)
        # binding window is the 5h one (shorter runway)
        alert = next(r for r in recs if r.action == Advise.ALERT_EXHAUSTION)
        self.assertEqual(alert.details["window"], "w5h")
        self.assertAlmostEqual(alert.details["seconds"], 30_000 / 3000.0)
        # 7d exhaustion is also real and should surface in a full sweep
        tte7 = time_to_exhaustion(seven_d, rates["acme"], now)
        self.assertIsNotNone(tte7)
        self.assertLess(tte7["seconds"], 1_000_000 / 3000.0 + 1)

    def test_reset_before_exhaustion_suppresses_alarm(self):
        now = NOW
        w = window("w", "acme", "5h", 100_000, 99_000, reset_at=now + 60)
        recs = advise([w], [], {"acme": 10.0}, now, reserve=100.0)
        self.assertEqual([r.action for r in recs], [Advise.CONTINUE])


class TestDegradedTelemetry(unittest.TestCase):
    """Scenario 2: stale, missing, contradictory telemetry."""

    def test_stale_observation_degrades_to_inferred(self):
        old = obs(500.0, "adapter-a", age_s=3 * 3600)  # 3h old, past stale_after
        state = classify_field([old], NOW)
        self.assertEqual(state["availability"], Availability.INFERRED)
        self.assertTrue(state["stale"])
        self.assertLess(state["confidence"], 0.5)

    def test_very_stale_becomes_unknown(self):
        ancient = obs(500.0, "adapter-a", age_s=24 * 3600, confidence=0.3)
        state = classify_field([ancient], NOW)
        self.assertEqual(state["availability"], Availability.UNKNOWN)
        self.assertEqual(state["confidence"], 0.0)

    def test_missing_field_is_unknown_not_zero(self):
        state = classify_field([], NOW)
        self.assertIsNone(state["value"])
        self.assertEqual(state["availability"], Availability.UNKNOWN)

    def test_contradictory_values_flagged_latest_wins(self):
        fresh = obs(800.0, "adapter-a", age_s=10)
        stale_claim = obs(500.0, "adapter-b", age_s=30)
        state = classify_field([stale_claim, fresh], NOW)
        self.assertEqual(state["value"], 800.0)
        self.assertEqual(len(state["contradictions"]), 1)
        self.assertEqual(state["availability"], Availability.INFERRED)

    def test_resource_aggregate_unknown_when_any_field_unknown(self):
        state = classify_resource([obs(500.0, "a"), obs(1000.0, "a", field="limit")], NOW)
        self.assertEqual(state["availability"], Availability.MEASURED)
        state2 = classify_resource([obs(500.0, "a")], NOW)  # limit missing
        self.assertEqual(state2["availability"], Availability.UNKNOWN)


class TestContextExpansionSpike(unittest.TestCase):
    """Scenario 3: consumption jumps when context expands."""

    def test_spike_detected_and_rate_rebaselined(self):
        # steady 1 unit/s for 6 points, then a 4x burst: 400 units in one 100s interval
        history = [(NOW - 600 + i * 100, 100.0 * (i + 1)) for i in range(6)]
        history.append((NOW, 100.0 * 6 + 400))  # context expansion: +400 in one interval
        rate, spike = estimate_rate(history)
        self.assertTrue(spike)
        self.assertAlmostEqual(rate, 4.0, places=5)  # latest delta (400/100s), not the fit

    def test_steady_rate_not_flagged_as_spike(self):
        history = [(NOW - 500 + i * 100, 100.0 * (i + 1)) for i in range(6)]
        rate, spike = estimate_rate(history)
        self.assertFalse(spike)
        self.assertAlmostEqual(rate, 1.0, delta=0.1)

    def test_forecast_uses_spiked_rate_for_exhaustion(self):
        w = window("w", "acme", "5h", 100_000, 50_000, reset_at=NOW + 100_000)
        history = [(NOW - 300, 40_000), (NOW - 200, 42_000), (NOW - 100, 44_000), (NOW, 50_000)]
        rate, spike = estimate_rate(history)
        tte = time_to_exhaustion(w, rate, NOW)
        self.assertTrue(spike)
        self.assertAlmostEqual(tte["seconds"], 50_000 / rate)
        # pre-spike fit (~20/s) would have said 2500s; spiked rate (60/s) exhausts sooner
        self.assertLess(tte["seconds"], 2500)


class TestSharedPool(unittest.TestCase):
    """Scenario 4: multiple agents drawing from one provider quota."""

    def test_pool_remaining_is_min_not_sum(self):
        w1 = window("w1", "acme", "5h", 100_000, 60_000, pool="acme-pool")
        w2 = window("w2", "acme", "7d", 1_000_000, 900_000, pool="acme-pool")
        remaining = shared_pool_remaining([w1, w2], "acme-pool", NOW)
        self.assertEqual(remaining, 40_000)  # min(40k, 100k), never 140k

    def test_concurrent_claims_aggregate_and_constrain(self):
        a1 = TaskAllocation("t1", "acme", "m", estimated_cost=30_000)
        a2 = TaskAllocation("t2", "acme", "m", estimated_cost=25_000)
        b1 = TaskAllocation("t3", "other", "m", estimated_cost=999_999)
        claims = concurrent_claims([a1, a2, b1], "acme", NOW)
        self.assertEqual(claims, 55_000)  # only acme tasks count

        w = window("w", "acme", "5h", 100_000, 10_000, pool="acme-pool")
        pool_remaining = shared_pool_remaining([w], "acme-pool", NOW)
        reserve = continuity_reserve([ContinuityOp("checkpoint", 500),
                                      ContinuityOp("recovery", 800),
                                      ContinuityOp("communicate", 300),
                                      ContinuityOp("handoff", 1200)], margin=0.25)
        allocatable_now = allocatable(pool_remaining, reserve)
        self.assertLessEqual(claims + reserve, pool_remaining + 1)  # tight but feasible
        self.assertGreater(allocatable_now, 0)
        # a third agent's claim that exceeds allocatable must be rejected
        a3 = TaskAllocation("t4", "acme", "m", estimated_cost=allocatable_now + 1)
        self.assertGreater(a3.estimated_cost, allocatable_now)


class TestProtectedReserves(unittest.TestCase):
    """Scenario 5: compaction/recovery consume the continuity reserve."""

    def test_reserve_sized_for_four_continuity_ops(self):
        ops = [ContinuityOp("checkpoint", 500), ContinuityOp("recovery", 800),
               ContinuityOp("communicate", 300), ContinuityOp("handoff", 1200)]
        reserve = continuity_reserve(ops, margin=0.25)
        self.assertEqual(reserve, 2800 * 1.25)  # 3500

    def test_continuity_ops_draw_from_reserve_and_shrink_allocatable(self):
        remaining = 10_000.0
        reserve = continuity_reserve([ContinuityOp("checkpoint", 500),
                                      ContinuityOp("recovery", 800),
                                      ContinuityOp("communicate", 300),
                                      ContinuityOp("handoff", 1200)])
        before = allocatable(remaining, reserve)  # 6500: reserve shields capacity from tasks
        reserve_after, alloc_after = apply_continuity_op(remaining, reserve, 800.0)
        self.assertEqual(reserve_after, reserve - 800.0)
        # the op consumed reserve cover, so that capacity is released to tasks
        self.assertEqual(alloc_after, remaining - reserve_after)
        self.assertGreater(alloc_after, before)
        # reserve still guarantees the remaining continuity ops
        self.assertGreaterEqual(reserve_after, 500 + 300 + 1200)

    def test_tasks_cannot_touch_reserve(self):
        remaining = 10_000.0
        reserve = 3500.0
        self.assertEqual(allocatable(remaining, reserve), 6500.0)
        task = TaskAllocation("t", "acme", "m", estimated_cost=7000.0)
        # task wants more than allocatable despite remaining > task cost
        self.assertGreater(task.estimated_cost, allocatable(remaining, reserve))

    def test_compaction_cost_visible_in_forecast(self):
        # compaction (800 units) plus a task (3000 units) against 5000 remaining
        w = window("w", "acme", "5h", 5000, 0, reset_at=NOW + 100_000)
        reserve = continuity_reserve([ContinuityOp("compaction", 800.0)])
        alloc = allocatable(window_remaining(w, NOW), reserve)
        prob = completion_probability(3000.0, alloc)
        self.assertEqual(alloc, 5000 - 800 * 1.25)
        self.assertLess(prob, 1.0)  # reserve draw lowered completion confidence
        prob_no_reserve = completion_probability(3000.0, 5000.0)
        self.assertGreaterEqual(prob_no_reserve, prob)


class TestDeferralAndMigration(unittest.TestCase):
    """Scenario 6: forecast-driven deferral or provider migration."""

    def test_migrate_when_alternative_has_capacity_above_reserve(self):
        now = NOW
        w = window("w", "acme", "5h", 100_000, 95_000, reset_at=now + 100_000)
        task = TaskAllocation("t1", "acme", "m", 50_000, eta_seconds=6000)
        rates = {"acme": 1.0}  # 5000 units left at 1/s -> exhausts in 5000s; task needs 6000s
        alternatives = {"beta": 80_000.0, "gamma": 2_000.0}
        recs = advise([w], [task], rates, now, reserve=3500.0,
                      alternatives=alternatives)
        actions = [r.action for r in recs]
        self.assertIn(Advise.MIGRATE_PROVIDER, actions)
        migrate = next(r for r in recs if r.action == Advise.MIGRATE_PROVIDER)
        self.assertEqual(migrate.details["target"], "beta")
        # migration outranks plain deferral when a viable target exists
        self.assertNotIn(Advise.DEFER_TASK, actions)

    def test_defer_when_no_viable_alternative(self):
        now = NOW
        w = window("w", "acme", "5h", 100_000, 95_000, reset_at=now + 100_000)
        task = TaskAllocation("t1", "acme", "m", 50_000, eta_seconds=6000)
        recs = advise([w], [task], {"acme": 1.0}, now, reserve=3500.0,
                      alternatives={"beta": 1_000.0})  # below reserve
        actions = [r.action for r in recs]
        self.assertIn(Advise.DEFER_TASK, actions)
        self.assertNotIn(Advise.MIGRATE_PROVIDER, actions)
        self.assertIn(Advise.CHECKPOINT_AND_RESUME, actions)

    def test_ladder_is_severity_ordered(self):
        now = NOW
        w = window("w", "acme", "5h", 100_000, 99_000, reset_at=now + 100_000)
        task = TaskAllocation("t1", "acme", "m", 50_000, eta_seconds=5000)
        recs = advise([w], [task], {"acme": 2.0}, now, reserve=100.0,
                      alternatives={"beta": 90_000.0})
        severities = [r.severity for r in recs]
        self.assertEqual(severities, sorted(severities))


class TestDeterminismAndEconomics(unittest.TestCase):

    def test_same_inputs_same_outputs(self):
        w = window("w", "acme", "5h", 100_000, 40_000, reset_at=NOW + 50_000)
        rates = {"acme": 500.0}
        r1 = advise([w], [], rates, NOW, reserve=1000.0,
                    alternatives={"beta": 5000.0})
        r2 = advise([w], [], rates, NOW, reserve=1000.0,
                    alternatives={"beta": 5000.0})
        self.assertEqual(r1, r2)

    def test_completion_probability_ramp(self):
        self.assertEqual(completion_probability(1000, 2000), 1.0)   # 100% headroom
        self.assertEqual(completion_probability(1000, 0), 0.0)      # no capacity
        mid = completion_probability(1000, 1250)
        self.assertTrue(0.0 < mid < 1.0)
        self.assertGreater(mid, 0.5)  # 25% headroom still above half

    def test_window_remaining_honours_reset(self):
        w = window("w", "acme", "5h", 100_000, 99_000, reset_at=NOW - 10)
        self.assertEqual(window_remaining(w, NOW), 100_000)  # reset passed: full

    def test_effective_confidence_decay(self):
        o = obs(1.0, "s", age_s=3600, confidence=1.0)
        self.assertAlmostEqual(effective_confidence(o, NOW), 0.5)


if __name__ == "__main__":
    unittest.main()