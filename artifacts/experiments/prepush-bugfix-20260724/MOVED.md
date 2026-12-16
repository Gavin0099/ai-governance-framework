# Moved: long-path experiment subtrees (#484)

The following directories were moved out of `main` so that a consumer can
check out the framework as a Git submodule on Windows without long-path
support. Their paths reached 206–225 characters here; under a consumer prefix
of 60–90 characters, checkout exceeds the Windows 260-character limit.

- `gate1-preregistration/` (216 files)
- `gate2-runtime/` (190 files)
- `gate3-route-v2/` (77 files)

**Nothing was deleted or edited.** The exact files are on the branch
`evidence/484-experiments-archive`, commit `fee5848d897d7aa504c53178c909bc58c710b386`, at the same paths and with
the same Git blob ids as `main` at `a5649435a1d6729daa9be06e499202432e6e0242`. The archive also carries the
`.gitattributes` of that commit so byte handling stays reproducible.

`MOVED-manifest.tsv` lists every moved path with its Git blob id, and the
SHA-256 and size of the **stored blob bytes**, i.e. what
`git show <commit>:<path>` prints. A working-tree checkout can differ for text
files because of line-ending conversion (with `core.autocrlf=true` on Windows,
71 of the 483 files are checked out with CRLF), so verify against blob bytes,
not against checked-out files:

```
git show <archive commit>:<path> | sha256sum     # equals the manifest SHA-256
git rev-parse <archive commit>:<path>            # equals the manifest blob id
```

To read a file without checking out the archive:

```
git fetch origin evidence/484-experiments-archive
git show fee5848d897d7aa504c53178c909bc58c710b386:<path from MOVED-manifest.tsv>
```

References to these paths elsewhere in `main` (memory, docs, evidence receipts)
were left unchanged on purpose; they remain resolvable through the archive.
No test or runtime code depends on these directories.
