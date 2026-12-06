import {finite, normalizedTier} from "./data.mjs";

export const RESULT_SIGNALS = [
  {id: "caution", label: "Caution"},
  {id: "negative_edge_favorite", label: "Model above 50% · Negative edge"},
  {id: "positive_edge_underdog", label: "Model below 50% · Positive edge"},
];

export function matchesResultSignal(row, signal) {
  const {model, edge, tier} = row;
  if (!finite(model) || model < 0 || model > 1) return false;
  if (signal === "caution") return normalizedTier(tier).trim() === "CAUTION";
  if (!finite(edge)) return false;
  if (signal === "negative_edge_favorite") return model > .5 && edge < 0;
  return signal === "positive_edge_underdog" && model < .5 && edge > 0;
}

export function resultSignalRecords(index, sport, mode, signal) {
  return index?.result_signals?.[sport]?.[mode]?.[signal];
}
