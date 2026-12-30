# Check Statsforge against SAS itself

Statsforge was written without a copy of SAS. Its [DATA step helpers](../../../docs/guides/data-step.md) follow the SAS documentation, but only SAS can show that they're right.

**If you have SAS, you can help in about ten minutes:**

1. Make an empty folder that SAS can write to.
2. Open [`datastep.sas`](datastep.sas), set `folder` on the first lines, and run it. It takes a few seconds.
3. Attach the files from the folder, and the log, to [issue #44](https://github.com/millsks/statsforge/issues/44).

The program makes all of its own data. It doesn't read anything of yours. The results do contain your SAS version, operating system and encoding, in `about.sas7bdat`. Check that your company lets you share SAS output, and look through the log before you attach it.

## Compare the results

```
python packages/sas-compat/sas-checks/datastep.py path/to/folder
```

This rebuilds each result in Python and lists every difference. Saved in `packages/sas-compat/tests/sas-output`, the same files are checked by the tests from then on.

**Nobody has run this yet.** The SAS program may contain mistakes of its own.
