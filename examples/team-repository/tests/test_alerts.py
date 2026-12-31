import pandas as pd
from alerts import large


def test_the_largest_come_first_and_small_ones_are_left_out():
    alerts = pd.DataFrame({"region": ["EAST", "WEST", "EAST", "EAST"], "amount": [50, 900, 100, 5]})
    assert large(alerts, "EAST", 10)["amount"].tolist() == [100, 50]
