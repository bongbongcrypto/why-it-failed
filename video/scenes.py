"""HTML for every state of every scene. A state is one still image held for ``seconds``.

All text on screen comes from the input data (``inputs.load``) except the captions and fixed labels.
Chain- and model-written text is HTML-escaped. A ``.fit`` box shrinks its text until it fits and flags
the page when it cannot; the build refuses a page that is flagged.
"""

from __future__ import annotations

import base64
import json
import re
from html import escape as esc
from pathlib import Path
from typing import Any

from . import inputs

WHO = {"sender": "The sender", "contract_admin": "The contract admin", "named_account": "The account named in the call",
       "nobody": "Nobody", "unknown": "Unknown"}
STATE_CHECK = {
    "confirmed_at_block": "Confirmed: the call reverts the same way on the state before the failing block.",
    "different_revert_at_block": "Different revert text on the state before the failing block.",
    "succeeded_before_block": "The call succeeds on the state before the block: something inside the block made it fail (inference).",
    "same_revert_at_latest": "Not confirmed at the failing block. The same revert happens now.",
    "different_revert_at_latest": "Not confirmed at the failing block. Re-running now gives other revert text.",
    "cleared_at_latest": "Not confirmed at the failing block. Re-running now succeeds: the condition has cleared.",
}

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1920px;height:1080px;overflow:hidden;background:#eee8da;color:#1d1b17;font-family:Cambria,Georgia,serif}
h1,.sec h2,.fnd h2{font-family:Georgia,'Times New Roman',serif}
.mono{font-family:Consolas,'Courier New',monospace}
#strip{position:absolute;left:0;top:0;width:1920px;height:56px;padding:0 80px;display:flex;align-items:center;font:700 26px/1 'Segoe UI',Arial,sans-serif;white-space:nowrap}
#strip.rehearsal{background:#8c2a1c;color:#fbf6ea}
#strip.final{background:#d8d0bd;color:#1d1b17;font-weight:600}
#head{position:absolute;left:80px;right:80px;top:70px;height:70px;display:flex;justify-content:space-between;align-items:flex-end;border-bottom:3px double #1d1b17;padding-bottom:10px}
#head .l{font:700 30px/1 'Segoe UI',Arial,sans-serif;letter-spacing:.06em;text-transform:uppercase}
#head .l span{font-weight:400;letter-spacing:.02em;text-transform:none;margin-left:18px;color:#4a463d}
#head .r{font:600 28px/1 'Segoe UI',Arial,sans-serif;color:#4a463d}
#main{position:absolute;left:80px;right:80px;top:160px;height:776px;overflow:hidden}
#cap{position:absolute;left:0;top:952px;width:1920px;height:128px;background:#1d1b17;color:#f5efe0;display:flex;align-items:center;justify-content:center;padding:0 110px;text-align:center}
#cap .fit{font-size:40px;line-height:1.28;height:104px;width:100%;display:flex;align-items:center;justify-content:center}
.lab{font:700 26px/1.1 'Segoe UI',Arial,sans-serif;letter-spacing:.07em;text-transform:uppercase;color:#6a6456}
.red{color:#8c2a1c}
.dim{opacity:.34}
.nw{white-space:nowrap}
h1{font-size:176px;line-height:.98;font-weight:700;letter-spacing:-.02em}
.sub{font-size:50px;line-height:1.28;margin-top:40px;max-width:1500px}
table.kv{border-collapse:collapse;width:100%}
table.kv td{border-top:2px solid #1d1b17;padding:15px 0;vertical-align:top}
table.kv td.k{width:330px;padding-top:21px}
table.kv td.v{font-family:Consolas,'Courier New',monospace;font-size:31px;line-height:1.3;word-break:break-all}
tr.hl td.v{font-size:40px;font-weight:700;color:#8c2a1c}
tr.hl td.k{color:#8c2a1c}
tr.note td{border-top:0;padding:0 0 10px 0;font-size:34px;font-style:italic;color:#8c2a1c}
tr.note td.v{font-family:Cambria,Georgia,serif}
.tl{width:100%;border-collapse:collapse;font-family:Consolas,'Courier New',monospace;font-size:26px}
.tl td,.tl th{padding:0 14px 0 0;height:47px;border-bottom:1px solid #b9b19c;text-align:left;white-space:nowrap}
.tl th{font:700 22px 'Segoe UI',Arial,sans-serif;letter-spacing:.07em;text-transform:uppercase;color:#6a6456;height:38px;border-bottom:2px solid #1d1b17}
.tl tr.cut td{background:#e0d6bd;color:#6b2013;font:italic 700 27px Cambria,Georgia,serif;text-align:center;border-bottom:1px solid #b9b19c;height:42px}
.tl .bad{color:#8c2a1c;font-weight:700}
.tl .good{color:#2b5a3a;font-weight:700}
.tl tr.hide{visibility:hidden}
.facts{font:600 27px/1.2 'Segoe UI',Arial,sans-serif;color:#4a463d;height:44px;white-space:nowrap}
.sum{margin-top:10px;font-size:30px;line-height:1.3;height:44px}
.sec{display:grid;grid-template-columns:430px 1fr;border-top:2px solid #1d1b17;height:178px;padding-top:10px;transition:none}
.sec .n{font-size:58px;line-height:1;font-style:italic;color:#8c2a1c}
.sec h2{font-size:36px;line-height:1.15;margin-top:4px}
.sec .body{height:158px;overflow:hidden;font-size:32px;line-height:1.3}
.sec .body .m{font-family:Consolas,'Courier New',monospace}
.tag{height:40px;font:700 26px/40px 'Segoe UI',Arial,sans-serif;letter-spacing:.04em;border-top:2px solid #1d1b17;padding-top:0}
.ev{font-family:Consolas,'Courier New',monospace;font-size:29px;line-height:1.42;background:#e4dcc7;border-left:8px solid #8c2a1c;padding:22px 30px}
.ev b{color:#8c2a1c}
.two{display:grid;grid-template-columns:1fr 1fr;gap:70px}
.fnd h2{font-size:46px;line-height:1.18;margin:10px 0 26px}
.fnd p{font-size:38px;line-height:1.32;margin-bottom:22px}
.steps{list-style:none;counter-reset:s}
.steps li{counter-increment:s;display:grid;grid-template-columns:90px 1fr;border-top:2px solid #1d1b17;padding:18px 0;min-height:150px}
.steps li:before{content:counter(s);font-size:70px;font-style:italic;color:#8c2a1c;line-height:1}
.steps .nm{font:700 36px Consolas,monospace}
.steps .tx{font-size:32px;line-height:1.3;margin-top:6px}
"""

JS = """
function run(){
 document.querySelectorAll('.fit').forEach(function(el){
  var s=parseFloat(getComputedStyle(el).fontSize),min=parseFloat(el.dataset.min||22);
  while(el.scrollHeight>el.clientHeight+1&&s>min){s-=1;el.style.fontSize=s+'px';}
  if(el.scrollHeight>el.clientHeight+1)el.setAttribute('data-bad','height');
 });
 document.querySelectorAll('.nw').forEach(function(el){
  var box=el.closest('td')||el.parentElement;
  if(el.scrollWidth>box.clientWidth+1)el.setAttribute('data-bad','width');
 });
 var st=document.getElementById('strip');if(st&&st.scrollWidth>st.clientWidth+1)st.setAttribute('data-bad','strip');
 var m=document.getElementById('main');if(m.scrollHeight>m.clientHeight+1)m.setAttribute('data-bad','main');
 if(document.querySelector('[data-bad]')||document.body.scrollHeight>1081)document.documentElement.setAttribute('data-overflow','1');
}
run();
"""


def page(data: dict[str, Any], n: int, scene: str, body: str, caption: str) -> str:
    run = data["run"]
    problems = data["final_problems"]
    if data["rehearsal_reasons"] or problems or not data.get("is_final"):
        why = data["rehearsal_reasons"] or [problems[0][:70]] if problems else data["rehearsal_reasons"]
        why_text = f' ({esc(", ".join(why))})' if why else ""
        strip = (f'<div id="strip" class="rehearsal">REHEARSAL INPUT, NOT FINAL: run {esc(run["id"])}{why_text}. '
                 f'Replace with the model run.</div>')
    else:
        w = data["report"]["written_by"]
        strip = (f'<div id="strip" class="final">Run {esc(run["id"])} \u00b7 report written by model {esc(str(w.get("model")))} '
                 f'via {esc(str(w.get("provider")))}</div>')
    short = data["report"]["tx_hash"]
    head = (f'<div id="head"><div class="l">Why it failed<span>Incident report {esc(short[:10])}\u2026{esc(short[-6:])}</span></div>'
            f'<div class="r">{n} of 5 \u00b7 {esc(scene)}</div></div>')
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body>{strip}{head}'
            f'<div id="main">{body}</div><div id="cap"><div class="fit" data-min="26">{esc(caption)}</div></div>'
            f'<script>{JS}</script></body></html>')


def _kv(label: str, value: str, cls: str = "") -> str:
    return f'<tr class="{cls}"><td class="k lab">{esc(label)}</td><td class="v">{esc(value)}</td></tr>'


def scene1(data: dict[str, Any]) -> list[dict[str, Any]]:
    r = data["report"]
    title = (f'<h1>Why it<br>failed</h1><div class="sub fit" style="height:220px">{esc(data["readme"]["intro"])}</div>')
    gas = r["gas"]

    def table(notes: bool) -> str:
        vis = "" if notes else ' style="visibility:hidden"'
        return ('<div class="lab" style="margin-bottom:12px">As the explorer shows this failed transaction (fields from the report)</div><table class="kv">'
                + _kv("Transaction", r["tx_hash"]) + _kv("Status", "Failed (receipt status 0)") + _kv("Block", str(r["block_number"]))
                + _kv("From", r["from"]) + _kv("To", r["to"])
                + _kv("Method", r["call"]["selector"], "hl")
                + f'<tr class="note"{vis}><td></td><td class="v">Which call is this? With which arguments?</td></tr>'
                + _kv("Revert", r["revert"]["reason"] or "(no revert text)", "hl")
                + f'<tr class="note"{vis}><td></td><td class="v">Why? Who has to do what?</td></tr>'
                + _kv("Gas used", f'{gas["used"]:,} of {gas["limit"]:,}') + '</table>')
    return [
        {"scene": 1, "name": "The problem", "body": title, "seconds": 8, "caption": "Why It Failed: an OpenMinion agent for failed transactions on Cortensor's chain."},
        {"scene": 1, "name": "The problem", "body": table(False), "seconds": 8,
         "caption": "What the explorer gives for this failed transaction: a raw method ID and an error text."},
        {"scene": 1, "name": "The problem", "body": table(True), "seconds": 8,
         "caption": "It does not say which call this was, with what arguments, or who must act."},
    ]


def _timeline_html(data: dict[str, Any], shown: int) -> str:
    rows = data["rows"]
    out = ['<table class="tl"><tr><th style="width:190px">Log time (UTC)</th><th style="width:140px">Since start</th><th style="width:130px">Actor</th><th>Event in the log</th><th style="width:480px">Result</th></tr>']
    for i, row in enumerate(rows):
        hide = ' class="hide"' if i >= shown else ""
        if row["type"] == "cut":
            out.append(f'<tr class="cut{" hide" if i >= shown else ""}"><td colspan="5">\u2014 {esc(row["text"])} \u2014</td></tr>')
            continue
        res = row["result"]
        cls = "good" if row["ok"] else ("bad" if row["ok"] is False else "")
        out.append(f'<tr{hide}><td>{esc(row["clock"])}</td><td>{esc(row["since"])}</td><td>{esc(row["actor"])}</td>'
                   f'<td><span class="nw">{esc(row["text"])}</span></td><td class="{cls}"><span class="nw">{esc(res)}</span></td></tr>')
    out.append("</table>")
    return "".join(out)


CAPTURES = (
    ("1-steps", 7, "The real run on GitHub Actions: it scans 40 blocks and takes the newest failed transaction."),
    ("2-model-turn", 9, "The replay reverts with the same error. Then the model's turn starts, with its own blockchain.inspect call."),
    ("3-report", 8, "After about nine minutes of model time, the report is printed: the call, decoded, with its arguments."),
    ("4-answer", 10, "And what the model wrote: the sender must act, and what to do. The log names the model and its time."),
)


def _captures(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Screen captures of this very run's log page, if ``video/captures/<run id>`` has them."""
    folder = Path(__file__).resolve().parent / "captures" / str(data["run"]["id"])
    out = []
    for name, seconds, caption in CAPTURES:
        path = folder / f"{name}.png"
        if not path.exists():
            continue
        image = base64.b64encode(path.read_bytes()).decode("ascii")
        out.append({"scene": 2, "name": "The agent run", "seconds": seconds, "caption": caption,
                    "body": f'<img alt="" style="display:block;width:1760px;height:775px" src="data:image/png;base64,{image}">'})
    return out


def scene2(data: dict[str, Any]) -> list[dict[str, Any]]:
    run, c, s = data["run"], data["counts"], data["summary"]
    model = "no model (no_model run)" if s.get("no_model") else f'{s.get("provider")} / {s.get("model")}'
    facts = f'Run {run["id"]} \u00b7 workflow explain \u00b7 model: {model} \u00b7 conclusion: {run["conclusion"] or "unknown"}'
    foot = (f'The report lists {c["total"]} tool calls: {c["pipeline"]} by the pipeline, {c["model"]} by the model.')
    n = len(data["rows"])
    marks = [max(1, round(n * k / 4)) for k in (1, 2, 3, 4)]
    caps = [
        "The same run step by step. Times come from the Actions log and the agent's message store.",
        "First the pipeline reads the facts with OpenMinion's blockchain tools. The replay fails the same way.",
        "Then the model must call the receipt tool itself before it answers. Long waits are cut and stated.",
        "The answer is published as the report only after it passes the claim check." if not data["rehearsal_reasons"]
        else "Rehearsal input: this run had no model, so the pipeline alone made these calls.",
    ]
    secs = [6, 6, 7, 8]
    out = _captures(data)
    for k in range(4):
        body = (f'<div class="facts"><span class="nw">{esc(facts)}</span></div>' + _timeline_html(data, marks[k])
                + f'<div class="sum fit" data-min="22">{esc(foot)}</div>')
        out.append({"scene": 2, "name": "The agent run", "body": body, "seconds": secs[k], "caption": caps[k]})
    return out


def scene3(data: dict[str, Any]) -> list[dict[str, Any]]:
    r = data["report"]
    call, ev, act, w = r["call"], r["evidence"], r["action"], r["written_by"]
    args = call["arguments"]
    arg_html = "&emsp;".join(f'{esc(a["name"])}<span class="red">=</span>{esc(str(a["value"]).lower() if isinstance(a["value"], bool) else str(a["value"]))}'
                             for a in args) if args else "Not decoded: no ABI entry for this method ID."
    head = (f'<span class="m">{esc(call["signature"] or call["selector"])}</span>'
            + (f' on {esc(call["contract_name"])}' + (' <i>(inferred from method ID)</i>' if str(call.get("abi_source") or "").startswith("abi/") else "")
               if call.get("contract_name") else ""))
    sims = " &middot; ".join(f'block {esc(str(s["block"]))}: <span class="m">{esc(s["outcome"])}</span>'
                       + (f' ({esc(s["reason"])})' if s.get("reason") else "") for s in ev["simulations"])
    sure = STATE_CHECK.get(ev["state_check"], ev["state_check"])
    limit = r["limits"][min(1, len(r["limits"]) - 1)] if r["limits"] else ""  # limits[0] only repeats the state check
    who = WHO.get(act["who"], act["who"]) + (f' ({act["who_address"]})' if act.get("who_address") else "")
    secs = [
        ("1", "Which call failed", f'<div class="fit" data-min="22" style="height:156px">{head}<br><span class="m">{arg_html}</span></div>'),
        ("2", "Why it failed", f'<div class="fit" data-min="22" style="height:156px">Revert text: <b class="red">{esc(r["revert"]["reason"] or "none")}</b> '
                               f'(source: {esc(r["revert"]["source"])}).<br>Cause class <span class="m">{esc(r["cause"]["class"])}</span>, rule <span class="m">{esc(r["cause"]["rule"])}</span>.'
                               + (f'<br>{esc(r["cause"]["summary"])}' if w["mode"] == "model" else "") + '</div>'),
        ("3", "How sure", f'<div class="fit" data-min="22" style="height:156px"><b>{esc(sure)}</b> <span class="m">[{esc(ev["state_check"])}]</span><br>{sims}<br><i>{esc(limit)}</i></div>'),
        ("4", "Who must act, and what to do", f'<div class="fit" data-min="22" style="height:156px"><b>{esc(who)}.</b><br>{esc(act["what_to_do"])}</div>'),
    ]
    writer = ("Written by: rules, no model (rehearsal only)" if w["mode"] != "model"
              else f'Written by: model {w.get("model")} via {w.get("provider")}, {w.get("model_seconds")} s of model time')
    caps = ["1. Which call failed: the method name and arguments, decoded from the transaction's calldata with a matching ABI from the local registry.",
            "2. Why: the revert text, and the cause class that a fixed rule assigned.",
            "3. How sure: what happened when the call was run again, and what stays an inference.",
            "4. Who must act, and one concrete next step."]
    out = []
    for k in range(4):
        parts = []
        for i, (num, title, body) in enumerate(secs):
            cls = "sec" if i == k else "sec dim"
            parts.append(f'<div class="{cls}"><div><div class="n">{num}</div><h2>{esc(title)}</h2></div><div class="body">{body}</div></div>')
        parts.append(f'<div class="tag">{esc(writer)} \u00b7 {esc(r["generated_at"])}</div>')
        out.append({"scene": 3, "name": "The report", "body": "".join(parts), "seconds": 7, "caption": caps[k]})
    return out


def scene4(data: dict[str, Any]) -> list[dict[str, Any]]:
    f = data["finding"]
    fl = f["fields"]
    version = fl.get("Version", "")

    def field(name: str, whole: bool = True) -> str:
        text = re.sub(r"\s*\((?:see )?[A-Z]{2,3}-\d+\)", "", fl.get(name, ""))
        text = text if whole else inputs.first_sentence(text)
        return esc(text[:1].upper() + text[1:])
    top = (f'<div class="lab">Found in OpenMinion \u00b7 {esc(f["id"])} \u00b7 from docs/BUILDING-BLOCKS-TESTED.md</div>'
           f'<h2 class="fit" data-min="30" style="font-size:46px;line-height:1.18;margin:12px 0 22px;height:120px">{esc(f["title"])}</h2>')
    first = (top + f'<div class="fnd"><p class="fit" data-min="26" style="height:130px"><b>Expected.</b> {field("Expected")}</p>'
             f'<p class="fit" data-min="24" style="height:260px"><b>Actual.</b> {field("Actual")}</p>'
             f'<p class="fit" data-min="24" style="height:90px"><span class="lab">Version</span> {esc(inputs.first_sentence(version))}</p></div>')

    said = {"recent block": "Recent block", "old block": "Old block, RPC is up", "no RPC there": "No RPC listening at all"}
    rows = "<br><br>".join(
        f'<b>{esc(said.get(r["name"], r["name"]))}</b><br>' + ("ok" if r["ok"] == "True" else f'{esc(r["code"])}<br>{esc(r["details"])}')
        for r in data["repro"])
    second = (top + '<div class="two"><div class="fnd">'
              f'<p class="fit" data-min="24" style="height:200px"><b>Impact.</b> {field("Impact")}</p>'
              f'<p class="fit" data-min="24" style="height:250px"><b>Existing report.</b> {field("Existing report")}</p></div>'
              f'<div><div class="lab" style="margin-bottom:12px">repro/pruned_block.py on OpenMinion 0.1.27</div>'
              f'<div class="ev fit" data-min="20" style="height:430px">{rows}</div></div></div>')
    return [
        {"scene": 4, "name": "What we found in OpenMinion", "body": first, "seconds": 18,
         "caption": "Building this agent on OpenMinion 0.1.22 showed one gap in its blockchain debug tool."},
        {"scene": 4, "name": "What we found in OpenMinion", "body": second, "seconds": 18,
         "caption": "The same call, three situations: a pruned block and a dead RPC give the agent the same answer."},
    ]


def scene5(data: dict[str, Any]) -> list[dict[str, Any]]:
    rd = data["readme"]
    repo = data["run"]["url"].split("/actions/")[0] if data["run"]["url"] else ""
    items = []
    for name in ("explain", "repro", "ci"):
        if name in rd["steps"]:
            qual, text = "", rd["steps"][name]
            m = re.match(r"^\(([^)]*)\):\s*(.*)$", text)
            if m:
                qual, text = m.group(1), m.group(2)
                text = text[:1].upper() + text[1:]
            items.append(f'<li><div><div class="nm">{esc(name)} <span style="font:600 28px Cambria,serif;color:#6a6456">{esc(qual)}</span></div>'
                         f'<div class="tx fit" data-min="22" style="height:110px">{esc(text)}</div></div></li>')
    first = (f'<div class="lab" style="margin-bottom:14px">How to run it</div>'
             f'<div class="fit" data-min="30" style="font-size:44px;height:70px;margin-bottom:22px">{esc(rd["lead"])}</div><ol class="steps">{"".join(items)}</ol>')
    end = (f'<h1 style="font-size:150px">Why it failed</h1><div class="sub fit" style="height:150px;font-size:44px">{esc(rd["intro"])}</div>'
           f'<div class="ev" style="margin-top:50px">Repository: {esc(repo)}<br>Run shown: {esc(data["run"]["url"])}<br>Report file on the data branch: reports/{esc(data["report"]["tx_hash"])}.json</div>')
    return [
        {"scene": 5, "name": "How to run it", "body": first, "seconds": 24,
         "caption": "Run it from GitHub Actions: nothing to install. The hosted model needs one API key."},
        {"scene": 5, "name": "How to run it", "body": end, "seconds": 12,
         "caption": "Why It Failed: which call failed, with which arguments, why, and who must act."},
    ]


def all_states(data: dict[str, Any]) -> list[dict[str, Any]]:
    states = scene1(data) + scene2(data) + scene3(data) + scene4(data) + scene5(data)
    for i, st in enumerate(states):
        st["html"] = page(data, st["scene"], st["name"], st["body"], st["caption"])
        st["file"] = f"s{i + 1:02d}"
    return states
