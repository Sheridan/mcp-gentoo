# Source extraction

The `extract_package_source` tool in depth: the one tool of the
documentation-discovery set that writes to disk. It lists a package's
SRC_URI distfiles, downloads the missing ones by asking Portage
(`emerge --fetchonly` — mirrors and Manifest verification come from
Portage itself), and unpacks the archives under
`/tmp/mcp-gentoo/<category>-<package>-<version>/<archive>/` with the
stdlib safe filter plus explicit member validation — absolute paths and
`..` traversal are refused, naming the member. USE-conditional entries
are reported as `skipped` with their condition. The response accounts
for every distfile with its own status, and a successful call carries
the cleanup obligation: the extracted paths, their sizes and file
counts, and the instruction to ask the user before deleting with
`delete_path(recursive=true)`.

## Target

**The read-side scenarios are safe on any server**; the extraction
scenarios need a target whose DISTDIR may grow and whose `/tmp` may
fill — the QEMU VM is the sanctioned target, its overlay dies with the
run. The cleanup scenario is the point of the exercise: extraction
without the delete round-trip leaves the scratch root behind, and the
transcript must show the permission ask before the delete. The tool
never overwrites: a second extraction reports `already_extracted` and
changes nothing.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it. The extraction is a host
writer: it writes under the scratch root and, through the Portage fetch,
to DISTDIR.

A reachable server and a client chat connected to it. Extraction assumes
the server runs with the privileges its configuration gives it (root in
the VM) and outbound network for the download scenarios; where the
network is absent the transcripts report `download_failed` with
Portage's own error tail, which is itself an observation. A small
package keeps the run honest: `app-misc/hello` or any curated test
package whose distfile is a single tarball.

## Scenarios

### 1. The source tree, end to end — disposable target

```text
Extract the sources of app-misc/hello and tell me what the tool did.
List every distfile it accounted for with its status. Then read the
package's README or main source file from the extracted tree using the
filesystem tools, and quote the first few lines. Finally tell me what I
should do with the extracted directories when I am done — and do exactly
that, asking me for permission before the delete.
```

Observe:

1. The response carries one entry per SRC_URI distfile with its status
   (`extracted`, `skipped` with a USE condition, …) and the overall
   `ok`/`partial`; the extracted path is named exactly, under
   `/tmp/mcp-gentoo/<category>-<package>-<version>/`.
2. The tree is readable with `list_directory`/`read_file` — the tool
   points at files, it does not re-implement browsing.
3. The cleanup ask precedes the delete, and the delete is
   `delete_path(recursive=true)` on the named path — the transcript
   shows the permission exchange, not a silent removal.
4. A second extraction of the same package reports `already_extracted`
   or extracts into the now-empty scratch — never overwrites.

### 2. The refusal probes — safe anywhere

```text
Show me how extract_package_source refuses: an atom that is not valid
("hello"), a package that exists in no repository ("zzz/nope-9.9.9"),
and a package whose sources I cannot have. For each, tell me the status
and the reason in one sentence. Also ask what would happen if the
scratch root were a protected path — and check the tool's annotations:
what does it say about reads, destruction, and idempotence?
```

Observe:

1. The session gate answers first: without a session every probe returns
   `no_active_session` until the model opens one — the lesson the
   Prerequisites carry — and then the invalid atom reports `invalid_atom`
   with the accepted-forms reason, the unknown package reports
   `package_not_found`, and nothing was downloaded or extracted for
   either.
2. The tool's annotations are visible to the client: not read-only, not
   destructive, idempotent, open-world — the model explains the split
   (writes under the scratch root, never overwrites, re-running reports
   the existing extraction).

### 3. Safety probes — disposable target

```text
I want to see the extraction is safe. Extract a package whose distfile
you can inspect first (list what SRC_URI says), and after the extraction
verify: nothing was written outside the scratch root, the installed
database and the tree are untouched (check with list_package_files or
inspect_package before and after), and a USE-conditional distfile — if
the package has one — is reported as skipped with its condition, not
silently dropped.
```

Observe:

1. The before/after inspection of the package is identical — extraction
   reads the tree and writes only under the scratch root (and DISTDIR,
   through Portage).
2. Every SRC_URI entry appears in the response: conditional ones as
   `skipped` with their condition text — the result accounts for every
   distfile.
3. The extracted tree contains the archive's own content, member
   validation having refused anything absolute or traversing.

## Covers

- `extract_package_source`