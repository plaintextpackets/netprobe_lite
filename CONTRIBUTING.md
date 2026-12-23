# Contributing

Thanks for helping with Netprobe. Bug reports are as welcome as code.

## Before you write code

- For anything bigger than a small fix, open an issue first, so you don't spend time on something that won't be merged
- `master` is v1, which only gets fixes. New features belong in v2, described in [docs/v2-plan.md](docs/v2-plan.md)
- Please report security problems [privately](https://github.com/plaintextpackets/netprobe_lite/security/advisories/new), not in a public issue

## Pull requests

- Keep each one to a single change
- Fix bugs with a test that fails without the fix
- Add changes that users will notice to [CHANGELOG.md](CHANGELOG.md)
- Don't change the metric names and labels, or the project and volume names in `compose.yml`. Existing installs depend on them

Run the checks before you open it:

```
pip install -r requirements-dev.txt
ruff check .
python -m pytest
```

## License of your contributions

Netprobe is released under the [PolyForm Noncommercial License 1.0.0](LICENSE). By contributing, you confirm that:

- You wrote the contribution, or have the right to submit it
- It can be used under that license
- The maintainer (plaintextpackets) may also release it under other licenses in the future, including ones that allow commercial use

You keep the copyright to your work.
