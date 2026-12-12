# Test packages

`tests/packages_for_tests` is the committed list of packages the integration
suite may operate on. One Gentoo package atom per line; blank lines and lines
starting with `#` are ignored. The list exists because integration tests must
run against a real tree, and a real tree means real packages — curation is a
human act, so it is recorded in a reviewed file rather than hardcoded in test
bodies where it would be invisible (design decision 5 of the
`add-package-info` change).

## The safety property an entry must satisfy

**Building or removing an entry must not be able to affect critical parts of
the operating system the suite runs on — the test VM (ADR 0014).** An
entry is curated only when all of the following hold:

- **It exists in the tree.** `portdb.cp_list(atom)` is non-empty; the
  integration suite asserts this for every entry on every run, so curation
  drift fails loudly instead of silently skipping.
- **It is not in the world file** (`/var/lib/portage/world`). A world member
  is something the operator asked to keep; tests do not get to touch it.
- **It is not installed as a dependency of anything.** A package that is not
  installed cannot be depended on by the running system, and one that is
  installed outside the world is a dependency — removing it would take
  something with it.

Leaf utilities are the natural candidates: small, no critical runtimes,
buildable in seconds. The current entries (`app-editors/mg`,
`app-text/html2text`, `net-misc/ipcalc-ng`) were checked against all three
properties inside the test VM (the suite's environment — ADR 0014);
re-check them when the golden image is recreated.

## How the list is consumed

- The harness `tests/package_list.py` parses the file: malformed lines fail
  with the file path, the line number, and the offending content
  (`PackageListError`). Its unit tests live under `tests/unit` — parsing
  needs neither Gentoo nor Portage.
- Integration tests take their targets from the `package_list` fixture
  instead of hardcoding atoms, so a miscurated entry is a list-editing
  conversation, not a test-body archaeology dig.

## The subset guard

`tests/package_list.py` also ships `assert_removals_are_safe`: before any
destructive operation, the removal set is checked against the list, and a set
that is not a subset of it aborts the run (`UnsafeRemovalError`, naming every
offender). Curation is a human act and humans err — the guard converts a bad
entry from "the test suite removed a package the VM's system depends
on" into "the test suite refused to run" (design decision 6).

The `add-package-info` change ships no destructive operation — inspection is
read only — but the guard lands now so the first destructive change inherits
it instead of building its own.

## Curating a new entry

Add the atom to the file, one per line, and verify the three safety
properties above inside the test VM — a probe in the running VM (`make
qemu_start`, then one-off commands through `tests/qemu/ssh.sh`) is the
natural instrument: the tree, the world file (`/var/lib/portage/world`), and
the installed database (`/var/db/pkg`) it reads are the guest's, never the
host's. The list is reviewed code: an entry is a grant that the test suite
may build or remove that package inside the test VM.