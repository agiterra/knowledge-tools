import { afterAll, describe, expect, test } from "bun:test";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";

// prune drops index entries whose file is gone. It must never drop an entry it merely
// cannot check (unreadable parent, relative key), and never run against a missing vault.
const SCRIPT = join(import.meta.dir, "..", "scripts", "index-vault.py");
const root = mkdtempSync(join(tmpdir(), "kt-prune-"));
afterAll(() => {
  chmodSync(join(root, "vault", "locked"), 0o755);
  rmSync(root, { recursive: true, force: true });
});

const vault = join(root, "vault");
mkdirSync(join(vault, "meta"), { recursive: true });
mkdirSync(join(vault, "locked"));
const live = join(vault, "live.md");
const dead = join(vault, "dead.md");
const deadDir = join(vault, "nodir", "x.md");
const locked = join(vault, "locked", "secret.md");
writeFileSync(live, "# live\n");
writeFileSync(locked, "# locked\n");
const idxPath = join(vault, "meta", "semantic-index.json");
const entry = { summary: "s", keywords: ["k"], content_hash: "h" };
writeFileSync(idxPath, JSON.stringify({
  version: 1,
  entries: {
    [live]: entry, [dead]: entry, [deadDir]: entry, [locked]: entry,
    "rel/path.md": entry, "vault/live.md": entry, "vault/gone-rel.md": entry,
  },
}));
chmodSync(join(vault, "locked"), 0o000);

// cwd = root and --vault "vault" (relative) is how a default '.knowledge' vault runs:
// keys like "vault/x.md" are relative to cwd and checkable; "rel/path.md" is not under it.
function run(args: string[], v = "vault") {
  const p = Bun.spawnSync(["python3", SCRIPT, "--vault", v, ...args], { cwd: root, stdout: "pipe", stderr: "pipe" });
  return { rc: p.exitCode, out: p.stdout.toString(), err: p.stderr.toString() };
}
const keys = () => Object.keys(JSON.parse(readFileSync(idxPath, "utf8")).entries).sort();

describe("index-vault.py prune", () => {
  test("--dry-run lists the gone entries and changes nothing", () => {
    const before = readFileSync(idxPath, "utf8");
    const r = run(["prune", "--dry-run"]);
    expect(r.rc).toBe(0);
    expect(r.out).toContain(`WOULD DROP: ${dead}`);
    expect(r.out).toContain(`WOULD DROP: ${deadDir}`);
    expect(r.out).toContain("WOULD DROP: vault/gone-rel.md");
    expect(r.out).toContain("prune: would drop 3 of 7 entries; 4 remain");
    expect(r.out).toContain("(unchecked, kept: 1 relative key(s) outside the vault as given here, 1 unreadable;");
    expect(readFileSync(idxPath, "utf8")).toBe(before);
  });
  test("drops only confirmed-gone entries; keeps unreadable and relative keys", () => {
    const r = run(["prune"]);
    expect(r.rc).toBe(0);
    expect(r.out).toContain("prune: dropped 3 of 7 entries; 4 remain (unchecked, kept: 1 relative key(s)");
    expect(keys()).toEqual([live, locked, "rel/path.md", "vault/live.md"].sort());
    expect(r.err).toContain("keep (relative key outside the vault");
    expect(r.err).toContain("keep (cannot check: PermissionError");
  });
  test("second run is a no-op", () => {
    expect(run(["prune"]).out).toContain("prune: dropped 0 of 4 entries; 4 remain");
  });
  test("refuses a missing vault", () => {
    const r = run(["prune"], "nope");
    expect(r.rc).toBe(1);
    expect(r.out).toContain("refusing to prune");
  });
  test("rejects unknown args", () => {
    expect(run(["prune", "--force"]).rc).toBe(1);
  });
});
