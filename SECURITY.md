<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Security Policy

## Supported versions

Security fixes go to the latest public release. **1.2.0 is the current supported version.**
If you have already migrated a data folder with the 1.3.0 candidate, do not open it with 1.2.0 or earlier.
Follow the [recovery guide](docs/project-backup-and-recovery.md).

| Version | Supported |
|---|---|
| 1.3.0 (unreleased) | No. Installation and hosted checks remain unverified. |
| 1.2.0 (current) | Yes |
| 1.1.2, 1.1.1, 1.1.0, 1.0.0 | No. Please update to 1.2.0. |
| 0.x previews and release candidates | No. Please update. |

The [1.2.0 release notes](RELEASE_NOTES_v1.2.0.md) explain how to verify the installer and what was tested.
See [Known limitations](docs/known-limitations.md#v12-120) for the limits of space isolation.

Support moves to 1.3.0 only after it is published as the latest stable release and its installer and checksums
are verified. At that point, 1.2.0 support ends. A candidate build or tag alone does not change support.
See the [1.3.0 preview notes](RELEASE_NOTES_v1.3.0.md) and [candidate limitations](docs/known-limitations.md#v13-130).
Keep project handoff and memory replacements off for real data until final verification.

## Reporting a vulnerability

Please report suspected vulnerabilities **privately** through GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately):
open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue, pull
request, or discussion for a security problem.

Please include the BIO CE version, Windows version, what you did, what you expected, and what happened. Use
synthetic data only. Never send real memories, host configuration files, connection tokens, or API keys.

Volunteers handle reports on a best-effort basis. There is no guaranteed response time. Please give a reasonable period for a fix before any public disclosure. There is no bug bounty.

## Scope

In scope, for example:

- An AI host doing more through BIO CE's MCP tools than its connection allows (writing while Read only or Paused,
  reading another project or namespace, using a revoked connection).
- An AI host learning anything about a space its connection may not read (a memory's title, text or id, the space's
  name, or that it exists) through any BIO CE answer, beyond the name or alias collision described in
  [Known Limitations](docs/known-limitations.md).
- Secrets, document content, or injected instructions being stored despite the memory policy in a way the
  documentation says is refused.
- The desktop app, installer, or uninstaller changing host settings or user data without the documented
  confirmation, or deleting user data unexpectedly.
- Memory content or tokens being written to logs or sent anywhere off the machine by BIO CE itself.

Out of scope, as documented in [Desktop Security](docs/desktop-security.md) and
[Known Limitations](docs/known-limitations.md):

- Attacks by other programs running as the same Windows user. They can read the SQLite files, backups, and host
  configuration (including connection tokens) directly. BIO CE does not encrypt data at rest.
- Retracted memories remaining recoverable from the database file. Retraction is not a secure erase.
- What a connected AI host or its model provider does with memories the host was allowed to read.
- Heuristic misses in the memory policy that the documentation already lists as limitations, unless they bypass
  a guarantee stated as absolute.
- Unsigned-installer or SmartScreen warnings.
