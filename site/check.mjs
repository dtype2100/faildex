// Rebuilds the graph in Relate WebAssembly under Node and prints the evaluation
// as JSON, so a test can compare it with what the Python side computes; with commands
// as arguments, also what the demo shows right after each of them fails; with
// `--lines` first, what the demo shows for each whole command line (lineNotices: the
// notice, and the context the agent receives); with `--paths` first, the ways out the
// page lists for each failure key (recoveryRows). It also prints export-web's
// failure_commands as the page reads them.
import { readFileSync } from "node:fs";
import { initSync, RelateDb } from "./vendor/relate.js";
import { load, evaluate, notices, run, lineNotices, recoveryRows, Q } from "./graph.js";

const here = (name) => new URL(name, import.meta.url);
initSync({ module: readFileSync(here("./vendor/relate_bg.wasm")) });
const data = JSON.parse(readFileSync(here("./data.json"), "utf8"));
const db = new RelateDb();
const calls = load(db, data);
const args = process.argv.slice(2);
const linesMode = args[0] === "--lines";
const pathsMode = args[0] === "--paths";
const items = linesMode || pathsMode ? args.slice(1) : args;
const shown = linesMode || pathsMode ? {} : Object.fromEntries(items.map((c) => [c, notices(db, run, c)]));
const lines = linesMode ? Object.fromEntries(items.map((l) => [l, lineNotices(db, run, l)])) : {};
const paths = pathsMode ? Object.fromEntries(items.map((f) => [f, recoveryRows(run(db, Q.recovery, { failure: f }), 10)])) : {};
console.log(JSON.stringify({
  calls,
  scores: evaluate(db, data.sources),
  notices: shown,
  lines,
  paths,
  failure_commands: data.failure_commands ?? null,
}));
