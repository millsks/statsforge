"""How much memory and disk this session has left."""

import os
import re
import shutil
import tempfile
import warnings
from pathlib import Path

CGROUP = Path("/sys/fs/cgroup")
UNITS = {"": 1, **{unit: 1000**power for power, unit in enumerate("KMGT", 1)}}
UNITS |= {f"{unit}i": 1024**power for power, unit in enumerate("KMGT", 1)}


class LargeData(UserWarning):
    """This needs more memory than the session has left. Without memory, a notebook loses everything it holds."""


def free_memory() -> int | None:
    """Bytes, or None if nothing says. A container's own limit counts, not the computer that it runs on."""
    found = [_in_container(), _on_computer()]
    return min((number for number in found if number is not None), default=None)


def _in_container(root: Path = CGROUP) -> int | None:
    for limit, used, unneeded in (
        ("memory.max", "memory.current", "inactive_file"),
        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes", "total_inactive_file"),
    ):
        try:
            most, now = int((root / limit).read_text()), int((root / used).read_text())
            about = dict(line.split() for line in (root / used).with_name("memory.stat").read_text().splitlines())
        except OSError, ValueError:  # there is no limit, which is written as "max"
            continue
        # Files that were read stay in memory until someone needs the room, and count as used.
        return max(0, most - now + int(about.get(unneeded, 0)))
    return None


def _on_computer() -> int | None:
    try:
        import psutil
    except ImportError:
        return None
    return psutil.virtual_memory().available


def cores(root: Path = CGROUP) -> int:
    """How many processors this session may use, which can be fewer than there are."""
    there = os.process_cpu_count() or 1
    try:
        most, period = (root / "cpu.max").read_text().split()
        return max(1, min(there, round(int(most) / int(period))))
    except OSError, ValueError:
        return there


def warn_if_large(name: str, need: float, level: int = 3):
    free = free_memory()
    if free is not None and need > free:
        warnings.warn(
            f"{name} needs about {size(need)} of memory, and this session has {size(free)} left. If that runs out, "
            "you lose everything in this notebook. Read fewer columns, or use .on_disk() to work with it from disk.",
            LargeData,
            stacklevel=level + 1,
        )


def scratch() -> Path:
    """A folder on the session's own disk. It goes away with the session."""
    return Path(os.environ.get("STATSFORGE_SCRATCH") or tempfile.gettempdir())


def free_disk(used: int = 0) -> int:
    """Bytes that may still be written. ``used`` is what this program has written already.

    On Kubernetes, a session that goes over its size is stopped, so this keeps a tenth of it free.
    """
    free = shutil.disk_usage(scratch()).free
    if most := in_bytes(os.environ.get("STATSFORGE_SCRATCH_SIZE", "")):
        free = min(free, int(most * 0.9) - used)
    return max(0, free)


def in_bytes(text: str) -> int | None:
    found = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]i?)?", text)
    return int(float(found[1]) * UNITS[found[2] or ""]) if found else None


def size(count: float) -> str:
    return f"{count / 1024**3:.1f} GB" if count >= 1024**3 else f"{max(1, round(count / 1024**2)):,} MB"
