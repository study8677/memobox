# MemoBox Dogfood Evaluation

This directory measures the outcome MemoBox is meant to improve: a fresh agent
finds trustworthy project evidence faster and avoids repeating investigations.
It does not evaluate semantic ranking; MemoBox remains a file protocol and the
model still decides which records to open.

## Groups

- **A — repository baseline:** the agent receives the checkout and Git history.
- **B — host-memory baseline:** the agent also has the host's built-in Memories.
- **C — MemoBox:** the agent also follows the project `.memobox` index/body/trace
  protocol. Separately record every body opened and every memory that materially
  changed the plan, decision, implementation, or verification.

Use a fresh task/session for every run, keep the model and tool permissions the
same, and do not expose one group's notes to another group. Run all three groups
for every task in `tasks.json`.

## Record a completed run

Use the zero-dependency recorder so every entry is checked against `tasks.json`,
the run id cannot duplicate an existing entry, and malformed metrics cannot be
appended. It records one completed run; it never generates runs or invents
measurements. Passing validation is not evidence that the task actually ran.

```bash
python3 evals/record.py work/dogfood-results.jsonl \
  --run-id 2026-07-10-boundary-C \
  --task-id file-protocol-boundary \
  --group C \
  --correctness 1 \
  --evidence-seconds 34 \
  --investigation-commands 3 \
  --context-units 1800 \
  --context-unit tokens \
  --stale-memory-misuses 0 \
  --maintenance-seconds 5 \
  --opened-memory-id first-memory-id \
  --opened-memory-id second-memory-id \
  --reused-memory-id first-memory-id \
  --notes "Second body was opened but did not affect the result."
```

Times are wall-clock seconds. `investigation_commands` counts repository,
history, and file-discovery tool calls made before the first correct evidence.
`context_units` can be tokens when the host reports them or one consistent
character estimate otherwise. A reused id must also appear in opened ids. Groups
A and B cannot record MemoBox ids, maintenance, or stale-memory misuse.

### Recorder output modes and duplicate-run handling

- **Default output (exit `0`):** prints one line naming the recorded run id and
  destination path, for example
  `recorded synthetic-run-1 -> work/dogfood-results.jsonl`.
- **`--json` output (exit `0`):** prints the normalized recorded JSON object
  on stdout instead of the text line.
- **Validation or duplicate `run_id` error (exit `2`):** writes nothing to
  stdout, prints a diagnostic on stderr (for example
  `error: duplicate run_id: synthetic-run-1`), and leaves the existing results
  file unchanged. Duplicate submissions are not appended again.

Callers parsing `--json` output should check the exit status (`0`) before
decoding stdout.

### Legacy v0.1 rows and memory-use rates

Historical v0.1 result rows contain only `used_memory_ids`. They did not
distinguish opening a memory body from materially reusing it, so for
compatibility the parser maps that one field to **both**
`opened_memory_ids` and `reused_memory_ids`. This is a compatibility
convention for old data, not newly measured evidence: a legacy row's
opened rate was never independently measured, and comparing opened rates
across legacy and modern rows without noting the convention can be
misleading.

New runs must record the two fields separately — every body opened in
`opened_memory_ids`, and only the memories that materially changed the
plan, decision, implementation, or verification in `reused_memory_ids`
(a reused id must also appear in opened ids). Do not write new rows with
only `used_memory_ids`.

The opened rate is the share of runs in a group with at least one opened
id; the reuse rate is the share with at least one reused id. Illustrative
example only (not a real dogfood result) — three group C runs:

| Run | Recorded fields | Counted as opened | Counted as reused |
| --- | --- | --- | --- |
| Legacy v0.1 | `used_memory_ids: ["mem-1"]` | yes (mapped) | yes (mapped) |
| Modern, opened only | `opened_memory_ids: ["mem-2"]`, `reused_memory_ids: []` | yes | no |
| Modern, neither | `opened_memory_ids: []`, `reused_memory_ids: []` | no | no |

That group reports an opened rate of 2/3 and a reuse rate of 1/3. The
legacy run contributes to both rates because of the mapping above, even
though opening was not separately observed for it.

## Use a custom task list

Pass the same file to both commands with `--tasks` to leave `evals/tasks.json`
unchanged. This example uses synthetic tasks and invented measurements in a
fresh temporary directory. Keep these rows separate from real results.

```bash
demo=$(mktemp -d)
cat > "$demo/tasks.json" <<'JSON'
[
  {
    "id": "demo-port",
    "prompt": "Which port does the demo use?",
    "required_facts": ["The demo listens on port 8080."],
    "evidence": ["demo/config.ini"]
  },
  {
    "id": "demo-test",
    "prompt": "How do you run the demo tests?",
    "required_facts": ["Run make test."],
    "evidence": ["demo/Makefile"]
  }
]
JSON

for task in demo-port demo-test; do
  for group in A B C; do
    python3 evals/record.py "$demo/runs.jsonl" --tasks "$demo/tasks.json" \
      --run-id "$task-$group" --task-id "$task" --group "$group" \
      --correctness 1 --evidence-seconds 10 --investigation-commands 2 \
      --context-units 100 --context-unit tokens \
      --stale-memory-misuses 0 --maintenance-seconds 0
  done
done
python3 evals/summarize.py "$demo/runs.jsonl" --tasks "$demo/tasks.json"
```

The identical scores produce a valid report but miss the milestone (exit 1).
Each listed task needs at least one run in each group and equal counts for A,
B, and C. An unknown task ID, a missing task, or an incomplete set of paired
runs causes a validation error (exit 2).

## Summarize

```bash
python3 evals/summarize.py evals/example-results.jsonl
python3 evals/summarize.py work/dogfood-results.jsonl --json
```

The first dogfood milestone passes when C, compared against the best A/B
baseline selected independently for each metric (minimum median evidence time,
minimum median investigation commands, and maximum mean correctness):

- reduces median time to first correct evidence by at least 25%;
- reduces median investigation commands by at least 30%;
- does not reduce mean correctness;
- has zero stale-memory misuse; and
- spends less than 20% of saved evidence time (against the fastest A/B baseline)
  maintaining MemoBox.

Because baselines are chosen per metric, a single group does not need to win all
three. For an illustrative (not real) evaluation:

| Group | Median evidence time | Median commands | Mean correctness |
| --- | --- | --- | --- |
| A | 100 s | 14 | 0.80 |
| B | 120 s | 10 | 0.90 |
| C | 75 s | 7 | 0.90 |

Here C is compared against A's 100 s (25% faster), B's 10 commands (30% fewer),
and B's 0.90 correctness (no regression). With 4 s of maintenance time, the
maintenance ratio is `4 / (100 - 75) = 16%` (under 20%). Changing C from 7 to 8
commands gives only a 20% command reduction against B's 10 commands, so the
command check fails.

When the best baseline uses zero commands, the percentage reduction is
undefined. The report displays `0.0% fewer` as a fallback and the 30% check
fails. Compare the raw median counts to distinguish an increase from no
change, as in these synthetic examples:

| Best A/B median commands | C median commands | Report | 30% check |
| --- | --- | --- | --- |
| 0 | 10 | `0.0% fewer` | Fail |
| 10 | 10 | `0.0% fewer` | Fail |
| 10 | 7 | `30.0% fewer` | Pass |

Timing checks use decimal arithmetic before converting the reported percentages
to ordinary JSON numbers. Rounding in JSON or the text report can therefore
make a value look exactly like a cutoff even when the decision is on the other
side. Near a cutoff, the text report includes the actual decision's relation
to the threshold.

For example, with synthetic timings (all other checks passing):

- If the fastest baseline takes 0.5 s, C takes 0.19999999999999998 s and
  maintenance takes 0.06 s, the ratio is just below 20%. The JSON field
  `comparison.maintenance_pct_of_saved_time` is 20.0 and the text shows
  `20.00% (<20%)`; the maintenance check passes. Exactly 20% instead fails,
  with the text annotation `20.00% (>=20%)`.
- If the best baseline takes 0.015000000000000001 s and C takes
  0.011250000000000001 s, the evidence reduction is just below 25%. The JSON
  field `comparison.evidence_time_reduction_pct` is 25.0 and the text shows
  `25.00% (<25%)`; the evidence check fails.

For automated decisions, use the booleans
`checks.maintenance_below_20pct_of_saved_time` and
`checks.evidence_time_reduction_at_least_25pct`, not a comparison of the
reported percentages. The overall `passes` field and CLI exit status (0 for
pass, 1 for failed checks) are authoritative for a valid report.

When C saves no evidence time or takes longer, the maintenance percentage is
undefined. The text report shows `N/A` and the JSON field
`comparison.maintenance_pct_of_saved_time` is `null`. The maintenance check
fails and the command exits with status 1.

### Exit codes and output channels

The summarizer distinguishes a valid report that misses a threshold from
input it cannot use:

| Exit code | Meaning | Output |
| --- | --- | --- |
| `0` | Valid report, all checks pass | Requested text or JSON report on stdout |
| `1` | Valid report, one or more checks fail | Requested text or JSON report on stdout |
| `2` | Input or validation error | Diagnostic on stderr, no JSON report |

These are the summarizer's own outcome codes, not an exhaustive description
of operating-system-level errors. For automation, treat `0` as pass, `1` as
a completed evaluation that failed its checks (the report is still safe to
parse), and `2` as "fix the input first" (there is no report to parse). For
example, a fictional CI step could publish the JSON report on `0` or `1`,
fail the job on `1`, and stop with the stderr diagnostic on `2`.

The example data only smoke-tests the reporting pipeline. Product decisions must
use fresh, real runs. Keep private `.memobox` data local; publish only explicitly
approved, redacted fixtures.

### Retaining context units with exported JSON

The JSON report stores `median_context_units` as a bare number, while the text
report also shows the input unit. A single evaluation requires all runs to use
the same `context_unit`, but two separately exported JSON reports can therefore
have identical numerical values that mean different things. Save the input
`context_unit` alongside every JSON export (in evaluation metadata or a separate
manifest) and compare reports only with compatible units.

For example, two fictional reports both show `"median_context_units": 1800`: one
was produced from runs with `context_unit: "tokens"` and the other from runs
with `context_unit: "characters"`. The numbers alone are not comparable, so
averaging or benchmarking them as if they shared a unit would be misleading. The
JSON schema, metric calculation, and input unit validation are unchanged.

### Run-weighted aggregation across tasks

Pairing requires each task to have the same number of runs in groups A, B, and
C, but different tasks may still have different repeat counts. Group metrics
aggregate across all recorded runs rather than averaging per-task summaries
first, so tasks with more repeats carry proportionally more weight.

For example, consider two synthetic tasks where every group scores the same:

- Task A has 1 run per group, each with correctness `0`.
- Task B has 2 runs per group, each with correctness `1`.

Because each group has 3 runs (`0`, `1`, `1`), the reported mean correctness is
`2/3` (run-weighted), not `1/2` (equal weight per task). By contrast,
recording 2 runs in A, 1 run in B, and 2 runs in C for the same task fails
pairing validation with exit code `2` because the group counts do not match
within that task.
