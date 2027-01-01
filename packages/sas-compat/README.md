# statsforge-sas

Read SAS files in Python, and compare results with SAS output. Python programs that [`statsforge draft`](https://github.com/millsks/statsforge/blob/main/docs/guides/draft-python.md) writes use this library.

```
pip install statsforge-sas
```

```python
from statsforge_sas import Library, compare

fraud = Library("fraud", "path/to/sas/files")
alerts = fraud["alerts"].read()  # alerts.sas7bdat or alerts.xpt, with dates, labels and formats

result = compare(alerts, "path/to/alerts-from-sas.sas7bdat", key="alert_id")
result.report("alerts-check.html")
```

It needs Python 3.14 or later. Making PDF reports also needs Pango, which [WeasyPrint's guide](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html) explains how to install.

## The rest of Statsforge

This is one part of [Statsforge](https://github.com/millsks/statsforge), an open platform for teams moving from SAS to Python, built on JupyterHub and JupyterLab. It's at an early stage, and isn't ready for real data.

Team libraries, schedules, alerts, live apps and forms use the platform, so those functions work only in a session there. To run one, follow the [install guide](https://github.com/millsks/statsforge/blob/main/docs/guides/install.md).

## License

[Apache 2.0](https://github.com/millsks/statsforge/blob/main/LICENSE). SAS is a registered trademark of SAS Institute Inc. This project isn't affiliated with or endorsed by SAS Institute.
