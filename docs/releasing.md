# Releasing Netprobe

For the maintainer. Nothing here happens by itself, except the weekly rebuilds of versions that are already released.

## Release a new v2 version

1. If there is a new version of LibreSpeed's program, enter it and its checksums in the `Dockerfile`. Dependabot doesn't do that.
2. Check that the CI of the branch passed, and that `CHANGELOG.md` describes the version.
3. Create and push a tag, such as:

   ```
   git tag v2.1.0
   git push origin v2.1.0
   ```

4. GitHub runs all tests. Then open the run on the Actions page, press **Review deployments** and approve it. Nothing is published before that.

| Tag | Published as | Who gets it |
|---|---|---|
| `v2.1.0` | `:2.1.0` and `:2` | Everyone on v2, at their next `docker compose pull` |
| `v2.1.0-beta.1` | `:2.1.0-beta.1` | Only people who enter that name in their `compose.yml` |
| `v2.0.5`, when `v2.1.0` exists | `:2.0.5` | Only people who enter that name |

Any other tag that starts with `v2.` is refused. v1 is released the same way with a `v1.` tag on the branch `master`, and is the only version that is published as `:latest`.

If a version turns out to be bad, release a new one with the fix. Until then, people can enter an older version, such as `:2.0.0`, in their `compose.yml`.

## Weekly rebuilds

Every Tuesday, GitHub builds the newest v1 and v2 again, tests them with real containers and publishes them as `:latest` and `:2`. That brings in security fixes for Linux and Python. The code is the same, so this needs no approval. Exact versions, such as `:2.1.0`, are never changed.

You can also start it by hand: Actions, **Weekly rebuild**, **Run workflow**.

If something fails, GitHub opens an issue called "The weekly rebuild failed". It also does so if the new image still has a serious vulnerability that can be fixed, usually by merging a pull request from Dependabot and releasing a new version.

**GitHub turns the rebuilds off after 60 days without activity in the repository**, and then there is no issue either. To be told, use a free monitoring service that expects a sign of life, such as healthchecks.io. Set it to expect one every 8 days, and save the address it gives you as `REBUILD_PING_URL` (see below). To turn the rebuilds on again: Actions, **Weekly rebuild**, **Enable workflow**.

## Settings on GitHub

Under Settings, Environments:

| Environment | Protection | Secrets |
|---|---|---|
| `release` | You as required reviewer | `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN` |
| `rebuild` | Deployment branches: only `main`. No reviewer | The same two, and optionally `REBUILD_PING_URL` |

The limit to `main` matters, as `rebuild` publishes without asking. Without it, a workflow on any other branch of this repository could use the Docker Hub token.

The rebuilds and Dependabot only work from the default branch, so they start when `main` becomes the default.
