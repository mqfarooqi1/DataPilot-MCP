# Releasing

Releases are driven by a tag. `.github/workflows/release.yml` builds, publishes
to PyPI, and registers with the official MCP Registry. **No secrets are stored
anywhere**: PyPI uses Trusted Publishing and the registry uses GitHub OIDC, so
there is no token to leak or rotate.

## One-time setup

Both steps are done by a human, once, and cannot be automated from here.

**1. PyPI Trusted Publisher.** On <https://pypi.org/manage/account/publishing/>,
add a pending publisher:

| Field | Value |
| --- | --- |
| PyPI project name | `datapilot-mcp` |
| Owner | `mqfarooqi1` |
| Repository | `DataPilot-MCP` |
| Workflow | `release.yml` |
| Environment | `pypi` |

This is better than an API token: it issues a short-lived credential scoped to
this one workflow in this one repository, so there is nothing long-lived to
steal.

**2. A GitHub environment named `pypi`.** Settings → Environments → New
environment → `pypi`. Add a required reviewer if you want a human gate before
anything reaches PyPI.

Nothing is needed for the registry. `io.github.mqfarooqi1/*` is authenticated
by the repository's own OIDC identity, which is what makes the listing
*verified* rather than merely claimed.

## Cutting a release

```bash
# 1. Bump all three versions together. The workflow refuses to publish if they
#    disagree, because a mismatch is far cheaper to catch now than after a
#    version number has been burned.
#    - pyproject.toml        version
#    - server.json           version
#    - server.json           packages[0].version

# 2. Tag and push.
git tag v0.1.0
git push origin v0.1.0
```

The workflow then:

1. **verify** — checks the three versions match the tag, runs the full suite
   and the linter on the tagged commit.
2. **pypi** — builds, runs `twine check`, confirms the README still carries the
   ownership marker, and publishes.
3. **registry** — waits for PyPI to actually serve the new version, validates
   `server.json`, logs in with OIDC and publishes.

## Things that are easy to get wrong

**The ownership marker is frozen per release.** The registry proves you own the
PyPI package by fetching the published description and looking for:

```
mcp-name: io.github.mqfarooqi1/datapilot-mcp
```

It lives as an HTML comment at the top of `README.md`, which `pyproject.toml`
ships as the long description. It is checked by the workflow before upload
because **it cannot be fixed afterwards** — PyPI will not let you re-upload a
version, so a missing marker costs you a version number.

The space after the colon is required. The token must be followed by a
boundary (newline, space, or `-->`), not glued to another character.

**PyPI versions are permanent.** You cannot re-upload `0.1.0`, even after
deleting it. Test with `uv build` and `twine check` locally first; the workflow
does both again before uploading.

**Validate the manifest without publishing** any time:

```bash
curl -L "https://github.com/modelcontextprotocol/registry/releases/latest/download/mcp-publisher_linux_amd64.tar.gz" | tar xz mcp-publisher
./mcp-publisher validate server.json
```

## Verifying the result

```bash
pip install datapilot-mcp
curl -s "https://registry.modelcontextprotocol.io/v0/servers?search=datapilot" | jq
```
