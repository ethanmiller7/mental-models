import {readFile, writeFile} from "node:fs/promises";

const target = process.argv[2];
const freeDashboard = process.argv[3] === "--free-dashboard";
if (!target) throw new Error("Usage: node wayumsin/bundle.mjs /tmp/wayumsin-worker.mjs --free-dashboard");
const facts = await readFile(new URL("../site/js/wayumsin-facts.mjs", import.meta.url), "utf8");
const worker = await readFile(new URL("worker.mjs", import.meta.url), "utf8");
const standalone = worker.replace(/^import \{[^\n]+\} from "\.\.\/site\/js\/wayumsin-facts\.mjs";\n/, "")
  .replace("const FREE_DASHBOARD_MODE = false;", `const FREE_DASHBOARD_MODE = ${freeDashboard};`);
if (standalone.includes('from "../site/js/wayumsin-facts.mjs"')) throw new Error("The Wayumsin facts import could not be bundled");
await writeFile(target, `${facts}\n${standalone}\n`);
