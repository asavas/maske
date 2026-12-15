# Security Policy

## Supported versions

The latest `0.1.x` release and the `main` branch are supported.

## Reporting a vulnerability

Report vulnerabilities privately through [GitHub's Report a vulnerability form](https://github.com/asavas/maske/security/advisories/new) (Security tab → Advisories). Do not open a public issue for a vulnerability.

Do not include real personal data in a report. Use synthetic data. Include the affected version or commit, the conditions needed to reproduce the issue, its impact, and any safe reproduction steps or logs with secrets and personal data removed.

The project aims to acknowledge reports within 7 days on a best-effort basis. This is a single-maintainer project; no response or remediation timeline is guaranteed.

## Scope

In scope:

- Masking bypasses that send detectable personal data to an upstream provider.
- Policy bypasses, such as routing data externally when policy requires local processing, including through fallbacks.
- Authentication or admin access bypasses.
- Content or secret leaks into logs or telemetry.
- Request smuggling or denial of service in the HTTP server.

Out of scope:

- Misses involving data types that the recognizers do not claim to cover.
- Deployments without TLS termination in front of the plain-HTTP server.
- Issues in third-party gateways or model providers.

## Project status and data

The project is early and has been tested only with synthetic data. Production use requires your own risk assessment, including obligations under KVKK/GDPR. Never send real personal data in a security report; use synthetic data.
