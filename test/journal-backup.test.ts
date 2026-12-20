import { afterAll, describe, expect, test } from "bun:test";
import { mkdtempSync, rmSync, readFileSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";

// journal.py backup strips FTS objects from iterdump() and re-creates them canonically.
// iterdump's shape for the virtual table depends on the python version (3.9: CREATE VIRTUAL
// TABLE; 3.12: INSERT INTO sqlite_master under writable_schema). The filter must catch both,
// whichever python runs this suite (Vacherin 1049194: 3.12 on EC2 failed the reload).
const SCRIPTS = join(import.meta.dir, "..", "scripts");
const vault = mkdtempSync(join(tmpdir(), "kt-backup-"));
afterAll(() => rmSync(vault, { recursive: true, force: true }));

function py(code: string) {
  const p = Bun.spawnSync(["python3", "-c", code], {
    env: { ...process.env, PYTHONPATH: SCRIPTS },
    stdout: "pipe",
    stderr: "pipe",
  });
  return { rc: p.exitCode, out: p.stdout.toString() + p.stderr.toString() };
}
function run(args: string[]) {
  const p = Bun.spawnSync(["python3", join(SCRIPTS, "journal.py"), "--vault", vault, ...args], {
    stdout: "pipe",
    stderr: "pipe",
  });
  return { rc: p.exitCode, out: p.stdout.toString() + p.stderr.toString() };
}

describe("journal.py backup FTS filter", () => {
  test("strips both iterdump shapes of journal_fts, keeps journal rows that mention them", () => {
    const r = py(`
import importlib.util as u, json
sp = u.spec_from_file_location("j", ${JSON.stringify(join(SCRIPTS, "journal.py"))})
m = u.module_from_spec(sp); sp.loader.exec_module(m)
cases = {
  "py39": "CREATE VIRTUAL TABLE journal_fts USING fts5(summary, context, tags, content='journal', content_rowid='id')",
  "py312": "INSERT INTO sqlite_master(type,name,tbl_name,rootpage,sql)VALUES('table','journal_fts','journal_fts',0,'CREATE VIRTUAL TABLE journal_fts USING fts5(x)');",
  "shadow": "CREATE TABLE 'journal_fts_data'(id INTEGER PRIMARY KEY, block BLOB)",
  "trigger": "CREATE TRIGGER journal_ai AFTER INSERT ON journal BEGIN SELECT 1; END;",
  "row": "INSERT INTO \\"journal\\" VALUES(1,'t','c','INSERT INTO sqlite_master(type)VALUES(\\\\'table\\\\',\\\\'journal_fts\\\\')',NULL,NULL,NULL,NULL);",
  "pragma": "PRAGMA writable_schema=ON;",
}
print(json.dumps({k: bool(m._FTS_OBJ.match(v)) for k, v in cases.items()}))
`);
    expect(r.rc).toBe(0);
    expect(JSON.parse(r.out.trim())).toEqual({
      py39: true, py312: true, shadow: true, trigger: true, row: false, pragma: false,
    });
  });

  test("backup round-trips and the reloaded dump has a working FTS index", () => {
    expect(run(["init"]).rc).toBe(0);
    for (const s of ["alpha entry", "beta mentions journal_fts and sqlite_master"]) {
      expect(run(["add", "fact", s, "ctx"]).rc).toBe(0);
    }
    const b = run(["backup"]);
    expect(b.out).toContain("(verified)");
    expect(b.rc).toBe(0);
    const sql = join(vault, "journal.sql");
    const r = py(`
import sqlite3
c = sqlite3.connect(":memory:"); c.executescript(open(${JSON.stringify(sql)}).read())
print(c.execute("select count(*) from journal").fetchone()[0], c.execute("select count(*) from journal_fts where journal_fts match 'beta'").fetchone()[0])
`);
    expect(r.out.trim()).toBe("2 1");
    expect(readFileSync(sql, "utf8")).toContain("beta mentions journal_fts");
  });
});
