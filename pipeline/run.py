"""Scheduled entry point for the Mental Models data and Pages workflows."""

import argparse
import logging
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("morning", "refresh", "pregame_guard", "grade", "audit", "publish", "validate"))
    parser.add_argument("--state", type=Path, default=Path("state"))
    parser.add_argument("--site", type=Path, default=Path("dist"))
    parser.add_argument("--active-only", action="store_true", help="Refresh only games near their start time")
    args = parser.parse_args()
    if args.active_only and args.stage != "refresh":
        parser.error("--active-only requires the refresh stage")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.stage in {"publish", "validate"}:
        from pipeline.publish import publish, validate

        operation = publish if args.stage == "publish" else validate
        operation(args.state, args.site)
        return
    from pipeline.stages import Pipeline

    pipeline = Pipeline(args.state)
    if args.stage == "refresh":
        pipeline.refresh(active_only=args.active_only)
    else:
        getattr(pipeline, args.stage)()


if __name__ == "__main__":
    main()
