"""Shared by the jobs and the tests. Everything in the repository goes along with a release."""

import pandas as pd


def large(alerts: pd.DataFrame, region: str, smallest: float) -> pd.DataFrame:
    """The alerts of one region that are worth looking at, the largest first."""
    wanted = alerts[(alerts["region"] == region) & (alerts["amount"] >= smallest)]
    return wanted.sort_values("amount", ascending=False).reset_index(drop=True)
