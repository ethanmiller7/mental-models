from dataclasses import dataclass


@dataclass(frozen=True)
class SportSettings:
    recency_days: int
    team_penalty: float
    sparse_conference_penalty: float
    minimum_history: int
    final_buffer_hours: int
    natural_pace: float
    pace_unit: str
    min_sd: float
    max_sd: float
    context_prior_samples: float
    base_scoring: tuple[float, ...] = ()

    @property
    def football(self):
        return self.pace_unit == "drives"


# These tune regularization and sampling support. Actual means, variances and
# team strengths are estimated from the games available as of the forecast.
SPORTS = {
    "NFL": SportSettings(200, 12, 0, 96, 5, 10.7, "drives", 7.0, 20, 85,
                         (0.654, 0.002, 0.147, 0.014, 0.180, 0.003)),
    "NBA": SportSettings(170, 13, 0, 180, 3, 99.0, "possessions", 8.0, 24, 100),
    "CFB": SportSettings(205, 20, 15, 125, 5, 11.5, "drives", 8.0, 30, 145,
                         (0.632, 0.002, 0.121, 0.015, 0.226, 0.004)),
    "CBB": SportSettings(135, 15, 12, 150, 3, 68.0, "possessions", 7.0, 25, 115),
    "WCBB": SportSettings(155, 19, 15, 150, 3, 69.0, "possessions", 8.0, 29, 130),
}
SPORT_ALIASES = {"MCBB": "CBB", "NCAAM": "CBB", "NCAAW": "WCBB"}
