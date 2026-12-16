# Security policy

## Reporting a vulnerability

Please report security vulnerabilities privately using GitHub's private
vulnerability reporting: open the repository's **Security** tab and choose
**Report a vulnerability**. This keeps the report visible only to the
maintainer until a fix is ready.

Please do **not** open a public issue for a security vulnerability.

## Supported versions

Only the latest release is supported. Fixes land on `main` and are published
in the next release.

## Handling sensitive data in reports

This integration controls real cameras, so issue reports and logs often
contain more than the reporter intends. Before posting anything publicly:

- Never paste camera passwords, account passwords, tokens, or pairing
  credentials.
- Sanitize VUIDs/UIDs, MAC addresses, and private IP addresses
  (for example `VE680XXXXXXRDIC`, `192.168.x.x`).
- For Home Assistant bug reports, prefer **Download diagnostics** on the
  O-KAM Local integration page - it redacts secrets automatically.
- Never attach raw `.pcap` captures; they contain credentials in clear text.

If you believe you have already exposed a credential in a public issue or
commit, rotate it immediately (change the camera password or account
password) and let the maintainer know so the content can be removed.
