# Security Policy

- No real API secrets in Git, prompts, logs, fixtures, screenshots, or evidence packets.
- Use separate test and production credentials.
- Trading keys should have the least privileges necessary; withdrawal permission should not be granted to bot keys where the venue allows separation.
- `.env` is ignored by Git. The starter `.env` contains blank placeholders only.
- Live promotion requires explicit owner authorization and separate evidence.
- Treat any leaked credential as compromised and rotate it.
- Never “helpfully” reconstruct a redacted credential.
