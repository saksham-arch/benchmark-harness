import argparse
import importlib
from typing import Callable

from .runner import run


def load_target(specification: str) -> Callable[[], object]:
    try:
        module_name, attribute = specification.split(":", maxsplit=1)
    except ValueError as error:
        raise ValueError("target must use module:function syntax") from error
    if not module_name or not attribute or any(
        not part for part in attribute.split(".")
    ):
        raise ValueError("target must use module:qualified.function syntax")
    target = importlib.import_module(module_name)
    for part in attribute.split("."):
        target = getattr(target, part)
    if not callable(target):
        raise TypeError("target must be callable")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark a zero-argument Python callable")
    parser.add_argument("target", help="module:function")
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--operations-per-sample", type=int, default=1)
    parser.add_argument("--disable-gc", action="store_true")
    parser.add_argument("--collect-before-sample", action="store_true")
    parser.add_argument("--pause-seconds", type=float, default=0)
    parser.add_argument("--setup-target", help="module:function to call before each sample")
    parser.add_argument("--teardown-target", help="module:function to call after each sample")
    args = parser.parse_args()
    result = run(
        load_target(args.target),
        warmups=args.warmups,
        iterations=args.iterations,
        operations_per_sample=args.operations_per_sample,
        disable_gc=args.disable_gc,
        collect_before_sample=args.collect_before_sample,
        pause_seconds=args.pause_seconds,
        setup=load_target(args.setup_target) if args.setup_target else None,
        teardown=load_target(args.teardown_target) if args.teardown_target else None,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
