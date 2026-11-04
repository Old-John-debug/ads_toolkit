"""缺失器件模型的获取、校验与封装调用。

固定边界（工具包核心只留通用能力，型号/参数/证据属于项目目录）：

  * lookup  只登记候选来源清单，不采用任何参数，也不写模型卡；
  * import  只解析来源原文里的模型卡（SPICE .model 或 ADS model 行），
            必需参数缺失直接报错，绝不猜、不用默认值补齐；
  * check   用 hpeesofsim 实测模型自身的直流 I-V 与小信号 C-V，
            与人工提供的数据手册表值算残差；
  * emit    才把器件写进 plan/v1 spec；默认要求卡片已经 check 过。

卡片 JSON 必须带出处：来源类型、URL 或文件、抓取时间、原文 sha256、
命中的那一行原文。没有出处的卡片 import 会拒绝写出。
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.request

MODEL_CARD_KIND = "diode"

# SPICE 二极管模型参数名 -> ADS Diode_Model 参数名
SPICE_TO_ADS = {
    "IS": "Is", "N": "N", "RS": "Rs", "CJO": "Cjo", "VJ": "Vj", "M": "M",
    "FC": "Fc", "TT": "Tt", "EG": "Eg", "XTI": "Xti", "BV": "Bv", "IBV": "Ibv",
    "ISR": "Isr", "NR": "Nr", "KF": "Kf", "AF": "Af", "IKF": "Ikf",
    "CJSW": "Cjsw", "MJ": "Mj", "TNOM": "Tnom",
}
REQUIRED = ("Is", "N", "Rs", "Cjo", "Vj", "M")
RECOMMENDED = ("Fc", "Bv", "Ibv", "Eg", "Tt")

# 候选来源模板：只是"该去哪一类地方查"的通用规律，不含任何具体型号数据。
# url_pattern 里的 {vendor}/{part} 拼出来的是**猜测地址**，多半会 404；
# 真正定位页面要靠 query 里的检索式（人工或 AI 用搜索引擎/厂商站内搜索）。
# --fetch 只回报"这个猜测地址是否活着、文本里有没有模型卡行"，不采用任何参数。
SOURCE_TEMPLATES = (
    {"source": "vendor-product-page", "kind": "html",
     "url_pattern": "https://www.{vendor}.com/product/{part}",
     "provides": "绝对最大值、VF/IR/Ct 表值、模型下载入口",
     "query": "{part} site:{vendor}.com"},
    {"source": "vendor-spice", "kind": "text",
     "url_pattern": "https://www.{vendor}.com/ds/{part}.lib",
     "provides": "SPICE .model 原文",
     "query": '{part} SPICE model ".model" filetype:lib'},
    {"source": "vendor-datasheet", "kind": "pdf",
     "url_pattern": "https://www.{vendor}.com/datasheet/{part}.pdf",
     "provides": "参数表与曲线，表值需人工抄录",
     "query": "{part} datasheet pdf forward voltage capacitance"},
    {"source": "eda-vendor-kit", "kind": "ads-lib",
     "url_pattern": "",
     "provides": "ADS 厂商单元（注意多脚器件的内部拓扑，必须先做引脚判定）",
     "query": "{part} ADS design kit model"},
)

MODEL_LINE_RE = re.compile(
    r"""^\s*\*?\s*\.?model\s+(?P<name>[A-Za-z0-9_]+)\s+(?P<type>D|Diode|DIOSEM|DIODEM)\b
        (?P<rest>.*)$""", re.IGNORECASE | re.VERBOSE)
UNIT_RE = re.compile(r"^[a-zA-Zµ]+$")


def _param_pairs(body):
    """按 token 解析 key=value，把被空格分开的单位接回数值。

    `CJO=0.35 pF` 如果只按 `key=value` 取，会把 pF 丢掉变成 0.35 法拉，
    错到仿真里也不报错，所以必须按 token 走：值后面紧跟纯字母 token、
    且再下一个又是 key=value（或到此结束）时，把单位并进去。
    """
    text = body.replace("(", " ").replace(")", " ").replace(",", " ")
    toks = text.split()
    pairs = []
    i = 0
    while i < len(toks):
        tok = toks[i]
        if "=" not in tok:
            i += 1
            continue
        key, value = tok.split("=", 1)
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        after = toks[i + 2] if i + 2 < len(toks) else ""
        if nxt and UNIT_RE.match(nxt) and ("=" not in nxt) and (not after or "=" in after):
            value = value + nxt
            i += 2
        else:
            i += 1
        pairs.append((key, value))
    return pairs


def candidate_urls(part, vendors=("infineon", "nxperia", "skyworksinc", "analog", "ti")):
    """生成候选来源清单（不联网、不采用）。url 为猜测地址，query 才是可用检索式。"""
    out = []
    for vendor in vendors:
        for tpl in SOURCE_TEMPLATES:
            pattern = tpl.get("url_pattern") or ""
            out.append({
                "part": part,
                "source": tpl["source"],
                "kind": tpl["kind"],
                "url": pattern.format(vendor=vendor, part=part) if pattern else "",
                "query": tpl["query"].format(vendor=vendor, part=part),
                "provides": tpl["provides"],
                "url_is_guess": bool(pattern),
                "decision": "pending_human",
            })
    return out


def fetch(url, timeout=20, max_bytes=400_000):
    """只读抓取公开 http(s) 页面；不带凭证、不重试、不执行任何远端代码。"""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError("只允许 http(s) 来源")
    req = urllib.request.Request(url, headers={"User-Agent": "ads_toolkit-model-lookup/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            body = resp.read(max_bytes)
            return {"url": url, "status": getattr(resp, "status", 200),
                    "content_type": resp.headers.get("Content-Type", ""),
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "bytes": len(body), "text": body.decode("utf-8", "replace")}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"url": url, "status": None, "error": str(exc), "text": ""}


def find_model_lines(text):
    """从原文里挑出模型卡行（可能是 SPICE 或 ADS 两种写法）。"""
    hits = []
    for line in text.splitlines():
        m = MODEL_LINE_RE.match(line.strip())
        if m:
            hits.append(line.strip())
    return hits


def parse_model_line(line, part=None):
    """-> (params, unmapped, model_name)。数值一律保留原文写法，不做单位换算。"""
    m = MODEL_LINE_RE.match(line.strip())
    if not m:
        raise ValueError("不是模型卡行")
    rest = m.group("rest") or ""
    body = rest[rest.find("(") + 1:] if "(" in rest else rest
    params, unmapped = {}, []
    for key, value in _param_pairs(body):
        value = value.strip('"').strip("'")
        ads = SPICE_TO_ADS.get(key.upper())
        if ads is None:
            unmapped.append(f"{key}={value}")
            continue
        if ads in params:
            raise ValueError(f"参数 {ads} 重复出现，来源文本有歧义")
        params[ads] = value
    missing = [k for k in REQUIRED if k not in params]
    if missing:
        raise ValueError(f"必需参数缺失: {', '.join(missing)}；"
                         "import 不猜参数，请换来源或人工补齐后再跑")
    return params, unmapped, m.group("name")


def make_card(part, params, unmapped, provenance, model_name=None):
    """组装模型卡；没有出处直接拒绝。"""
    if not provenance or not provenance.get("sha256"):
        raise ValueError("缺少出处（sha256 与来源），拒绝写出模型卡")
    missing_opt = [k for k in RECOMMENDED if k not in params]
    return {
        "version": 1,
        "kind": MODEL_CARD_KIND,
        "part": part,
        "model_name": model_name or f"DM_{re.sub(r'[^A-Za-z0-9_]', '_', part)}",
        "params": dict(params),
        "unmapped_source_params": list(unmapped or []),
        "optional_params_missing": missing_opt,
        "provenance": dict(provenance),
        "status": "imported",
        "check": None,
    }


def save_card(card, path):
    target = os.path.abspath(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(card, fh, ensure_ascii=False, indent=2, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, target)
    return target


def load_card(path):
    with open(path, encoding="utf-8") as fh:
        card = json.load(fh)
    if card.get("kind") != MODEL_CARD_KIND:
        raise ValueError(f"不支持的模型卡类型: {card.get('kind')}")
    missing = [k for k in REQUIRED if k not in card.get("params", {})]
    if missing:
        raise ValueError(f"模型卡缺必需参数: {', '.join(missing)}")
    return card


def model_tail(card):
    """ADS `model <name> Diode ...` 的参数串。"""
    return " ".join(f"{k}={v}" for k, v in card["params"].items())


# ---------------------------------------------------------------- 探针网表

_OPTIONS = ('Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no '
            'TopDesignName="lib:cell:schematic" DcopOutputNodeVoltages=yes '
            'DcopOutputPinCurrents=yes DcopOutputAllSweepPoints=no DcopOutputDcopType=0')
_OUTPUT = """OutputPlan:{name}_Output \\
      Type="Output" \\
      UseNodeNestLevel=yes \\
      NodeNestLevel=2 \\
      UseEquationNestLevel=yes \\
      EquationNestLevel=2 \\
      UseSavedEquationNestLevel=yes \\
      SavedEquationNestLevel=2 \\
      UseDeviceCurrentNestLevel=yes \\
      DeviceCurrentNestLevel=2 \\
      DeviceCurrentDeviceType="All" \\
      DeviceCurrentSymSyntax=yes \\
      UseCurrentNestLevel=yes \\
      CurrentNestLevel=999 \\
      UseDeviceVoltageNestLevel=no \\
      DeviceVoltageNestLevel=0 \\
      DeviceVoltageDeviceType="All"
"""


def dc_probe_netlist(card, start=-1.0, stop=0.7, step=0.01):
    """单只二极管的直流 I-V 探针网表。"""
    return "\n".join([
        '; Top Design: "lib:cell:schematic"',
        "",
        _OPTIONS,
        f'"{card["model_name"]}":D1  a 0 Mode=1 Noise=yes ',
        f"model {card['model_name']} Diode {model_tail(card)} ",
        "V_Source:Vdc a 0 Type=\"V_DC\" Vdc=vsw SaveCurrent=1",
        f"DC:DC1 StatusLevel=2 DevOpPtLevel=0 UseFiniteDiff=no PrintOpPoint=yes "
        f"Restart=1 \\\nSweepVar=\"vsw\" SweepPlan=\"DC1_stim\" "
        f"OutputPlan=\"DC1_Output\"",
        "",
        f"SweepPlan: DC1_stim Start={start} Stop={stop} Step={step}",
        "",
        _OUTPUT.format(name="DC1"),
        "",
        "vsw=0",
    ]) + "\n"


def cv_probe_netlist(card, freq_hz=889e6, biases=None, rbias=1000.0):
    """多偏置点小信号电容探针网表（一次 AC 分析全部偏置）。

    拓扑：V_DC(bias) --R_bias-- 节点 a --二极管-- 地，并在 a 注入 1 A 交流。
    R_bias 是纯电阻，只改实部不改虚部，所以 C = Im(1/V(a))/omega 与它无关。
    """
    biases = list(biases if biases is not None else
                  [-1.0, -0.8, -0.6, -0.4, -0.2, -0.1, 0.0])
    lines = ['; Top Design: "lib:cell:schematic"', "", _OPTIONS,
             f"model {card['model_name']} Diode {model_tail(card)} "]
    for i, v in enumerate(biases):
        tag = f"B{i:02d}"
        lines.append(f'"{card["model_name"]}":D_{tag} n_{tag}_a 0 Mode=1 Noise=yes ')
        lines.append(f"R:Rb_{tag} n_{tag}_b n_{tag}_a R={rbias} Ohm Noise=no")
        lines.append(f'V_Source:V_{tag} n_{tag}_b 0 Type="V_DC" Vdc={v} SaveCurrent=1')
        lines.append(f'I_Source:I_{tag} n_{tag}_a 0 Type="I_AC" Idc=0 mA Iac=1 '
                     f"Freq=freq I_Noise=0 pA")
    lines += [
        "AC:AC1 CalcNoise=no SortNoise=0 IncludePortNoise=yes BandwidthForNoise=1 Hz "
        "FreqConversion=no UseFiniteDiff=no StatusLevel=2 OutputBudgetIV=no "
        "DevOpPtLevel=0 \\",
        'SweepVar="freq" SweepPlan="AC1_stim" OutputPlan="AC1_Output"',
        "",
        f"SweepPlan: AC1_stim Start={freq_hz} Hz Stop={freq_hz} Hz Step=1 Hz",
        "",
        _OUTPUT.format(name="AC1"),
    ]
    return "\n".join(lines) + "\n", biases


def capacitance_from_voltage(v_complex, freq_hz):
    """AC 探针读到的节点电压（1 A 激励）-> 电容 F。符号由电流源参考方向决定。"""
    import math
    y = 1.0 / complex(v_complex)
    return abs(y.imag) / (2.0 * math.pi * freq_hz)


def _column(cols, *cands):
    for c in cands:
        if c in cols:
            return c
    return None


def run_check(card, outdir, ads, freq_hz=889e6, top="lib:cell:schematic",
              reference=None, timeout=300):
    """实测模型自身的 I-V 与 C-V，并与人工表值算残差。

    reference 形如 {"iv": [{"v": 0.1, "i_ua": 3.2}], "cv": [{"v": -0.5, "c_pf": 0.31}]}，
    由人从数据手册抄录；没有 reference 时只返回实测曲线，不做任何"通过"判定。
    """
    from . import sim

    def _run(text, tag):
        root = os.path.join(os.path.abspath(outdir), tag)
        os.makedirs(root, exist_ok=True)
        nl = text.replace('"lib:cell:schematic"', f'"{top}"')
        ok, ds, tail = sim.run_netlist(nl, root, ads, timeout=timeout)
        if not ok or not ds:
            raise ValueError(f"{tag} 探针失败: {tail or '仿真没有产生数据集'}")
        return ds

    from keysight.edatoolbox.dataset import Dataset

    out = {"iv": [], "cv": [], "residual": {}, "freq_hz": freq_hz}

    ds = _run(dc_probe_netlist(card), "iv")
    d1 = Dataset(ds)
    df = d1.to_dataframe(varblock=list(d1.varblocks)[0])
    cols = list(df.columns)
    icol = _column(cols, "I(Vdc)", "Vdc.i") or next((c for c in cols if c.startswith("I(V")), None)
    if icol is None:
        raise ValueError(f"直流探针数据集里没有源电流列，现有列: {cols[:8]}")
    for v, i in zip(list(df.index), df[icol]):
        out["iv"].append({"v": float(v), "i_ua": round(-float(i) * 1e6, 6)})

    cv_kwargs = {}
    if reference and reference.get("cv"):
        # 参考表里有哪些偏置点就测哪些点，否则残差会因为偏置点不对齐而全部"未匹配"
        cv_kwargs["biases"] = sorted({round(float(p["v"]), 6) for p in reference["cv"]})
    cv_text, biases = cv_probe_netlist(card, freq_hz, **cv_kwargs)
    ds = _run(cv_text, "cv")
    d2 = Dataset(ds)
    df = d2.to_dataframe(varblock=list(d2.varblocks)[0])
    cols = list(df.columns)
    for i, v in enumerate(biases):
        col = _column(cols, f"n_B{i:02d}_a", f"V.n_B{i:02d}_a")
        if col is None:
            continue
        c = capacitance_from_voltage(complex(df[col].iloc[0]), freq_hz)
        out["cv"].append({"v": float(v), "c_pf": round(c * 1e12, 6)})

    if reference:
        out["residual"] = residuals(out, reference)
    return out


def residuals(curves, reference, tol_i_ua=1.0, tol_c_pf=0.05):
    """把实测曲线与人工表值逐点对比，返回最大残差与是否超阈。

    阈值只是"要不要提醒人工复核"，不是物理判据；超阈不代表模型错。
    """
    res = {}
    for kind, key, unit, tol in (("iv", "i_ua", "uA", tol_i_ua),
                                 ("cv", "c_pf", "pF", tol_c_pf)):
        want = reference.get(kind) or []
        measured = {round(p["v"], 6): p[key] for p in curves.get(kind, [])}
        diffs = []
        for point in want:
            got = measured.get(round(point["v"], 6))
            if got is None:
                diffs.append(None)
                continue
            diffs.append(round(abs(got - point[key]), 9))
        valid = [d for d in diffs if d is not None]
        res[kind] = {
            "compared": len(valid),
            "unmatched": sum(1 for d in diffs if d is None),
            "max": max(valid) if valid else None,
            "unit": unit,
            "over_tolerance": bool(valid) and max(valid) > tol,
            "tolerance": tol,
        }
    return res


# ---------------------------------------------------------------- 封装调用

def emit_plan_lines(card, inst="D1", card_inst="DM1"):
    """plan 格式的 [器件] 两行 + [选项] 增量（plan 不写坐标）。"""
    params = "; ".join(f"{k}={v}" for k, v in card["params"].items())
    return [
        f"{inst} | ads_rflib | Diode | Model={card_inst}",
        f"{card_inst} | ads_rflib | Diode_Model | {params}",
        "器件类型 = Diode, Diode_Model",
    ]


def emit_v1_lines(card, origin="(0.0, 0.0)", angle=0, inst="D1", card_inst="DM1"):
    """v1 固定文本的 [器件] 两行（坐标由调用方或 layout 决定）。"""
    params = "; ".join(f"{k}={v}" for k, v in card["params"].items())
    return [
        f"{inst} | ads_rflib | Diode | {origin} | {angle} | Model={card_inst}",
        f"{card_inst} | ads_rflib | Diode_Model | (0.0, -6.0) | 0 | {params}",
        "器件类型 = Diode, Diode_Model",
    ]


def emit(card, fmt="plan", require_checked=True, **kw):
    if require_checked and card.get("status") != "checked":
        raise ValueError(
            f"模型卡状态是 {card.get('status')}，还没跑 model check。"
            "确认口径后加 --allow-unchecked，或先完成校验")
    if fmt == "plan":
        return emit_plan_lines(card, **kw)
    if fmt == "v1":
        return emit_v1_lines(card, **kw)
    raise ValueError(f"未知输出格式: {fmt}")
