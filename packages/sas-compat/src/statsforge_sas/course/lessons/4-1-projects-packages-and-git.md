# Projects, packages and Git

**About 35 minutes.** One person's notebook is easy to keep in order. This lesson is about code that other people use, and that has to work the same way next year.

```python
from pathlib import Path

import numpy as np
import pandas as pd
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
```

## Shared code goes in a file

Many SAS teams keep their macros in one folder, and each program brings in what it needs:

```sas
/* /sas/macros/risk_band.sas */
%macro risk_band(data=, out=);
  data &out;
    set &data;
    length band $7;
    if score < 600 then band = 'HIGH';
    else if score < 700 then band = 'MEDIUM';
    else band = 'LOW';
  run;
%mend;

/* any program */
%include '/sas/macros/risk_band.sas';
%risk_band(data=accounts, out=banded);
```

In Python, a function goes into a file whose name ends in `.py`. Usually you would choose **File**, **New**, **Python File** and type it there. This cell writes one, so that the lesson works by itself:

```python
folder = Path("practice-bands")
folder.mkdir(exist_ok=True)
code = '''"""Risk bands for credit scores."""

import numpy as np


def band(scores):
    """HIGH below 600, MEDIUM below 700, and LOW from there on."""
    return np.select([scores < 600, scores < 700], ["HIGH", "MEDIUM"], "LOW")
'''
(folder / "bands.py").write_text(code)
```

It shows how many characters it wrote. Now `import` brings the function in, as `%include` does:

```python
import sys

sys.path.append("practice-bands")  # only because the file is in another folder than this notebook
from bands import band

accounts.assign(BAND=band(accounts["SCORE"])).head(8)
```

**A file is read once.** If you change `bands.py` later, this notebook still has the old version. Choose **Kernel**, **Restart Kernel**, and run the cells again.

## A test says what should happen

Look at the account without a score in the table above. It got `LOW`. SAS would have said `HIGH`, because there a missing number is below every other. Both are bad answers: nobody knows how risky that account is.

You find such a thing by trying the function on a few values that you can judge yourself. That is all a test is:

```python
few = pd.Series([550, 600, 699, 700, np.nan])
band(few).tolist()
```

Notice what is in it: an ordinary value, one exactly on each limit, and a missing one. Mistakes live there.

**Exercise 14.1** Write a better `band`. A missing score gives `UNKNOWN`, and everything else stays the same. Then use it on `few`.

```python exercise 14.1
def band(scores):
    return ...


answer = band(few)
```

```hint 14.1
np.select goes through its conditions in order, and takes the first one that is true. Put scores.isna() in front of the others, with "UNKNOWN" in the same place of the second list.
```

```python solution 14.1 ordered
import numpy as np
import pandas as pd


def band(scores):
    """UNKNOWN without a score, HIGH below 600, MEDIUM below 700, and LOW from there on."""
    rules = [scores.isna(), scores < 600, scores < 700]
    return np.select(rules, ["UNKNOWN", "HIGH", "MEDIUM"], "LOW")


answer = band(pd.Series([550, 600, 699, 700, np.nan]))
```

```python wrong 14.1: The missing score still gets LOW. It needs a condition of its own.
import numpy as np
import pandas as pd

few = pd.Series([550, 600, 699, 700, np.nan])
answer = np.select([few < 600, few < 700], ["HIGH", "MEDIUM"], "LOW")
```

```python wrong 14.1: Look at the scores on the limits. 600 isn't below 600, so it is MEDIUM, and 700 is LOW.
import numpy as np
import pandas as pd

few = pd.Series([550, 600, 699, 700, np.nan])
answer = np.select([few.isna(), few <= 600, few <= 700], ["UNKNOWN", "HIGH", "MEDIUM"], "LOW")
```

## Packages: whose version is it?

In SAS, everything comes in one release, and the whole company moves to the next one together. Python is made of many packages, and each has versions of its own. So a program should say which ones it was made with.

What you've used so far came from your **pack**, which an administrator looks after. If you need something that isn't in it, make a **project**, a folder with its own packages:

```py
from statsforge_sas import new_project

new_project("churn", packages=["polars"])
```

It isn't a cell here, because it takes a few minutes and about 800 MB. It makes `home/projects/churn`, with two files that matter:

- **`pixi.toml`** is what you asked for. People read it and change it.
- **`pixi.lock`** is exactly what was installed, down to the last package. Pixi writes it. With that file, a colleague gets the same versions, today or in two years.

In `pixi.toml` you'll see lines like this one:

```
polars = ">=1.30,<2"
```

It means 1.30 or anything later, but not version 2. The first number usually goes up when something changes that could break your code. The numbers between the dots are counted, so 1.9 is **older** than 1.30.

**Exercise 14.2** Which of these versions fit `">=1.30,<2"`? Take the others out of the list.

```python exercise 14.2
versions = ["1.9.0", "1.30.0", "1.35.2", "2.0.0"]
answer = ...
```

```hint 14.2
Compare the numbers one after the other: first what's before the first dot, and only if that's equal, what comes after it. 9 is less than 30.
```

```python solution 14.2
answer = ["1.30.0", "1.35.2"]
```

```python wrong 14.2: 1.9.0 is older than 1.30.0, because 9 is less than 30.
answer = ["1.9.0", "1.30.0", "1.35.2"]
```

```python wrong 14.2: 2.0.0 isn't below 2.
answer = ["1.30.0", "1.35.2", "2.0.0"]
```

```python wrong 14.2: >= means that 1.30.0 itself fits too.
answer = ["1.35.2"]
```

## Git: no more `report_v2_final.sas`

Git remembers every version of a folder that you tell it to remember: what changed, who changed it, when and why. You can look at any of them, and go back.

Commands that start with `!` run in the terminal instead of in Python. These make `practice-bands` a **repository**, a folder that Git looks after:

```python
!git init -b main practice-bands
!git -C practice-bands config user.name "Course"
!git -C practice-bands config user.email "course@example.com"
```

`-C practice-bands` says in which folder. The last two lines say who you are, for this folder only. For real work, the account that you connect takes care of that.

Saving a version takes two steps. **Add** chooses the files, and **commit** keeps them, with a message that says why:

```python
!git -C practice-bands add bands.py
!git -C practice-bands commit -m "Add risk bands"
```

Now change the file:

```python
file = Path("practice-bands/bands.py")
text = file.read_text()
file.write_text(text.replace("scores < 700", "scores < 680").replace("below 700", "below 680"))
```

And ask Git what is different:

```python
!git -C practice-bands --no-pager diff
```

Lines that start with `-` were there before, and lines with `+` are new. This is what a colleague reads when they review your work. Commit it, and look at the history:

```python
!git -C practice-bands commit -a -m "Lower the limit for MEDIUM to 680, as the risk team asked"
!git -C practice-bands --no-pager log --oneline
```

Suppose that was wrong. This brings back the file as it was one version ago:

```python
!git -C practice-bands restore --source HEAD~1 bands.py
print("scores < 700" in file.read_text())
```

Nothing is lost by that. The version with 680 is still in the history. To keep the older one, commit again.

## What belongs in Git

Git never forgets, and that's the point. It's also why some things must never go in. A customer's data is still in the history after you delete the file, for everyone who has a copy.

**Exercise 14.3** These files are in a project. Which ones should you commit?

- `pixi.toml` and `pixi.lock`
- `bands.py`
- `report.ipynb`, with its outputs cleared
- `.pixi`, the folder with the installed packages
- `customers.sas7bdat`, a copy of a table
- `report.xlsx`, which the notebook makes

```python exercise 14.3
# For example: ["bands.py", "report.xlsx"]
answer = ...
```

```hint 14.3
Keep what people write, and what says which versions to use. Leave out data, and anything that can be made again from the rest.
```

```python solution 14.3
answer = ["pixi.toml", "pixi.lock", "bands.py", "report.ipynb"]
```

```python wrong 14.3: The lock file belongs in Git too. Without it, a colleague may get other versions than you.
answer = ["pixi.toml", "bands.py", "report.ipynb"]
```

```python wrong 14.3: report.xlsx holds data, and the notebook can make it again. Leave it out.
answer = ["pixi.toml", "pixi.lock", "bands.py", "report.ipynb", "report.xlsx"]
```

```python wrong 14.3: Never commit data, such as customers.sas7bdat. Git keeps it forever.
answer = ["pixi.toml", "pixi.lock", "bands.py", "report.ipynb", "customers.sas7bdat"]
```

```python wrong 14.3: .pixi is large, and Pixi makes it again from the lock file. Leave it out.
answer = ["pixi.toml", "pixi.lock", "bands.py", "report.ipynb", ".pixi"]
```

**Why clear a notebook first?** The tables that it shows are data. Choose **Edit**, then **Clear Outputs of All Cells**, before you commit it.

## Go deeper (optional)

**With your team's Git server.** Nobody else sees what you did here. To share work, someone with a connected account clones a repository, commits to a **branch**, pushes it, and opens a pull request for others to review. The [Git guide](https://github.com/millsks/statsforge/blob/main/docs/guides/git.md) shows how to connect yours, if your team uses it. The Git tab on the left does most of this with buttons.

**A macro library, done better.** If many people need your function, make it a [team package](https://github.com/millsks/statsforge/blob/main/docs/guides/team-packages.md). Each version stays available and never changes. Someone who uses 0.1.0 keeps it until they decide to move, so your improvement can't break their report. Your tests run before every version, and nothing is published if one fails.

**More about projects.** The [projects guide](https://github.com/millsks/statsforge/blob/main/docs/guides/projects.md) covers adding packages later, and sharing a project with your team.

**Clean up.** You can delete the folder `practice-bands` whenever you like.

**Next:** programs that run while you sleep.
