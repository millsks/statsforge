"""A hands-on course for people who know SAS and are new to Python.

Each lesson is a Markdown file in ``lessons``. Opening one turns it into a notebook in the person's own files, next to
made-up data that ``lib("course")`` finds. Exercises are checked against a solution in the same file, which also says
what the usual wrong answers mean.
"""

from .checking import check, hint, solution

__all__ = ["check", "hint", "solution"]
