# Package documentation

The documentation-discovery surface: `get_package_documentation` maps
where a package's documentation lives — the installed man/info/doc files
its database records classify, the tree's pointers (homepage, remote-id
URLs, metadata.xml), the ebuild artifacts (vdb copy, repository ebuild,
patch directory, ChangeLog, live-ebuild repository hints), and the
distfiles with their DISTDIR status — as typed pointers, every entry
naming the tool that consumes it in `read_with`. `read_package_documentation`
serves their content: any absolute path, decompressed (gz/bz2/xz/zstd),
format-named (man-roff, info, html, text), local HTML through the same
converter chain `fetch_url` uses, in the `read_file` modes. The map never
inlines content and never fetches; the reader never writes.

## Target

**Every scenario is safe on any server** — both tools are read only: the
map makes no network request and writes nothing, the reader decompresses
in memory. The scenarios assume a server whose host has installed
packages with real documentation (a man page or a doc directory makes
the inventory visible) and, for the conversion observation, an HTML
converter or its absence. No disposable target, no privileges beyond the
service's own.

## Prerequisites

A reachable server and a client chat connected to it. The map scenario
assumes at least one installed package whose documentation you can name
(`mc`, `openssh`, or whatever the host carries); the tree-only variant
needs a package in the tree that is not installed.

## Scenarios

### 1. Map → read: the two-step flow — safe anywhere

```text
Map the documentation of mc (or another installed package you pick). List
the sources it found by kind — man, info, doc, data, and the tree's
pointers — and say which tool each kind points at. Then read the package's
man page with the documentation reader and quote its first lines, and read
one compressed doc file the same way. Tell me what format and compression
each response named.
```

Observe:

1. Every map entry carries kind, location, status, and a `read_with`
   hint — the model explains the flow without the prompt spelling it out.
2. The man page reads back decompressed with `format: man-roff` and the
   compression named; a `.bz2` doc file reads as text the same way —
   `read_file` alone would have called it binary.
3. The map made no network request and wrote nothing: the transcript
   shows only the two reads.

### 2. Tree-only packages and the not-installed categories — safe anywhere

```text
Map a package that is in the tree but not installed on this host. What
does the map return for the local documentation categories? Which sources
are still useful, and what do their read_with hints say?
```

Observe:

1. The local categories (man, info, doc, data) come back with
   `not_installed` status — reported, never omitted.
2. The tree's pointers survive: ebuild paths, metadata.xml, homepage and
   remote-id URLs (`fetch_url`), distfiles with their DISTDIR status
   (`extract_package_source`).

### 3. The pointers' consumers — safe anywhere

```text
From the map of an installed package, pick one upstream URL and fetch it
with the fetch tool; pick a distfile and say which tool would unpack it;
pick the patch directory and say how you would list it. Do not fetch or
unpack anything here — just show me that every kind of pointer names a
tool that can consume it.
```

Observe:

1. Upstream entries name `fetch_url`, distfiles name
   `extract_package_source`, the patch directory names `list_directory` —
   the map's `read_with` hints match the tools that exist.
2. No call is made beyond the map: the exercise is about the pointers,
   and the model resists the urge to follow them.

### 4. HTML and the converter dependency — safe anywhere

```text
Read an HTML documentation file from an installed package with the
documentation reader (the map's doc or data entries, if any are HTML).
Tell me what format the response named and which converter produced the
text — or, if no converter is installed, what the server asks me to
install.
```

Observe:

1. With a converter installed, the response names `format: html` and the
   converter that ran.
2. Without one, the response asks to install `app-text/html2text` and
   returns no raw HTML — the explicit-dependency principle, not a silent
   fallback.
3. If no HTML doc exists on the host, the model says so plainly instead
   of forcing a conversion.

## Covers

- `get_package_documentation`
- `read_package_documentation`