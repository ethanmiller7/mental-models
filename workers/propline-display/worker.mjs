const SOURCE = "PropLine · DraftKings";
const SITE_ORIGIN = "https://ethanmiller7.github.io";
const SPORTS = "NFL|NBA|CFB|CBB|WCBB";
const READ_PATH = new RegExp(`^/v1/splits/(${SPORTS})/([0-9]{1,30})$`);
const INGEST_PATH = new RegExp(`^/v1/ingest/(${SPORTS})$`);
const TEAM_ID = /^[0-9]{1,30}$/;
const MARKET_ID = /^[0-9A-Za-z_-]{1,100}$/;
const BASE64URL = /^[A-Za-z0-9_-]+$/;
const ISSUER = "https://token.actions.githubusercontent.com";
const REPOSITORY = "ethanmiller7/mental-models";
const REPOSITORY_ID = "1484029226";
const REF = "refs/heads/main";
const WORKFLOW = `${REPOSITORY}/.github/workflows/autopilot.yml@${REF}`;
const UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/;
const FAMILIES = {moneyline: ["away", "home"], spread: ["away", "home"], total: ["over", "under"]};
const MATCHES = new Set(["exact", "different_line", "different_terms", "no_match"]);
const MAX_BODY = 512_000;
const MAX_FIXTURES = 500;
const FRESHNESS = 15 * 60_000;
const MIN_WRITE_INTERVAL = 10 * 60_000;
const EXPIRATION_SECONDS = 20 * 60;
const JWKS_LIFETIME = 5 * 60_000;
const VERIFY_ALGORITHM = {name: "RSASSA-PKCS1-v1_5", hash: "SHA-256"};
let githubKeys;
let githubKeysExpires = 0;

function json(value, status = 200, origin) {
  const headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Vary": "Origin"};
  if (origin) headers["Access-Control-Allow-Origin"] = origin;
  return value === null ? new Response(null, {status, headers}) : Response.json(value, {status, headers});
}

function time(value) {
  return typeof value === "string" && UTC.test(value) ? Date.parse(value) : NaN;
}

function validMarket(row) {
  if (!row || !Object.hasOwn(FAMILIES, row.family) || !MATCHES.has(row.match)) return false;
  if (row.match === "exact" ? !MARKET_ID.test(row.market_id ?? "") : row.market_id !== null) return false;
  if (row.family === "moneyline" ? row.line !== null : !Number.isFinite(row.line) || Math.abs(row.line) > 1000) return false;
  if (row.family === "total" && row.line <= 0) return false;
  if (!Number.isFinite(time(row.as_of))) return false;
  const keys = FAMILIES[row.family];
  return Array.isArray(row.sides) && row.sides.length === keys.length
    && keys.every((key, index) => row.sides[index]?.key === key)
    && ["tickets", "handle"].every(metric => row.sides.every(side => Number.isFinite(side[metric])
      && side[metric] >= 0 && side[metric] <= 1) && Math.abs(row.sides[0][metric] + row.sides[1][metric] - 1) <= .01001);
}

function freshMarket(row, start, checked) {
  const asOf = time(row.as_of);
  return validMarket(row) && asOf <= checked && asOf < start && checked - asOf <= FRESHNESS;
}

function validMatchup(fixture, sport, identifier) {
  if (!fixture || fixture.sport !== sport || fixture.game_id !== identifier || fixture.source !== SOURCE
      || !TEAM_ID.test(fixture.home_id ?? "") || !TEAM_ID.test(fixture.away_id ?? "")
      || fixture.home_id === fixture.away_id || !Number.isFinite(time(fixture.start))) return false;
  return Array.isArray(fixture.markets) && fixture.markets.length > 0 && fixture.markets.length <= 3
    && new Set(fixture.markets.map(row => row?.family)).size === fixture.markets.length;
}

function fromBase64Url(value) {
  const base64 = value.replaceAll("-", "+").replaceAll("_", "/");
  return Uint8Array.from(atob(base64), char => char.charCodeAt(0));
}

async function githubSigningKey(id, checked) {
  if (!githubKeys || checked >= githubKeysExpires) {
    const response = await fetch(`${ISSUER}/.well-known/jwks`, {
      headers: {Accept: "application/json"}, redirect: "error", signal: AbortSignal.timeout(4000),
    });
    if (!response.ok) return null;
    const {keys} = await response.json();
    if (!Array.isArray(keys) || keys.length > 32) return null;
    githubKeys = keys;
    githubKeysExpires = checked + JWKS_LIFETIME;
  }
  const matches = githubKeys.filter(key => key.kid === id && key.kty === "RSA"
    && (!key.alg || key.alg === "RS256") && (!key.use || key.use === "sig"));
  if (matches.length !== 1) return null;
  return crypto.subtle.importKey("jwk", matches[0], VERIFY_ALGORITHM, false, ["verify"]);
}

export async function verifyActionsToken(auth, audience, checked, getKey = githubSigningKey) {
  if (!audience || !auth?.startsWith("Bearer ") || auth.length > 12_000) return false;
  const segments = auth.slice(7).split(".");
  if (segments.length !== 3 || !segments.every(segment => BASE64URL.test(segment))) return false;
  const [headerPart, payloadPart, signaturePart] = segments;
  try {
    const decoder = new TextDecoder("utf-8", {fatal: true});
    const header = JSON.parse(decoder.decode(fromBase64Url(headerPart)));
    const claims = JSON.parse(decoder.decode(fromBase64Url(payloadPart)));
    if (header.alg !== "RS256" || header.typ !== "JWT" || header.crit || !MARKET_ID.test(header.kid ?? "")) return false;
    const seconds = Math.floor(checked / 1000);
    if (claims.iss !== ISSUER || claims.aud !== audience || claims.repository !== REPOSITORY
        || claims.repository_id !== REPOSITORY_ID || claims.ref !== REF || claims.workflow_ref !== WORKFLOW
        || !Number.isSafeInteger(claims.exp) || !Number.isSafeInteger(claims.nbf)
        || claims.nbf > seconds || claims.exp <= seconds) return false;
    const key = await getKey(header.kid, checked);
    return !!key && await crypto.subtle.verify(VERIFY_ALGORITHM, key, fromBase64Url(signaturePart),
      new TextEncoder().encode(`${headerPart}.${payloadPart}`));
  } catch {
    return false;
  }
}

async function boundedBody(request) {
  const declared = request.headers.get("Content-Length");
  if (declared !== null && !/^[1-9][0-9]{0,5}$/.test(declared)) return null;
  if (Number(declared) > MAX_BODY || !request.body) return null;
  const reader = request.body.getReader();
  const decoder = new TextDecoder("utf-8", {fatal: true});
  const parts = [];
  let received = 0;
  while (true) {
    const {value, done} = await reader.read();
    if (done) break;
    received += value.byteLength;
    if (received > MAX_BODY) {
      await reader.cancel();
      return null;
    }
    parts.push(decoder.decode(value, {stream: true}));
  }
  if (!received || (declared !== null && received !== Number(declared))) return null;
  return parts.join("") + decoder.decode();
}

async function ingest(request, env, url, sport, checked) {
  const audience = env.PROPLINE_DISPLAY_AUDIENCE;
  if (request.headers.has("Origin") || audience !== url.origin
      || !await verifyActionsToken(request.headers.get("Authorization"), audience, checked)) {
    return json({error: "unauthorized"}, 401);
  }
  if (request.headers.get("Content-Type") !== "application/json") return json({error: "invalid_type"}, 415);

  const key = `draftkings:${sport}`;
  const prior = await env.PROPLINE_DISPLAYS.getWithMetadata(key, "text");
  if (checked - prior.metadata?.storedAt < MIN_WRITE_INTERVAL) return json(null, 204);
  const raw = await boundedBody(request);
  if (raw === null) return json({error: "invalid_size"}, 413);
  if (raw === prior.value) return json(null, 204);

  let payload;
  try {
    payload = JSON.parse(raw);
  } catch {
    return json({error: "invalid_json"}, 400);
  }
  const fixtures = payload?.fixtures;
  if (!fixtures || Array.isArray(fixtures) || typeof fixtures !== "object"
      || Object.keys(fixtures).length > MAX_FIXTURES || !Object.keys(fixtures).length) {
    return json({error: "invalid_board"}, 400);
  }
  let hasFreshFixture = false;
  for (const [identifier, fixture] of Object.entries(fixtures)) {
    if (!TEAM_ID.test(identifier) || !validMatchup(fixture, sport, identifier) || !fixture.markets.every(validMarket)) {
      return json({error: "invalid_board"}, 400);
    }
    const start = time(fixture.start);
    hasFreshFixture ||= start > checked && fixture.markets.some(row => freshMarket(row, start, checked));
  }
  if (!hasFreshFixture) return json(null, 204);
  await env.PROPLINE_DISPLAYS.put(key, raw, {expirationTtl: EXPIRATION_SECONDS, metadata: {storedAt: checked}});
  return json(null, 201);
}

function publicMarket(row) {
  const {family, line, as_of, match, market_id} = row;
  const sides = row.sides.map(({key, tickets, handle}) => ({key, tickets, handle}));
  return {family, line, as_of, match, market_id, sides};
}

async function matchup(request, env, url, sport, identifier, checked) {
  const origin = env.PROPLINE_DISPLAY_ORIGIN || SITE_ORIGIN;
  if (request.headers.get("Origin") !== origin) return json({error: "forbidden"}, 403);
  const [start, home, away] = ["start", "home", "away"].map(key => url.searchParams.get(key));
  if (url.searchParams.size !== 3 || !(time(start) > checked) || !TEAM_ID.test(home ?? "") || !TEAM_ID.test(away ?? "")) {
    return json({error: "unavailable"}, 404, origin);
  }
  const client = request.headers.get("CF-Connecting-IP") || "unknown";
  const {success} = await env.MATCHUP_RATE_LIMIT.limit({key: client});
  if (!success) return json({error: "rate_limited"}, 429, origin);

  const stored = await env.PROPLINE_DISPLAYS.get(`draftkings:${sport}`, "json");
  const fixture = stored?.fixtures?.[identifier];
  if (!validMatchup(fixture, sport, identifier) || time(fixture.start) !== time(start)
      || fixture.home_id !== home || fixture.away_id !== away) return json({error: "unavailable"}, 404, origin);
  const markets = fixture.markets.filter(row => freshMarket(row, time(fixture.start), checked)).map(publicMarket);
  if (!markets.length) return json({error: "stale"}, 404, origin);
  const asOf = markets.reduce((latest, row) => time(row.as_of) > time(latest) ? row.as_of : latest, markets[0].as_of);
  return json({sport, game_id: identifier, start: fixture.start, home_id: home, away_id: away,
               source: SOURCE, as_of: asOf, markets}, 200, origin);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const checked = Date.now();
    if (url.protocol !== "https:") return json({error: "unavailable"}, 404);
    try {
      if (request.method === "PUT" && !url.search && INGEST_PATH.test(url.pathname)) {
        return await ingest(request, env, url, url.pathname.match(INGEST_PATH)[1], checked);
      }
      if (request.method === "GET" && READ_PATH.test(url.pathname)) {
        const [, sport, identifier] = url.pathname.match(READ_PATH);
        return await matchup(request, env, url, sport, identifier, checked);
      }
    } catch {
      const origin = env.PROPLINE_DISPLAY_ORIGIN || SITE_ORIGIN;
      return json({error: "temporarily_unavailable"}, 503, request.headers.get("Origin") === origin ? origin : undefined);
    }
    return json({error: "unavailable"}, 404);
  },
};
