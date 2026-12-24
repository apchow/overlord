# System #4 handoff: intake + approval queue

Branch: `system4/intake-approval-queue`, from `main` at `d2e67ae`. Draft PR only; nothing is merged
and `main` is untouched. Nothing on this branch is deployed.

## What to look at first

1. `docs/system4/AUDIT.md`: where approval-gate-mcp lives, what Overlord already has, and the
   gaps. The short version: Overlord already has a hash-chained ledger and a review queue, so the
   plan extends those instead of adding a second ledger.
2. `docs/system4/MERGE_PROPOSAL.md`: the nine steps and the two open questions at the end.
3. `risk_scorer.py`: the weight table in its docstring is the one place where a decision of yours
   changes behaviour.

## Commits, in order

| Commit | Adds | Touches existing code? |
|---|---|---|
| `docs(system4): audit ...` | `docs/system4/AUDIT.md` | No |
| `docs(system4): propose ...` | `docs/system4/MERGE_PROPOSAL.md` | No |
| `System #4 step 1: ...` | `gst_validator.py` + `tests/test_gst_validator.py` (11 tests): GSTIN format, state code and checksum; CGST+SGST vs IGST by supplier state and place of supply; equal CGST/SGST; known GST rates. | No |
| `System #4 step 2: ...` | `matcher_flags.py` + `tests/test_matcher_flags.py` (9 tests): `DUPLICATE_INVOICE`, `POSSIBLE_DUPLICATE_INVOICE`, `MATH_MISMATCH`, `MISSING_GSTIN`, `UNMATCHED_PO`, `POTENTIAL_UNBILLED_WORK`. | No |
| `System #4 step 3: ...` | `risk_scorer.py` + `tests/test_risk_scorer.py` (8 tests): 0-100 score with every point listed in `reasons`, bands, CRITICAL override, LOW-only bulk approve. | No |
| `docs(system4): handoff ...` | this file, and one wording fix in the proposal's open question 1. | No |

All three new modules are standard library only, take the dicts Overlord already builds
(`po_data`, `gr_data`, `invoice_data`, the `reconcile_three_way` result, `evaluate_policies`
output), return new lists or dicts, and never change their inputs. No existing file imports them
yet, so the app behaves exactly as on `main`.

## How to run the tests

```
pip install -r requirements-dev.txt
OVERLORD_LIVE_LLM=0 python -m pytest -q
ruff check .
```

The three new test files need only pytest, so they also run without the app's dependencies:

```
python -m pytest -q tests/test_gst_validator.py tests/test_matcher_flags.py tests/test_risk_scorer.py
```

## What was and wasn't run

- The 28 new tests passed locally with pytest.
- The existing 76 tests and `ruff` were not run locally, because the app's dependencies aren't
  installed in this workspace. CI on the draft PR runs `ruff check .` and the full suite on
  Python 3.10, 3.12 and 3.13, plus the Docker build; the PR shows that result.
- approval-gate-mcp's own 15 tests were read, not run.

## When step 4 wires these in

- Add `gst_validator`, `matcher_flags` and `risk_scorer` to `py-modules` in `pyproject.toml` and to
  the `COPY` line in the `Dockerfile`, or the container won't find them.
- `DUPLICATE_INVOICE` needs earlier invoices for the same client; `storage.audit_runs` has
  `vendor_gstin` but no invoice number or date yet, so step 4 adds those nullable columns.
