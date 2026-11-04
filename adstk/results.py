"""Dataset post-processing via keysight.edatoolbox."""
import csv
import math
import os


def _dataframe(ds_path, varblock=None):
    from keysight.edatoolbox.dataset import Dataset
    ds = Dataset(ds_path)
    blocks = list(ds.varblocks)
    if not blocks:
        raise ValueError(f"dataset has no varblocks: {ds_path}")
    if varblock is None:
        hb = [b for b in blocks if str(b).upper() == "HB" or str(b).upper().endswith(".HB")]
        if len(blocks) == 1:
            varblock = blocks[0]
        elif len(hb) == 1:
            varblock = hb[0]
        else:
            raise ValueError(f"multiple varblocks {blocks}; specify varblock explicitly")
    if varblock not in blocks:
        raise ValueError(f"varblock '{varblock}' not in dataset; available: {blocks}")
    return ds.to_dataframe(varblock)


def eta_curve(ds_path, rl, up=None, dn=None, varblock=None, power_axis="pwr"):
    """-> list of (pwr_dBm, vdc, eta_pct); None when no output probe is present."""
    rl = float(rl)
    if not math.isfinite(rl) or rl <= 0:
        raise ValueError("load resistance rl must be finite and positive")
    df = _dataframe(ds_path, varblock)
    cols = set(df.columns)
    if up is None:
        if "V_UP.net" in cols:
            up = "V_UP.net"
        elif "V_OUT.net" in cols:
            up = "V_OUT.net"
        else:
            return None
    if dn is None and up == "V_UP.net":
        if "V_DN.net" not in cols:
            raise ValueError("dual-rail probe V_UP.net requires V_DN.net")
        dn = "V_DN.net"
    if up not in cols:
        raise ValueError(f"probe column '{up}' not in dataset")
    if dn is not None and dn not in cols:
        raise ValueError(f"probe column '{dn}' not in dataset")

    names = [str(n).lower() if n is not None else "" for n in df.index.names]
    if "freq" not in names:
        raise ValueError(f"dataset index has no freq axis: {df.index.names}")
    axis = power_axis.lower()
    if axis not in names:
        raise ValueError(f"dataset index has no requested power axis '{power_axis}': {df.index.names}")
    power_levels = [i for i, name in enumerate(names) if name != "freq"]
    if len(power_levels) != 1 or names[power_levels[0]] != axis:
        raise ValueError(f"dataset needs exactly one swept axis named '{power_axis}', got {df.index.names}")
    power_level = power_levels[0]
    freq_name = df.index.names[names.index("freq")]

    rows = []
    for p in sorted(df.index.get_level_values(power_level).unique()):
        p_value = float(p)
        if not math.isfinite(p_value):
            raise ValueError(f"non-finite power value: {p}")
        sub = df.xs(p, level=power_level)
        freqs = [float(f) for f in sub.index.get_level_values(freq_name)]
        dc_positions = [i for i, f in enumerate(freqs) if f == 0.0]
        if len(dc_positions) != 1:
            raise ValueError(f"power {p} has {len(dc_positions)} DC rows; expected exactly one")
        row = sub.iloc[dc_positions[0]]
        vup = complex(row[up]).real
        vdn = complex(row[dn]).real if dn else 0.0
        vdc = vup - vdn
        if not math.isfinite(vdc):
            raise ValueError(f"power {p} has non-finite DC voltage")
        pin_w = 10 ** (p_value / 10.0) / 1000.0
        rows.append((p_value, vdc, 100.0 * (vdc * vdc / rl) / pin_w))
    return rows


def export_csv(rows, path, header=("pwr_dBm", "vdc", "eta_pct")):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow([f"{x:.6g}" for x in r])
    return path


# 输出规范见 docs/OUTPUT.md：图默认中文，CSV 列名保留英文（程序要读），
# 中文含义写进随 CSV 的说明文件。
CN_FONTS = ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "WenQuanYi Micro Hei",
            "DejaVu Sans")

# eta_curve 导出的三列固定含义，供 write_cn_note 使用
ETA_CSV_COLUMNS = (
    ("pwr_dBm", "输入功率", "dBm"),
    ("vdc", "整流输出直流电压", "V；单端口径取 V_OUT−0，双轨取 V_UP−V_DN"),
    ("eta_pct", "整流效率", "%；= 100×(Vdc²/RL)/Pin_W，Pin_W=10^(dBm/10)/1000"),
)


def cn_pyplot():
    """配置中文字体并返回 pyplot；找不到中文字体时只退化为缺省字体，不报错。"""
    import matplotlib
    matplotlib.use("Agg")
    matplotlib.rcParams["font.sans-serif"] = list(CN_FONTS)
    matplotlib.rcParams["axes.unicode_minus"] = False
    import matplotlib.pyplot as plt
    return plt


def plot(rows, path, title="整流效率随输入功率的变化",
         xlabel="输入功率 (dBm)", ylabel="整流效率 (%)", caption=None):
    """出图。默认中文坐标与题注；caption 写口径与来源，放在图下方小字。"""
    plt = cn_pyplot()
    p = [r[0] for r in rows]
    e = [r[2] for r in rows]
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.plot(p, e, marker="o", lw=1)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    ax.grid(alpha=0.3)
    if caption:
        import textwrap
        wrapped = "\n".join(textwrap.wrap(caption, width=62)) or caption
        n_lines = wrapped.count("\n") + 1
        fig.text(0.5, 0.012, wrapped, ha="center", va="bottom", fontsize=8)
        fig.tight_layout(rect=(0, 0.02 + 0.022 * n_lines, 1, 1))
    else:
        fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return path


def write_cn_note(csv_path, columns, provenance="", note=""):
    """给 CSV 配一份中文说明：列名含义、数据来源、口径声明。

    columns: [(英文列名, 中文含义, 单位或说明), ...]
    返回说明文件路径（<csv>.说明.md）。列名保持英文不变，程序仍按英文读。
    """
    target = os.path.abspath(csv_path)
    out = target + ".说明.md"
    lines = [f"# {os.path.basename(target)} 列说明", ""]
    lines.append("| 列名（程序读取用） | 含义 | 单位/说明 |")
    lines.append("|---|---|---|")
    for col, meaning, unit in columns:
        lines.append(f"| `{col}` | {meaning} | {unit} |")
    lines.append("")
    if provenance:
        lines.append(f"**数据来源**：{provenance}")
        lines.append("")
    lines.append(note or "表中数值为本次仿真/实测直接产出，未做平滑或外推。")
    lines.append("")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return out


def summarize(rows):
    if not rows:
        return None
    best = max(rows, key=lambda r: r[2])
    return {"points": len(rows),
            "peak_eta_pct": round(best[2], 4),
            "at_pwr_dBm": best[0],
            "vdc_at_peak": round(abs(best[1]), 4)}
