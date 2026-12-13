import assert from "node:assert/strict";
import {test} from "node:test";
import worker, {verifyActionsToken} from "./worker.mjs";

const SITE = "https://ethanmiller7.github.io";
const AUDIENCE = "https://mental-models-propline-display.example.workers.dev";
const ISSUER = "https://token.actions.githubusercontent.com";
const SPORT = "NBA";
const NOW = Date.parse("2026-12-13T23:00:00Z");
const MATCH = "/v1/splits/NBA/401900001?start=2026-12-13T23%3A30%3A00Z&home=2&away=3";
const REPO = "ethanmiller7/mental-models";
const KEY = {name: "RSASSA-PKCS1-v1_5", hash: "SHA-256", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1])};
const keys = await crypto.subtle.generateKey(KEY, true, ["sign", "verify"]);
const jwk = {...await crypto.subtle.exportKey("jwk", keys.publicKey), kid: "fixture-rsa", use: "sig"};

const CLAIMS = {
  iss: ISSUER, aud: AUDIENCE, exp: NOW / 1000 + 300, nbf: NOW / 1000 - 30,
  repository: REPO, repository_id: "1484029226", ref: "refs/heads/main",
  workflow_ref: `${REPO}/.github/workflows/autopilot.yml@refs/heads/main`,
};

function b64(value) {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

async function bearer(changes = {}, headers = {}) {
  const unsigned = `${b64({alg: "RS256", typ: "JWT", kid: jwk.kid, ...headers})}.${b64({...CLAIMS, ...changes})}`;
  const signature = await crypto.subtle.sign(KEY, keys.privateKey, new TextEncoder().encode(unsigned));
  return `Bearer ${unsigned}.${Buffer.from(signature).toString("base64url")}`;
}

function env() {
  const records = new Map();
  let writes = 0;
  let allowed = true;
  return {
    PROPLINE_DISPLAY_AUDIENCE: AUDIENCE,
    MATCHUP_RATE_LIMIT: {limit: async () => ({success: allowed})},
    PROPLINE_DISPLAYS: {
      async getWithMetadata(key) { return records.get(key) ?? {metadata: null, value: null}; },
      async get(key) { return records.has(key) ? JSON.parse(records.get(key).value) : null; },
      async put(key, value, {metadata}) { records.set(key, {value, metadata}); writes++; },
    },
    records,
    get writes() { return writes; },
    block() { allowed = false; },
  };
}

async function get(path, environment, origin = SITE) {
  return worker.fetch(new Request(`${AUDIENCE}${path}`, {headers: {Origin: origin, "CF-Connecting-IP": "192.0.2.10"}}), environment);
}

const FIXTURE = {
  sport: SPORT, source: "PropLine · DraftKings", game_id: "401900001", home_id: "2", away_id: "3",
  start: "2026-12-13T23:30:00Z", markets: [{family: "spread", line: -3.5, as_of: "2026-12-13T22:58:00Z",
    match: "exact", market_id: "contract-1", sides: [{key: "away", tickets: .58, handle: .34}, {key: "home", tickets: .41, handle: .65}]}],
};

test("verifies signature, workflow identity, audience, and exact lifetime", async () => {
  const verify = token => verifyActionsToken(token, AUDIENCE, NOW, async id => id === jwk.kid ? keys.publicKey : null);
  const token = await bearer();
  assert.equal(await verify(token), true);
  for (const claims of [
    {iss: "https://example.invalid"}, {aud: "https://unrelated.example"}, {aud: [AUDIENCE]},
    {repository: "other/mental-models"}, {repository_id: "100"}, {ref: "refs/heads/development"},
    {workflow_ref: `${REPO}/.github/workflows/ci.yml@refs/heads/main`}, {exp: NOW / 1000}, {nbf: NOW / 1000 + 1},
  ]) assert.equal(await verify(await bearer(claims)), false);
  assert.equal(await verify(await bearer({}, {alg: "none"})), false);
  assert.equal(await verify(await bearer({}, {kid: "unknown"})), false);
  const [header, , signature] = token.split(".");
  assert.equal(await verify(`${header}.${b64({...CLAIMS, exp: CLAIMS.exp + 60})}.${signature}`), false);
});

test("stores one current authenticated league bundle and returns only the requested matchup", async t => {
  const database = env();
  t.mock.method(Date, "now", () => NOW);
  t.mock.method(globalThis, "fetch", async (url, config) => {
    assert.equal(url, `${ISSUER}/.well-known/jwks`);
    assert.equal(config.redirect, "error");
    return Response.json({keys: [jwk]});
  });
  const token = await bearer();
  const payload = {fixtures: {[FIXTURE.game_id]: FIXTURE, "401900002": {...FIXTURE, game_id: "401900002", home_id: "8"}}};
  const put = (headers = {}) => worker.fetch(new Request(`${AUDIENCE}/v1/ingest/NBA`, {
    method: "PUT", headers: {"Content-Type": "application/json", Authorization: token, ...headers}, body: JSON.stringify(payload),
  }), database);
  assert.equal((await put({Authorization: "Bearer invalid"})).status, 401);
  assert.equal((await put({Origin: "https://other.example"})).status, 401);
  assert.equal((await put()).status, 201);
  assert.equal((await put()).status, 204);
  assert.equal(database.writes, 1);

  const response = await get(MATCH, database);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Access-Control-Allow-Origin"), SITE);
  assert.equal(response.headers.get("Cache-Control"), "private, no-store");
  const result = await response.json();
  assert.deepEqual(result, {...FIXTURE, as_of: "2026-12-13T22:58:00Z"});
  assert.equal((await get("/v1/ingest/NBA", database)).status, 404);
  assert.equal((await get("/v1/splits/NBA", database)).status, 404);
  assert.equal((await get(MATCH.replace("home=2", "home=8"), database)).status, 404);
  assert.equal((await get(MATCH.replace("away=3", "away=77"), database)).status, 404);
  assert.equal((await get(MATCH.replace("23%3A30", "23%3A31"), database)).status, 404);
  assert.equal((await get(MATCH, database, "https://wrong.example")).status, 403);

  const clock = t.mock.method(Date, "now", () => NOW + 14 * 60_000);
  const stale = await get(MATCH, database);
  assert.equal(stale.status, 404);
  assert.deepEqual(await stale.json(), {error: "stale"});
  clock.mock.mockImplementation(() => NOW + 31 * 60_000);
  assert.equal((await get(MATCH, database)).status, 404);
  clock.mock.mockImplementation(() => NOW);
  database.block();
  assert.equal((await get(MATCH, database)).status, 429);
});
