# Synthetic Account Demo

This is public example code, not a real production repository.

## Account creation

`AccountStore.create` rejects blank usernames and duplicate usernames. It stores only
the provided hash string. `AccountStore.authenticate` compares that saved hash to
the candidate hash; this deliberately small demonstration does not implement bcrypt.

## Usernames

`normalize_username` strips surrounding whitespace and lowercases the string.

## HTTP retry policy

`should_retry` allows 429, 500, 502, 503 and 504 only when attempt is less than 2.
401 is not retryable. There is no payment, shipment or weather module here.
