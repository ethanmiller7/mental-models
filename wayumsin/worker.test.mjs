import test from "node:test";
import assert from "node:assert/strict";
import {serveWayumsin} from "./worker.mjs";
import {resolveWayumsin, validateWayumsinRequest} from "../site/js/wayumsin-facts.mjs";

const now = Date.parse("2026-12-05T19:00:00Z");
const origin = "https://ethanmiller7.github.io";
const endpoint = "https://wayumsin.example.test/ask";
const input = {sport: "NBA", gameId: "100", question: "Why is the projected score higher than their win chance?"};
const game = {
  sport: "NBA", id: "100", start: "2026-12-06T00:00:00Z", captured_at: "2026-12-05T18:50:00Z",
  away: {name: "Detroit Pistons", abbr: "DET"}, home: {name: "Boston Celtics", abbr: "BOS"},
  projection: {away: 108.5, home: 109.2, total: 217.7, away_win: .54, home_win: .46},
  details: {version: "good", path: "https://untrusted.example/"},
  markets: [{id: "winner", family: "moneyline", sides: [{key: "home", face: .45}, {key: "away", face: .55}]},
    {id: "prop", category: "player_props", player_name: "Jayson Tatum", family: "points", label: "25+ Points", line: 25,
      sides: [{key: "yes", model: .57, face: .55}, {key: "no", model: .43, face: .45}]}],
};
const detail = {
  id: "100", sport: "NBA", version: "good", schema: 1,
  props: {prop: {history: [{status: "played", hit: true}, {status: "dnp", hit: false}, {status: "played", hit: false}, {status: "played", hit: false}, {status: "played", hit: null}]}},
  movement: {model: [["2026-12-05T16:00:00Z", .43, .57], ["2026-12-05T18:50:00Z", .46, .54]],
    polymarket: [["2026-12-05T18:50:00Z", .45, .55]]},
};
const results = {health: {NBA: {families: {moneyline: {raw: {n: 3, brier: .194}, blend: {n: 3, brier: .180}}}}}};
const bundle = {game, detail, results, generatedAt: "2026-12-05T18:59:00Z"};
let requestId = 0;

function request(body, headers = {}) {
  return new Request(endpoint, {method: "POST", headers: {Origin: origin, "Content-Type": "application/json",
    "CF-Connecting-IP": `203.0.113.${++requestId}`, ...headers}, body: JSON.stringify(body)});
}

function fetcher(expected, alternate = {}) {
  return async (url) => {
    assert.equal(url.origin, origin);
    const path = url.pathname;
    expected.push(path);
    const responses = {"/mental-models/data/wayumsin/nba/100.json": {schema: 1, game, generatedAt: bundle.generatedAt},
      "/mental-models/data/matchups/nba/100.json": detail, "/mental-models/data/results.json": results, ...alternate};
    return responses[path] ? Response.json(responses[path]) : new Response(null, {status: 404});
  };
}

test("compares model and market numbers and explains the average score paradox", () => {
  const result = resolveWayumsin(input, bundle, now);
  assert.match(result.answer, /Boston Celtics 109\.2/);
  assert.match(result.answer, /46\.0% for Boston Celtics/);
  assert.match(result.answer, /45\.0% for Boston Celtics/);
  assert.match(result.answer, /finishes ahead/);
  assert.equal(result.asOf, game.captured_at);
});

test("prop history grades the selected No side and excludes missing and DNP records", () => {
  const propQuestion = {...input, question: "How did Jayson Tatum do on No?", intent: "prop", marketId: "prop", sideKey: "no"};
  const result = resolveWayumsin(propQuestion, bundle, now);
  assert.match(result.answer, /No on 25\+ Points in 2 of 3 verifiable recent games/);
  assert.match(result.answer, /43\.0% chance/);
  assert.match(resolveWayumsin({...propQuestion, question: "Under 20 points?"}, bundle, now).answer, /published line for Jayson Tatum is 25\+ Points/);
  assert.match(resolveWayumsin(propQuestion, {...bundle, detail: {...detail, version: "different"}}, now).answer, /no verified recent results/);
});

test("movement uses distinct measurements and health calls out a thin matched sample", () => {
  const changes = resolveWayumsin({...input, question: "What changed for BOS since this morning?"}, bundle, now);
  assert.match(changes.answer, /43\.0%.*46\.0%.*3 percentage points higher/);
  assert.match(changes.answer, /Polymarket has one recorded observation/);
  const health = resolveWayumsin({...input, question: "How accurate?", intent: "health"}, bundle, now);
  assert.match(health.answer, /3 matched NBA winner forecasts.*0\.180.*0\.194.*small sample/);
});

test("does not use an outdated pregame candidate once the forecast freeze is missed", () => {
  const expired = Date.parse("2026-12-06T00:01:00Z");
  assert.match(resolveWayumsin(input, bundle, expired).answer, /no verified pregame forecast/);
  const frozen = {...game, freeze: {status: "frozen", captured_at: game.captured_at}};
  assert.match(resolveWayumsin(input, {...bundle, game: frozen}, expired).answer, /46\.0% for Boston Celtics/);
});

test("Warms only the requested trusted feeds, ignoring client and source URL suggestions", async () => {
  const seen = [];
  const response = await serveWayumsin(request({...input, intent: "prop", marketId: "prop", url: "https://untrusted.example"}), {}, {fetcher: fetcher(seen), now});
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("access-control-allow-origin"), origin);
  assert.deepEqual(seen, ["/mental-models/data/wayumsin/nba/100.json", "/mental-models/data/matchups/nba/100.json"]);
  assert.equal((await response.json()).mode, "data");
  assert.equal(validateWayumsinRequest({...input, gameId: "../../"}), null);
});

test("free dashboard AI uses only a verified intent without emitting model prose", async () => {
  const calls = [];
  const env = {AI: {async run(model, args) {
    calls.push({model, args});
    return {choices: [{message: {content: '{"intent":"score","answer":"Invented probability 100%"}'}}]};
  }}};
  const trustedOptions = {fetcher: fetcher([]), now, freeDashboard: true};
  const response = await serveWayumsin(request(input), env, trustedOptions);
  const actual = await response.json();
  assert.equal(actual.mode, "ai");
  assert.match(actual.answer, /46\.0% for Boston Celtics/);
  assert.doesNotMatch(actual.answer, /Invented|100%/);
  assert.match(calls[0].model, /gemma/);
  assert.equal(calls[0].args.messages[1].content, input.question);
  const gated = await serveWayumsin(request(input), env, {...trustedOptions, freeDashboard: false});
  assert.equal((await gated.json()).mode, "data");
  assert.equal(calls.length, 1);
});

test("rejects other origins, malformed IDs, oversized input and local abuse", async () => {
  const noFetch = () => { throw Error("Rejected input made a network request"); };
  assert.equal((await serveWayumsin(request(input, {Origin: "https://other.example"}), {}, {now, fetcher: noFetch})).status, 403);
  assert.equal((await serveWayumsin(request({...input, gameId: "../"}), {}, {now, fetcher: noFetch})).status, 400);
  assert.equal((await serveWayumsin(request({...input, question: "q".repeat(2000)}), {}, {now, fetcher: noFetch})).status, 400);
  const same = {"CF-Connecting-IP": "192.0.2.5"};
  for (let i = 0; i < 6; i += 1) assert.equal((await serveWayumsin(request(input, same), {}, {now, fetcher: fetcher([])})).status, 200);
  assert.equal((await serveWayumsin(request(input, same), {}, {now, fetcher: noFetch})).status, 429);
});
