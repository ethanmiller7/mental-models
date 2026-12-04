"""Export matched archive forecasts for an independent statistics check."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

from pipeline.ledger.journal import Journal, ledger_rows
from pipeline.ledger.metrics import FORECASTS, health


def export(state: Path, output: Path) -> None:
    journal = Journal(state)
    rows = []
    for frozen in journal.scan("frozen"):
        game = frozen["game"]
        rows.extend(ledger_rows(frozen, journal.grades(game), journal.at("closing", game)))

    with (output / "probabilities.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(("sport", "forecast", "outcome", "probability"))
        for row in rows:
            forecasts = row.get("forecasts", {})
            if (row.get("primary") and row.get("grade") in {"WIN", "LOSS"}
                    and all(forecasts.get(name) is not None for name in FORECASTS)):
                for name in FORECASTS:
                    writer.writerow((row["sport"], name, int(row["grade"] == "WIN"), forecasts[name]))

    with (output / "summary.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(("sport", "forecast", "n", "brier", "log_loss"))
        for sport, metrics in health(rows, {}).items():
            for name, variant in metrics["forecasts"].items():
                if variant["n"]:
                    writer.writerow((sport, name, variant["n"], variant["brier"], variant["log_loss"]))


if __name__ == "__main__":
    export(Path(sys.argv[1]), Path(sys.argv[2]))
