# Security Policy

## Supported versions

| Version | Security fixes |
|---|---|
| 0.1.x | yes |

Fixes are released as a new 0.1.x version. Run the latest one.

## Reporting a vulnerability

Please do not report vulnerabilities in public issues, discussions, or pull
requests.

Use GitHub's private vulnerability reporting: open the **Security** tab of
this repository and choose **Report a vulnerability**. Include the affected
version, a description of the issue, and steps to reproduce it. This is the
only channel for reports; there is no email address for them.

You can expect an acknowledgement within a few working days. Please give us a
reasonable amount of time to release a fix before you disclose the issue
publicly.

## What you are responsible for

ManyPens is software that you run yourself. It listens on plain HTTP and is
meant to run behind a reverse proxy. Whoever operates an installation is
responsible for that proxy and its TLS configuration, for the server and its
operating system, for access to the log and the data directory, and for
backups. [docs/security.md](docs/security.md) describes what ManyPens does and
where its limits are; [docs/reverse-proxy.md](docs/reverse-proxy.md) shows a
proxy configuration.
