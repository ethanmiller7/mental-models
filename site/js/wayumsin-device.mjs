import {WAYUMSIN_INTENT_INSTRUCTIONS, WAYUMSIN_INTENTS} from "./wayumsin-facts.mjs";

const modelOptions = {expectedInputs: [{type: "text", languages: ["en"]}],
  expectedOutputs: [{type: "text", languages: ["en"]}]};

export async function deviceAvailability() {
  try {
    return await globalThis.LanguageModel?.availability(modelOptions) ?? "unavailable";
  } catch {
    return "unavailable";
  }
}

export async function enableDeviceModel(report, signal) {
  const session = await globalThis.LanguageModel.create({...modelOptions, signal, monitor(monitor) {
    monitor.addEventListener("downloadprogress", ({loaded}) => {
      if (Number.isFinite(loaded)) report(Math.round(Math.max(0, Math.min(1, loaded)) * 100));
    });
  }});
  session.destroy();
}

function words(value) {
  return String(value ?? "").toLowerCase().match(/[a-z0-9]+/g) ?? [];
}

export async function routeOnDevice(question, props, signal) {
  if (await deviceAvailability() !== "available" || signal.aborted) return null;
  const asked = new Set(words(question));
  const matching = props.filter((prop) => words(prop.player).some((word) => word.length >= 3 && asked.has(word)))
    .slice(0, 20).map(({id, label}) => ({id, label}));
  const properties = {intent: {type: "string", enum: [...WAYUMSIN_INTENTS, "unknown"]}};
  if (matching.length) properties.marketId = {type: "string", enum: matching.map(({id}) => id)};
  let session;
  try {
    session = await globalThis.LanguageModel.create({...modelOptions, signal});
    const output = await session.prompt(`${WAYUMSIN_INTENT_INSTRUCTIONS} Include marketId in the same object when a listed prop is clearly requested.\n\n${JSON.stringify({question, props: matching})}`, {
      responseConstraint: {type: "object", properties, required: ["intent"], additionalProperties: false}, signal,
    });
    const result = JSON.parse(output);
    if (!WAYUMSIN_INTENTS.includes(result?.intent)) return null;
    const marketId = result.intent === "prop" && matching.some(({id}) => id === result.marketId) ? result.marketId : undefined;
    return {intent: result.intent, marketId};
  } catch {
    return null;
  } finally {
    session?.destroy();
  }
}
