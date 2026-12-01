// Rebuilds the faildex graph inside Relate (WebAssembly) and exposes the same
// queries the Python side runs. Used by index.html and by the Node check.

export const KEYS = { Session: "id", Call: "id", Command: "template", ErrorSig: "sig", Source: "name" };
export const RECOVERY_HOPS = 5;
// The Claude Code hook's rule and words right after a failure (hook.py `_precedent`,
// insight.py `Failure.notice`): no share of the command's runs is asked for.
export const RETRY = "retry";
const NOMATCH_SIG = "no matches found: <glob>";
const EQUALS_SIG = "=<word> not found";
export const SHELL_FIXES = {
  [NOMATCH_SIG]: "quote the glob, star included (`--include='*.py'`, not `--include=*.py`)",
  [EQUALS_SIG]: "quote words that start with `=` (`echo '===='`, not `echo ====`)",
};
const NOMATCH = /^(?:\(eval\)|zsh):(?:<n>:|\d+:)?\s*no matches found:\s+\S+/i;
const EQUALS = /^(?:\(eval\)|zsh):(?:<n>:|\d+:)?\s*=\S* not found$/i;
const TRANSIENT = new RegExp(String.raw`timed out|\btimeout(?:error| error| expired| exceeded)\b|deadline exceeded|connection (?:refused|reset|aborted)|econn(?:refused|reset)|too many requests|rate.?limit|service unavailable|bad gateway|internal server error|overloaded|temporarily unavailable|try again later|resource busy|\b(?:database|file|resource|table) is locked\b|(?:acquire|obtain|get) (?:the |a )?lock\b|index\.lock|another \S+ process seems to be running|\b(?:429|5\d\d)\b`, "i");
export const shellSig = (sig) =>
  sig === NOMATCH_SIG || NOMATCH.test(sig) ? NOMATCH_SIG : sig === EQUALS_SIG || EQUALS.test(sig) ? EQUALS_SIG : null;
export const isTransient = (sig) => TRANSIENT.test(sig);
const BATCH = 2000;

export const Q = {
  counts: `MATCH (n) RETURN labels(n)[0] AS label, count(n) AS n ORDER BY label`,
  relationships: `MATCH ()-[r]->() RETURN type(r) AS type, count(r) AS n ORDER BY type`,
  recurring: `MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
WITH e, count(DISTINCT s) AS sessions, count(f) AS calls,
     collect(DISTINCT k.template) AS commands, collect(DISTINCT f.tool) AS tools
WHERE sessions >= 2
RETURN e.sig AS failure, sessions, calls, commands, tools
ORDER BY sessions DESC, calls DESC LIMIT 15`,
  commandCounts: `MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
RETURN e.sig AS failure, k.template AS command, f.tool AS tool, count(f) AS calls
ORDER BY failure, calls DESC`,
  // How many failures came back at all (the list shows the biggest 15).
  recurringCount: `MATCH (e:ErrorSig)<-[:FAILED_WITH]-(:Call)<-[:HAS_CALL]-(s:Session)
WITH e, count(DISTINCT s) AS sessions WHERE sessions >= 2
RETURN count(e) AS n`,
  failureTotals: `MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)
RETURN e.sig AS failure, count(DISTINCT s) AS sessions, count(f) AS calls`,
  recovery: `MATCH (e:ErrorSig {sig: $failure})<-[:FAILED_WITH]-(f:Call)-[:RAN]->(k:Command)
WHERE coalesce(f.compound, false) = false
MATCH p = (f)-[:NEXT*1..${RECOVERY_HOPS}]->(g:Call {ok: true}), (g)-[:RAN]->(k)
WHERE coalesce(g.compound, false) = false AND (f.ts IS NULL OR g.ts IS NULL OR g.ts >= f.ts)
WITH f, k, min(length(p)) AS hops
MATCH q = (f)-[:NEXT*1..${RECOVERY_HOPS}]->(:Call {ok: true}) WHERE length(q) = hops
WITH f, k, hops, nodes(q)[1] AS step
OPTIONAL MATCH (step)-[:RAN]->(sk:Command)
RETURN k.template AS command, hops AS calls_until_it_worked,
       coalesce(sk.template, step.tool) AS first_step_after_failure, count(DISTINCT f) AS times
ORDER BY times DESC LIMIT 10`,
  // The recoveries of one failure of one command, all of them (the hook's own count).
  recoveryOf: `MATCH (e:ErrorSig {sig: $failure})<-[:FAILED_WITH]-(f:Call)-[:RAN]->(k:Command {template: $command})
WHERE coalesce(f.compound, false) = false
MATCH p = (f)-[:NEXT*1..${RECOVERY_HOPS}]->(g:Call {ok: true}), (g)-[:RAN]->(k)
WHERE coalesce(g.compound, false) = false AND (f.ts IS NULL OR g.ts IS NULL OR g.ts >= f.ts)
WITH f, k, min(length(p)) AS hops
MATCH q = (f)-[:NEXT*1..${RECOVERY_HOPS}]->(:Call {ok: true}) WHERE length(q) = hops
WITH f, k, hops, nodes(q)[1] AS step
OPTIONAL MATCH (step)-[:RAN]->(sk:Command)
RETURN f.id AS call, hops AS calls_until_it_worked, coalesce(sk.template, step.tool) AS first_step_after_failure
ORDER BY call`,
  evidence: `MATCH (e:ErrorSig {sig: $failure})<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)-[:FROM]->(d:Source)
WITH d.name AS dataset, s.agent AS agent, s.id AS session, f.source_path AS file, min(f.source_line) AS line
RETURN dataset, agent, session, file, line ORDER BY session LIMIT 8`,
  // One command's failures, per session: what the hook looks up after that command fails.
  preflight: `MATCH (k:Command {template: $command})<-[:RAN]-(c:Call)
WITH k, count(c) AS runs
MATCH (k)<-[:RAN]-(f:Call)-[:FAILED_WITH]->(e:ErrorSig), (f)<-[:HAS_CALL]-(s:Session)
RETURN e.sig AS sig, e.kind AS kind, s.id AS session, count(f) AS calls, runs`,
  // Commands with a failure seen in 2 or more sessions: the hook would speak after them.
  commandsWithFailures: `MATCH (k:Command)<-[:RAN]-(f:Call)-[:FAILED_WITH]->(e:ErrorSig), (f)<-[:HAS_CALL]-(s:Session)
WITH k, e, count(DISTINCT s) AS sessions
WHERE sessions >= 2
RETURN DISTINCT k.template AS command ORDER BY command`,
  // Every failed call with a failure key, for the timelines.
  occurrences: `MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)-[:FROM]->(d:Source)
RETURN e.sig AS failure, f.ts AS ts, s.id AS session, s.agent AS agent, d.name AS dataset`,
  // The sessions and commands around one failure: its neighbourhood in the graph.
  neighborhood: `MATCH (e:ErrorSig {sig: $failure})<-[:FAILED_WITH]-(f:Call)<-[:HAS_CALL]-(s:Session)
OPTIONAL MATCH (f)-[:RAN]->(k:Command)
RETURN s.id AS session, s.agent AS agent, k.template AS command, f.tool AS tool, count(f) AS calls
ORDER BY command, session`,
  // How many failed calls of each failure have a recorded recovery.
  recoveredCounts: `MATCH (e:ErrorSig)<-[:FAILED_WITH]-(f:Call)-[:RAN]->(k:Command)
WHERE coalesce(f.compound, false) = false
MATCH (f)-[:NEXT*1..${RECOVERY_HOPS}]->(g:Call {ok: true}), (g)-[:RAN]->(k)
WHERE coalesce(g.compound, false) = false AND (f.ts IS NULL OR g.ts IS NULL OR g.ts >= f.ts)
RETURN e.sig AS failure, count(DISTINCT f) AS recovered`,
  templates: `MATCH (k:Command) RETURN k.template AS template ORDER BY template`,
  sessionsOf: `MATCH (d:Source {name: $source})<-[:FROM]-(s:Session)
WHERE s.started_at IS NOT NULL
RETURN s.id AS id, s.started_at AS started ORDER BY started, id`,
  later: `MATCH (s:Session)-[:HAS_CALL]->(c:Call)-[:FAILED_WITH]->(e:ErrorSig)
WHERE s.id IN $later
OPTIONAL MATCH (c)-[:RAN]->(k:Command)
RETURN c.id AS call, e.sig AS sig, k.template AS command, coalesce(c.compound, false) AS compound`,
  earlierKeys: `MATCH (s:Session)-[:HAS_CALL]->(c:Call)-[:FAILED_WITH]->(e:ErrorSig)
WHERE s.id IN $earlier AND c.ts < $cut
RETURN DISTINCT e.sig AS sig`,
  recovered: `MATCH (s:Session)-[:HAS_CALL]->(f:Call)-[:FAILED_WITH]->(e:ErrorSig)
WHERE s.id IN $earlier AND f.ts < $cut AND coalesce(f.compound, false) = false
MATCH (f)-[:RAN]->(k:Command)<-[:RAN]-(g:Call {ok: true})
WHERE g.ts < $cut AND g.ts >= f.ts AND coalesce(g.compound, false) = false
MATCH (f)-[:NEXT*1..${RECOVERY_HOPS}]->(g)
RETURN DISTINCT e.sig AS sig, k.template AS command`,
};

export function run(db, query, params) {
  const result = JSON.parse(db.execute(query, params ? JSON.stringify(params) : null));
  if (result.error) throw new Error(result.error);
  // Rows come back with sorted keys; put them in the order of the RETURN clause.
  return result.rows.map((row) => Object.fromEntries(result.columns.map((c) => [c, row[c]])));
}

function batches(db, query, rows) {
  for (let i = 0; i < rows.length; i += BATCH) run(db, query, { rows: rows.slice(i, i + BATCH) });
}

// Loads the exported data. onProgress(done, total) is called between batches.
export function load(db, data, onProgress = () => {}) {
  for (const [label, key] of Object.entries(KEYS)) {
    run(db, `CREATE CONSTRAINT ${label.toLowerCase()}_${key} IF NOT EXISTS FOR (n:${label}) REQUIRE n.${key} IS UNIQUE`);
  }
  const str = (i) => data.strings[i];
  batches(db, `UNWIND $rows AS row CREATE (:Source {name: row.name, repo: row.repo, revision: row.revision, license: row.license, url: row.url})`, data.sources);
  batches(db, `UNWIND $rows AS row CREATE (:Session {id: row.id, agent: row.agent, started_at: row.started_at})`, data.sessions);
  batches(db, `UNWIND $rows AS row MATCH (s:Session {id: row.id}), (d:Source {name: row.source}) CREATE (s)-[:FROM]->(d)`,
    data.sessions.filter((s) => s.source));

  const calls = data.calls.map(([session, seq, tool, ok, ts, compound, path, line, command, failure, kind]) => {
    const sid = data.sessions[session].id;
    return { id: `${sid}:${seq}`, session: sid, seq, tool: str(tool), ok: ok === 1, ts, compound: compound === 1,
             path: str(path), line, command: str(command), failure: str(failure), kind: str(kind) };
  });
  const commands = [...new Set(calls.map((c) => c.command).filter(Boolean))].map((template) => ({ template }));
  const failures = new Map();
  for (const c of calls) if (c.failure) failures.set(c.failure, c.kind);
  batches(db, `UNWIND $rows AS row CREATE (:Command {template: row.template})`, commands);
  batches(db, `UNWIND $rows AS row CREATE (:ErrorSig {sig: row.sig, kind: row.kind})`,
    [...failures].map(([sig, kind]) => ({ sig, kind })));

  const steps = [
    [`UNWIND $rows AS row MATCH (s:Session {id: row.session})
CREATE (s)-[:HAS_CALL]->(:Call {id: row.id, seq: row.seq, tool: row.tool, ok: row.ok, ts: row.ts,
  compound: row.compound, source_path: row.path, source_line: row.line})`, calls],
    [`UNWIND $rows AS row MATCH (c:Call {id: row.id}), (k:Command {template: row.command}) CREATE (c)-[:RAN]->(k)`,
      calls.filter((c) => c.command)],
    [`UNWIND $rows AS row MATCH (c:Call {id: row.id}), (e:ErrorSig {sig: row.failure}) CREATE (c)-[:FAILED_WITH]->(e)`,
      calls.filter((c) => c.failure)],
    [`UNWIND $rows AS row MATCH (a:Call {id: row.prev}), (b:Call {id: row.next}) CREATE (a)-[:NEXT]->(b)`,
      calls.slice(1).flatMap((c, i) => (calls[i].session === c.session ? [{ prev: calls[i].id, next: c.id }] : []))],
  ];
  const total = steps.reduce((n, [, rows]) => n + rows.length, 0);
  let done = 0;
  for (const [query, rows] of steps) {
    for (let i = 0; i < rows.length; i += BATCH) {
      run(db, query, { rows: rows.slice(i, i + BATCH) });
      done += Math.min(BATCH, rows.length - i);
      onProgress(done, total);
    }
  }
  return calls.length;
}

// The evaluation of docs/evaluation.md, recomputed here: first 70% of each
// dataset's sessions are "earlier", the rest "later".
export function evaluate(db, sources) {
  const out = [];
  for (const { name } of sources) {
    const sessions = run(db, Q.sessionsOf, { source: name });
    const index = Math.floor(sessions.length * 0.7);
    if (index <= 0 || index >= sessions.length) continue;
    const earlier = sessions.slice(0, index).map((s) => s.id);
    const later = sessions.slice(index).map((s) => s.id);
    const cut = sessions[index].started;
    const known = new Set(run(db, Q.earlierKeys, { earlier, cut }).map((r) => r.sig));
    const fixed = new Set(run(db, Q.recovered, { earlier, cut }).map((r) => `${r.sig}\u0000${r.command}`));
    const failures = run(db, Q.later, { later });
    const recurring = failures.filter((f) => known.has(f.sig));
    out.push({
      dataset: name, earlier: earlier.length, later: later.length, failures: failures.length,
      recurring: recurring.length,
      warnable: recurring.filter((f) => !f.compound && fixed.has(`${f.sig}\u0000${f.command}`)).length,
    });
  }
  const sum = (key) => out.reduce((n, r) => n + r[key], 0);
  out.push({ dataset: "all", earlier: sum("earlier"), later: sum("later"), failures: sum("failures"),
             recurring: sum("recurring"), warnable: sum("warnable") });
  return out;
}


// The line the Claude Code hook shows the person (insight.py `Failure.notice`).
export function notice(command, sig, kind, sessions, fix) {
  const what = kind === "text" ? `failed with \`${sig}\`` : `exited with code ${sig.split(" ").pop()} and no useful output`;
  let after;
  if (sig in SHELL_FIXES) after = SHELL_FIXES[sig];
  else if (!fix) after = "no recovery on record";
  else if (fix === RETRY && isTransient(sig)) after = "it worked again on a later try";
  else if (fix === RETRY) after = "a later, changed call worked, so fix the cause before running it again";
  else after = `sessions got past it by running \`${fix}\` first`;
  return `faildex: \`${command}\` ${what} in ${sessions} earlier sessions; ${after}.`;
}

// What the hook would say right after `command` failed with each failure it knows, from a
// session that is not in the store: failures seen in `minSessions` or more sessions, with
// their recoveries on record, most sessions first. `run(db, query, params)` gives rows.
export function notices(db, run, command, minSessions = 2) {
  const found = new Map();
  for (const r of run(db, Q.preflight, { command })) {
    const sig = shellSig(r.sig) || r.sig;
    if (!found.has(sig)) found.set(sig, { known_failure: sig, kind: r.kind || "text", sessions: new Set(), calls: 0, runs: r.runs, raw: new Set() });
    const item = found.get(sig);
    item.sessions.add(r.session);
    item.calls += r.calls;
    item.raw.add(r.sig);
  }
  const out = [];
  for (const item of found.values()) {
    if (item.sessions.size < minSessions) continue;
    const fixes = new Map();
    for (const raw of item.raw) {
      for (const r of run(db, Q.recoveryOf, { failure: raw, command })) {
        const fix = r.calls_until_it_worked === 1 || r.first_step_after_failure === command ? RETRY : r.first_step_after_failure;
        fixes.set(fix, (fixes.get(fix) || 0) + 1);
      }
    }
    let fix = null;
    for (const [name, n] of fixes) if (fix === null || n > fixes.get(fix)) fix = name;
    const sessions = item.sessions.size;
    out.push({ known_failure: item.known_failure, kind: item.kind, sessions, calls: item.calls, runs: item.runs, fix,
      notice: notice(command, item.known_failure, item.kind, sessions, fix) });
  }
  return out.sort((a, b) => b.sessions - a.sessions || b.calls - a.calls || (a.known_failure < b.known_failure ? -1 : 1));
}

// ---- reading a command line the way the CLI does (normalize.command_templates), for the
// notice demo: every simple command of a line, so `cd x && git status` and `sudo git status`
// are looked up as `git status`. A lighter reading than the CLI's; tests keep them equal on
// the lines the page offers and the common shapes.
const WRAPPERS = new Set(["command", "env", "nice", "nohup", "setsid", "stdbuf", "sudo", "time", "timeout"]);
const WITH_VALUE = { sudo: new Set(["-u", "-g", "-h", "-p", "-C"]), nice: new Set(["-n"]), timeout: new Set(["-s", "-k"]) };
const ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*=/;

function splitTopLevel(line) {
  // Pipelines of a line, each a list of commands, split at unquoted && || ; & | and newlines.
  const pipelines = [[]];
  let word = "", quote = null;
  const cut = (newPipeline) => {
    pipelines[pipelines.length - 1].push(word);
    word = "";
    if (newPipeline) pipelines.push([]);
  };
  for (let i = 0; i < line.length; i++) {
    const ch = line[i], next = line[i + 1];
    if (quote) { if (ch === quote) quote = null; word += ch; continue; }
    if (ch === "'" || ch === '"') { quote = ch; word += ch; continue; }
    if (ch === "\\") { word += ch + (next ?? ""); i++; continue; }
    if ((ch === "&" && next === "&") || (ch === "|" && next === "|")) { cut(true); i++; continue; }
    if (ch === ";" || ch === "\n") { cut(true); continue; }
    if (ch === "|" && next !== "&") { cut(false); continue; }
    if (ch === "&" && next !== ">" && line[i - 1] !== ">" && line[i - 1] !== "<") { cut(true); continue; }
    word += ch;
  }
  cut(false);
  return pipelines.map((p) => p.map((c) => c.trim().replace(/^[({]\s*/, "").replace(/\s*[)}]$/, "").trim()).filter(Boolean)).filter((p) => p.length);
}

function program(command) {
  // The command with leading assignments and wrapper words (and their options) taken off.
  const words = command.split(/\s+/).filter(Boolean);
  let i = 0;
  while (i < words.length) {
    if (ASSIGNMENT.test(words[i])) { i++; continue; }
    const wrapper = words[i];
    if (!WRAPPERS.has(wrapper)) break;
    i++;
    while (i < words.length) {
      const w = words[i];
      if (WITH_VALUE[wrapper]?.has(w)) { i += 2; continue; }
      if (w.startsWith("-") || ASSIGNMENT.test(w)) { i++; continue; }
      if (wrapper === "timeout" && /^\d+(\.\d+)?[smhd]?$/.test(w)) { i++; continue; }
      break;
    }
  }
  return words.slice(i).join(" ");
}

export function lineTemplates(line, known) {
  const pipelines = splitTopLevel(String(line || ""));
  const firsts = [], rest = [];
  for (const p of pipelines) p.forEach((c, i) => (i === 0 ? firsts : rest).push(program(c)));
  const templateOf = (s) => {
    let best = null;
    for (const t of known) if ((s === t || s.startsWith(`${t} `)) && (!best || t.length > best.length)) best = t;
    return best || s.split(" ")[0] || "";
  };
  let found = [...firsts, ...rest].filter(Boolean).map(templateOf).filter(Boolean);
  if (found.some((t) => t !== "cd")) found = found.filter((t) => t !== "cd");
  return found.filter((t, i) => found.indexOf(t) === i);
}

// ---- query console values: a node, path or map as JSON, a list item by item.
export function cellText(value) {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.map(cellText).join(", ");
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

// ---- a failure's command label: the most frequent command, and how many others the CLI
// counts (export-web's failure_commands, from insight.failures), so both say the same.
export function commandLabel(list, cliCount, plusMore) {
  if (!list.length) return "";
  const others = (cliCount ?? list.length) - 1;
  return others > 0 ? `${list[0].label} (${plusMore(others)})` : list[0].label;
}
