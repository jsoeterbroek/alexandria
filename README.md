# Alexandria

Build a personal [ZIM](https://wiki.openzim.org/wiki/ZIM_file_format) collection
from Project Gutenberg ebooks. Alexandria downloads the ebook HTML and RDF
metadata, splits it into chapters, rewrites links and images, and packs each
book into its own searchable ZIM archive with
[libzim](https://github.com/openzim/python-libzim).

Every book is also assigned to one shelf. The shelf becomes the archive's
`_category` tag (for Kiwix's category filter) and a plain tag of the same name
(visible on Kiwix book cards), and selects the Kiwix library file that lists
the book:

| Shelf               | Library file                            |
|---------------------|-----------------------------------------|
| `classical`         | `output/library-classical.xml`          |
| `literature`        | `output/library-literature.xml`         |
| `gothic_scifi`      | `output/library-gothic-scifi.xml`       |
| `religion`          | `output/library-religion.xml`           |
| `history`           | `output/library-history.xml`            |
| `philosophy`        | `output/library-philosophy.xml`         |
| `science`           | `output/library-science.xml`            |
| `technology`        | `output/library-technology.xml`         |
| `political_science` | `output/library-political-science.xml`  |
| `social_sciences`   | `output/library-social-sciences.xml`    |
| `medicine`          | `output/library-medicine.xml`           |
| `preparedness`      | `output/library-preparedness.xml`       |

ZIMs built outside the descriptor still join a shelf when their tags carry its
plain name; `make library` picks up, for example, a YouTube playlist built with
`uv run python yt2zim.py --descriptor input/youtube.yaml`.

## ZIM vector indexes (Ktemata)

Ktemata's admin page can answer questions over a ZIM through a local vector
index. Building that index is work: the 615 MB post-disaster archive is ~49k
chunks and halts the Pi under the sustained load, so Alexandria builds it here
and only the finished Chroma directory travels to the device.

```bash
make rag ZIM=/path/to/book.zim                      # full index
make rag_install ZIM=/path/to/book.zim HOST=ktemata-wifi   # build, then rsync + chown
make rag ZIM=/path/to/book.zim RAGFLAGS="--rag-match-text biennial"
make rag ZIM=/path/to/book.zim RAGFLAGS="--rag-match foraging --rag-limit 4"
```

The first run clones a pinned KiwixRAG into `cache/rag/kiwixrag`, creates its
virtualenv, installs the CPU embedding stack and downloads the BGE model; later
runs reuse it. Articles are chunked at 500 characters and embedded with
`BAAI/bge-base-en-v1.5`, PDF entries included — their text is extracted with
`pypdf`, so a scanned PDF without a text layer contributes nothing.

`rag_install` renames the directory to the one the device derives from its own
ZIM path, rsyncs it with `--delete` and fixes ownership, so nothing is hand-copied.

`--rag-match`, `--rag-match-text` and `--rag-limit` select a subset; a subset
index is honest about what it contains and replaces the archive's previous
index. The command prints the copy, ownership and status-check commands. The
device directory is named from the *device* ZIM path, so build anywhere:

```bash
rsync -a output/zim/book_<hash>_rag_index/ ktemata@ktemata-wifi:/srv/kiwix/zim/book_<hash>_rag_index/
ssh ktemata@ktemata-wifi 'sudo chown -R ktemata:kiwix /srv/kiwix/zim/book_<hash>_rag_index'
```

`input/rag-skip.txt` is the do-not-index list: the three giants (survivorlibrary,
khanacademy, wikipedia_en_all) and the mid-size reference archives (wikisource,
wikibooks, ifixit, wikiversity, wikipedia medicine). `make rag` and
`alexandria --rag` refuse those names with a `skip …` line instead of spending
hours or days embedding them; name one deliberately with
`RAGFLAGS=--rag-include-skipped` to override. Entries are ZIM file names and
may be globs (`wikipedia_en_*_maxi_*.zim`); `#` starts a comment. An unreadable
or missing file disables the list.

`chromadb==1.5.9` is pinned because the index format must open on the device;
the collection is always `kiwix_chunks`.

## Syncing to the device

`rsync.sh` mirrors the collection to the device in three selectable steps:
ZIM files, RAG index directories, and the final `chgrp -R kiwix`. With no step
argument all three run, preserving the previous behaviour.

```bash
./rsync.sh --zim                 # ZIMs only, skip the slow RAG/permission steps
./rsync.sh --rag                 # RAG indexes only
./rsync.sh --perms               # fix group ownership only
./rsync.sh --rag --perms         # indexes, then permissions
./rsync.sh --all                 # all three (default)
./rsync.sh --zim SRC DEST        # explicit source and destination
```

`--help` prints the same list. `SRC` defaults to `/Volumes/Data/ZIM` and `DEST`
to `ktemata@ktemata-wifi:/srv/kiwix/zim/`.

## Usage

```bash
make                                # help: every target
make gutenberg                      # convert missing books (skips ZIMs that already exist)
make gutenberg_all                  # rebuild every book, overwriting existing ZIMs
make gutenberg_list                 # books in the descriptor, with their shelf
make other                          # convert missing scanned works (input/other.yaml)
make other_all                      # rebuild every scanned work, overwriting existing ZIMs
make other_list                     # list the scanned works in input/other.yaml
make only ID=11                     # (re)build one book
make collection GENRE=classical     # rebuild every book on one shelf
make library                        # rewrite the twelve genre library files
make serve LIBRARY=classical        # kiwix-serve on :8080 for that shelf
make youtube                        # convert missing YouTube playlists (input/youtube.yaml)
make youtube_all                    # rebuild every YouTube playlist ZIM
make youtube_list                   # list the playlists and their lectures
make youtube_one URL=<playlist>     # build one playlist or video
make ocw                            # convert missing MIT OCW courses (input/ocw.yaml)
make ocw_all                        # rebuild every OCW course ZIM
make ocw_list                       # list the courses and their PDF counts
make sacred                         # convert missing sacred-texts.com books
make sacred_all                     # rebuild every sacred-texts book
make sacred_list                    # list the books in input/sacred-texts.yaml
make resistance                     # pack the resistance reading list into ZIMs
make resistance_all                 # rebuild every resistance ZIM
make resistance_list                # list the documents in input/resistance.yaml
make verify                         # integrity-check output/zim/*.zim
make check-toc                      # audit every archive's table of contents
make test                           # offline test suite
make check                          # lint + format check + tests
```

Without make:

```bash
uv sync
uv run alexandria              # uses input/gutenberg.yaml
uv run alexandria --list
uv run alexandria --only 11 --only 28054
uv run alexandria --collection gothic_scifi
uv run alexandria --library    # writes the twelve genre libraries
uv run alexandria --verify output/zim/*.zim
uv run python yt2zim.py --descriptor input/youtube.yaml
uv run python yt2zim.py --list --descriptor input/youtube.yaml
uv run python ocw2zim.py --descriptor input/ocw.yaml
uv run python ocw2zim.py --list --descriptor input/ocw.yaml
uv run python sacred2zim.py --descriptor input/sacred-texts.yaml
uv run python resistance2zim.py --descriptor input/resistance.yaml
```

ZIM files are written to `output/zim/`, one per book; downloads are cached in
`cache/`.

YouTube refuses anonymous downloads ("Sign in to confirm you're not a bot"),
so `input/youtube.yaml` sets `cookies_from_browser` to a browser profile that
is signed in; `--cookies-from-browser` overrides it.

### Course sites and sacred texts

Three descriptor-driven scripts feed the same `output/zim/` directory and library
files as the book pipeline:

- `yt2zim.py` — one ZIM per YouTube playlist: a lecture page per video with an
  embedded `<video>`, thumbnail and subtitles (480p default, `--quality`
  overrides), plus a course index. `input/youtube.yaml` holds the playlists and
  their Kiwix shelf.
- `ocw2zim.py` — MIT OpenCourseWare. Reads the course's download page, fetches
  the static-site ZIP, rewrites `/courses/<slug>/…` and `/static_shared/…`
  links to archive paths, adds directory redirects, then downloads the YouTube
  and archive.org videos the pages reference and swaps them for local players.
  `cookies_from_browser` in `input/ocw.yaml` is used for the video downloads.
- `sacred2zim.py` — sacred-texts.com books. The site sits behind Cloudflare, so
  pages are fetched through curl-cffi's Chrome impersonation; a book is crawled
  from its landing page, the text article extracted from each page, chapter
  links rewritten, and the pages packed with a generated index.

`input/resistance.yaml` is a source list only: ten manuals, handbooks and case
studies with verified PDF or web URLs — the Whole Earth Catalog, The Anarchist
Cookbook, Steal This Book, Recipes for Disaster, Beautiful Trouble,
Civilian-Based Defense, Total Resistance, the Minimanual of the Urban Guerrilla,
the Resistance Operating Concept and MSB's advice page. Each entry records
format, source, and a note on editions or licensing. `resistance2zim.py` packs
each entry as `resistance-<id>-<slug>.zim`: the PDF plus an index page linking
to it, or the fetched web page. A PDF's extracted text is not shown, since it
has no usable layout, but it is indexed so full-text search still finds it.

Every archive carries `_category:<shelf>` tags, so `make library` groups them
with the books. `input/rag-skip.txt` lists the multi-GiB reference archives that
`make rag` refuses to index unless `--rag-include-skipped` is passed.

### Descriptor

`input/gutenberg.yaml` lists the books to convert, sorted by ebook id:

```yaml
output: output/zim
library: output
cache: cache

books:
  - id: 10
    title: "The King James Version of the Bible"  # top-100 #59
  - id: 11
    title: "Alice's Adventures in Wonderland"  # top-100 #4
  - id: 766
    title: "David Copperfield"
    author: "Charles Dickens"
```

`output:` is the directory the ZIM files are written to — on this workstation
`output/zim/`, a symlink to the collection volume. `library:` (default: the
output directory) is where the Kiwix library files go, which keeps them in the
repository while the archives stay on the data volume; a ZIM's `path` in the XML
is written relative to that directory, so it reads `zim/<name>.zim`.

Each entry accepts optional keys:

| Key        | Meaning                                                                      |
|------------|------------------------------------------------------------------------------|
| `id`       | Gutenberg ebook number; required unless the entry has `html`/`pdf`/`video` (otherwise slugified from `title`) |
| `title`    | Display title; used by `make gutenberg_list` and as the archive title (RDF when absent) |
| `author`   | Display author; replaces the RDF creator in the archive and library (RDF when absent) |
| `language` | Replace the RDF language (ISO 639-1 or 639-3)                                 |
| `modernize`| Rewrite archaic English ("thou knowest", "quoth") into modern English (default `false`) |
| `html`     | Use a local HTML file instead of downloading the ebook                       |
| `pdf`      | Use a local PDF file; the archive embeds the PDF as-is and opens it from a one-page index |
| `video`    | Use a local MP4/WebM file; the archive embeds it as-is and plays it from a one-page HTML5 player |
| `rdf`      | Use a local RDF metadata file instead of downloading it                       |
| `build`    | `false` keeps the entry in the file but skips it (default `true`)             |
| `genre`    | Shelf for this book (`classical`, `literature`, `gothic_scifi`, `history`, `medicine`, `social_sciences`, `political_science`, `science`, `technology`, `philosophy`, `religion`); overrides the top-level map |
| `subject`  | Override the subject tag derived from the RDF classification, e.g. fold a one-book class into `classical_literature` |

A top-level `prefix:` renames every archive to `<prefix>_<id>-<slug>.zim`
(`<prefix>_<slug>.zim` for entries without a numeric id), which keeps a document
collection distinct from the `gutenberg-` ones; `input/msb.yaml` sets
`prefix: msb_en`.

A top-level `logo:` (PNG/JPEG/WebP) is packed as the illustration of every
archive built from a local `pdf`/`video`, so document shelves show the
publisher's mark on Kiwix's book cards instead of an empty placeholder.

Entries with `html`, `pdf` or `video` may omit `id`; the id is then slugified from
`title`, and metadata comes from the descriptor instead of RDF. This is how
`input/other.yaml` builds scanned works that are not on Project Gutenberg
(`make other`, or `uv run alexandria input/other.yaml`): each PDF is embedded verbatim and
opened from a one-page index.

`build: false` entries are not built and are omitted from `--list` output:

```yaml
  - id: 145
    title: "Middlemarch"
    build: false
```

`make gutenberg_list` prints `id  title — author` for every buildable entry, using the
descriptor values only — no network lookup. Both `title` and `author` are
display overrides: they replace the RDF values in the archive's `Title` and
`Creator` metadata, and the summary in `library.xml` is regenerated from them.
That matters for records whose RDF is wrong or incomplete — ebook #68282 (*The
call of Cthulhu*) ships a metadata record belonging to a different book, and the
*Thousand Nights* volumes list Burton only as translator.

An `id` may appear only once per descriptor: the archive is named after it, so a
second entry would overwrite the first. A repeated id is rejected and named in the
error, so the duplicate can be removed rather than hiding one archive.

### Genres

Every buildable book must belong to exactly one of the twelve shelves. List the
ebook ids under the top-level `genres:` map:

```yaml
genres:
  classical:
    - 228     # The Aeneid
  literature:
    - 11      # Alice's Adventures in Wonderland
  gothic_scifi:
    - 84      # Frankenstein
  religion:
    - 10      # The King James Version of the Bible
  history:
    - 7142    # The History of the Peloponnesian War
  philosophy:
    - 2680    # Meditations
  science:
    - 1228    # On the Origin of Species
  technology:
    - 38015   # De Re Metallica
  political_science:
    - 1232    # The Prince
  social_sciences:
    - 3300    # The Wealth of Nations
  medicine:
    - 12439   # Notes on Nursing
```

The split is explicit, not derived from the Library of Congress code: LCC puts
Shakespeare, Dante and Homer in different subclasses, and the gothic/sci-fi
shelf cuts across `PR`, `PS` and `PT`. `classical` is the broad canon —
Greco-Roman antiquity, ancient world literature (Mahabharata, Analects, Eddas,
Beowulf, *The Art of War*), and canonical works before the 19th century
(Cervantes, Shakespeare, Dante, Chaucer, *Gulliver*, *Candide*). The
19th-century novels and modern non-fiction go to `literature`. `gothic_scifi`
takes gothic horror, ghost stories, weird fiction and science fiction.
`religion` takes scripture, theology and church history (LCC `BM`–`BX`).
`history` takes historiography, chronicles, biographies and memoirs (LCC `C`,
`D`, `E`, `F`). `philosophy` takes the LCC class `B` works that are not
religion: ethics, logic, metaphysics and political thought. `science` takes
natural science, mathematics and the history of science (LCC `Q`). `technology`
takes engineering, manufacture and practical crafts (LCC `T`).
`political_science` takes political theory and constitutional thought (LCC `J`).
`social_sciences` takes economics, sociology and social thought (LCC `H`).
`medicine` takes nursing, midwifery and domestic medicine (LCC `R`).

`build: false` entries do not need a genre. An ebook listed twice, an unknown
id, or a buildable book without a genre is a descriptor error.

```bash
make collection GENRE=classical   # rebuild every book on that shelf
make only ID=84                   # rebuild one book
```

`--only` rebuilds that book's ZIM regardless of `build: false`; it does not
touch the other books on the shelf.

### Modern English

Some Gutenberg texts are written in archaic English — Burton's *Thousand
Nights and a Night* alone has thousands of "thou", "thee", "hath", "quoth",
"cometh" and "-est" verbs. Set `modernize: true` on such an entry and
`alexandria/archaic.py` rewrites the prose before the book is split:

```yaml
  - id: 3435
    title: "The Book of the Thousand Nights and a Night — Volume 01 (of 10)"
    modernize: true
```

The rewrite is rule-based and deterministic, not a machine translation:

- pronouns and agreement — `thou knowest` → `you know`, `knowest thou` →
  `know you`, `thou art` → `you are`, `thy`/`thine` → `your`;
- verbs — `he cometh` → `he comes`, `she kisseth` → `she kisses`;
- auxiliaries and function words — `hath` → `has`, `dost` → `do`, `shalt` →
  `shall`, `quoth` → `said`, `verily` → `truly`, `aught`/`naught` →
  `anything`/`nothing`, `whither` → `where`, `ere` → `before`, `whilst` →
  `while`;
- phrases — `in very sooth` → `in truth`, `good morrow` → `good morning`,
  `bade him adieu` → `said adieu to him`.

Verb stems are validated against the words the book actually uses, so modern
lookalikes stay put: `the best guest`, `his teeth`, `the twentieth night`, `the
fairest of women`, `the art of war`, `flowers wilt`, `we wrought iron`,
`the money is mine`. Markup, attributes, links and proper names are untouched;
only text nodes change. Spelling and dialect stay as printed.

`--only ID` (and `make only ID=…`) always rebuilds that book, overriding the
skip-if-already-built rule.

CLI flags: `-o/--output`, `-c/--cache`, `--refresh` (ignore the cache),
`--force` (rebuild existing ZIMs), `--only ID`, `--collection GENRE`,
`--list`, `--library [XML]`, `--verify`, `--check-toc [--offline]`.

### When gutenberg.org is unavailable

Alexandria probes the site before its first download. If gutenberg.org is down
or serving its maintenance page, it prints one notice and looks each title up
in the Project Gutenberg Australia and Canada catalogs. Books found in Australia
are downloaded from there (with metadata taken from the descriptor). Canada
serves scanned PDFs; those downloads need a World Public Library session cookie
(`npl.session`). Export it to `cache/gutenberg-ca-cookies.txt` (Netscape cookie
format) or point `GUTENBERG_CA_COOKIES` at the file. `GUTENBERG_CA_USERNAME`,
`GUTENBERG_CA_PASSWORD`, and `GUTENBERG_CA_CAPTCHA` can log in programmatically,
but the site's reCAPTCHA normally requires a browser. A Canada-only book without
a session is reported and skipped rather than failed.

### Incremental builds

`make gutenberg` skips a book when `output/zim/gutenberg-<id>-*.zim` already exists and
opens cleanly, so a rerun only converts what is new (a book you disabled with
`build: false` and later re-enabled is built again). Unreadable or partial
archives are rebuilt instead of trusted. `make gutenberg_all` (`--force`) rebuilds
everything; `make refresh` also re-downloads the cached Gutenberg files.

## What ends up in a ZIM

- `index.html` — title page with metadata, subjects and a nested table of contents.
- `chapter/NNN.html` — one article per chapter; part/book dividers are merged into the following chapter so no article is heading-only.
- `media/*` — every referenced image, plus the Gutenberg cover.
- `style.css` — Gutenberg's own stylesheet plus a small reader stylesheet.

### Table of contents

Gutenberg's editions disagree about how a book is structured, and taking the
markup at face value is what used to produce wrong contents: a chapter heading
may be a bare numeral (`I`), a division may be numbered in words (`THE FIRST
BOOK`) instead of `BOOK I`, or dozens of stories may share one `div.chapter` per
volume. Alexandria therefore splits the book at the edition's *own* contents
page whenever there is a usable one — its entry titles, order and nesting
(bold part/volume lines parent the chapters under them) drive the articles —
and falls back to `div.chapter` wrappers, then to section headings, when the
ebook has no such page. Nested wrappers are descended into, and the printed
chapter lists that follow a contents page stay with the article they introduce
instead of becoming stub pages.

`make check-toc` (`uv run alexandria --check-toc output/zim/*.zim`) audits the
result: every entry must resolve to an existing article and anchor, titles
must not be placeholders (`[Pg 12]`, `ibid`, `Untitled`), no entry may repeat,
nesting may not skip a level, and every article has to appear once. Each index
is then compared entry by entry with the edition currently published on
gutenberg.org, so a stale cached download cannot hide a wrong structure.
`--offline` skips that network comparison.

Metadata (`Title`, `Creator`, `Language`, `Description`, `Date`, `Keywords`,
`Source`, `License`, `Contributor`, `Tags`) comes from the RDF record, with
descriptor overrides applied. Full-text and title indexes use the book's ISO
639-3 language. Each book's cover is stored as a ZIM illustration at 192 px plus
a 48 px favicon.

A genre descriptor replaces the Library-of-Congress shelf label with the book's
shelf, so every archive is tagged `classical;_category:classical` (or
`literature;_category:literature`, `gothic_scifi;_category:gothic_scifi`,
`religion;_category:religion`, `history;_category:history`,
`philosophy;_category:philosophy`, `science;_category:science`,
`technology;_category:technology`,
`political_science;_category:political_science`,
`social_sciences;_category:social_sciences`,
`medicine;_category:medicine`).
Kiwix shows the plain tag on its book cards and the `_category` value in its
category dropdown. Both are the same one-word label: libkiwix indexes the
category by splitting it on whitespace but filters by the raw string as a single
Xapian term, so a space or hyphen would list in the dropdown and then match
nothing.

Books keep their LCC class as a subject tag even when a genre override assigns
them to a shelf, so Kiwix shows both the shelf and the subject (for example
`history;classical`, `science;literature`, `english_literature;literature`).
Religion subclasses (`BM`–`BX`, except `BL`) are tagged `religion` instead of
`philosophy`, so scripture, theology and church history stay labelled correctly.

A descriptor without a `genres:` map keeps the per-book LCC label from
`alexandria/classification.py` (`PR` → `english_literature`, `QA` → `science`,
`PA` → `classical_literature`, and so on).

Downloads are cached per URL (`cache/media/<name>-<digest>.<ext>`): Gutenberg
reuses filenames such as `images/cover.jpg` across books, so a filename-only
cache would hand one book another book's cover. Covers fall back to
`pg<id>.cover.medium.jpg` when `images/cover.jpg` does not exist. Cache files
are written via rename, and a book's images are fetched eight at a time —
illustrated titles such as *Calculus Made Easy* (#33283, 2 341 figures) would
otherwise spend minutes downloading one connection at a time.

Some ebooks have no HTML edition at all — Tractatus Logico-Philosophicus
(#5740) ships only as PDF and LaTeX. Those are converted to HTML by
`alexandria/formats.py` (pypdf / pylatexenc), split into sections on headings
and proposition numbers, and then follow the normal pipeline. Audio-only
ebooks (e.g. #26471, a LibriVox recording) are reported as unbuildable rather
than packed as a track list.

The archive is written to a `.part` file and only renamed after
`libzim.Archive.check()` and a main-entry check pass, so a failed build never
replaces a good file.

## Library files

Every run rewrites one Kiwix library file per shelf
([FeedFormat](https://wiki.kiwix.org/wiki/FeedFormat)), named
`output/library-<shelf>.xml` after the shelf that lists the book (see the table
under *Genres*).

Each file lists only the books assigned to that shelf, sorted by title, with one
`<book>` element per ZIM — id, title, description, language, creator, publisher,
name, tags, category, date, `articleCount`, `mediaCount`, `size` and the base64
favicon:

```xml
<library version="20110515">
  <book id="0c2d1f59-…" path="zim/gutenberg-11-alice-s-adventures-in-wonderland.zim"
        title="Alice's Adventures in Wonderland" language="eng" category="literature" … />
</library>
```

Paths are relative to the library file, so `zim/…` in each entry resolves through
the `output/zim` symlink; the same files work on the device from `/srv/kiwix/`
with the archives in `/srv/kiwix/zim/`.

Point Kiwix at one shelf at a time:

```bash
make library                              # rewrite the shelf files without rebuilding
make serve LIBRARY=classical              # kiwix-serve :8080, --monitorLibrary
make serve LIBRARY=preparedness PORT=9000 # another shelf, another port
kiwix-serve --library output/library-classical.xml
uv run alexandria --library               # the same shelf files from the CLI
uv run alexandria --library all.xml       # one combined library for every ZIM
```

`make serve` wants `kiwix-serve` on `PATH` (override with `KIWIX_SERVE=…`) from
kiwix-tools **3.x** — 4.x dropped the XML `FeedFormat` and loads OPDS catalogs
only. It stops before starting when the shelf has no library file, listing the
shelves that do.

Unreadable files are skipped rather than aborting the write.

## Layout

| Module                      | Responsibility                                      |
|-----------------------------|-----------------------------------------------------|
| `alexandria/config.py`      | YAML descriptor loading, genres and validation      |
| `alexandria/collections.py` | The three shelves and their library file names      |
| `alexandria/gutenberg.py`   | RDF metadata, edition discovery, cover lookup        |
| `alexandria/net.py`         | Cached HTTP fetching with retries                   |
| `alexandria/document.py`    | Gutenberg HTML → pages, media, table of contents    |
| `alexandria/toc.py`         | Table-of-contents audit, including gutenberg.org     |
| `alexandria/archaic.py`     | Archaic English → modern English rewrite            |
| `alexandria/zim.py`         | libzim writing, metadata, verification              |
| `alexandria/archive.py`     | Reading ZIMs without libzim's stray stderr notices  |
| `alexandria/classification.py` | LCC class → Kiwix shelf category (no genres map) |
| `alexandria/formats.py`     | PDF/TeX editions converted to parseable HTML         |
| `alexandria/library.py`     | Kiwix `library.xml` generation                       |
| `alexandria/workflow.py`    | Per-book orchestration, genre libraries, error isolation |
| `alexandria/cli.py`         | Command line interface                              |

## Tests

```bash
uv run python -m unittest discover -s tests
```

The suite parses synthetic Gutenberg HTML in all three layouts and validates
the built archives: main entry, metadata, full-text search, media, per-genre
library files, and that every internal link resolves.
