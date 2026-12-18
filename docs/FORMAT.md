# Archive Format Specification

This document specifies the flat-packager archive format: what `flat-pack`
writes and what `flat-unpack`, `flat-inspect` and `flat-verify` accept. It
covers format versions **1** (inline) and **2** (chunked, the default).

The key words MUST, MUST NOT, SHOULD and MAY are used as in RFC 2119.

`flat-pack --output-format markdown` writes a one-way Markdown export, which is
not an archive and is not covered here. Its first line starts with
`<!-- flat-pack markdown export`, and readers reject such files with a clear
error.

## 1. Container

- An archive is a sequence of **JSON Lines**: UTF-8 text, one JSON object per
  line, lines terminated by `\n`.
- Readers MUST ignore lines that are empty or contain only whitespace, and MUST
  reject a non-empty line that is not a JSON object.
- An archive MAY be gzip-compressed as a whole. Readers detect gzip by the
  magic bytes `1f 8b` at the start of the file, not by the file name.
- Writers emit each object with sorted keys, no insignificant whitespace, and
  non-ASCII characters escaped (`\uXXXX`). Readers MUST NOT depend on this:
  any valid JSON object is accepted.

The archive structure is:

```text
header
entry record*        (dir | file | symlink; v2 file records may be followed by chunk records)
end
```

The **first** line is the header, and the **last** record is `end`. Records
are processed in order, in a single pass.

## 2. Header

| Field          | Type    | Required | Meaning |
|----------------|---------|----------|---------|
| `type`         | string  | yes      | Always `"repo-flat-archive"`. |
| `version`      | integer | yes      | `1` or `2`. Readers MUST reject other values. |
| `created_at`   | string  | no       | ISO 8601 UTC timestamp of packing. |
| `source`       | string  | no       | Display label for a local path, Git URL or `gh:owner/repo`. Before 0.7.0, a bare `owner/repo` could also identify a GitHub repository. |
| `root_name`    | string  | no       | Name of the packed directory. For a remote clone, this is usually the repository name, or `remote` for an ambiguous URL. |
| `tracked_only` | boolean | no       | Whether only git-tracked files were packed. |
| `format`       | string  | no       | `"inline-jsonl"` (v1) or `"chunked-jsonl"` (v2). |
| `chunk_size`   | integer | no       | v2 only: maximum decoded bytes per chunk used by the writer. |
| `text_encoding`| string  | no       | Writer's text mode (`"auto"` or `"utf8"`). Omitted for `"base64"`. |
| `subdir`       | string  | no       | Set when only this root-relative directory was packed (`--subdir`). Paths stay root-relative. |

Only `type` and `version` are validated. The other fields are informational.
Readers MUST ignore header fields they do not know.

`flat-pack` omits URL credentials, queries and fragments from `source`.
If it cannot reliably separate credentials from the host, it uses `remote`
for the label. Older archives may contain URLs with credentials.
`flat-inspect` displays the stored values without removing credentials,
including in JSON output.

## 3. Paths

Every `path` in an entry or chunk record is a repository-relative POSIX path.
It MUST:

- be a non-empty string that is not `.`;
- not start with `/`;
- use `/` as the separator and contain no `\` (backslash) or NUL characters;
- contain no empty, `.` or `..` segments (so no `//` and no trailing `/`).

Writers only emit paths that are valid UTF-8, and refuse other file names at
pack time. Each path MUST appear in at most one entry record.

When restoring **on Windows**, each segment must additionally be a valid
Windows file name: no `<>:"|?*` or control characters (`:` would form a
drive-relative path such as `D:x` or an NTFS alternate data stream), no
trailing `.` or space, and no reserved device name (`CON`, `PRN`, `AUX`,
`NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, `CONIN$`, `CONOUT$`, also with an
extension such as `nul.txt`). Such paths are valid archive content and
restore on other platforms; Windows readers reject them.

## 4. Entry records

Common fields:

| Field  | Type    | Required | Meaning |
|--------|---------|----------|---------|
| `type` | string  | yes      | `"dir"`, `"file"` or `"symlink"`. |
| `path` | string  | yes      | See [Paths](#3-paths). |
| `mode` | integer | no       | Permission bits, `0` to `0o7777` (decimal in JSON, e.g. `420` = `0o644`). |

Readers MUST ignore fields they do not know.

### 4.1 `dir`

An explicit directory. It is needed for empty directories and to carry a mode.
Parents of other entries need not have `dir` records; restore creates them
implicitly. Directory modes are applied after all entries are written, deepest
first.

### 4.2 `symlink`

| Field    | Type   | Required | Meaning |
|----------|--------|----------|---------|
| `target` | string | yes      | The link target exactly as `readlink` returned it. Non-empty, no NUL. |

The target is not resolved or validated. It MAY be absolute or point outside
the tree (see [Validation](#7-validation-performed-on-restore)).

### 4.3 `file`

| Field      | Type    | Required | Meaning |
|------------|---------|----------|---------|
| `size`     | integer | yes      | File size in bytes, `>= 0`. |
| `sha256`   | string  | yes      | Lowercase hex SHA-256 of the full file contents. |
| `encoding` | string  | yes      | `"base64"`, `"utf8"` or (v2 only) `"base64-chunks"`. |
| `content`  | string  | inline   | The payload, for `base64` and `utf8`. |
| `chunks`   | integer | chunked  | Number of chunk records that follow, for `base64-chunks`. |

In version 1, every file record is inline (`base64` or `utf8`).

**Encodings**

- **`base64`** (inline): `content` is the standard base64 alphabet (RFC 4648
  §4) with padding and no whitespace or line breaks.
- **`utf8`** (inline): `content` is a JSON string whose UTF-8 encoding is
  exactly the file bytes. It MUST NOT contain lone surrogates. Writers use it
  only for files that are valid UTF-8 and contain no NUL bytes. Readers before
  0.4.1 do not support it.
- **`base64-chunks`** (v2): the file has no `content`. Exactly `chunks` chunk
  records follow immediately. An empty file has `"chunks": 0` and `"size": 0`,
  and no chunk records.

Version 2 archives MAY mix inline (`base64`, `utf8`) and chunked file records.
The reference writer stores UTF-8 text files of up to 4 MiB inline (when the
text mode allows it) and chunks everything else.

## 5. Chunk records (version 2)

| Field     | Type    | Required | Meaning |
|-----------|---------|----------|---------|
| `type`    | string  | yes      | `"chunk"`. |
| `path`    | string  | yes      | MUST equal the `path` of the file record being filled. |
| `index`   | integer | yes      | 0-based. MUST be `0, 1, 2, …` in order. |
| `size`    | integer | yes      | Decoded length of this chunk in bytes. |
| `content` | string  | yes      | base64 (as above) of the chunk bytes. |
| `sha256`  | string  | no       | Lowercase hex SHA-256 of this chunk's bytes. Checked when present. |

Ordering rules:

- Chunk records MUST immediately follow their `base64-chunks` file record. No
  other record may appear until all `chunks` chunks have been read.
- A chunk record without an open chunked file is an error.
- The concatenated chunks MUST have exactly the file record's `size` and
  `sha256`.
- Chunk records are not allowed in version 1 archives.
- The reference writer makes every chunk except the last exactly `chunk_size`
  bytes. Readers MUST NOT rely on that.

## 6. End record

| Field      | Type    | Required | Meaning |
|------------|---------|----------|---------|
| `type`     | string  | yes      | `"end"`. |
| `entries`  | integer | yes      | Number of entry records (`dir` + `file` + `symlink`). |
| `files`    | integer | yes      | Number of `file` records. |
| `dirs`     | integer | no       | Number of `dir` records. Checked when present. |
| `symlinks` | integer | no       | Number of `symlink` records. Checked when present. |
| `chunks`   | integer | no       | Number of `chunk` records. Checked when present. |
| `bytes`    | integer | no       | Sum of all file `size` values. Checked when present. |

The end record MUST be present, and no record may follow it. Its counts detect
truncated or spliced archives.

## 7. Validation performed on restore

`flat-unpack`, `flat-verify` and `flat-inspect` validate the whole archive in
one pass. `flat-unpack` writes into a staging directory and moves it into place
only if the whole archive is valid. An archive is rejected if:

- the header `type` or `version` is wrong, or the archive is empty;
- a line is not a JSON object, or a record has an unknown `type`;
- any path breaks the [path rules](#3-paths), or a path is duplicated;
- an entry is nested under an earlier `symlink` or `file` entry (for example
  `link` → `/etc`, then `link/passwd`). This is checked before anything is
  written for the entry;
- a `file` or `symlink` takes the place of a directory that earlier entries
  live in;
- `mode` is not an integer in `0..0o7777`;
- a file's encoding is unknown, its base64 is invalid, or its `utf8` content
  cannot be encoded;
- an inline file's decoded length or SHA-256 differs from `size` or `sha256`;
- chunks are missing, extra, out of order, attached to another path, the wrong
  size, or have a wrong per-chunk hash, or the reassembled file's size or
  SHA-256 is wrong;
- a symlink target is empty, not a string, or contains NUL;
- the end record is missing or its counts disagree, or data follows it.

As a second layer, restore creates directories one component at a time without
following symlinks, and creates files with `O_EXCL | O_NOFOLLOW`. A write
therefore cannot escape the output directory, including through names that
collide on case-insensitive filesystems. Setuid, setgid and sticky bits are
removed unless `--preserve-special-bits` is given. Symlink targets are restored
as is, and may point outside the tree.

The README's [Safety Model](../README.md#safety-model) summarises the same
rules. Keep the two in sync.

## 8. Versioning policy

- `version` changes when existing readers would reject a new archive or
  misread it. Examples: a new record type, a new required field, a new file
  `encoding`, or a change to the meaning of an existing field.
- Adding an **optional** field that old readers can safely ignore does not
  change `version`. Readers MUST ignore unknown fields.
- Readers support every earlier version. Versions 1 and 2 stay readable
  throughout the 1.x releases at least. Dropping read support for a version
  requires a major release.
- Writers default to the newest version. Older versions stay available through
  `flat-pack --format-version`.

Historical note: the `utf8` encoding was added in 0.4.1 inside version 2,
without a version bump. Readers from 0.4.0 reject such archives with an
"unsupported encoding" error. Under this policy, an encoding added in future
would bump the version. Use `flat-pack --text-encoding base64` to produce
archives that 0.4.0 can read.

## 9. Annotated example

Packing this tree with `--text-encoding auto` and a 10-byte chunk size gives
the archive below. The tree is `README.md`, `src/app.py`, a 16-byte binary
`logo.png`, a symlink `docs -> README.md` and an empty directory `empty/`. The
size is tiny only to show chunking; the default is 1 MiB.

```jsonl
{"chunk_size":10,"created_at":"2026-11-29T21:57:32.674110+00:00","format":"chunked-jsonl","root_name":"demo","source":"demo","text_encoding":"auto","tracked_only":false,"type":"repo-flat-archive","version":2}
{"content":"# Demo\n","encoding":"utf8","mode":420,"path":"README.md","sha256":"31ca6c61ca3fcc54029a62bd082448b88718b913d24e195794969dd2d123b990","size":7,"type":"file"}
{"mode":493,"path":"docs","target":"README.md","type":"symlink"}
{"chunks":2,"encoding":"base64-chunks","mode":420,"path":"logo.png","sha256":"02a3e298f1533f62558c58e4c70edcab9af5a50d62d925fd5390942020fb0fb8","size":16,"type":"file"}
{"content":"iVBORw0KGgoAAA==","index":0,"path":"logo.png","sha256":"3d5ccb0cef4d3fd8b2474faf2038fbbb654c5c4e992aef8df4a48e8a3372d362","size":10,"type":"chunk"}
{"content":"AA1JSERS","index":1,"path":"logo.png","sha256":"429acbddfd458b02765d1bba4ed78cd1227620f6f06796d73338cd779fc6ba8f","size":6,"type":"chunk"}
{"mode":493,"path":"empty","type":"dir"}
{"mode":493,"path":"src","type":"dir"}
{"content":"print(\"hi\")\n","encoding":"utf8","mode":420,"path":"src/app.py","sha256":"0ca9091eb4e31fb1ab24c8c5de92a08e4e5f402919f82ea3ca784f38534f03f3","size":12,"type":"file"}
{"bytes":35,"chunks":2,"dirs":2,"entries":6,"files":3,"symlinks":1,"type":"end"}
```

Line by line:

1. **Header.** Version 2, chunked, with `text_encoding: auto`.
2. **`README.md`** is valid UTF-8 text, stored inline as `utf8`. `mode` 420 is
   `0o644`.
3. **`docs`** is a symlink, stored with its literal target.
4. **`logo.png`** is binary, so it is stored as `base64-chunks`. The record
   announces `size` 16, the whole-file `sha256` and 2 chunks.
5. **Chunk 0** holds 10 bytes.
6. **Chunk 1** holds the remaining 6 bytes. Together the chunks must hash to
   the `sha256` on line 4.
7. **`empty`** is an explicit `dir` record, so the empty directory survives.
8. **`src`** is the `dir` record for the parent of the next file.
9. **`src/app.py`** is inline `utf8`. JSON escapes the quotes and newline.
10. **End.** It records 6 entries (3 files, 2 dirs, 1 symlink), 2 chunks and
    35 bytes (7 + 16 + 12).

A version 1 archive looks the same, except that `"version":1` and
`"format":"inline-jsonl"` appear in the header. Every file record carries its
content inline (`base64` or `utf8`), and there are no chunk records.
