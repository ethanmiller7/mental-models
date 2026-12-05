import {WAYUMSIN_SITE, WAYUMSIN_INTENT_INSTRUCTIONS, guessWayumsinIntent, parseWayumsinIntent, resolveWayumsin, validateWayumsinRequest} from "../site/js/wayumsin-facts.mjs";

const WEB_ORIGIN = "https://ethanmiller7.github.io";
const MODEL = "@cf/google/gemma-4-26b-a4b-it";
// The dashboard bundle may enable this only on the Workers Free plan.
const FREE_DASHBOARD_MODE = false;
const DAILY_AI_LIMIT = 200;
const API_MAX_BYTES = 1536;
const FEED_MAX_BYTES = 1_500_000;
const localRequests = new Map();
let localAICount = 0;
let localAIDay = "";

function json(data, status, cors = WEB_ORIGIN) {
  return Response.json(data, {status, headers: {
    "access-control-allow-origin": cors,
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "vary": "Origin",
  }});
}

async function readBounded(response, maxBytes) {
  if (!response.body || Number(response.headers.get("content-length")) > maxBytes) return null;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let text = "";
  let size = 0;
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) return JSON.parse(text + decoder.decode());
      size += value.byteLength;
      if (size > maxBytes) {
        await reader.cancel();
        return null;
      }
      text += decoder.decode(value, {stream: true});
    }
  } catch {
    return null;
  }
}

async function feed(path, fetcher) {
  try {
    const response = await fetcher(new URL(path, WAYUMSIN_SITE), {
      redirect: "error",
      signal: AbortSignal.timeout(3500),
      cf: {cacheTtl: 30, cacheEverything: true},
      headers: {accept: "application/json"},
    });
    return response.ok ? await readBounded(response, FEED_MAX_BYTES) : null;
  } catch {
    return null;
  }
}

function localLimit(key, minute) {
  if (localRequests.size >= 1000) {
    for (const [address, entry] of localRequests) if (entry.minute !== minute) localRequests.delete(address);
    if (!localRequests.has(key) && localRequests.size >= 1000) return false;
  }
  const previous = localRequests.get(key);
  const count = previous?.minute === minute ? previous.count + 1 : 1;
  localRequests.set(key, {minute, count});
  return count <= 6;
}

async function requestAllowed(env, request, now) {
  const key = request.headers.get("CF-Connecting-IP") || "unknown";
  if (!localLimit(key, Math.floor(now / 60_000))) return false;
  try {
    return !env.RATE || (await env.RATE.limit({key})).success;
  } catch {
    return false;
  }
}

async function canAskAI(env, now, freeDashboard) {
  if (!env.AI) return false;
  try {
    if (env.BUDGET) {
      const budget = env.BUDGET.get(env.BUDGET.idFromName("wayumsin-daily"));
      const result = await budget.fetch("https://budget.internal/ask", {method: "POST", signal: AbortSignal.timeout(1000)});
      return result.ok;
    }
    if (!freeDashboard) return false;
    // The Free plan's daily inference ceiling bounds all isolates combined.
    const day = new Date(now).toISOString().slice(0, 10);
    if (day !== localAIDay) {
      localAICount = 0;
      localAIDay = day;
    }
    if (localAICount >= 40) return false;
    localAICount += 1;
    return true;
  } catch {
    return false;
  }
}

async function classifyAi(env, input, now, freeDashboard) {
  if (input.intent || !(await canAskAI(env, now, freeDashboard))) return null;
  let timer;
  try {
    const answer = await Promise.race([
      env.AI.run(MODEL, {
        messages: [{role: "system", content: WAYUMSIN_INTENT_INSTRUCTIONS}, {role: "user", content: input.question}],
        max_completion_tokens: 32,
        temperature: 0,
        chat_template_kwargs: {enable_thinking: false},
      }),
      new Promise((resolve) => { timer = setTimeout(() => resolve(null), 5500); }),
    ]);
    return parseWayumsinIntent(answer?.response ?? answer?.choices?.[0]?.message?.content);
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function serveWayumsin(request, env, {fetcher = fetch, now = Date.now(), freeDashboard = FREE_DASHBOARD_MODE} = {}) {
  if (request.headers.get("Origin") !== WEB_ORIGIN) return json({error: "Open Wayumsin from Mental Models."}, 403, "null");
  if (new URL(request.url).pathname !== "/ask") return json({error: "Endpoint not found."}, 404);
  if (request.method === "OPTIONS") return new Response(null, {status: 204, headers: {
    "access-control-allow-origin": WEB_ORIGIN,
    "access-control-allow-methods": "POST, OPTIONS",
    "access-control-allow-headers": "Content-Type",
    "access-control-max-age": "600",
    "vary": "Origin",
  }});
  if (request.method !== "POST") return json({error: "Wayumsin accepts a JSON POST."}, 405);
  if (request.headers.get("Content-Type")?.split(";")[0]?.trim().toLowerCase() !== "application/json") {
    return json({error: "Wayumsin expects JSON."}, 415);
  }
  const input = validateWayumsinRequest(await readBounded(request, API_MAX_BYTES));
  if (!input) return json({error: "Choose a matchup and enter a question of 400 characters or fewer."}, 400);
  if (!(await requestAllowed(env, request, now))) return json({error: "Wayumsin received several questions. Try again in a minute."}, 429);

  const gamePath = `${input.sport.toLowerCase()}/${input.gameId}.json`;
  const snapshot = await feed(`data/wayumsin/${gamePath}`, fetcher);
  const game = snapshot?.game;
  if (snapshot?.schema !== 1 || String(game?.id) !== input.gameId || game?.sport !== input.sport) {
    return json({error: "The current Wayumsin snapshot is unavailable for this matchup."}, 404);
  }
  const aiIntent = await classifyAi(env, input, now, freeDashboard);
  const intent = aiIntent || input.intent || guessWayumsinIntent(input.question);
  const needsDetail = game.details?.version && ["prop", "movement"].includes(intent);
  const [detail, results] = await Promise.all([
    needsDetail ? feed(`data/matchups/${gamePath}`, fetcher) : null,
    intent === "health" ? feed("data/results.json", fetcher) : null,
  ]);
  const answer = resolveWayumsin({...input, intent}, {game, detail, results, generatedAt: snapshot.generatedAt}, now);
  return json({...answer, mode: aiIntent ? "ai" : "data"}, 200);
}

export class WayumsinBudget {
  constructor(ctx) {
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY, day TEXT NOT NULL, used INTEGER NOT NULL)");
  }

  async fetch(request) {
    if (request.method !== "POST" || new URL(request.url).pathname !== "/ask") return new Response(null, {status: 404});
    const utcDay = new Date().toISOString().slice(0, 10);
    const result = this.sql.exec(`INSERT INTO budget (id, day, used) VALUES (1, ?, 1)
      ON CONFLICT(id) DO UPDATE SET used = CASE WHEN budget.day = excluded.day THEN budget.used + 1 ELSE 1 END,
      day = excluded.day WHERE budget.day <> excluded.day OR budget.used < ? RETURNING used`, utcDay, DAILY_AI_LIMIT);
    return new Response(null, {status: result.toArray().length ? 204 : 429});
  }
}

export default {fetch: (request, env) => serveWayumsin(request, env)};
