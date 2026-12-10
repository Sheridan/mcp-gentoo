# 0009. The sets write boundary: direct file edits, not emerge

Package-set management (the `package-sets` capability) writes through the
typed adapter layer directly: enumeration reads the set registry through
`portage._sets.load_default_config`, and user-set creation, deletion, and
membership edits are plain file operations — atomic tempfile + `os.replace`
writes of the one-atom-per-line files under `/etc/portage/sets/`. No
`emerge` subprocess is involved in either direction.

This is the "future operation [that] may justify a different boundary"
reserved by [ADR 0003](0003-typed-portage-facade.md) and re-reserved by
[ADR 0007](0007-read-write-split-applied.md). Two facts make the emerge
subprocess the wrong tool here, verified against Portage 3.0.83 on the
target host:

- **emerge cannot express the operations.** It has no command to create an
  empty set and none to delete one — deleting a set is removing its file by
  hand. A subprocess boundary could carry additions (`--select`) at best,
  splitting one capability across two write paths.
- **The stability concern does not apply.** ADR 0003 routed writes through
  emerge because merge orchestration lives in a private module with no
  stability guarantee. Set files are configuration data, not merge state:
  the format is one atom per line, Portage's own loader is the only reader,
  and the daemon writes through the same atomic path Portage's
  `EditablePackageSet.write()` uses.

What this commits to:

- The write side of the typed facade is real code in a second sanctioned
  adapter, `src/mcp_gentoo/portage_sets.py`; the boundary audit in
  `tests/unit/test_portage_boundary.py` sanctions exactly
  `portage_read.py` and `portage_sets.py`, and a third importer still fails
  the suite.
- System sets — everything the registry does not build from the `usersets`
  multiset — are never written, and a user-set file named after a system
  set is never created: a duplicate name only lands in `SetConfig.errors`
  and would silently shadow the system set (trap 14 in
  `docs/portage-api-traps.md`).
- Writes stay inside `<usersets dir>/<validated name>`; the name grammar
  rejects every form Portage's loader skips, so a created set is always a
  set Portage and `list_sets` show.

Rejected alternatives:

- **`emerge --select` per addition** — cannot create or delete sets, pays a
  full emerge startup per call, and splits the capability in two.
- **Portage's `EditablePackageSet.add()`/`remove()`/`write()`** — `add()`
  silently parks invalid atoms in `_nonatoms` instead of raising, and
  `write()` rewrites the file sorted from parsed atoms, dropping comments
  and blank lines; the facade validates atoms itself and edits by line
  surgery, preserving everything it does not own.
- **A dedicated sets daemon or database** — the files on disk are the
  registry; a parallel store would fork the truth `emerge` reads.