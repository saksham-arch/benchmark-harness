import gc
import io
import json
import sys
import unittest
from types import ModuleType
from unittest.mock import patch

from benchmark_harness import run
from benchmark_harness.__main__ import load_target, main


class FakeClock:
    def __init__(self, values: list[int]) -> None:
        self._values = iter(values)

    def __call__(self) -> int:
        return next(self._values)


class RunnerTests(unittest.TestCase):
    def test_collects_after_setup_before_each_measured_batch(self) -> None:
        events: list[str] = []
        ticks = iter([0, 2, 3, 5])

        def clock() -> int:
            events.append("clock")
            return next(ticks)

        with patch("benchmark_harness.runner.gc.collect", side_effect=lambda: events.append("collect")) as collect:
            result = run(
                lambda: events.append("operation"),
                setup=lambda: events.append("setup"),
                warmups=1,
                iterations=2,
                collect_before_sample=True,
                clock=clock,
            )

        self.assertEqual(result.samples_ns, (2, 2))
        self.assertEqual(
            events,
            ["setup", "operation", "setup", "collect", "clock", "operation", "clock",
             "setup", "collect", "clock", "operation", "clock"],
        )
        self.assertEqual(collect.call_count, 2)
        self.assertTrue(json.loads(result.to_json())["collect_before_sample"])

    def test_disables_gc_only_during_measured_operations(self) -> None:
        original_state = gc.isenabled()
        states: list[bool] = []
        try:
            result = run(
                lambda: states.append(gc.isenabled()),
                warmups=1,
                iterations=2,
                disable_gc=True,
                clock=FakeClock([0, 2, 3, 5]),
            )
            self.assertEqual(states, [original_state, False, False])
            self.assertEqual(gc.isenabled(), original_state)
            self.assertTrue(json.loads(result.to_json())["disable_gc"])
        finally:
            if original_state:
                gc.enable()
            else:
                gc.disable()

    def test_restores_gc_after_failed_measured_operation(self) -> None:
        original_state = gc.isenabled()

        def fail() -> None:
            self.assertFalse(gc.isenabled())
            raise RuntimeError("operation failed")

        try:
            with self.assertRaisesRegex(RuntimeError, "operation failed"):
                run(fail, warmups=0, disable_gc=True)
            self.assertEqual(gc.isenabled(), original_state)
        finally:
            if original_state:
                gc.enable()
            else:
                gc.disable()

    def test_runs_warmups_and_records_samples(self) -> None:
        calls = 0

        def operation() -> None:
            nonlocal calls
            calls += 1

        result = run(
            operation,
            warmups=2,
            iterations=3,
            clock=FakeClock([0, 10, 20, 35, 50, 80]),
        )
        self.assertEqual(calls, 5)
        self.assertEqual(result.samples_ns, (10, 15, 30))
        self.assertEqual(result.median_ns, 15)
        self.assertEqual(result.p95_ns, 30)
        self.assertEqual(result.median_absolute_deviation_ns, 5)
        self.assertEqual(result.relative_median_absolute_deviation, 1 / 3)
        payload = json.loads(result.to_json())
        self.assertEqual(payload["iterations"], 3)
        self.assertEqual(payload["relative_median_absolute_deviation"], 1 / 3)

    def test_validates_configuration(self) -> None:
        with self.assertRaises(ValueError):
            run(lambda: None, warmups=-1)
        with self.assertRaises(ValueError):
            run(lambda: None, iterations=0)
        with self.assertRaises(ValueError):
            run(lambda: None, operations_per_sample=0)
        for pause in (-1, float("nan"), float("inf")):
            with self.subTest(pause=pause), self.assertRaises(ValueError):
                run(lambda: None, pause_seconds=pause)

    def test_pauses_between_measured_samples_after_teardown(self) -> None:
        events: list[str] = []
        result = run(
            lambda: events.append("operation"),
            warmups=1,
            iterations=3,
            pause_seconds=0.25,
            teardown=lambda: events.append("teardown"),
            sleeper=lambda seconds: events.append(f"pause {seconds}"),
            clock=FakeClock([0, 2, 3, 5, 6, 9]),
        )

        self.assertEqual(result.samples_ns, (2, 2, 3))
        self.assertEqual(
            events,
            [
                "operation", "teardown",
                "operation", "teardown", "pause 0.25",
                "operation", "teardown", "pause 0.25",
                "operation", "teardown",
            ],
        )

    def test_loads_callable_target(self) -> None:
        target = load_target("json:loads")
        self.assertTrue(callable(target))

    def test_loads_qualified_callable_target(self) -> None:
        from pathlib import Path

        self.assertEqual(load_target("pathlib:Path.cwd")(), Path.cwd())

    def test_cli_runs_setup_and_teardown_around_each_sample(self) -> None:
        events: list[str] = []
        fixture = ModuleType("benchmark_cli_fixture")
        fixture.prepare = lambda: events.append("setup")
        fixture.operate = lambda: events.append("operation")
        fixture.cleanup = lambda: events.append("teardown")
        argv = [
            "benchmark_harness",
            "benchmark_cli_fixture:operate",
            "--warmups", "1",
            "--iterations", "2",
            "--operations-per-sample", "2",
            "--setup-target", "benchmark_cli_fixture:prepare",
            "--teardown-target", "benchmark_cli_fixture:cleanup",
        ]
        output = io.StringIO()
        with patch.dict(sys.modules, {fixture.__name__: fixture}), patch.object(
            sys, "argv", argv
        ), patch("sys.stdout", output):
            main()

        self.assertEqual(
            events,
            ["setup", "operation", "operation", "teardown"] * 3,
        )
        self.assertEqual(json.loads(output.getvalue())["iterations"], 2)

    def test_rejects_invalid_target_specification(self) -> None:
        for specification in (
            "missing_separator",
            "pathlib:",
            "pathlib:Path.",
            ":Path",
        ):
            with self.subTest(specification=specification), self.assertRaises(ValueError):
                load_target(specification)

    def test_runs_setup_before_each_iteration_outside_timing(self) -> None:
        events: list[str] = []

        def setup() -> None:
            events.append("setup")

        def operation() -> None:
            events.append("operation")

        result = run(
            operation,
            warmups=1,
            iterations=2,
            setup=setup,
            clock=FakeClock([0, 5, 10, 15]),
        )
        self.assertEqual(
            events,
            ["setup", "operation", "setup", "operation", "setup", "operation"],
        )
        self.assertEqual(result.samples_ns, (5, 5))

    def test_batches_short_operations_and_reports_normalized_samples(self) -> None:
        calls = 0

        def operation() -> None:
            nonlocal calls
            calls += 1

        result = run(
            operation,
            warmups=1,
            iterations=2,
            operations_per_sample=4,
            clock=FakeClock([0, 20, 30, 42]),
        )

        self.assertEqual(calls, 12)
        self.assertEqual(result.operations_per_sample, 4)
        self.assertEqual(result.samples_ns, (20, 12))
        self.assertEqual(result.samples_ns_per_operation, (5.0, 3.0))
        self.assertEqual(result.median_ns_per_operation, 4.0)
        self.assertEqual(result.mean_ns_per_operation, 4.0)
        self.assertEqual(result.p95_ns, 20)
        self.assertEqual(result.p95_ns_per_operation, 5.0)
        self.assertEqual(result.median_absolute_deviation_ns, 4.0)
        self.assertEqual(result.median_absolute_deviation_ns_per_operation, 1.0)
        self.assertEqual(result.relative_median_absolute_deviation, 0.25)
        self.assertEqual(result.operations_per_second, 250_000_000)
        payload = json.loads(result.to_json())
        self.assertEqual(payload["operations_per_sample"], 4)
        self.assertEqual(payload["samples_ns_per_operation"], [5.0, 3.0])
        self.assertEqual(payload["median_ns_per_operation"], 4.0)
        self.assertEqual(payload["mean_ns_per_operation"], 4.0)
        self.assertEqual(payload["p95_ns_per_operation"], 5.0)
        self.assertEqual(payload["median_absolute_deviation_ns"], 4.0)
        self.assertEqual(
            payload["median_absolute_deviation_ns_per_operation"],
            1.0,
        )
        self.assertEqual(payload["operations_per_second"], 250_000_000)

    def test_zero_median_has_no_relative_dispersion(self) -> None:
        result = run(
            lambda: None,
            warmups=0,
            iterations=2,
            clock=FakeClock([0, 0, 0, 0]),
        )

        self.assertIsNone(result.relative_median_absolute_deviation)
        self.assertIsNone(result.operations_per_second)
        self.assertIsNone(
            json.loads(result.to_json())["relative_median_absolute_deviation"]
        )
        self.assertIsNone(json.loads(result.to_json())["operations_per_second"])

    def test_runs_teardown_after_each_sample_outside_timing(self) -> None:
        events: list[str] = []

        def setup() -> None:
            events.append("setup")

        def operation() -> None:
            events.append("operation")

        def teardown() -> None:
            events.append("teardown")

        run(
            operation,
            warmups=1,
            iterations=2,
            setup=setup,
            teardown=teardown,
            clock=FakeClock([0, 5, 10, 15]),
        )

        self.assertEqual(
            events,
            [
                "setup",
                "operation",
                "teardown",
                "setup",
                "operation",
                "teardown",
                "setup",
                "operation",
                "teardown",
            ],
        )

    def test_runs_teardown_when_operation_fails(self) -> None:
        teardown_calls = 0

        def fail() -> None:
            raise RuntimeError("operation failed")

        def teardown() -> None:
            nonlocal teardown_calls
            teardown_calls += 1

        with self.assertRaisesRegex(RuntimeError, "operation failed"):
            run(fail, warmups=1, teardown=teardown)
        self.assertEqual(teardown_calls, 1)

    def test_runs_teardown_when_setup_fails(self) -> None:
        events: list[str] = []

        def fail_setup() -> None:
            events.append("setup")
            raise RuntimeError("setup failed")

        with self.assertRaisesRegex(RuntimeError, "setup failed"):
            run(
                lambda: events.append("operation"),
                warmups=0,
                setup=fail_setup,
                teardown=lambda: events.append("teardown"),
            )
        self.assertEqual(events, ["setup", "teardown"])


if __name__ == "__main__":
    unittest.main()
