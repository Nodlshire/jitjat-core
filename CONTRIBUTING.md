# Contributing to `jitjat-core`

Contributions are welcome under the Apache 2.0 license.

## Development Setup

```bash
git clone https://github.com/Nodlshire/jitjat-core.git
cd jitjat-core
pip install --no-build-isolation --no-deps -e .
python3 -m pytest -v tests/
```

## Engineering Standards

1. **Zero External Dependencies:** All runtime code in `jitjat/` must use the Python 3.10+ standard library only.
2. **Type Annotations & Docstrings:** All public functions and classes must include type hints and docstrings.
3. **Tests Required:** Every bug fix or feature must include pytest coverage in `tests/` and pass `python3 -m compileall -q jitjat tests`.
4. **No Private Paths or Credentials:** Never commit `.env`, `.db`, `.log`, or machine-specific paths.
