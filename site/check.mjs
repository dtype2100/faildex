// Rebuilds the graph in Relate WebAssembly under Node and prints the evaluation
// as JSON, so a test can compare it with what the Python side computes; with commands
// as arguments, also what the demo shows right after each of them fails; with
// `--lines` first, what the demo shows for each whole command line (lineNotices). It
// also prints export-web's failure_commands as the page reads them.
import { readFileSync } from "node:fs";
import { initSync, RelateDb } from "./vendor/relate.js";
import { load, evaluate, notices, run, lineNotices } from "./graph.js";

const here = (name) => new URL(name, import.meta.url);
initSync({ module: readFileSync(here("./vendor/relate_bg.wasm")) });
const data = JSON.parse(readFileSync(here("./data.json"), "utf8"));
const db = new RelateDb();
const calls = load(db, data);
const args = process.argv.slice(2);
const linesMode = args[0] === "--lines";
const items = linesMode ? args.slice(1) : args;
const shown = linesMode ? {} : Object.fromEntries(items.map((c) => [c, notices(db, run, c)]));
const lines = linesMode ? Object.fromEntries(items.map((l) => [l, lineNotices(db, run, l)])) : {};
console.log(JSON.stringify({
  calls,
  scores: evaluate(db, data.sources),
  notices: shown,
  lines,
  failure_commands: data.failure_commands ?? null,
}));
