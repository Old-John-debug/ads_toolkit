# ads_toolkit —— ADS 原理图建模与无界面仿真工具包

用 ADS 自带 Python 读回原理图、从 JSON/固定文本 spec 或简化布局计划重建、检查连接、生成网表、调用 `hpeesofsim`，再计算 PCE。

工具包只包含**跨论文复用的能力**；论文参数、实验数据、器件厂商数据和复现结论应留在各自项目目录。

- 完整操作手册：[docs/USAGE.md](docs/USAGE.md)
- 简化布局计划：[docs/LAYOUT_PLAN.md](docs/LAYOUT_PLAN.md)
- AI 使用提示词：[docs/AI_PROMPT.md](docs/AI_PROMPT.md)
- 通用 demo：[examples/specs/demo_layout.plan.txt](examples/specs/demo_layout.plan.txt)

**目前只在 ADS 2025 Update 2 + Windows 实测，其他版本和电脑尚未验证。**

## 文件分类

```text
ads_toolkit/
  README.md                 入口与速查
  docs/USAGE.md             完整使用手册
  docs/LAYOUT_PLAN.md       简化布局计划说明
  docs/OUTPUT.md            输出规范：中文题注、三列对照、来源标注、不贴原始日志
  docs/AI_PROMPT.md         给其他 AI 的任务提示词
  adstk/                    内核：建模/审计/网表/仿真/PCE/文本 spec/布局/器件模型卡
  tools/                    从已有设计生成 spec
  templates/                骨架、通用引脚表、最小设计配置、报告骨架
  examples/specs/           合成 demo：plan 与生成后的 v1
  tests/                    单元测试与回归反例
  de_sim.cfg                ADS 环境配置
  hpeesofsim.cfg            ADS 仿真环境配置
```

论文专属的示例、证据、引脚表、器件模型卡和结果不放进本仓库。需要时在项目目录用 `--pin-table` 提供项目专属器件数据，用 `adstk model ...` 把型号参数落到项目 `models/`。

## 五分钟上手

```bat
"<ADS>\tools\python\python.exe" -B -m unittest discover -s tests -v
"<ADS>\tools\python\python.exe" -B -m adstk --help
```

demo 需要把工作区/库/单元改成自己的环境后才可真正 build。

## 两条输入路线

### 已有 ADS 原理图

复制 `templates/design_only.json`，填写 `design` 三件套：

```bat
"<ADS>\tools\python\python.exe" -B -m adstk readback my_design.json --netlist-out my.log
```

`readback` 只读，不保存设计。

### 从 spec 建图

```bat
:: 只检查，不保存
"<ADS>\tools\python\python.exe" -B -m adstk build my_spec.txt --reference expected.log --netlist-out built.log

:: 检查通过后保存（自动查锁、备份）
"<ADS>\tools\python\python.exe" -B -m adstk build my_spec.txt --apply --reference expected.log

:: 仿真 / 扫参
"<ADS>\tools\python\python.exe" -B -m adstk sim my_spec.txt --rl 550 --csv eta.csv
"<ADS>\tools\python\python.exe" -B -m adstk sweep my_spec.txt --part L2 --param L --values "22 nH,30 nH,36 nH" --rl 2000
"<ADS>\tools\python\python.exe" -B -m adstk load-sweep my_spec.txt --part R1 --param R --values "30,35,40,45,50,55,60,65,70" --pwr 21
```

未通过 dry 前不要加 `--apply`。负载扫描使用 `load-sweep`，不要用固定 `--rl` 的 `sweep` 扫负载。

## 简化布局计划

只写器件、网络和布局角色，不写坐标/连线：

```bat
"<ADS>\tools\python\python.exe" -B -m adstk layout my_layout.plan.txt my_spec.txt
```

生成的是完整 v1 文本，再按正常流程 build dry。适合“源 → 串联主链 → 输出节点”加对地支路、探针和控制器的拓扑。

- 多脚器件会自动把同一网络的额外引脚绕到符号外侧并接。
- 移动器件不会带动已有连线；**不要靠 GUI 拖动来改布局**，改 plan/spec 后重新生成。
- 论文/项目专用器件用 `--pin-table` 提供项目引脚表。
- 间距按 `--scale` 放大，默认 **2.5**（`--scale 1.0` 回到旧版紧凑间距）。只放大间距，
  不放大符号引脚偏移；控制器本体较宽，旧间距容易报 `body overlap`。

## 缺失器件模型

ADS 里没有可用模型时，用 `model` 子命令把"查资料 → 建模型 → 封装调用"分成四步，
每步都可单独复核：

```bat
:: 1) 只登记候选来源，不采用任何参数
"<ADS>\tools\python\python.exe" -B -m adstk model lookup BAT15 --out models/BAT15.candidates.json

:: 2) 解析来源原文里的模型卡；必需参数缺失直接失败，不猜、不补默认值
"<ADS>\tools\python\python.exe" -B -m adstk model import BAT15 --from <文件或URL> --match BAT15 --out models/BAT15.json

:: 3) 实测模型自身 I-V / C-V，与人工表值算残差
"<ADS>\tools\python\python.exe" -B -m adstk model check models/BAT15.json --design <lib:cell:schematic> --reference models/BAT15.reference.json

:: 4) 输出 Diode + Diode_Model 器件增量，接回正常 build 流程
"<ADS>\tools\python\python.exe" -B -m adstk model emit models/BAT15.json --format plan
```

`emit` 默认拒绝还没 `check` 过的卡片；确认口径后才用 `--allow-unchecked`。

## 输出规范

所有图、表、报告、聊天汇报按 [docs/OUTPUT.md](docs/OUTPUT.md) 来：正文中文、技术标识英文；
图默认中文坐标与题注，题注写口径与来源，只画真实跑出的点；CSV 列名英文并配
`<csv>.说明.md`（`results.write_cn_note` 或 `--cn-note`）；报告用
[templates/report_skeleton.md](templates/report_skeleton.md)，对照表固定三列
"论文值 | 本次值 | 差多少、为什么"；没跑的实验写"未验证"。

## 保存门禁

`--apply` 只有在以下检查全部通过时才保存：

1. 引脚探测事务回滚，无临时实例残留。
2. 参数和 VAR/TAHB 设置成功。
3. 几何检查通过：漏/重引脚、单脚网络、短路、悬空、交叉、共线、零长度/非正交线、器件重叠、线穿本体、同网连通。
4. spec 引脚关联集与 ADS 实际生成网表一致（`master_pin.term_number - 1`）。
5. 如果提供 `--reference`，网表和控制器比较也通过。

## 固定文本与 AI

文本固定为 `版本 = 1` 和六段：`[工程] [变量] [器件] [网络] [连线] [选项]`；另可选 `[库路径]` 用于厂商/项目库。

厂商器件项目要同时配置：`[库路径] 库名 = 路径`，以及 `[选项] 器件类型 = 网表器件类型`。只给 pin table 只影响布局，不会让 build 打开模型库，也不会让保守网表比较识别该器件。

给 AI 时必须同时提供：

- 空白骨架：`templates/circuit_skeleton.txt`
- 通用引脚表：`templates/device_pin_table.json`
- 合成示例：`examples/specs/demo_circuit.txt`
- 布局计划骨架：`templates/layout_plan_skeleton.txt`

推荐两轮：先写工程/器件/网络，再补布局；每次用 `build` dry 的带行号错误迭代。JSON 与文本可互转：

```bat
"<ADS>\tools\python\python.exe" -B -m adstk convert input.json output.txt
"<ADS>\tools\python\python.exe" -B -m adstk convert input.txt output.json
```

## PCE 口径

```text
Vdc = V_UP - V_DN      双轨
Vdc = V_OUT - 0        单端
PCE = 100 × (Vdc² / RL) / Pin_W
Pin_W = 10^(pwr_dBm/10) / 1000
```

`V_UP/V_DN` 必须成对；功率轴默认名 `pwr`（spec `power_axis` 或 `--power-axis` 均可指定）；DC 必须满足 `freq == 0`。`--rl` 是负载电阻，不是匹配阻抗。探针实例名不是 `V_UP`/`V_OUT`/`V_DN` 时，用 `--up`/`--dn` 指定数据列。

**注意：`sweep` 的 `--rl` 对所有扫点固定。扫负载电阻请用 `load-sweep`**，它会让每个负载点用自身阻值计算 PCE；`sweep` 只用于匹配网络等非负载参数。

## 安全边界

- 写设计前关闭 ADS GUI；工具查 `.cdslck` 并自动备份 `sch.oa`。
- dry 不保存设计，但 ADS 仍可能更新工作区元数据；要求物理零写入时用副本。
- `sim`/`sweep` 会写输出目录，并清理本次顶层单元的旧 `.ds`。
- 无 reference 时，“无 problems”只代表结构和连接符合 spec。
- **ADS 工具链不接受中文路径**：工作区、仿真输出目录、数据集目录必须全英文，
  否则 `hpeesofsim` 报"系统找不到指定的路径"。人读的成品目录可以用中文，`work/` 这类
  参与仿真的树不行（实测于 ADS 2025 Update 2）。

## 验证状态

- **97 项**单元测试通过（tests/test_adstk.py、tests/test_textspec.py、tests/test_models.py）。
- 通用布局、六脚器件外侧并接、审计、网表比较、PCE 和失败门禁均有回归测试；另含针对独立评审发现的回归：接地岛网表兜底、AUTO_PLAN 精确碰撞、load-sweep 逐点 RL、多余器件引脚拒绝、CLI 错误路径。
- 文本和 plan 支持可选 `[库路径]`，厂商库无需退回 JSON。
- 模型卡器件（`"DM1":D1` 写法）的连接核对、`model` 子命令的卡片解析/单位保留/探针网表、
  布局 `--scale` 只放大间距不放大引脚偏移，均有回归测试。
- 2026-11-04 在 `G:\ADS_Projects\WideRange_Harvester_2024` 真机验证：含 `Diode` + `Diode_Model`
  的设计 dry 连接核对通过、`--apply` 保存成功、`readback` 回读无悬空引脚；
  `model check` 用 `hpeesofsim` 实测 I-V/C-V 并与参考表算出残差。
- 真实 ADS 写入/仿真需在具体项目工作区中验证；本仓库不附带项目数据和论文结果。

已知限制：仅 0/90/180/270 旋转；不支持镜像和任意拓扑自动布线；未知且**不带引号**的器件类型在网表比较中仍保守处理；PCE 自动探针名默认 `V_UP`/`V_OUT`/`V_DN`（其他名称用 `--up`/`--dn`）；`model` 子命令目前只支持二极管类模型卡（`kind="diode"`），BJT/FET 需要再扩映射表，也没有"从数据手册表值反推参数"的能力；多脚器件没有"故意悬空引脚"的表达方式，未用引脚接任何网络都会引入有源支路，这类器件请走手写网表或改用两脚等效模型；其他 ADS 版本和电脑未验证。
