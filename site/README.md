# Showcase site and walkthrough video

A static launch page for the Autonomous Earnings-Options Desk, with an auto-generated silent walkthrough video.
Everything is built by one script; the output is a plain folder.

## Build

From the repository root:

```
uv run python site/build_site.py                        # draft: WF-0 fixture results
uv run python site/build_site.py --run runs/<run_id>    # final: results from <run_dir>/scorecard.json
```

Options: `--out <dir>` (default `site/dist`), `--no-video` (screenshots only), `--no-shots` (HTML only, no
Chrome, no video), `--keep-frames` (keep the temporary video frames for inspection).

Requirements: Python 3.12 via `uv`, Google Chrome at
`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` (override with `CHROME_BIN`), and `ffmpeg` /
`ffprobe` on `PATH` (falls back to `/opt/homebrew/bin`). A full build takes about 15–20 seconds.

Chrome runs headless and is driven over `--remote-debugging-pipe`, so no network port is opened, and it is shut
down at the end of the build. Nothing is uploaded or served.

## Output (`site/dist/`)

| File | What it is |
| --- | --- |
| `index.html` | The whole page: inline CSS, JS and SVG, system fonts, a CSP that blocks every external request |
| `assets/walkthrough.mp4` | Silent H.264, yuv420p, 1920x1080, 30 fps, about 70 s |
| `assets/walkthrough-poster.png` | Poster frame for the video element |
| `assets/screens/*.png` | Screenshots of the page's sections (desktop and 390 px mobile) and, with `--run`, of the read-only inspector |
| `assets/demo.mp4` | Optional human-recorded demo (see below); never created or deleted by the build |

`dist/` is a plain static folder: copy it as-is to any static host (it also works opened from disk). It contains
no server code and makes no requests outside its own folder. Note that the repository's `.gitignore` ignores
`dist/` directories.

## What each section reads

| Section | Source |
| --- | --- |
| Hero, Team, Built with | `site/content.yaml` (project, pitch, team, members, tools, sponsors, repo link) |
| The problem and the bet | Fixed copy from TDD sections 1, 2.1 and 2.3 (in `build_site.py`, `page()`) |
| One decision, end to end | `fixtures/wf0/wf0.json` only. Limits, fills, cash and the implied move are re-derived at build time and checked against the fixture's hand-computed values; any disagreement is printed as a warning and counted on the page |
| Architecture | Section 5 of the TDD, drawn as inline SVG (`arch_svg()`); sponsor pills show "active" when `<run_dir>/run.json` marks the service active |
| Honesty by design | Sections 4, 18.8 and 19.5 (fixed copy) |
| Results | `<run_dir>/scorecard.json` (funnel, accounts, hypotheses and verdicts, reliability, conclusion) and `<run_dir>/nav.csv` (NAV paths) when `--run` is given and the scorecard exists; otherwise the WF-0 fixture, labeled "Fixture mechanics, not a backtest result" |
| Media | `assets/walkthrough.mp4`, `assets/demo.mp4` if present, and the screenshots |

Inspector screenshots: with `--run`, the build calls `ui.inspector.build_inspector(run_dir, <temp dir>)` and
captures its index, portfolio and first opportunity page. If the module is missing or fails, they are skipped.
The inspector HTML itself is not copied into `dist/`.

## Swapping in the human demo video

Drop the recording at `site/dist/assets/demo.mp4` (H.264 MP4 recommended). Then either:

- rebuild (`uv run python site/build_site.py ...`): the page shows the demo next to the walkthrough; or
- do nothing: the page already contains a hidden player for `assets/demo.mp4` that appears as soon as the file
  loads.

The build never deletes `assets/demo.mp4`. If you build to a different `--out`, put the file in that folder's
`assets/`.

## Content safety

- The only market quotes on the page are the synthetic WF-0 fixture's. Results from a real run show aggregates,
  verdicts, per-account ROI and NAV, never quote series. Real-run inspector screenshots show per-event decision rows
  (prices at the fill and exit frames); check them against the licensing rule in TDD 6.6 before publishing.
- Every data-derived string is HTML-escaped. After writing the page the build scans it for secret values of the
  variables in `desk.contracts.env.SECRET_VARS`, email addresses and anything that could trigger an external
  request, and exits non-zero if it finds one.
- `content.yaml` must not contain email addresses; the build refuses to run if it does.
- Language follows TDD 19.5: no profitability claims; fixture results are labeled wherever they appear.

## Files

```
site/build_site.py   build script (page, screenshots, video)
site/content.yaml    editable copy
site/src/style.css   page styles (inlined at build)
site/src/app.js      page behaviour: reveal, scroll/click/keyboard timeline, tooltips, lightbox (inlined)
site/src/frame.css   1920x1080 video-frame layouts
```
