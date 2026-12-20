import { afterAll, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync, chmodSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";

// 2026-12-20 02:08Z: Vacherin's index went 1145 -> 43. Two writers (host kx-sweep and a
// persona boot) ran `update` at once. save_index wrote in place and load_index read the
// half-written file as an EMPTY index. These tests pin the three fixes: one lock for all
// writers, atomic save, and a loud refusal on an unparseable index.
const SCRIPT = join(import.meta.dir, "..", "scripts", "index-vault.py");
const root = mkdtempSync(join(tmpdir(), "kt-conc-"));
afterAll(() => rmSync(root, { recursive: true, force: true }));
const vault = join(root, "vault");
mkdirSync(join(vault, "meta"), { recursive: true });
const idxPath = join(vault, "meta", "semantic-index.json");
const N0 = 300, W = 24;
const entries: Record<string, unknown> = {};
for (let i = 0; i < N0; i++) entries[join(vault, `old-${i}.md`)] = { summary: "s".repeat(200), keywords: ["k"], content_hash: "h" };
writeFileSync(idxPath, JSON.stringify({ version: 1, entries }));
chmodSync(idxPath, 0o660);
const count = () => Object.keys(JSON.parse(readFileSync(idxPath, "utf8")).entries).length;

describe("index-vault.py concurrent writers", () => {
  test(`${W} parallel updates keep every entry`, async () => {
    const procs = [];
    for (let i = 0; i < W; i++) {
      const f = join(vault, `new-${i}.md`);
      writeFileSync(f, `# new ${i}\n`);
      procs.push(Bun.spawn(["python3", SCRIPT, "--vault", vault, "update", f, "sum", "a,b"], { stdout: "pipe", stderr: "pipe" }));
    }
    const rcs = await Promise.all(procs.map((p) => p.exited));
    expect(rcs.every((r) => r === 0)).toBe(true);
    expect(count()).toBe(N0 + W);
  });

  test("atomic save keeps the old file's mode", () => {
    expect(statSync(idxPath).mode & 0o777).toBe(0o660);
  });

  test("an unparseable index is refused, not treated as empty", () => {
    writeFileSync(idxPath, '{"version": 1, "entries": {"x": ');
    const f = join(vault, "after.md");
    writeFileSync(f, "# after\n");
    const p = Bun.spawnSync(["python3", SCRIPT, "--vault", vault, "update", f, "sum", "a"], { stdout: "pipe", stderr: "pipe" });
    expect(p.exitCode).toBe(2);
    expect(p.stderr.toString()).toContain("not valid JSON");
    expect(readFileSync(idxPath, "utf8")).toBe('{"version": 1, "entries": {"x": ');
  });
});
