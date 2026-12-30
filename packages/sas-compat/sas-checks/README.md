# Check Statsforge against SAS itself

Statsforge was written without a copy of SAS. Its [DATA step helpers](../../../docs/guides/data-step.md) and [formats](../../../docs/guides/formats.md), and the Python in the [conversion guide](../../../docs/guides/convert-sas-programs.md), follow the SAS documentation, but only SAS can show that they're right.

**If you have SAS, you can help in about fifteen minutes:**

1. Make an empty folder that SAS can write to.
2. Open [`datastep.sas`](datastep.sas), set `folder` on the first lines, and run it. It takes a few seconds.
3. Do the same with [`formats.sas`](formats.sas) and another empty folder, then with [`conversion.sas`](conversion.sas) and a third.
4. Attach the files from the three folders, and the logs, to [issue #44](https://github.com/millsks/statsforge/issues/44).

The programs make all of their own data. They don't read anything of yours. The results do contain your SAS version, operating system and encoding, in `about.sas7bdat`. Check that your company lets you share SAS output, and look through the log before you attach it.

## Compare the results

```
python packages/sas-compat/sas-checks/datastep.py path/to/folder
python packages/sas-compat/sas-checks/formats.py path/to/other/folder
python packages/sas-compat/sas-checks/conversion.py path/to/third/folder
```

This rebuilds each result in Python and lists every difference. Saved in `packages/sas-compat/tests/sas-output/datastep`, `formats` and `conversion`, the same files are checked by the tests from then on.

**Nobody has run this yet.** The SAS programs may contain mistakes of their own.
