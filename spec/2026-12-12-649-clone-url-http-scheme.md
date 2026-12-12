---
status: approved
issue: 649
intent: intent/2026-12-12-649-clone-url-http-scheme.md
---

# Spec: a connection stored with http:// gets an http:// clone URL

## Design

In `clone_url` (`apps/backend/cfactory/git_config.py`, about line 383), the base URL is split once and both return statements use a computed scheme in place of the literal `https://`:

```python
parsed = urlsplit((base_url or "").strip())
netloc = parsed.netloc
...
# http only for the stored host itself: github.com is always https (#649).
scheme = "http" if parsed.scheme == "http" and host == netloc else "https"
```

`host` is chosen as today. It differs from `netloc` only for GitHub with no base URL or with `api.github.com`, where the clone host is `github.com`; that stays `https`. `urlsplit` lower-cases the scheme, so `HTTP://` is covered. Port, sub-path and project handling do not change.

## Alternatives rejected

- Refusing `http://` connections in `validate_base_url`: breaks existing internal hosts and their API calls, which work today.
- Copying the scheme unconditionally: `http://api.github.com` would yield `http://github.com/...`.

## Risks

- A tenant that stored `http://` for a host that also serves https now gets an `http://` clone URL. That is the URL they configured, and the same scheme CFactory already uses for that host's API.

## Verification

In `tests/test_tfactory_ingest_git_url.py`:

- O1: a new parametrized test asserts `http://gitlab.internal:8080` → `http://gitlab.internal:8080/g/p.git`, `http://gitlab.internal/gitlab/api/v4` → `http://gitlab.internal/gitlab/g/p.git`, and `http://ghe.internal/api/v3` → `http://ghe.internal/g/p.git`. It fails before the change.
- O2: a new assertion that `http://api.github.com` still yields `https://github.com/g/p.git`, and the existing `clone_url` tests in the file pass unchanged.
