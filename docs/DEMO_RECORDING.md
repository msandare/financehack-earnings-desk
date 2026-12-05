# Recording the demo video (about 3 minutes, Mike's Mac)

Fallback already built: `site/dist/assets/walkthrough.mp4` (75 s, silent, 1080p). If recording fails, submit that.
Record with macOS **Cmd-Shift-5 → Record Selected Portion**, microphone on. Use a browser window of about 1440×900.

## Set up before recording (2 minutes)

```bash
cd ~/workplace/financehack-earnings-desk
uv run python site/build_site.py --run results/historical-test-20261205T175452Z   # rebuild the site
open site/dist/index.html                                                         # tab 1: the site
export DESK_RUNS_DIR=$(mktemp -d)                                                 # scratch runs dir
```

In a terminal with a large font, run these once so the output is already on screen:

```bash
uv run python -m desk replay --fixtures all --mode fixture    # 4/4 PASS, to the cent
set -a; . ~/.financehack/mongo.env; set +a; uv run python -m desk mongo check   # Atlas: RESULT: PASS
cat desk/forecast/sealed/HASHES.txt
```

Never show `python -m desk.lake gate-nxpi` or any raw quote output on the recording (licensed OPRA data).

## Script

**0:00–0:20 — the problem** *(site hero)*
> An earnings straddle buys a call and a put before a company reports and sells them after the reaction. Our desk
> trades straddles on its own across six issuers under two timing policies, five accounts of fifty thousand
> dollars each, crossing the full spread and paying fees. The question is whether it has an edge, and whether you
> can trust the answer.

**0:20–1:10 — one decision, end to end** *(site "One decision" timeline; click Next through the steps)*
> Here is one synthetic event, worked out by hand before any code existed. Research reads only documents that
> existed before 9:30. At 15:30 the forecaster compares its predicted move with the option-implied move. At 15:45
> the snapshot freezes and each account computes a limit from its own forecast. At 15:46 the ask sits above the
> challenger's limit, so the order rests; at 15:47, exactly at the deadline, it fills. Price-only never fills; its
> limit is lower. The next morning the exit sells three packages, then one, at the bid. Every cent lands in an
> append-only journal, and the replay reproduces it exactly.

**1:10–1:35 — why you can trust it** *(site architecture section, then the terminal with the fixture replay)*
> Decisions only see an as-of view; outcomes live in a separate store that only the evaluator opens, and CI fails
> the build if code crosses that line. Golden fixtures pass to the cent, an independent QA agent attacks the
> engine with hidden scenarios, and seeded bugs like midpoint fills must be caught.

**1:35–2:20 — the sealed result** *(site results section: the "What we are testing" table, funnel, then verdicts)*
> We test five hypotheses, each against a no-effect null: the machinery is exact; run-up straddles make money;
> a history-versus-implied signal picks better trades; AI agents forecast moves better; and those forecasts are
> good enough to trade on.
> On the sealed test block, eleven real releases from July to November 2026, the models wanted to buy on every
> eligible event, but the ask stayed above their limits, so price-only and challenger never traded. Had they
> bought, they would have lost about sixteen percent per package through the release. The always-buy control lost
> money, and on the run-up the rubric says no economically meaningful edge. On eleven events, inconclusive is
> the honest answer for the model comparison, and we say so.

**2:20–2:45 — the agents** *(site results / the 40-event table in SUBMISSION.md)*
> The move-forecasting agents, Claude and Gemini, scored better than the historical baseline on forty post-cutoff
> events, with intervals that are still too narrow. And we sealed forecasts for Broadcom and Costco today, before
> they report next week; the hashes are committed.

**2:45–3:00 — sponsors and close** *(terminal with `desk mongo check` → RESULT: PASS)*
> MongoDB Atlas is built and qualified: separate database users make the information boundary a credential
> boundary, and Vector Search filters by publication time inside the database. Everything is historical
> simulation. The repo, the scorecard and every hash are in the submission.
