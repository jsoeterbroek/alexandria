"""The three shelf categories the descriptor's books are grouped into.

A book's ``genre`` in the descriptor selects one of :data:`COLLECTIONS`. The
value drives the per-book ZIM's ``_category`` tag and the library file that
lists the book. ``classical`` follows the broad definition: Greco-Roman
antiquity, ancient world literature, and the older canonical works that precede
the 19th century. ``gothic_scifi`` is the horror/gothic/science-fiction shelf;
everything else (19th- and 20th-century fiction, poetry, drama, and modern
non-fiction) is ``literature``.

Every category is a single Xapian token (lower-case letters and underscores):
libkiwix indexes a category by splitting it on whitespace but filters by the
raw string as one term, so a space or hyphen would list in the dropdown and
then match nothing.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Collection:
    """One shelf category and the Kiwix library file that lists it."""

    key: str
    title: str
    library_filename: str
    description: str

    @property
    def category(self) -> str:
        return self.key


COLLECTIONS = (
    Collection(
        key="classical",
        title="Classical",
        library_filename="library-classical.xml",
        description=(
            "Greco-Roman antiquity, ancient world literature, and the older canonical works before the 19th century."
        ),
    ),
    Collection(
        key="literature",
        title="Literature",
        library_filename="library-literature.xml",
        description=(
            "19th- and 20th-century novels, short stories, poetry, drama, and "
            "modern non-fiction from Project Gutenberg."
        ),
    ),
    Collection(
        key="gothic_scifi",
        title="Gothic & Science Fiction",
        library_filename="library-gothic-scifi.xml",
        description=("Gothic horror, ghost stories, weird fiction, and science fiction from Project Gutenberg."),
    ),
)

GENRES = {collection.key: collection for collection in COLLECTIONS}
