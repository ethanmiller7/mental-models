"""Capture forecast backups separately from the authoritative ledger writer."""

import argparse
import json
import logging
import subprocess
from datetime import timedelta
from pathlib import Path

from pipeline.common import day, instant, now, read_json, stamp, write_json
from pipeline.ledger.journal import (
    FREEZE_LEAD, MAX_CANDIDATE_AGE, Journal, game_key, validated_pregame_backup,
)
from pipeline.ledger.observations import pregame_start

LOG = logging.getLogger(__name__)
BRANCH = "pregame-candidates"
REMOTE_REF = f"refs/remotes/origin/{BRANCH}"
PREPARE_AHEAD = timedelta(minutes=12)
FETCH_INTERVAL = timedelta(seconds=30)


class GitPregameBackup:
    """Read the separate backup ref on demand, only for an otherwise missed game."""

    def __init__(self):
        self._last_fetch = None
        self._root = Path(__file__).resolve().parents[1]

    def _git(self, *args):
        try:
            return subprocess.run(["git", *args], cwd=self._root, timeout=12,
                                  capture_output=True, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            LOG.warning("Pregame backup unavailable: %s", error)
            return None

    def __call__(self, key, observed):
        if self._last_fetch is None or observed - self._last_fetch >= FETCH_INTERVAL:
            self._last_fetch = observed
            self._git("fetch", "--quiet", "--no-tags", "--depth=1", "origin", f"+refs/heads/{BRANCH}:{REMOTE_REF}")
        result = self._git("show", f"{REMOTE_REF}:candidates/{key}.json")
        if result is None or result.returncode:
            return None
        try:
            return json.loads(result.stdout)
        except (UnicodeError, ValueError):
            LOG.warning("Unreadable pregame backup for %s", key)
            return None


def _upcoming(state, checked):
    slate = read_json(state / "working" / "slate.json", {})
    if slate.get("date") != str(day(checked)):
        return []
    return [game for game in slate.get("games", ()) if game["status"] == "upcoming" and day(game["start"]) == day(checked)]


def _should_prepare(games, journal, checked):
    for game in games:
        cutoff = pregame_start(game) - FREEZE_LEAD
        if (checked < cutoff and cutoff - MAX_CANDIDATE_AGE <= checked + PREPARE_AHEAD
                and not journal.at("frozen", game)):
            return True
    return False


def _restore_candidates(games, journal, output):
    """Reuse earlier verified backups in this scratch run to avoid duplicate work."""
    for game in games:
        envelope = read_json(output / f"{game_key(game)}.json")
        candidate = validated_pregame_backup(game, envelope)
        if candidate is None:
            continue
        path = journal.working("candidates", game)
        previous = read_json(path, {})
        if previous.get("scheduled_start") == game["start"] and previous.get("captured_at", "") >= candidate["captured_at"]:
            continue
        write_json(path, candidate)
        if supplement := envelope.get("paper_depth"):
            write_json(journal.working("paper_depth", game), supplement)


def _export_candidates(games, journal, output, started):
    count = 0
    for game in games:
        candidate = read_json(journal.working("candidates", game))
        envelope = {"schema": 1, "candidate": candidate}
        if validated_pregame_backup(game, envelope) is None or candidate["ready_at"] < stamp(started):
            continue
        path = output / f"{game_key(game)}.json"
        previous = validated_pregame_backup(game, read_json(path))
        if previous is not None and previous["captured_at"] > candidate["captured_at"]:
            continue
        if supplement := journal.candidate_paper_depth(game, candidate):
            envelope["paper_depth"] = supplement
        count += write_json(path, envelope)
    return count


def capture(state, output):
    from pipeline.stages import Pipeline

    started = now()
    pipeline = Pipeline(state)
    games = _upcoming(state, started)
    if _should_prepare(games, pipeline.journal, started):
        _restore_candidates(games, pipeline.journal, output)
        pipeline.pregame_guard()
        count = _export_candidates(games, pipeline.journal, output, started)
        LOG.info("Exported %d completed pregame backup forecasts", count)
    oldest = day(started) - timedelta(days=2)
    for path in output.glob("*/*.json"):
        record = read_json(path, {})
        scheduled = (record.get("candidate") or {}).get("scheduled_start")
        if scheduled and day(scheduled) < oldest:
            path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("check", "capture"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.stage == "check":
        checked = now()
        print("true" if _should_prepare(_upcoming(args.state, checked), Journal(args.state), checked) else "false")
        return
    if args.output is None:
        parser.error("--output is required for capture")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    capture(args.state, args.output)


if __name__ == "__main__":
    main()
