"""Says whether the rows of a read changed, in any order, and nothing about what is in them.

It works on whole Arrow columns, because a loop over a million rows in Python takes longer than reading them. Each row
becomes a number from its values, and the numbers are added up. This finds changes. It isn't made to stop someone who
looks for two tables with the same fingerprint on purpose, and fingerprints never leave the hub for that reason.

The numbers are kept for years, so a change here needs a new name in ``KIND``. The hub compares only those of one kind.
"""

from hashlib import blake2b

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

KIND = "table"
LONG = 1024  # bytes. Longer texts are hashed one by one.
A, B, C = (np.uint64(number) for number in (0x9E3779B97F4A7C15, 0xBF58476D1CE4E5B9, 0x94D049BB133111EB))
MISSING, SECOND = np.uint64(0x2545F4914F6CDD1D), np.uint64(0xD6E8FEB86659FD93)


class Rows:
    def __init__(self):
        self._first = self._second = self._count = 0

    def add(self, batch: pa.RecordBatch):
        if not batch.num_rows:
            return
        rows = np.zeros(batch.num_rows, np.uint64)
        for column in batch.columns:  # the order of the columns counts, as it does for a program
            rows = _mix((rows * A) ^ _numbers(column))
        self._first += int(rows.sum(dtype=np.uint64))
        self._second += int(_mix(rows ^ SECOND).sum(dtype=np.uint64))
        self._count += batch.num_rows

    def __str__(self):
        return f"{KIND}:{self._first % 2**64:016x}{self._second % 2**64:016x}{self._count:x}"


def _mix(values: np.ndarray) -> np.ndarray:
    """Spreads each change over all 64 bits. These are the last steps of SplitMix64."""
    values = (values ^ (values >> np.uint64(30))) * B
    values = (values ^ (values >> np.uint64(27))) * C
    return values ^ (values >> np.uint64(31))


def _numbers(column: pa.Array) -> np.ndarray:
    """One number for each value. Equal values have the same one, in whatever batch they are."""
    kind = column.type
    if pa.types.is_integer(kind):
        found = _plain(column, pa.int64(), 0)
    elif pa.types.is_boolean(kind):
        found = _plain(column, pa.int64(), 0)
    elif pa.types.is_floating(kind):
        values = pc.fill_null(column.cast(pa.float64()), 0.0).to_numpy(zero_copy_only=False).copy()
        values[np.isnan(values)] = np.nan  # there are many, and they all mean the same
        found = values.view(np.uint64)
    elif pa.types.is_date32(kind):
        found = _plain(column.view(pa.int32()), pa.int64(), 0)
    elif pa.types.is_timestamp(kind):
        found = _plain(column.view(pa.int64()), pa.int64(), 0)
    else:
        found = _texts(column.cast(pa.large_binary() if pa.types.is_binary(kind) else pa.large_string()))
    found = _mix(found ^ A)
    if column.null_count:
        found = np.where(column.is_null().to_numpy(zero_copy_only=False), MISSING, found)
    return found


def _plain(column: pa.Array, kind: pa.DataType, missing) -> np.ndarray:
    return pc.fill_null(column.cast(kind), missing).to_numpy(zero_copy_only=False).view(np.uint64)


def _texts(column: pa.Array) -> np.ndarray:
    """Eight bytes of every text at a time."""
    _, places, content = column.buffers()
    count = len(column)
    places = np.frombuffer(places, np.int64, count + 1, column.offset * 8)
    starts, lengths = places[:-1], np.diff(places)
    found = lengths.astype(np.uint64) * B
    if not content or not content.size:
        return found
    if (long := np.flatnonzero(lengths > LONG)).size:
        whole = memoryview(content)
        for row in long:
            text = whole[starts[row] : starts[row] + lengths[row]]
            found[row] = np.frombuffer(blake2b(text, digest_size=8).digest(), np.uint64)[0]
    # Every place in the content as the start of eight bytes. The copy has room for the last ones.
    first, last = int(places[0]), int(places[-1])
    padded = np.zeros(last - first + 8, np.uint8)
    padded[:-8] = np.frombuffer(content, np.uint8, last - first, first)
    words = np.ndarray((last - first + 1,), "<u8", padded, strides=(1,))
    rows = np.flatnonzero((lengths > 0) & (lengths <= LONG))
    at, left = starts[rows] - first, lengths[rows]
    state = found[rows]
    while rows.size:
        word = words[at]
        ends = left < 8
        if ends.any():  # without the start of the next text
            word = np.where(ends, word & ~(~np.uint64(0) << (np.minimum(left, 7) * 8).astype(np.uint64)), word)
        state = _mix((state * A) ^ word)
        done = left <= 8
        if done.any():
            found[rows[done]] = state[done]
            more = ~done
            rows, at, left, state = rows[more], at[more], left[more], state[more]
        at, left = at + 8, left - 8
    return found
