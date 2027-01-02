# Your first notebook

**About 15 minutes.** You'll read a SAS file, look at it, and see how a notebook differs from SAS.

In SAS, you write a program in one window, and find the log and the results in two others. A notebook keeps them together. It's made of **cells**. Some hold text, like this one, and others hold Python. What a cell prints or shows appears right below it.

Click a cell, then press **Shift+Enter** to run it. Start with the one below.

## Read a table

In SAS, you'd point to a library and print the first rows:

```sas
libname course "/data/course";

proc print data=course.accounts(obs=5);
run;
```

In Python:

```python
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
accounts.head()
```

Line by line:

- **`from statsforge_sas import lib`** makes `lib` available. Python starts with very little, and you bring in what you need.
- **`accounts = ...`** reads the table and calls it `accounts`. It's now in memory, much like a dataset in WORK.
- **`accounts.head()`** gives the first five rows. A notebook shows the value of a cell's last line.

There are no semicolons and no RUN. Each line is a step, and it runs when you run the cell.

## Ask about a table

You'd use PROC CONTENTS for this. Here, you ask the table itself:

```python
len(accounts)
```

```python
accounts.dtypes
```

`float64` is a number and `object` or `str` is text or a date. SAS has only numbers and text, so a SAS account number arrives as `1001.0`.

One column is written in square brackets, with its name in quotes:

```python
accounts["SEGMENT"].value_counts()
```

## Four habits that differ from SAS

| In SAS | In Python |
| --- | --- |
| `region` and `REGION` are the same | Upper and lower case matter, in names and in text |
| A statement ends with `;` | A statement ends with the line |
| `* a comment;` | `# a comment` |
| DO and END mark a block | Spaces at the start of the line do |

## Your turn

Each exercise has a cell with three dots. Put your answer in their place and run the cell. It tells you whether you're right.

**Exercise 1.1** How many rows does the table `payments` have? It's in the library `course` too.

```python exercise 1.1
payments = ...
answer = ...
```

```hint 1.1
Read it the way the lesson reads accounts, with another name in the second pair of brackets. Then use len().
```

```python solution 1.1
from statsforge_sas import lib

payments = lib("course")["payments"].read()
answer = len(payments)
```

```python wrong 1.1: That's the number of rows in accounts. Read payments instead.
from statsforge_sas import lib

answer = len(lib("course")["accounts"].read())
```

```python wrong 1.1: That's five rows, because head() cuts the table off. Count the whole table.
answer = 5
```

**Exercise 1.2** Show the first three rows of `payments`. `head` takes a number.

```python exercise 1.2
answer = ...
```

```hint 1.2
accounts.head(10) would give ten rows of accounts.
```

```python solution 1.2
from statsforge_sas import lib

payments = lib("course")["payments"].read()
answer = payments.head(3)
```

**Exercise 1.3** How many different segments are there in `accounts`? Someone wrote `accounts["Segment"].nunique()` and got an error. Put that after `answer =`, and correct it.

```python exercise 1.3
answer = ...
```

```hint 1.3
Look at how the column's name is written in the table. Upper and lower case matter.
```

```python solution 1.3
from statsforge_sas import lib

accounts = lib("course")["accounts"].read()
answer = accounts["SEGMENT"].nunique()
```

## Go deeper (optional)

**The order that you run cells in matters, and not their order on the page.** The number in brackets beside a cell says when it ran. If you change a cell and don't run it, the rest still uses the old result. When something looks odd, choose **Run**, then **Restart Kernel and Run All Cells**. That's like a new SAS session that runs your whole program.

**Counting starts at 0.** In SAS, the first row is `_N_ = 1`. In Python, it's row 0:

```python
accounts.iloc[0]
```

A range leaves out its end, so `accounts.iloc[0:3]` gives rows 0, 1 and 2. That's three rows.

**Nothing is saved until you save it.** Tables live in the memory of the notebook's **kernel**, the program that runs your cells. They go away when your session stops, like WORK. Your notebook file stays.

**Next:** libraries and SAS files.
