#!/usr/bin/env python3
"""Semantic index for an agent's memory vault.

Builds a keyword-based semantic index of all markdown files in .knowledge/.
Designed to be driven by a model subagent that generates summaries and
keywords for each file, then updates the index via the `update` command.

The index lives at .knowledge/meta/semantic-index.json and supports search
by keyword overlap, structured JSON output for reranking, and miss
logging for evaluation.

Usage:
  # Scan vault — print files that need indexing
  python3 scripts/index-vault.py scan

  # Print a single file's content + hash (for the subagent to summarize)
  python3 scripts/index-vault.py file .knowledge/some/note.md

  # Update index entry after subagent generates summary + keywords
  python3 scripts/index-vault.py update <path> <summary> <keywords-csv> [related-csv]

  # Search by keyword overlap
  python3 scripts/index-vault.py search <query>

  # Search with structured JSON output (for subagent reranking)
  python3 scripts/index-vault.py search-json <query>

  # Log a missed association (query didn't surface expected file)
  python3 scripts/index-vault.py miss <query> <expected-path> [reason]

  # Show miss log
  python3 scripts/index-vault.py misses

  # Show index stats
  python3 scripts/index-vault.py stats

  # Drop entries whose file is gone (--dry-run lists them, changes nothing)
  python3 scripts/index-vault.py prune [--dry-run]
"""

import contextlib
import fcntl
import glob
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
import config


def _index_file():
    """Return path to the semantic index JSON file."""
    return os.path.join(config.vault_dir(), 'meta', 'semantic-index.json')


def _miss_log_file():
    """Return path to the miss log JSON file."""
    return os.path.join(config.vault_dir(), 'meta', 'miss-log.json')


def content_hash(text):
    """Short SHA-256 hash for change detection."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def load_index():
    """Load index from disk. A missing file is a fresh, empty index.

    An index that exists but does not parse is NOT empty: treating it as empty let the
    next save write only its own entries (Vacherin 2026-12-20 02:08Z, 1145 -> 43, two
    writers raced on an in-place write). Refuse loudly instead; nothing is written.
    """
    idx = _index_file()
    try:
        with open(idx, 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        return {'version': 1, 'entries': {}}
    except json.JSONDecodeError as e:
        print(f'Error: {idx} exists but is not valid JSON ({e}). Refusing to treat it as an '
              f'empty index: a save would then drop every entry. Nothing was written. Rebuild '
              f'the index or restore the file, then re-run.', file=sys.stderr)
        sys.exit(2)


@contextlib.contextmanager
def index_lock():
    """Exclusive lock for a read-modify-write of the index, shared by EVERY writer.

    kx-sweep's own mkdir lock covered only the sweep: a persona's boot `update` raced it
    and one writer read a half-written file (2026-12-20). flock on a sidecar file
    serializes all index-vault.py writers on the host, whatever started them.
    """
    meta = os.path.dirname(_index_file())
    os.makedirs(meta, exist_ok=True)
    lock_path = os.path.join(meta, '.semantic-index.lock')
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o660)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def save_index(index):
    """Write index to disk atomically: temp file in the same dir, then rename over.

    A reader never sees a partial file. The old file's mode and group carry over, so a
    shared vault stays group-writable (the 2026-09-15 0644 lock-out). If the dir is not
    writable by this uid, fall back to an in-place write (still under index_lock) and say so.
    """
    idx = _index_file()
    d = os.path.dirname(idx)
    os.makedirs(d, exist_ok=True)
    data = json.dumps(index, indent=2)
    try:
        st = os.stat(idx)
    except FileNotFoundError:
        st = None
    try:
        fd, tmp = tempfile.mkstemp(dir=d, prefix='.semantic-index.', suffix='.tmp')
    except PermissionError as e:
        print(f'Warning: cannot create a temp file in {d} ({e}); writing {idx} in place '
              f'(not atomic: a concurrent reader may see a partial file).', file=sys.stderr)
        with open(idx, 'w') as f:
            f.write(data)
        return
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if st is not None:
            os.chmod(tmp, st.st_mode & 0o7777)
            if st.st_gid != os.stat(tmp).st_gid:
                try:
                    os.chown(tmp, -1, st.st_gid)
                except PermissionError as e:
                    print(f'Warning: could not keep group {st.st_gid} on {idx} ({e}); the '
                          f'new file has this uid\'s group.', file=sys.stderr)
        os.replace(tmp, idx)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def read_vault_text(fpath):
    """Return fpath's text, or None when the bytes are not UTF-8 (a gzip or other binary file
    saved under a .md name). The caller decides what None means; this logs the full error and
    the path to stderr, never silently."""
    with open(fpath, 'rb') as f:
        data = f.read()
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as e:
        kind = ' (gzip data)' if data[:2] == b'\x1f\x8b' else ''
        print(f'UNREADABLE: {fpath}: not UTF-8 text{kind}: {type(e).__name__}: {e}', file=sys.stderr)
        return None


def vault_files():
    """Find all markdown files in the vault and any extra_dirs."""
    files = []
    for d in config.vault_dirs():
        files.extend(glob.glob(os.path.join(d, '**', '*.md'), recursive=True))
    return sorted(files)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_scan():
    """Find files needing indexing. Prints info for a subagent to process."""
    index = load_index()
    files = vault_files()
    needs_indexing = []
    unreadable = []

    for fpath in files:
        text = read_vault_text(fpath)
        if text is None:
            unreadable.append(fpath)
            continue
        h = content_hash(text)
        entry = index['entries'].get(fpath)
        if entry and entry.get('content_hash') == h:
            continue
        needs_indexing.append(fpath)
        print(f'NEEDS_INDEX: {fpath}')
        print(f'  hash: {h}')
        # Preview first 5 lines for context
        for line in text.split('\n')[:5]:
            print(f'  | {line}')
        print()

    if not needs_indexing:
        print('All files indexed and up to date.')
    else:
        print(f'\n{len(needs_indexing)} file(s) need indexing.')
    if unreadable:
        print(f'{len(unreadable)} file(s) skipped: not UTF-8 text (paths and errors on stderr).')

    return needs_indexing


def cmd_file(fpath):
    """Print file contents and hash for a subagent to summarize."""
    if not os.path.isfile(fpath):
        print(f'Error: file not found: {fpath}')
        sys.exit(1)
    text = read_vault_text(fpath)
    if text is None:
        print(f'Error: {fpath} is not UTF-8 text; refusing to index it.', file=sys.stderr)
        sys.exit(1)
    print(text)
    print(f'\nContent hash: {content_hash(text)}')


def cmd_update(fpath, summary, keywords, related=None):
    """Update a single entry in the index."""
    if not os.path.isfile(fpath):
        print(f'Error: file not found: {fpath}')
        sys.exit(1)
    text = read_vault_text(fpath)
    if text is None:
        print(f'Error: {fpath} is not UTF-8 text; refusing to index it.', file=sys.stderr)
        sys.exit(1)
    with index_lock():
        index = load_index()
        index['entries'][fpath] = {
            'source_path': fpath,
            'content_hash': content_hash(text),
            'summary': summary,
            'keywords': keywords,
            'related': related or [],
        }
        save_index(index)
    print(f'Indexed: {fpath} ({len(keywords)} keywords)')


def _expand_keywords(keywords):
    """Expand compound keywords into individual terms for partial matching.

    "Borden twins" -> {"borden twins", "borden", "twins"}
    """
    terms = set()
    for k in keywords:
        kl = k.lower()
        terms.add(kl)
        parts = kl.split()
        if len(parts) > 1:
            terms.update(parts)
    return terms


def cmd_search(query, expanded_terms=None):
    """Search by keyword overlap with query terms. Prints ranked results.

    If expanded_terms is provided (comma-separated string or list), those
    terms are included as additional query terms at reduced weight (0.6x).
    This enables Haiku-powered query expansion without changing the core
    scoring logic.
    """
    index = load_index()
    query_terms = set(query.lower().split())

    # Parse expanded terms if provided
    expansion = set()
    if expanded_terms:
        if isinstance(expanded_terms, str):
            expansion = {t.strip().lower() for t in expanded_terms.split(',') if t.strip()}
        else:
            expansion = {t.lower() for t in expanded_terms}
        expansion -= query_terms  # Don't double-count original terms

    results = []

    for fpath, entry in index['entries'].items():
        entry_terms = _expand_keywords(entry.get('keywords', []))
        summary_terms = set(entry.get('summary', '').lower().split())
        # Original query terms: full weight for keywords, half for summary
        kw_overlap = len(query_terms & entry_terms)
        summary_overlap = len(query_terms & summary_terms) * 0.5
        # Expanded terms: reduced weight (0.6 for keywords, 0.3 for summary)
        exp_kw_overlap = len(expansion & entry_terms) * 0.6 if expansion else 0
        exp_summary_overlap = len(expansion & summary_terms) * 0.3 if expansion else 0
        score = kw_overlap + summary_overlap + exp_kw_overlap + exp_summary_overlap
        if score > 0:
            results.append((score, fpath, entry))

    results.sort(key=lambda x: -x[0])

    if not results:
        print(f'No matches for: {query}')
        return []

    print(f'Results for: {query}')
    if expansion:
        print(f'  (expanded: {", ".join(sorted(expansion))})')
    print()
    for score, fpath, entry in results[:10]:
        print(f'  [{score:.1f}] {fpath}')
        print(f'        {entry.get("summary", "")[:100]}')
        matched = query_terms & _expand_keywords(entry.get('keywords', []))
        exp_matched = expansion & _expand_keywords(entry.get('keywords', [])) if expansion else set()
        if matched or exp_matched:
            parts = []
            if matched:
                parts.append(', '.join(sorted(matched)))
            if exp_matched:
                parts.append(f'expanded: {", ".join(sorted(exp_matched))}')
            print(f'        matched: {" | ".join(parts)}')
        print()

    return results


def cmd_search_json(query, top_n=10, expanded_terms=None):
    """Search and return structured JSON for subagent reranking."""
    index = load_index()
    query_terms = set(query.lower().split())

    expansion = set()
    if expanded_terms:
        if isinstance(expanded_terms, str):
            expansion = {t.strip().lower() for t in expanded_terms.split(',') if t.strip()}
        else:
            expansion = {t.lower() for t in expanded_terms}
        expansion -= query_terms

    results = []

    for fpath, entry in index['entries'].items():
        entry_terms = _expand_keywords(entry.get('keywords', []))
        summary_terms = set(entry.get('summary', '').lower().split())
        kw_overlap = len(query_terms & entry_terms)
        summary_overlap = len(query_terms & summary_terms) * 0.5
        exp_kw_overlap = len(expansion & entry_terms) * 0.6 if expansion else 0
        exp_summary_overlap = len(expansion & summary_terms) * 0.3 if expansion else 0
        score = kw_overlap + summary_overlap + exp_kw_overlap + exp_summary_overlap
        if score > 0:
            results.append((score, fpath, entry))

    results.sort(key=lambda x: -x[0])

    candidates = []
    for score, fpath, entry in results[:top_n]:
        matched_kw = sorted(query_terms & _expand_keywords(entry.get('keywords', [])))
        exp_matched = sorted(expansion & _expand_keywords(entry.get('keywords', []))) if expansion else []
        candidates.append({
            'path': fpath,
            'keyword_score': score,
            'summary': entry.get('summary', ''),
            'keywords': entry.get('keywords', []),
            'matched_keywords': matched_kw,
            'expanded_matched': exp_matched,
            'related': entry.get('related', []),
        })

    output = {
        'query': query,
        'query_terms': sorted(query_terms),
        'expanded_terms': sorted(expansion) if expansion else [],
        'candidate_count': len(candidates),
        'candidates': candidates,
    }
    print(json.dumps(output, indent=2))
    return output


def cmd_miss(query, expected_path, reason=''):
    """Log a search miss for evaluation."""
    miss_log = _miss_log_file()
    try:
        with open(miss_log, 'r') as f:
            log = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        log = []

    log.append({
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'query': query,
        'expected_path': expected_path,
        'reason': reason,
    })
    os.makedirs(os.path.dirname(miss_log), exist_ok=True)
    with open(miss_log, 'w') as f:
        json.dump(log, f, indent=2)
    print(f'Logged miss: query=\'{query}\' expected=\'{expected_path}\'')


def cmd_misses():
    """Print the miss log for review."""
    try:
        with open(_miss_log_file(), 'r') as f:
            log = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        print('No misses logged yet.')
        return

    print(f'Miss log: {len(log)} entries\n')
    for entry in log:
        print(f'  [{entry.get("timestamp", "?")[:10]}] query: {entry["query"]}')
        print(f'    expected: {entry["expected_path"]}')
        if entry.get('reason'):
            print(f'    reason: {entry["reason"]}')
        print()


def cmd_stats():
    """Print index statistics."""
    index = load_index()
    entries = index.get('entries', {})
    total_files = len(vault_files())
    indexed = len(entries)

    all_keywords = set()
    for entry in entries.values():
        all_keywords.update(k.lower() for k in entry.get('keywords', []))

    # Check for stale entries (files that were deleted)
    stale = [p for p in entries if not os.path.isfile(p)]

    print(f'Vault files:      {total_files}')
    print(f'Indexed:          {indexed}')
    print(f'Unique keywords:  {len(all_keywords)}')
    if stale:
        print(f'Stale entries:    {len(stale)} (indexed file no longer exists)')
    if all_keywords:
        sample = sorted(all_keywords)[:20]
        print(f'Sample keywords:  {", ".join(sample)}')

    # Miss log stats
    try:
        with open(_miss_log_file(), 'r') as f:
            misses = json.load(f)
        print(f'Logged misses:    {len(misses)}')
    except (FileNotFoundError, json.JSONDecodeError):
        pass


def _confirmed_gone(path, rel_prefixes, kept=None):
    """True only when the OS says the path does not exist.

    os.path.isfile() is also False for a path we may not read (another uid's tree,
    an unmounted volume's parent): pruning on that would empty a live index. So only
    FileNotFoundError/NotADirectoryError count as gone; any other error keeps the entry.

    Keys are written as the vault dir was given: the default '.knowledge' makes them
    relative to the project cwd. A relative key is checked only when it lies under a
    relative vault dir that resolves from here (rel_prefixes); any other relative key
    would resolve against the wrong directory, so it is kept.
    """
    if not os.path.isabs(path):
        norm = os.path.normpath(path)
        if not any(norm.startswith(pre + os.sep) for pre in rel_prefixes):
            print(f'  keep (relative key outside the vault as given here): {path}', file=sys.stderr)
            if kept is not None:
                kept['relative'] += 1
            return False
    try:
        os.stat(path)
        return False
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError as e:
        print(f'  keep (cannot check: {type(e).__name__}: {e}): {path}', file=sys.stderr)
        if kept is not None:
            kept['unreadable'] += 1
        return False


def cmd_prune(dry_run=False):
    """Drop index entries whose file no longer exists. Returns the dropped paths."""
    vault = config.vault_dir()
    if not os.path.isdir(vault):
        print(f'Error: vault dir not found: {vault} (refusing to prune against a missing vault)')
        sys.exit(1)
    with index_lock():
        return _prune_locked(dry_run)


def _prune_locked(dry_run):
    index = load_index()
    entries = index.get('entries', {})
    total = len(entries)
    rel_prefixes = [os.path.normpath(d) for d in config.vault_dirs()
                    if not os.path.isabs(d) and os.path.isdir(d)]
    kept = {'relative': 0, 'unreadable': 0}
    gone = sorted(p for p in entries if _confirmed_gone(p, rel_prefixes, kept))
    for p in gone:
        print(f'{"WOULD DROP" if dry_run else "DROP"}: {p}')
    if gone and not dry_run:
        for p in gone:
            del entries[p]
        save_index(index)
    verb = 'would drop' if dry_run else 'dropped'
    summary = f'prune: {verb} {len(gone)} of {total} entries; {total - len(gone)} remain'
    # Kept-unchecked entries were never tested, so the count above is a floor, not the
    # number of gone files. Name them: a run with another cwd or --vault counts differently.
    if kept['relative'] or kept['unreadable']:
        summary += (f" (unchecked, kept: {kept['relative']} relative key(s) outside the vault"
                    f" as given here, {kept['unreadable']} unreadable; run from the project dir"
                    f" with the default vault to check relative keys)")
    print(summary)
    return gone


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

USAGE = """\
Usage: index-vault.py [--vault <path>] <command> [args]

Commands:
  scan                              Find files needing indexing
  file <path>                       Print file content + hash
  search <query>                    Search by keyword overlap
  search <query> --expand <terms>   Search with expanded terms (reduced weight)
  search-json <query>               Search with JSON output for reranking
  search-json <query> --expand <t>  JSON search with expanded terms
  update <path> <summary> <kw-csv>  Update index entry
  miss <query> <expected> [reason]  Log a search miss
  misses                            Show miss log
  stats                             Show index statistics
  prune [--dry-run]                 Drop entries whose file is gone
"""

if __name__ == '__main__':
    # Parse --vault before command dispatch
    args = sys.argv[1:]
    if '--vault' in args:
        idx = args.index('--vault')
        if idx + 1 < len(args):
            config.set_vault_dir(args[idx + 1])
            args = args[:idx] + args[idx + 2:]
        else:
            print('Error: --vault requires a path argument')
            sys.exit(1)

    if len(args) < 1:
        print(USAGE)
        sys.exit(1)

    cmd = args[0]

    if cmd == 'scan':
        cmd_scan()
    elif cmd == 'file':
        if len(args) < 2:
            print('Usage: index-vault.py file <path>')
            sys.exit(1)
        cmd_file(args[1])
    elif cmd in ('search', 'search-json'):
        if len(args) < 2:
            print(f'Usage: index-vault.py {cmd} <query> [--expand <terms-csv>]')
            sys.exit(1)
        # Parse --expand flag from args
        cmd_args = args[1:]
        expanded = None
        if '--expand' in cmd_args:
            eidx = cmd_args.index('--expand')
            if eidx + 1 < len(cmd_args):
                expanded = cmd_args[eidx + 1]
                cmd_args = cmd_args[:eidx]  # query is everything before --expand
            else:
                print('Error: --expand requires a comma-separated terms argument')
                sys.exit(1)
        query = ' '.join(cmd_args)
        if cmd == 'search':
            cmd_search(query, expanded_terms=expanded)
        else:
            cmd_search_json(query, expanded_terms=expanded)
    elif cmd == 'update':
        UPDATE_USAGE = ('Usage: index-vault.py update <path> <summary> <keywords-csv> [related-csv]\n'
                        "   or: index-vault.py update <path> --stdin <<'EOF'\n"
                        '       <summary line>\n       <keywords-csv line>\n       [related-csv line]\n       EOF')
        # --stdin keeps the prose summary out of shell arguments, where the shell would
        # interpolate it first (backticks and $(...) execute; an apostrophe ends a '...' early).
        if len(args) == 3 and args[2] == '--stdin':
            if sys.stdin.isatty():
                print('index-vault.py update --stdin: summary and keywords must come on stdin (a quoted heredoc)')
                print(UPDATE_USAGE)
                sys.exit(2)
            lines = [l.strip() for l in sys.stdin.read().split('\n')]
            while lines and not lines[-1]:
                lines.pop()
            if len(lines) < 2 or len(lines) > 3 or not lines[0] or not lines[1]:
                print('index-vault.py update --stdin: expected 2-3 lines (summary, keywords-csv, [related-csv]); '
                      f'got {len(lines)}')
                print(UPDATE_USAGE)
                sys.exit(2)
            fpath = args[1]
            summary = lines[0]
            kw_csv = lines[1]
            rel_csv = lines[2] if len(lines) > 2 else ''
        else:
            if len(args) < 4:
                print(UPDATE_USAGE)
                sys.exit(1)
            fpath = args[1]
            summary = args[2]
            kw_csv = args[3]
            rel_csv = args[4] if len(args) > 4 else ''
        keywords = [k.strip() for k in kw_csv.split(',')]
        related = [r.strip() for r in rel_csv.split(',') if r.strip()] if rel_csv else []
        cmd_update(fpath, summary, keywords, related)
    elif cmd == 'miss':
        if len(args) < 3:
            print('Usage: index-vault.py miss <query> <expected-path> [reason]')
            sys.exit(1)
        cmd_miss(args[1], args[2], args[3] if len(args) > 3 else '')
    elif cmd == 'misses':
        cmd_misses()
    elif cmd == 'stats':
        cmd_stats()
    elif cmd == 'prune':
        extra = [a for a in args[1:] if a != '--dry-run']
        if extra:
            print('Usage: index-vault.py prune [--dry-run]')
            sys.exit(1)
        cmd_prune(dry_run='--dry-run' in args[1:])
    else:
        print(f'Unknown command: {cmd}')
        print(USAGE)
        sys.exit(1)
