/**
 * src/models/registry.js - Modular 6-Sport Engine Registry (V3.3)
 */

export const SPORT_REGISTRY = [
  {
    id: "NBA",
    name: "NBA",
    active: true,
    markets: ["ML", "Spread", "Total", "Player Props"],
    modelDesc: "Calibrated Bottom-Up Ratings + Bayesian Market Shrinkage + Full-Roster Props + Injury Shocks",
    color: "#F97316"
  },
  {
    id: "MCBB",
    name: "MCBB",
    active: false,
    markets: ["ML", "Spread", "Total"],
    modelDesc: "Plug-in Ready · College Game Lines Only (SOS Efficiency & Tempo)",
    color: "#3B82F6"
  },
  {
    id: "NHL",
    name: "NHL",
    active: false,
    markets: ["ML", "Spread", "Total", "Player Props"],
    modelDesc: "Plug-in Ready · Poisson Goals + Goalie GSAx + SOG Props",
    color: "#38BDF8"
  },
  {
    id: "NFL",
    name: "NFL",
    active: false,
    markets: ["ML", "Spread", "Total", "Player Props"],
    modelDesc: "Plug-in Ready · Key-Number Spreads + Gamma Yards / Poisson TD Props",
    color: "#22C55E"
  },
  {
    id: "CFB",
    name: "CFB",
    active: false,
    markets: ["ML", "Spread", "Total"],
    modelDesc: "Plug-in Ready · College Game Lines Only (EPA & Key Numbers)",
    color: "#F43F5E"
  },
  {
    id: "TENNIS",
    name: "Tennis",
    active: false,
    markets: ["ML"],
    modelDesc: "Plug-in Ready · Surface Elo + Hold/Break Markov (ML Only)",
    color: "#A3E635"
  }
];
