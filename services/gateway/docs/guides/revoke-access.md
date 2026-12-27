# Revoking access

Revoke tokens, clients, and keys when a client, key, or password should no longer have access.

## Revoke all tokens and sessions

Run these commands in the container.

```bash
docker exec <container> python -m gateway.admin revoke-all
docker exec <container> python -m gateway.admin revoke-all --delete-clients   # also delete registered clients
docker exec <container> python -m gateway.admin purge                          # delete expired rows
```

## Revoke one client

Send the token to `/revoke`. Revoking a refresh token revokes its whole family.

## Revoke a static key

Delete the key from `STATIC_API_KEYS` and redeploy.

## Leaked owner password

Change `OWNER_PASSWORD_HASH` and `SESSION_SECRET`, redeploy, then run `revoke-all`.
