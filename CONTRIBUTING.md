# Contributing

```bash
python -m pip install --upgrade pip
python -m pip install -e . --group dev
python -m pytest
ruff check . && ruff format --check . && mypy
```

The easiest contribution is a token behavior that the arithmetic should describe. Add it to `tests/test_ledger.py`
with small, synthetic numbers.

Use synthetic data only. Do not commit customer data, private exports or provider credentials.
Every bug fix needs a test that fails without it.
