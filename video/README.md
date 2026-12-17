# Demo video generator

Builds the 1 to 5 minute demo video (about 110 s, 1920x1080, 30 fps, H.264, burned-in English captions, no
voice, no music) from files. Nothing on screen is typed in by hand except the captions and fixed labels.

## Inputs

| Input | What it supplies |
|---|---|
| `--log` | The `explain` run's job log with its marked lines (`wif/logmark.py`): real timestamps, the tool calls, the report and the summary. |
| `--run-json` | The run's metadata (job start and end, conclusion). Default: the `.json` beside the log. |
| `--report` | Optional: the report JSON the run produced (for example from the `data` branch). It must equal the report printed in the log, or the input is not final. |
| `docs/BUILDING-BLOCKS-TESTED.md` | The OpenMinion finding for scene 4 (`--finding`, default `BB-1`), with this run's own `simulate_call` answers beside it. |
| `README.md` | The one-line description and the "Run it" steps for scene 5. |

## Scenes

1. The problem: one failed transaction as the explorer shows it (raw method ID, error text).
2. The agent run: the log's own timestamps and tool calls. Every gap over 5 s is replaced by a row that states how
   much log time is not shown; more than 13 rows are cut to a stated "n more log events" row.
3. The report: which call failed and with which arguments, why, how sure, who must act and what to do.
4. What we found in OpenMinion.
5. How to run it, then an end card with the repository and run links taken from the run summary.

## Rehearsal and final

`tests/fixtures/runs/44209554564.*` is a **rehearsal input**: a `no_model` run, its report is written by rules.
Every frame of a build without `--final` carries a red strip saying so (it also names the first final problem when the
input has no rehearsal reason), and the file is named `rehearsal.mp4`.

`--final` refuses to render (exit code 2, with the reasons) unless: the input is not under `tests/fixtures`; the
run's conclusion is `success` and its metadata names the same run as the summary; the report passes the schema and
is written by a model; the summary is not `no_model`, counts a model-written report and has no failed kill check; the
report lists a working tool call made by the model; and `docs/BUILDING-BLOCKS-TESTED.md` no longer has the
"TODO: model run result" line. The scene-2 timeline reads the model's stored session rows defensively; that path is
untested against a real model-run log, so look at the rendered frames after the real run exists.

## Run

Needs Microsoft Edge (headless) and `ffmpeg` on the machine; Python standard library only, no install.
`-I` keeps the working folder off the import path; the script adds the repository root itself.

    python -I video/build.py --log tests/fixtures/runs/44209554564.log.txt --out <new folder>
    python -I video/build.py --log run.log.txt --run-json run.json --report report.json --final --out <new folder>

`--no-video` renders only the stills. Set `EDGE_PATH` if Edge is not in its default place. Every page is also
checked in the browser: text that does not fit its box fails the build (exit 4) instead of being clipped.
The output folder holds `pages/` (HTML), `stills/` (PNG) and the mp4; keep it out of git.
