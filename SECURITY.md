# Security policy

Orchard handles evidence, so security problems matter more than usual.

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private reporting instead:
**Security › Report a vulnerability** on this repository. Include what you found, how to reproduce it
(with synthetic data only, never real case data), and the Orchard version (`python -m orchard --version`).

You will get an answer within 7 days.

## What counts

- Anything that writes to, or changes, the acquired evidence (`CASE/acquisition/`).
- A way to edit the audit log without breaking its hash chain.
- Another web page or program on the same computer driving Orchard's local server.
- Network access other than the WhatsApp media download the examiner starts and confirms.
- Case data or passwords leaking outside the case folder.

## Scope

Orchard binds to `127.0.0.1` only. Running it on a shared or untrusted computer is outside its threat model.
