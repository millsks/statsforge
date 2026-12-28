# Changelog

Only the `statsforge` package has been released so far. Changes to the rest of the platform are listed too.

## 0.1.0 - 2026-12-28

The first release holds the SAS program scanner.

- `statsforge scan <folder>` reports the PROCs, DATA step features, macros, formats, libraries and outputs that SAS programs use
- Each program is rated easy, moderate or hard to convert, with reasons
- Reports can be saved as Markdown or CSV, and leave out data values, comments and passwords
- Works on Python 3.11 and later, on Linux, macOS and Windows
