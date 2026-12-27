"""The twelve shelf categories the descriptor's books are grouped into.

A book's ``genre`` in the descriptor selects one of :data:`COLLECTIONS`. The
value drives the per-book ZIM's plain category tag and its ``_category:`` tag
(visible on Kiwix book cards and in its category filter respectively) and the
library file that lists the book. ``classical`` follows the broad definition:
Greco-Roman antiquity, ancient world literature, and the older canonical works
that precede the 19th century. ``gothic_scifi`` is the horror/gothic/science-fiction shelf;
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
    Collection(
        key="history",
        title="History",
        library_filename="library-history.xml",
        description=(
            "Historiography, chronicles, biographies, and memoirs: the Library of "
            "Congress history classes (C, D, E, F)."
        ),
    ),
    Collection(
        key="medicine",
        title="Medicine",
        library_filename="library-medicine.xml",
        description=("Nursing, midwifery, and domestic medicine: the Library of Congress class R."),
    ),
    Collection(
        key="social_sciences",
        title="Social Sciences",
        library_filename="library-social-sciences.xml",
        description=("Economics, sociology, and social thought: the Library of Congress class H."),
    ),
    Collection(
        key="political_science",
        title="Political Science",
        library_filename="library-political-science.xml",
        description=("Political theory and constitutional thought: the Library of Congress class J."),
    ),
    Collection(
        key="preparedness",
        title="Civil Defence & Preparedness",
        library_filename="library-preparedness.xml",
        description=(
            "Civil defence, emergency preparedness and survival manuals: shelter, water, "
            "food, fire, first aid, and self-reliance away from the grid."
        ),
    ),
    Collection(
        key="technology",
        title="Technology",
        library_filename="library-technology.xml",
        description=("Engineering, manufacture, and practical crafts: the Library of Congress class T."),
    ),
    Collection(
        key="science",
        title="Science",
        library_filename="library-science.xml",
        description=("Natural science, mathematics, and the history of science: the Library of Congress class Q."),
    ),
    Collection(
        key="philosophy",
        title="Philosophy",
        library_filename="library-philosophy.xml",
        description=(
            "Philosophy from the LCC class B, excluding religion subclasses: "
            "ethics, logic, metaphysics, and political thought."
        ),
    ),
    Collection(
        key="religion",
        title="Religion",
        library_filename="library-religion.xml",
        description=(
            "Scripture, theology, and church history: the LCC religion subclasses "
            "(BM–BX), kept separate from the philosophy shelf."
        ),
    ),
)

GENRES = {collection.key: collection for collection in COLLECTIONS}
