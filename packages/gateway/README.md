# statsforge-gateway

This is one part of [Statsforge](https://github.com/millsks/statsforge), an open platform for teams moving from SAS to Python, built on JupyterHub and JupyterLab. It's at an early stage, and isn't ready for real data.

It has two gateways. One holds the database password and answers requests for team data. The other holds the passwords for package repositories. Sessions never see either kind.

To run the platform, don't install this package by itself. Follow the [install guide](https://github.com/millsks/statsforge/blob/main/docs/guides/install.md), which gets every part from conda channels with Pixi. Some parts aren't Python packages, so `pip` can't install them.

With `pip`, it also needs the PostgreSQL client library, such as `libpq5` on Debian and Ubuntu, and everything that [`statsforge-hub`](https://pypi.org/project/statsforge-hub/) needs.

## License

[Apache 2.0](https://github.com/millsks/statsforge/blob/main/LICENSE). SAS is a registered trademark of SAS Institute Inc. This project isn't affiliated with or endorsed by SAS Institute.
