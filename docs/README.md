# Statsforge documentation

| Folder | What belongs there | Start with |
| --- | --- | --- |
| [`architecture/`](architecture/README.md) | How Statsforge is designed and why | [Architecture](architecture/README.md) |
| [`decisions/`](decisions/README.md) | What has been decided, what is proposed and what is still open | [Decision log](decisions/README.md) |
| [`guides/`](guides/) | How to do one task | [Install from packages](guides/install.md), [What a deployment has to provide](guides/deployment.md), [Upgrade, and go back](guides/upgrade.md), [Back up, and recover](guides/backup.md), [Try it on a test cluster](guides/test-cluster.md), [When sessions stop](guides/sessions.md), [Development](guides/development.md), [Processes and ports](guides/processes-and-ports.md), [Network rules](guides/network-rules.md), [Encrypt connections](guides/encryption.md), [Entitlements](guides/entitlements.md), [Run jobs on a schedule](guides/jobs.md), [Use Git in JupyterLab](guides/git.md), [Move work from development to production](guides/staging.md), [See how a result was made](guides/history.md), [Packages and vulnerabilities](guides/sboms.md), [Work with tables that are larger than memory](guides/large-tables.md), [How large an installation has to be](guides/sizing.md), [Learn Statsforge](guides/learn.md), [Find and describe data](guides/catalog.md), [Analyze without code](guides/analyze.md), [Retire SAS programs](guides/retire-sas-programs.md), [Publish results](guides/published-pages.md), [Live apps](guides/live-apps.md), [Forms: reports with choices](guides/forms.md), [Change settings while people work](guides/change-settings.md), [The page for administrators](guides/platform-page.md), [Logs](guides/logs.md), [Audit records](guides/audit.md), [Limit rows and columns](guides/data-rules.md), [Database](guides/database.md), [Object storage](guides/object-storage.md), [Secrets](guides/secrets.md), [Packs](guides/packs.md), [Releasing](guides/releasing.md), [Projects](guides/projects.md), [Package sources](guides/package-sources.md), [Scan SAS programs](guides/scan-sas-programs.md), [Draft Python from SAS programs](guides/draft-python.md), [Convert SAS programs](guides/convert-sas-programs.md), [Use SAS-style procedures](guides/procedures.md), [Read SAS files](guides/read-sas-files.md), [Compare results with SAS](guides/compare-with-sas.md) |
| [`demos/`](demos/README.md) | Short recordings of what people can do | [Demos](demos/README.md) |
| [`infographics/`](infographics/README.md) | Visual pages: an overview for newcomers, and a training guide to the code | [Meet Statsforge](infographics/README.md#meet-statsforge), [Inside Statsforge](infographics/README.md#inside-statsforge) |
| [`slides/`](slides/README.md) | Presentations about Statsforge | [Pilot proposal](slides/README.md#pilot-proposal), for asking leadership |

To run Statsforge on your own machine, see the [main README](../README.md).

## Adding to the docs

- Write in Markdown, so pages can be read on GitHub. Only infographics are HTML, and only slides are PowerPoint. Draw diagrams with Mermaid.
- Put a page in the folder that matches its purpose, and add it to the table above.
- Update the docs in the same pull request as the change they describe.
- When a decision is made or reversed, update the decision log and the architecture together.
- Leave out real addresses, credentials and internal names. Use made-up teams, as the examples do.
