/**
 * src/models/registry.js - Modular 6-Sport Engine Registry (V3.6)
 * Defines active status, markets, and exact Game-Line & Player-Prop subcategories for every sport.
 */

export const SPORT_REGISTRY = [
  {
    id: "NBA",
    name: "NBA",
    active: true,
    markets: ["ML", "Spread", "Total", "Player Props"],
    subcats: {
      lines: ["ML", "Spread", "Total"],
      props: ["PTS", "REB", "AST", "3PM", "PRA", "DD", "TD"]
    },
    modelDesc: "SOS Ridge Ratings + 260-Game Rolling Props + Injury Shocks + Category Self-Learning",
    color: "#F97316"
  },
  {
    id: "MCBB",
    name: "MCBB",
    active: true,
    markets: ["ML", "Spread", "Total"],
    subcats: {
      lines: ["ML", "Spread", "Total"],
      props: []
    },
    modelDesc: "D1 Sparse Ridge SOS Efficiency + Neutral-Site Aware + Game Lines Only",
    color: "#3B82F6"
  },
  {
    id: "NHL",
    name: "NHL",
    active: true,
    markets: ["ML", "Spread", "Total", "Player Props"],
    subcats: {
      lines: ["ML", "Spread", "Total"],
      props: ["SOG", "Goals", "Assists", "Points", "Saves"]
    },
    modelDesc: "Bivariate Poisson Goals + SOS Ratings + Goalie GSAA + Skater/Goalie Props",
    color: "#38BDF8"
  },
  {
    id: "NFL",
    name: "NFL",
    active: true,
    markets: ["ML", "Spread", "Total", "Player Props"],
    subcats: {
      lines: ["ML", "Spread", "Total"],
      props: ["Pass Yds", "Rush Yds", "Rec Yds", "Receptions", "Anytime TD"]
    },
    modelDesc: "SOS Ridge + Key-Number Spreads + Injury Shocks + Gamma Yards / Poisson TD Props",
    color: "#22C55E"
  },
  {
    id: "CFB",
    name: "CFB",
    active: true,
    markets: ["ML", "Spread", "Total"],
    subcats: {
      lines: ["ML", "Spread", "Total"],
      props: []
    },
    modelDesc: "FBS Sparse Ridge SOS + Neutral Bowl/CFP Aware + Game Lines Only",
    color: "#F43F5E"
  },
  {
    id: "TENNIS",
    name: "Tennis",
    active: true,
    markets: ["ML"],
    subcats: {
      lines: ["ML"],
      props: []
    },
    modelDesc: "ATP & WTA Surface Elo (Hard/Clay/Grass) + Exact Bo5 Markov (ML Only)",
    color: "#A3E635"
  }
];
