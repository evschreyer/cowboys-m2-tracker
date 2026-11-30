// node tests/parity.mjs  (fixtures written by tests/parity.py)
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
new Function(readFileSync(join(here, "../engine/engine.js"), "utf8"))();
const E = globalThis.M2Engine;
const FIELDS = ["gp", "w", "l", "t", "otw", "otl", "gmperf", "sched", "total", "otadj", "raw", "awp"];
let failed = false;
for (const f of ["parity_2025-26.json", "parity_anchor_2026-27.json"]) {
  const d = JSON.parse(readFileSync(join(here, f), "utf8"));
  const t0 = performance.now();
  const js = E.solve(d.games, d.anchor ? { anchor: d.anchor } : {});
  const ms = performance.now() - t0;
  let maxd = 0, worst = "", missing = 0;
  for (const k in d.python) {
    if (!js[k]) { missing++; continue; }
    for (const fld of FIELDS) {
      const x = Math.abs(d.python[k][fld] - js[k][fld]);
      if (x > maxd) { maxd = x; worst = `${k} ${fld}`; }
    }
  }
  const extra = Object.keys(js).filter((k) => !(k in d.python)).length;
  const ok = maxd < 1e-6 && !missing && !extra;
  failed ||= !ok;
  console.log(`${ok ? "PASS" : "FAIL"} ${f}: ${Object.keys(js).length} teams, ${js._iterations} iterations, ${Math.round(ms)} ms, ` +
              `max |py-js| ${maxd.toExponential(2)}${worst ? ` (${worst})` : ""}, missing ${missing}, extra ${extra}`);
}
process.exit(failed ? 1 : 0);
