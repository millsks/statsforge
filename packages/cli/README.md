# Statsforge

Find out what your SAS programs use, and how hard each one looks to convert to Python.

```
pip install statsforge
statsforge scan path/to/programs --report scan.md
```

The scanner reads `.sas` files without running them. It works on your computer, needs no copy of SAS, and sends nothing over the network. The report shows:

- PROCs, DATA step features, macros, formats, libraries and outputs, with how many programs use each
- whether each program looks easy, moderate or hard to convert, and why
- macros that programs call but the folder doesn't define
- programs that may contain a password, by file and line, without showing it

Use a report name that ends in `.csv` for one row per program. Reports hold names of files, macros and formats, but not data values, comments, titles or passwords. Read the [guide](https://github.com/millsks/statsforge/blob/main/docs/guides/scan-sas-programs.md) before you share one.

The effort is a guide for planning, not a time estimate.

## Draft Python from a program

```
statsforge draft path/to/programs --to drafts
```

This writes a first Python version of each program, and a test that compares it with SAS. It uses fixed rules and no AI, and also works on your computer alone. A step that it doesn't know is marked with the line and the reason, and never guessed. Drafts need a review, and the `statsforge_sas` library to run. Read the [guide](https://github.com/millsks/statsforge/blob/main/docs/guides/draft-python.md).

## The rest of Statsforge

Statsforge is becoming an open platform for teams moving from SAS to Python, built on JupyterHub and JupyterLab. It's at an early stage, and isn't ready for real data. Its other parts are packages of their own, and the [install guide](https://github.com/millsks/statsforge/blob/main/docs/guides/install.md) shows how to get them all.

The other commands, such as `statsforge dev`, work only inside a copy of the repository.

## License

[Apache 2.0](https://github.com/millsks/statsforge/blob/main/LICENSE). SAS is a registered trademark of SAS Institute Inc. This project isn't affiliated with or endorsed by SAS Institute.
