# Profile seed placeholder fix — spec and plan v1

Drafted 2026-12-11. Approved and built 2026-12-12. The cold review added
`placeholder_seeds`, used by the Client Profile tab's validator and the probe's
run log, so a dropped seed is reported, not only logged.

## Background

Another session reported four review findings it had fixed (D-M-04, D-M-14,
D-M-18, D-M-25) and asked to re-apply them here. All four are already fixed in
`main` by review chunk D3b (`599a744`, 2026-11-17); `docs/methodology.md`
("The narrower cases") describes each one. Nothing is re-applied.

The same report named one problem D3b did not fix, and it is live.

## Problem

`client_profiles.yml` has three questions with `{city}` under `seed_questions`:

- `clinician_trainee`: `clinical supervision family systems {city}`
- `referrer`: `where to refer a family for counselling in {city}`
- `referrer`: `family counselling services for GP referral {city}`

`profile_questions` sends seeds word for word, by design. Before D3b the
20-question cap took only the first persona, so these were never asked. D3b's
`interleave_by_persona` gives every persona a share of the cap, so all three
are now selected. Running the current profile and config through
`build_question_set` selects them: the next AI-visibility run sends each one,
with `{city}` in it, to Gemini, Claude and Perplexity (9 calls of 60). No
stored output contains `{city}`, so no past run asked them.

## Fix

1. **Data:** move the three questions from `seed_questions` to `templates` in
   the same persona. Persona-level templates are filled once per city
   (North Vancouver, West Vancouver, Vancouver), so 3 questions become 9 and
   the profile generates 33 instead of 27. The 20-question cap and the
   60-call ceiling do not change; the round-robin still spreads the 20 across
   the three personas.
2. **Guard:** in `profile_questions._persona_questions`, a seed that still
   contains a `{...}` placeholder is dropped with a warning that names the seed
   and says to move it under `templates`. The module docstring and the
   `client_profiles.yml` header comment change from "a `{city}` inside a seed is
   literal" to "a seed with a placeholder is dropped". Rationale: no client
   wants the literal text `{city}` sent to an engine, so passing it through is
   never the right outcome.

## Acceptance criteria

| ID | Criterion | Test |
|---|---|---|
| PP.1 | No question that `profile_questions.generate` produces from the shipped `client_profiles.yml` contains `{` or `}`. | `tests/test_profile_placeholder_fix.py::test_shipped_profile_has_no_unfilled_placeholder` |
| PP.2 | With the shipped profile and `config.yml`, `build_question_set` selects questions from all three personas and none contains `{city}`. | `…::test_shipped_selection_covers_personas_without_placeholder` |
| PP.3 | A seed containing `{city}` (or any `{name}`) is dropped and a warning naming it is logged; other seeds in the tier are kept. | `…::test_seed_with_placeholder_dropped_and_logged` |
| PP.4 | The three moved questions now appear once per configured city. | `…::test_moved_questions_expand_per_city` |

Existing tests that assert a seed with `{city}` is passed through literally (if
any) are changed to assert PP.3, and that change is named in the checkpoint
report.

## Order

1. Write the four tests (they fail).
2. Add the guard and update the docstring (PP.3).
3. Move the three questions in `client_profiles.yml` and update its header
   comment (PP.1, PP.2, PP.4).
4. Update `docs/methodology.md` (profile questions section) in the same commit,
   since it describes this module. Run the full suite with `SERP_NO_GUI_TESTS=1`.

Effort tier: Full (`profile_questions.py` is on the probe's data path). Review:
one cold `learning-qa` pass over the diff.

## Adjacent issues found, not fixed

- The test suite writes `output/ai_visibility_export_living_systems_<ts>.json`
  into the real `output/` folder on every run. Recorded in `TODO.md`.
