# statsforge-hub

This is one part of [Statsforge](https://github.com/millsks/statsforge), an open platform for teams moving from SAS to Python, built on JupyterHub and JupyterLab. It's at an early stage, and isn't ready for real data.

It holds the settings, sign-in, team access and launch rules, and the scheduler for jobs. It also has the pages that administrators use. JupyterHub runs on Linux and macOS. On Windows, only the settings that the gateways read are of use.

To run the platform, don't install this package by itself. Follow the [install guide](https://github.com/millsks/statsforge/blob/main/docs/guides/install.md), which gets every part from conda channels with Pixi. Some parts aren't Python packages, so `pip` can't install them.

`pip` builds `psycopg2` from source, so it needs a C compiler and the PostgreSQL client library with its headers, such as `libpq-dev` on Debian and Ubuntu.

## License

[Apache 2.0](https://github.com/millsks/statsforge/blob/main/LICENSE). SAS is a registered trademark of SAS Institute Inc. This project isn't affiliated with or endorsed by SAS Institute.
