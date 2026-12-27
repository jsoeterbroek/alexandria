# Alexandria workflow. Run `make` (or `make help`) for the target list.
UV ?= uv
DESCRIPTOR ?= input/gutenberg.yaml
OTHER ?= input/other.yaml
YT ?= input/youtube.yaml
OCW ?= input/ocw.yaml
SACRED ?= input/sacred-texts.yaml
RESISTANCE ?= input/resistance.yaml
LIBRARY ?= classical
LIBRARYPATH = output/library-$(LIBRARY).xml
PORT ?= 8080
KIWIX_SERVE ?= kiwix-serve
PDFFLAGS ?=
YTFLAGS ?=
PYTHON ?= $(UV) run python

.DEFAULT_GOAL := help
.PHONY: help sync rag rag_install gutenberg gutenberg_all other other_all other_list gutenberg_list library verify check-toc pdfs pdfs_all youtube youtube_all youtube_list youtube_one ocw ocw_all ocw_list sacred sacred_all sacred_list resistance resistance_all resistance_list test lint fmt fmt-check check clean refresh only collection serve

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

rag: sync ## Build a KiwixRAG vector index for a ZIM: make rag ZIM=output/zim/book.zim (RAGFLAGS=--rag-match-text X)
	@test -n "$(ZIM)" || { echo "usage: make rag ZIM=<path.zim>" >&2; exit 2; }
	$(PYTHON) -m alexandria --rag "$(ZIM)" $(RAGFLAGS)

rag_install: sync ## Build a ZIM's index and copy it to the device: make rag_install ZIM=... HOST=ktemata-wifi
	@test -n "$(ZIM)" || { echo "usage: make rag_install ZIM=<path.zim> HOST=<[user@]host>" >&2; exit 2; }
	@test -n "$(HOST)" || { echo "usage: make rag_install ZIM=<path.zim> HOST=<[user@]host>" >&2; exit 2; }
	$(PYTHON) -m alexandria --rag "$(ZIM)" --rag-host "$(HOST)" $(RAGFLAGS)

sync: ## Create/refresh the uv environment
	$(UV) sync

gutenberg: sync ## Convert missing books (skips ZIMs that already exist)
	$(UV) run alexandria $(DESCRIPTOR)

gutenberg_all: sync ## Rebuild every book, overwriting existing ZIMs
	$(UV) run alexandria $(DESCRIPTOR) --force

other: sync ## Convert missing scanned works (input/other.yaml)
	$(UV) run alexandria $(OTHER)

other_all: sync ## Rebuild every scanned work, overwriting existing ZIMs
	$(UV) run alexandria $(OTHER) --force

only: sync ## (Re)build one book: make only ID=11
	@test -n "$(ID)" || { echo "usage: make only ID=<gutenberg-id>" >&2; exit 2; }
	$(UV) run alexandria $(DESCRIPTOR) --only $(ID)

collection: sync ## Rebuild every book on one shelf: make collection GENRE=classical
	@test -n "$(GENRE)" || { echo "usage: make collection GENRE=<classical|literature|gothic_scifi>" >&2; exit 2; }
	$(UV) run alexandria $(DESCRIPTOR) --collection $(GENRE)

gutenberg_list: sync ## List the books in the descriptor
	$(UV) run alexandria $(DESCRIPTOR) --list

other_list: sync ## List the scanned works in input/other.yaml
	$(UV) run alexandria $(OTHER) --list

library: sync ## (Re)write the three genre library files
	$(UV) run alexandria $(DESCRIPTOR) --library

verify: sync ## Check the integrity of every built archive
	$(UV) run alexandria --verify output/zim/*.zim

check-toc: sync ## Audit the table of contents of every built archive
	$(UV) run alexandria --check-toc output/zim/*.zim

pdfs: sync ## Pack TruePrepper PDFs into ZIMs (PDFFLAGS=--force rebuilds)
	$(UV) run python pdf2zim.py $(PDFFLAGS)

pdfs_all: sync ## Rebuild every TruePrepper ZIM, overwriting existing files
	$(UV) run python pdf2zim.py --force

resistance: sync ## Pack the resistance reading list into ZIMs
	$(UV) run resistance2zim.py --descriptor $(RESISTANCE)

resistance_all: sync ## Rebuild every resistance ZIM, overwriting existing ones
	$(UV) run resistance2zim.py --descriptor $(RESISTANCE) --force

resistance_list: sync ## Documents in the resistance descriptor
	$(UV) run resistance2zim.py --list --descriptor $(RESISTANCE)

sacred: sync ## Convert missing sacred-texts.com books
	$(UV) run sacred2zim.py --descriptor $(SACRED)

sacred_all: sync ## Rebuild every sacred-texts book, overwriting existing ZIMs
	$(UV) run sacred2zim.py --descriptor $(SACRED) --force

sacred_list: sync ## Books in the sacred-texts descriptor
	$(UV) run sacred2zim.py --list --descriptor $(SACRED)

ocw: sync ## Convert missing MIT OCW courses (skips ZIMs that already exist)
	$(UV) run ocw2zim.py --descriptor $(OCW)

ocw_all: sync ## Rebuild every OCW course, overwriting existing ZIMs
	$(UV) run ocw2zim.py --descriptor $(OCW) --force

ocw_list: sync ## Courses in the OCW descriptor
	$(UV) run ocw2zim.py --list --descriptor $(OCW)

youtube: sync ## Convert missing YouTube playlists (input/youtube.yaml)
	$(UV) run python yt2zim.py --descriptor $(YT) $(YTFLAGS)

youtube_all: sync ## Rebuild every YouTube playlist ZIM, overwriting existing files
	$(UV) run python yt2zim.py --descriptor $(YT) --force $(YTFLAGS)

youtube_list: sync ## List the YouTube playlists and their lectures
	$(UV) run python yt2zim.py --descriptor $(YT) --list $(YTFLAGS)

youtube_one: sync ## Build one YouTube URL: make youtube_one URL=<playlist> [YTFLAGS=...]
	@test -n "$(URL)" || { echo "usage: make youtube_one URL=<playlist-or-video-url> [YTFLAGS=...]" >&2; exit 2; }
	$(UV) run python yt2zim.py "$(URL)" $(YTFLAGS)

test: sync ## Run the offline test suite
	$(UV) run python -m unittest discover -s tests -v

lint: sync ## Lint with ruff
	$(UV) run ruff check src tests

fmt: sync ## Format with ruff
	$(UV) run ruff format src tests

fmt-check: sync ## Verify formatting without changing files
	$(UV) run ruff format --check src tests

check: lint fmt-check test ## Lint, format check and test

refresh: sync ## Re-download cached Gutenberg resources and rebuild everything
	$(UV) run alexandria $(DESCRIPTOR) --refresh --force

serve: ## Serve one genre library: make serve LIBRARY=classical (PORT=8080)
	@test -f $(LIBRARYPATH) || { echo "error: no $(LIBRARYPATH); shelves: $$(cd output 2>/dev/null && ls library-*.xml | sed 's/^library-//;s/\.xml$$//' | tr '\n' ' ')" >&2; exit 2; }
	@command -v $(KIWIX_SERVE) >/dev/null || { echo "error: $(KIWIX_SERVE) not found; kiwix-tools 3.x provides it and still reads the library XML (4.x dropped FeedFormat)" >&2; exit 2; }
	$(KIWIX_SERVE) --port=$(PORT) --monitorLibrary --library $(LIBRARYPATH)

clean: ## Remove generated ZIM files, library files and bytecode
	rm -f output/zim/*.zim output/zim/*.zim.part output/library*.xml
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +

distclean: clean ## Also remove the download cache and build metadata
	rm -rf cache .ruff_cache
