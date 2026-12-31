"""How much room text and tables need, worked out without a font."""

from datetime import UTC, datetime

from . import records
from .database import DataError
from .report import Table

MOST_CELLS = 20_000  # in a PDF or Word file, about 60 pages. More takes minutes and gigabytes.
MARGIN = 48  # points
PAPER = {"letter": (612, 792), "a4": (595, 842)}
SIZES = (10, 9, 8, 7)  # of the text in a table on paper, in points
_NARROW, _WIDE = set("ijltfrI.,:;'|!()[]- "), set("mwMWGOQ%@")


def length(text: str, size: float, bold: bool = False) -> float:
    """Roughly how long a line of text is, in points. A little too long is better than too short."""
    parts = sum(0.33 if one in _NARROW else 0.92 if one in _WIDE else 0.7 if one.isupper() else 0.57 for one in text)
    return parts * size * (1.08 if bold else 1)


def lines(text: str, size: float, width: int, bold: bool = False) -> int:
    """How many lines a text takes, broken between words."""
    room, count, used = width / 12700, 1, 0.0
    space = length(" ", size, bold)
    for word in text.split(" "):
        long = length(word, size, bold)
        if used and used + space + long > room:
            count, used = count + 1, 0.0
        if long > room:  # broken inside the word
            count += int(long // room)
            long %= room
        used += long + (space if used else 0)
    return count


def fit(table: Table, width: int, sizes) -> tuple[int, list[int]] | None:
    """The largest text that fits, and how wide each column is. None if nothing does. Widths are in EMU."""
    shown = [column.shown for column in table.columns]
    for size in sizes:
        wants, needs = [], []
        for place, column in enumerate(table.columns):
            heading = [cells for line in table.headings() for cells in line if cells[1] == place and cells[2] == 1]
            words = [word for text, *_ in heading for word in text.split()]
            texts = shown[place] or [""]
            pad = size * 1.3 + 2
            least = max((length(word, size, True) for word in words), default=0)
            full = max(length(text, size, True) for text in texts)
            # Numbers are never broken. Text may be, between words.
            tight = (
                full if column.numeric else max(length(word, size, True) for text in texts for word in text.split(" "))
            )
            needs.append(max(least, tight) + pad)
            wants.append(max(least, min(full, 260 if not column.numeric else full)) + pad)
        room = width / 12700
        if sum(wants) <= room:
            # A small table isn't stretched all the way, because numbers far apart are hard to follow.
            stretch = min(room / sum(wants), 1.6)
            return size, [int(want * stretch * 12700) for want in wants]
        if sum(needs) <= room:
            share = (room - sum(needs)) / (sum(wants) - sum(needs))
            return size, [int((need + (want - need) * share) * 12700) for need, want in zip(needs, wants, strict=True)]
    return None


def paper_size(style) -> tuple[int, int]:
    """The short and the long side, in points."""
    return PAPER[style.paper.lower()]


def fit_page(table: Table, style) -> tuple[int, list[int], bool]:
    """How large the text can be on a page, how wide the columns are, and whether the page is turned sideways."""
    short, long = paper_size(style)
    for sideways, side, sizes in ((False, short, SIZES[:2]), (True, long, SIZES)):
        if found := fit(table, (side - 2 * MARGIN) * 12700, sizes):
            return *found, sideways
    raise DataError(
        f"The table {table.title or 'without a title'!r} has {len(table.columns)} columns, which is too wide for a "
        "page. Show fewer columns, or save it as Excel."
    )


def say_who_made_it(properties, report):
    """Fill in what the file says about itself. The libraries leave their own author and a date in 2013."""
    now = datetime.now(UTC).replace(microsecond=0, tzinfo=None)
    properties.title, properties.subject = report.title[:255], report.subtitle[:255]
    properties.author = properties.last_modified_by = ""
    properties.comments = records.words()
    properties.created = properties.modified = now
