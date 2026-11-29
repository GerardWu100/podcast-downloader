# Insights

## Insights

- 2026-10-11: Behind a proxy, the client IP is the last `X-Forwarded-For` entry. The first entry and `CF-Connecting-IP` come from the visitor, so trusting them let a guesser dodge the login ban.
- 2026-09-27: Retention deletes MP3s but never their archive entries. Expansion lists a quiet channel's newest videos however old, so removing an entry downloaded the episode again every `retention_days`.

## Tested ideas

- 2026-08-10: A five-minute download timeout. *Disproved*: full-length episodes never finished and were never archived; the default is now one hour.
- 2026-08-28: Shipping an unsigned Firefox `.zip`. *Disproved*: Firefox rejects it as "corrupt", and it could be mistaken for the signed `.xpi`. Releases ship the signed `.xpi` only.

## Untried ideas
