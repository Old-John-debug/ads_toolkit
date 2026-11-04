"""CLI: python -m adstk {build|readback|sim|report|sweep|layout|convert|model} ..."""
import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time


def cmd_build(a):
    from . import build as B
    spec = B.load_spec(a.spec)
    res = B.build(spec, dry=not a.apply, reference=a.reference)
    state = " (dry)" if not a.apply else (" (saved)" if res.get("saved") else " (not saved)")
    print("ok:", res["ok"], state)
    if res["problems"]:
        print("PROBLEMS:")
        for p in res["problems"]:
            print("  ", p)
        return 1
    if a.netlist_out and res["netlist"]:
        with open(a.netlist_out, "w", encoding="utf-8") as fh:
            fh.write(res["netlist"])
        print("netlist ->", a.netlist_out)
    return 0 if res["ok"] else 1


def cmd_readback(a):
    from . import build as B, core, readback

    spec = B.load_design(a.spec)
    core.setup_env(spec.get("ads"))
    import keysight.ads.de as de
    from keysight.ads.de.db import DesignMode
    for lib, path in core.lib_paths(spec).items():
        try:
            de.Library.open(lib, path, de.LibraryMode.READ_ONLY)
        except Exception:  # noqa: BLE001
            pass
    ws = de.Workspace(spec["design"]["workspace"])
    ws.open()
    try:
        d = ws.design((spec["design"]["library"], spec["design"]["cell"], "schematic"),
                      DesignMode.READ_ONLY)
        nl = d.generate_netlist()
        readback.report(d, nl, device_types=spec.get("device_types"))
        if a.netlist_out:
            with open(a.netlist_out, "w", encoding="utf-8") as fh:
                fh.write(nl)
            print("netlist ->", a.netlist_out)
    finally:
        ws.close()
    return 0


def cmd_sim(a):
    from . import build as B, sim, results, core

    spec = B.load_spec(a.spec)
    if a.netlist:
        with open(a.netlist, encoding="utf-8") as fh:
            nl = fh.read()
    else:
        nl = sim.netlist_from_design(spec)
    outdir = a.outdir or os.path.join(os.path.dirname(os.path.abspath(a.spec)), "sim_out")
    ads = core.ads_root(spec)
    ok, ds, tail = sim.run_netlist(nl, outdir, ads, timeout=a.timeout)
    print(tail)
    print("sim ok:", ok, "ds:", ds)
    if not ok or ds is None:
        return 1
    rl = a.rl if a.rl is not None else float(spec.get("vars", {}).get("rl", 0) or 0)
    if rl <= 0:
        print("need --rl (positive load resistance)")
        return 1
    rows = results.eta_curve(ds, rl, up=a.up, dn=a.dn,
                             varblock=a.varblock or spec.get("varblock"),
                             power_axis=a.power_axis or spec.get("power_axis") or "pwr")
    if rows is None:
        print("eta vectors missing in dataset")
        return 1
    print("summary:", results.summarize(rows))
    if a.csv:
        results.export_csv(rows, a.csv)
        print("csv ->", a.csv)
        if a.cn_note:
            print("csv 说明 ->", results.write_cn_note(a.csv, results.ETA_CSV_COLUMNS,
                                                       provenance=a.cn_note))
    if a.png:
        results.plot(rows, a.png, caption=a.caption)
        print("png ->", a.png)
    return 0


def cmd_report(a):
    from . import results
    rows = results.eta_curve(a.ds, a.rl, up=a.up, dn=a.dn,
                             varblock=a.varblock, power_axis=a.power_axis)
    if rows is None:
        print("eta vectors missing in dataset")
        return 1
    print("summary:", results.summarize(rows))
    if a.csv:
        results.export_csv(rows, a.csv)
        print("csv ->", a.csv)
        if a.cn_note:
            print("csv 说明 ->", results.write_cn_note(a.csv, results.ETA_CSV_COLUMNS,
                                                       provenance=a.cn_note))
    if a.png:
        results.plot(rows, a.png, caption=a.caption)
        print("png ->", a.png)
    return 0


def cmd_sweep(a):
    from . import build as B, sweep as S

    spec = B.load_spec(a.spec)
    values = [v.strip() for v in a.values.split(",") if v.strip()]
    outdir = a.outdir or os.path.join(os.path.dirname(os.path.abspath(a.spec)), "sweep_out")
    print(f"sweeping {a.part}.{a.param}; eta uses the fixed --rl {a.rl} for EVERY point "
          "(do not sweep the load resistor itself)")
    errors = []
    rows = S.sweep(spec, a.part, a.param, values, a.rl, outdir, pwr=a.pwr,
                   timeout=a.timeout, errors=errors, up=a.up, dn=a.dn)
    for v, eta, p in rows:
        if eta is None:
            print(f"  {v:>10s}  FAILED")
        else:
            print(f"  {v:>10s}  eta={eta:6.2f}% @ {p:.0f} dBm")
    for v, message in errors:
        print(f"  {v}: {message}", file=sys.stderr)
    best = max((r for r in rows if r[1] is not None), key=lambda r: r[1], default=None)
    if best:
        print("best:", best)
    return 1 if errors else 0


def cmd_load_sweep(a):
    from . import build as B, sweep as S
    import csv

    spec = B.load_spec(a.spec)
    values = [v.strip() for v in a.values.split(",") if v.strip()]
    outdir = a.outdir or os.path.join(os.path.dirname(os.path.abspath(a.spec)), "load_sweep_out")
    print(f"load sweep {a.part}.{a.param}; each point uses its own load as PCE RL")
    errors = []
    rows = S.load_sweep(spec, a.part, a.param, values, outdir, pwr=a.pwr,
                        timeout=a.timeout, errors=errors, up=a.up, dn=a.dn)
    for value, vdc, eta, power in rows:
        if eta is None:
            print(f"  RL={value:>10s}  FAILED")
        else:
            print(f"  RL={value:>10s}  Vdc={vdc:8.4f} V  eta={eta:6.2f}% @ {power:.0f} dBm")
    for value, message in errors:
        print(f"  {value}: {message}", file=sys.stderr)
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(("RL", "vdc", "eta_pct", "pwr_dBm"))
            for row in rows:
                writer.writerow(["" if x is None else f"{x:.6g}" if isinstance(x, float) else x
                                 for x in row])
        print("csv ->", a.csv)
    return 1 if errors else 0


def cmd_layout(a):
    from . import layout, plan, textspec

    plan_path = os.path.abspath(a.plan)
    with open(plan_path, encoding="utf-8") as fh:
        spec, layout_hint = plan.parse(fh.read(), base_dir=os.path.dirname(plan_path))
    table = layout.load_pin_table(a.pin_table)
    scale = layout.DEFAULT_SCALE if a.scale is None else a.scale
    try:
        spec, problems, notes = layout.generate(spec, layout_hint, table, scale=scale)
    except ValueError as e:
        print("LAYOUT ERROR:", e)
        return 1
    for note in notes:
        print("layout:", note)
    if problems:
        print("LAYOUT PROBLEMS:")
        for problem in problems:
            print("  ", problem)
        return 1
    text = textspec.dumps(spec, base=os.path.dirname(os.path.abspath(a.output)))
    _atomic_write(a.output, text)
    print(f"layout spec -> {a.output}  scale={scale} parts={len(spec['parts'])} "
          f"nets={len(spec['nets'])} wires={len(spec['wires'])}")
    print("next:", f'"<ADS>\\tools\\python\\python.exe" -B -m adstk build "{a.output}" '
                   '--reference <reference.log> --netlist-out <built.log>')
    return 0


def _atomic_write(path, text):
    target = os.path.abspath(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".adstk_", dir=os.path.dirname(target), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def cmd_convert(a):
    from . import build as B, textspec

    spec = B.load_spec(a.input)
    if a.output.lower().endswith(".json"):
        output = dict(spec)
        output["parts"] = [{k: v for k, v in part.items() if k != "master"}
                           for part in spec["parts"]]
        output["nets"] = {net: [list(ref) for ref in refs]
                          for net, refs in spec["nets"].items()}
        text = json.dumps(output, ensure_ascii=False, indent=1) + "\n"
    else:
        text = textspec.dumps(spec, base=os.path.dirname(os.path.abspath(a.output)))
    _atomic_write(a.output, text)
    print("spec ->", a.output)
    return 0


def cmd_model(a):
    from . import core, models

    if a.action == "lookup":
        vendors = tuple(v.strip() for v in a.vendors.split(",") if v.strip())
        cands = models.candidate_urls(a.part, vendors)
        if a.fetch:
            for c in cands:
                if not c["url"]:
                    c["skipped"] = "无猜测地址，用 query 检索"
                    continue
                got = models.fetch(c["url"])
                c["http_status"] = got.get("status")
                if got.get("error"):
                    c["error"] = got["error"]
                if got.get("text"):
                    c["sha256"] = got["sha256"]
                    c["model_lines_found"] = len(models.find_model_lines(got["text"]))
        payload = {"part": a.part, "candidates": cands,
                   "note": "候选清单，未采用任何参数；采用哪条由人工确认"}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if a.out:
            _atomic_write(a.out, text + "\n")
            print("候选清单 ->", a.out)
        else:
            print(text)
        print(f"共 {len(cands)} 条候选")
        return 0

    if a.action == "import":
        if re.match(r"^https?://", a.frm, re.IGNORECASE):
            got = models.fetch(a.frm)
            body, origin = got.get("text", ""), a.frm
            if not body:
                print("IMPORT FAILED: 抓取失败:", got.get("error") or "空响应")
                return 1
        else:
            with open(a.frm, encoding="utf-8", errors="replace") as fh:
                body = fh.read()
            origin = os.path.abspath(a.frm)
        hits = models.find_model_lines(body)
        if not hits:
            print("IMPORT FAILED: 来源文本里没有模型卡行；不猜参数")
            return 1
        if a.match:
            hits = [h for h in hits if a.match.lower() in h.lower()]
            if not hits:
                print(f"IMPORT FAILED: 没有包含 {a.match!r} 的模型卡行")
                return 1
        if len(hits) > 1:
            print(f"来源里有 {len(hits)} 条模型卡行，不自动挑：")
            for i, h in enumerate(hits):
                print(f"  [{i}] {h[:140]}")
            print("请用 --match <型号> 指定一条")
            return 1
        line = hits[0]
        params, unmapped, name = models.parse_model_line(line, a.part)
        card = models.make_card(a.part, params, unmapped, {
            "origin": origin,
            "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "retrieved": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "matched_line": line,
            "note": a.note or "",
        }, model_name=name)
        out = a.out or os.path.join("models", f"{a.part}.json")
        print("模型卡 ->", models.save_card(card, out))
        print("  参数:", " ".join(f"{k}={v}" for k, v in card["params"].items()))
        if card["optional_params_missing"]:
            print("  可选项缺失(不补默认值):", ", ".join(card["optional_params_missing"]))
        if card["unmapped_source_params"]:
            print("  未映射的原文参数:", ", ".join(card["unmapped_source_params"]))
        print("  下一步: adstk model check", out, "--reference <表值.json>")
        return 0

    if a.action == "check":
        card = models.load_card(a.card)
        reference = None
        if a.reference:
            with open(a.reference, encoding="utf-8") as fh:
                reference = json.load(fh)
        try:
            res = models.run_check(card, a.outdir, core.ads_root(), freq_hz=a.freq,
                                   top=a.design, reference=reference)
        except ValueError as e:
            print("CHECK FAILED:", e)
            return 1
        print(f"实测 I-V {len(res['iv'])} 点，C-V {len(res['cv'])} 点 @ {a.freq:.3e} Hz")
        for kind, r in res["residual"].items():
            flag = "超阈，需人工复核" if r["over_tolerance"] else "在阈内"
            extra = f"，未匹配 {r['unmatched']} 点" if r["unmatched"] else ""
            print(f"  {kind}: 比对 {r['compared']} 点，最大残差 {r['max']} "
                  f"{r['unit']}（阈 {r['tolerance']}）{flag}{extra}")
        card["status"] = "checked"
        card["check"] = {"freq_hz": a.freq, "design": a.design,
                         "iv": res["iv"], "cv": res["cv"],
                         "residual": res["residual"],
                         "reference": os.path.abspath(a.reference) if a.reference else ""}
        print("模型卡已更新 ->", models.save_card(card, a.card))
        return 0

    if a.action == "emit":
        card = models.load_card(a.card)
        try:
            lines = models.emit(card, fmt=a.format, require_checked=not a.allow_unchecked)
        except ValueError as e:
            print("EMIT FAILED:", e)
            return 1
        text = "\n".join(lines) + "\n"
        if a.into:
            with open(a.into, encoding="utf-8") as fh:
                existing = fh.read()
            _atomic_write(a.into, existing + text)
            print("已追加到", a.into)
        else:
            print(text)
        print("下一步照常 build dry：Model= 必须指向 Diode_Model 的实例名")
        return 0

    print("未知动作", a.action)
    return 2


def main(argv=None):
    ap = argparse.ArgumentParser(prog="adstk")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("build", help="build a schematic from JSON or fixed text spec (audit-first)")
    p.add_argument("spec")
    p.add_argument("--apply", action="store_true", help="commit + save (default: dry)")
    p.add_argument("--reference", help="netlist file to compare against")
    p.add_argument("--netlist-out", help="write the generated netlist here")
    p.set_defaults(fn=cmd_build)

    p = sub.add_parser("readback", help="read back a design as saved (read-only)")
    p.add_argument("spec")
    p.add_argument("--netlist-out", help="write the generated netlist here")
    p.set_defaults(fn=cmd_readback)

    p = sub.add_parser("sim", help="headless hpeesofsim run + eta post-processing")
    p.add_argument("spec")
    p.add_argument("--netlist", help="use this netlist file instead of the saved design")
    p.add_argument("--outdir", help="simulation working directory")
    p.add_argument("--rl", type=float, help="load resistance for eta")
    p.add_argument("--varblock", help="dataset varblock when automatic selection is ambiguous")
    p.add_argument("--power-axis", default=None,
                   help="index name of the swept input power (default: spec power_axis or 'pwr')")
    p.add_argument("--up", help="voltage probe column for the top rail (default: V_UP.net or V_OUT.net)")
    p.add_argument("--dn", help="voltage probe column for the bottom rail (default: 0 for single-ended)")
    p.add_argument("--timeout", type=float, default=600, help="hpeesofsim timeout in seconds")
    p.add_argument("--csv")
    p.add_argument("--png")
    p.add_argument("--caption", help="PNG 图下方小字：口径与来源（默认不写）")
    p.add_argument("--cn-note", help="给 --csv 配一份中文列说明文件，内容写数据来源")
    p.set_defaults(fn=cmd_sim)

    p = sub.add_parser("report", help="post-process an existing dataset")
    p.add_argument("--ds", required=True)
    p.add_argument("--rl", type=float, required=True)
    p.add_argument("--varblock", help="dataset varblock when automatic selection is ambiguous")
    p.add_argument("--power-axis", default="pwr", help="index name of the swept input power")
    p.add_argument("--up", help="voltage probe column for the top rail (default: V_UP.net or V_OUT.net)")
    p.add_argument("--dn", help="voltage probe column for the bottom rail (default: 0 for single-ended)")
    p.add_argument("--csv")
    p.add_argument("--png")
    p.add_argument("--caption", help="PNG 图下方小字：口径与来源（默认不写）")
    p.add_argument("--cn-note", help="给 --csv 配一份中文列说明文件，内容写数据来源")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("sweep", help="in-memory param sweep (no design writes)")
    p.add_argument("spec")
    p.add_argument("--part", required=True)
    p.add_argument("--param", required=True)
    p.add_argument("--values", required=True, help="comma separated, e.g. 12,16,20")
    p.add_argument("--rl", type=float, required=True)
    p.add_argument("--pwr", type=float, help="evaluate eta at this exact input power")
    p.add_argument("--outdir", help="root dir for per-combo sim outputs")
    p.add_argument("--timeout", type=float, default=600, help="per-combo timeout in seconds")
    p.add_argument("--up", help="voltage probe column for the top rail (default: V_UP.net or V_OUT.net)")
    p.add_argument("--dn", help="voltage probe column for the bottom rail (default: 0 for single-ended)")
    p.set_defaults(fn=cmd_sweep)

    p = sub.add_parser("load-sweep", help="sweep a load and use each value as RL in PCE")
    p.add_argument("spec")
    p.add_argument("--part", required=True, help="load part name, e.g. R1")
    p.add_argument("--param", default="R", help="load parameter name (default: R)")
    p.add_argument("--values", required=True, help="comma separated positive load values")
    p.add_argument("--pwr", type=float, required=True, help="evaluate eta at this exact input power")
    p.add_argument("--outdir", help="root dir for per-load sim outputs")
    p.add_argument("--timeout", type=float, default=600, help="per-load timeout in seconds")
    p.add_argument("--up", help="voltage probe column for the top rail (default: V_UP.net or V_OUT.net)")
    p.add_argument("--dn", help="voltage probe column for the bottom rail (default: 0 for single-ended)")
    p.add_argument("--csv", help="write load sweep CSV")
    p.set_defaults(fn=cmd_load_sweep)

    p = sub.add_parser("layout", help="generate v1 geometry from a simplified layout plan")
    p.add_argument("plan", help="simplified .plan.txt file")
    p.add_argument("output", help="generated v1 .txt file")
    p.add_argument("--pin-table", help="override templates/device_pin_table.json")
    p.add_argument("--scale", type=float, default=None,
                   help="spacing multiplier (default 2.5; 1.0 = 旧版紧凑间距)")
    p.set_defaults(fn=cmd_layout)

    p = sub.add_parser("model", help="缺失器件模型：登记候选 / 导入原文 / 实测校验 / 封装调用")
    msub = p.add_subparsers(dest="action", required=True)
    q = msub.add_parser("lookup", help="只生成候选来源清单，不采用参数")
    q.add_argument("part")
    q.add_argument("--vendors", default="infineon,nxperia,skyworksinc,analog,ti")
    q.add_argument("--fetch", action="store_true",
                   help="实际访问候选 URL，只回报状态/散列/是否含模型卡行")
    q.add_argument("--out", help="候选清单 JSON 输出路径")
    q = msub.add_parser("import", help="解析来源原文里的模型卡，缺参数即失败")
    q.add_argument("part")
    q.add_argument("--from", dest="frm", required=True, help="本地文件或 http(s) 来源")
    q.add_argument("--match", help="来源里有多条模型卡时用于选定唯一一条")
    q.add_argument("--note", help="人工说明，写进 provenance")
    q.add_argument("--out", help="模型卡输出路径（默认 models/<part>.json）")
    q = msub.add_parser("check", help="实测模型 I-V/C-V 并与人工表值算残差")
    q.add_argument("card", help="模型卡 JSON")
    q.add_argument("--design", default="lib:cell:schematic",
                   help="探针网表的 Top Design（建议指向项目里的临时单元）")
    q.add_argument("--outdir", default="model_check", help="探针仿真输出目录")
    q.add_argument("--freq", type=float, default=889e6, help="C-V 探针频率 Hz")
    q.add_argument("--reference", help="人工表值 JSON：{iv:[{v,i_ua}],cv:[{v,c_pf}]}")
    q = msub.add_parser("emit", help="输出 Diode + Diode_Model 器件增量")
    q.add_argument("card", help="模型卡 JSON")
    q.add_argument("--format", choices=("plan", "v1"), default="plan")
    q.add_argument("--into", help="追加写入的 plan/v1 文件；不写则打印")
    q.add_argument("--allow-unchecked", action="store_true",
                   help="允许输出还没跑过 check 的卡片（默认拒绝）")
    q.set_defaults(fn=cmd_model)
    p.set_defaults(fn=cmd_model)

    p = sub.add_parser("convert", help="convert between JSON and fixed Chinese text spec v1")
    p.add_argument("input", help="input .json or text spec")
    p.add_argument("output", help="output .json or text spec")
    p.set_defaults(fn=cmd_convert)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (ValueError, RuntimeError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
