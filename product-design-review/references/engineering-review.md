# 工程核对

从原工程、圈图和已确认的改动读取对象、单位和尺寸基准。用同一截面或基准轴做改前改后测量。区分建模绝对公差与这次改动允许的尺寸偏差，后者取项目要求。没有允许偏差时，报告实测值和差值。保存副本后重新读取交付文件再测。可按“部位、原值、改后值、目标、实测偏差、复核状态”给设计同事。

## Windows Rhino 7 读回检查

有可用的 Rhino 7 时，使用随 Skill 提供的 PowerShell 运行器。它会启动一个独立的 Rhino 进程，用 RhinoCommon 读取 3DM 文件并写 JSON 报告。执行者定位程序、版本、对象 ID，并生成任务 JSON。

```powershell
& '<Skill目录>/scripts/Run-RhinoReview.ps1' -RhinoExe '<Rhino.exe绝对路径>' -Job '<任务JSON路径>' -Report '<新的报告.json路径>'
```

- 单文件任务填 `before` 的 3DM 绝对路径。报告列出文档单位、建模绝对公差、顶层零件的 ID、名称、图层、有效性、闭合状态和世界坐标包围盒。几何范围为 Brep、拉伸体、网格和 SubD。图纸空间、块定义和其他类型单独计数，遇到块实例需在 Rhino 中按装配位置核对。
- 对照任务再填 `after` 的绝对路径。两个文件按稳定的对象 ID 对比，标出增减及几何精确比较出现差异的对象。填 `changed_ids` 可标出这次允许变动的 ID，实际替换对象时可列入新旧 ID。保存或转换可能改变几何表达，出现差异的对象需进一步叠合、截面或量测。单位或建模公差变动时，核对保存和导出设置。
- 文件内含开曲面时，按设计意图判断是否应闭合。对要求闭合的部件核对 `valid`、`closed` 和边界。Rhino 中可用 `Check` 和 `ShowEdges` 定位问题。

示例任务中的 GUID、方向和偏差为格式示例。按实际工程填写。用 `checks` 检查同一对象在世界 X/Y/Z 轴的范围，数值用模型单位。 `metric` 省略时量跨度（`span`），也可量包围盒的下端（`min`）、上端（`max`）或中点（`center`）。例如某一侧内收且另一侧要保持原位，可分别检查两个端点。有目标时填 `expected_delta`（目标变动量）或 `expected_after`（改后目标值）。有目标和批准的 `tolerance` 时才判定是否超差。缺公差或只量实测时，结果为 `measured`，附前后数值及变化量。有目标时也附实际偏差。

```json
{
  "before": "C:/example-product/original.3dm",
  "after": "C:/example-product/revision.3dm",
  "changed_ids": ["00000000-0000-4000-8000-000000000001"],
  "checks": [
    {"id": "00000000-0000-4000-8000-000000000001", "axis": "X", "metric": "max", "expected_delta": -0.5, "tolerance": 0.05}
  ]
}
```

报告中的 `complete` 表示读取和测量完成。逐项看尺寸是否在允许偏差内，以及范围外有没有待复核对象。 `not_measured` 附未测量原因，例如单位不一致、找不到零件或几何没有可用包围盒。包围盒用于外廓、位置、箱规和尺度核对。圆角半径、孔中心距和局部壁厚从对应截面或几何量取。导出 STEP 后，用接收端可用的软件重开，再核对单位、选定关键尺寸和实体状态。

## 同截面自动量测

前后对象选好后，可在同一任务加入 `feature_checks`。各项提供名称、对象 ID、截面原点和法向，目标及允许偏差沿用外廓量测的规则。对重建后换了 ID 的对象可填 `after_id`。量测前确认“减 0.5 mm”对应圆角半径、截面边界位置或其他变量。

| kind | 附加输入 | 测量含义 |
|---|---|---|
| `section_radius` | `picks` 内填一个截面上的弧段附近点和 `search_radius` | 在该点附近匹配可识别的圆弧，返回截面弧半径。自由曲线的过渡用轮廓或多条探针核对。 |
| `section_position` | `probe` 内填截面上的两个端点 | 量从探针起点到该零件唯一截面交点的距离。适合有明确方向和基准的外缘内收。 |
| `hole_spacing` | `picks` 内填两个预计孔中心和 `search_radius` | 量该截面两个圆形孔口的中心距。选择穿过两孔圆形截面的平面，并核对报告所标孔位。 |
| `section_clearance` | 两个 `probe` 端点和 `other_id`，需要时填 `other_after_id` | 量在该截面与探针方向上，由第一零件边界到第二零件边界的有符号距离。需做整体间隙或干涉时另跑对应分析。 |

```json
{
  "name": "右侧外缘圆角",
  "kind": "section_radius",
  "id": "00000000-0000-4000-8000-000000000001",
  "plane": {"origin": [0, 0, 5], "normal": [0, 0, 1]},
  "picks": [[38.5, 1, 5]],
  "search_radius": 3,
  "expected_after": 2.5,
  "tolerance": 0.05
}
```

以当前模型单位填数值。弧段匹配和求交以建模绝对公差为默认，也可以设 `fit_tolerance`。默认生成截面曲线采样和量测见证点。选择点偏离截面、探针与多个边界相交、单位不一致或单条参数无效时，该项标为 `not_measured` 并列出原因，同批有效量测照常交付。自动截面针对可读回的 Brep 或 Extrusion。

输出叠图可运行 `python scripts/render_section_overlay.py --report <报告.json> --check <量测名称> --output <新叠图.svg>`。图中数值来自量测，前后截面使用同一模型坐标。注塑件还需按实际树脂、开模方向和适用要求看拔模、局部壁厚与倒扣。

## 曲面接缝和拔模角抽样检查

在同一个 Rhino 7 运行器的任务 JSON 里加 `surface_checks`，可批量检查同一工程里的多个部位。单文件填 `before` 即可，给了两个文件时默认检查 `after`。需在同一报告看改前部位时，给该项填 `"model": "before"`。单条检查用顶层 Brep 或拉伸体的对象 ID。圈图用于指认部位，由执行者在对应的 3DM 版本里定坐标或索引。

| kind | 怎么定位 | 怎么量 |
|---|---|---|
| `seam` 曲面接缝 | 用 `edge_index` 或 `pick` 加 `search_radius` 定位一条已连接两张面的边。两条未连接的开放边用 `other` 提供另一条边的定位，异件再填 `other.id`。 | 取边上等弧长测点，读取两侧曲面的对应边界点、法线与曲率。报告最大的点间距、法线夹角、法曲率差及坐标。独立边按端点方向和整段弧长比例配对，复核是否是同一段设计边界。 |
| `draft` 指定面拔模角 | 用 `face_index` 或 `pick` 加 `search_radius` 定位一个面，再给所属模侧的 `pull_direction` 世界坐标向量。 | 在裁剪范围内取参数网格点和修剪边界采样，按外法向和拉出方向计算有符号拔模角，报告最小值、最大值、位置及低于设定值的采样点数。 |

```json
{
  "before": "C:/example-product/revision.3dm",
  "surface_checks": [
    {
      "name": "外轮廓与凸起过渡",
      "kind": "seam",
      "id": "00000000-0000-4000-8000-000000000001",
      "pick": [38.5, 1, 5],
      "search_radius": 0.5,
      "limits": {"gap": 0.02, "tangent_degrees": 0.2, "curvature_delta": 0.002}
    },
    {
      "name": "凸起侧壁",
      "kind": "draft",
      "id": "00000000-0000-4000-8000-000000000001",
      "face_index": 4,
      "pull_direction": [0, 0, 1],
      "minimum_degrees": 2
    }
  ]
}
```

- 示例坐标和阈值用于展示格式。`gap` 和 `search_radius` 以模型单位计，`tangent_degrees` 和 `minimum_degrees` 用度，`curvature_delta` 以模型长度单位的倒数计。按目标连续性填所需的 `limits` 子项。阈值待确认时先量测并记录 `measured`。
- 面和边索引从 0 开始，针对本次读回的对象。拉伸体转换成分割折角的 Brep 后按转换结果编号，优先用 `pick` 跨过这层差异。选择点在接缝或尖角碰到多个候选时，另选边中段或面内部的点。对开曲面用 Rhino `Dir` 确认法线，给拔模项填 `normal_side` 为 `as_modeled` 或 `reversed`。闭合且朝向明确的实体使用外法向。
- 接缝默认 `samples` 为 41，可用 3 到 201。先结合间距和法线角度看连接，再看曲率差。曲率差取沿边建立的切平面方向上最大法曲率差。拔模默认 `grid` 为 21，每个参数方向可用 3 到 81，并沿修剪曲线加采样。曲率变化快或面很窄时，提高采样密度并在 Rhino 中复核高风险位置。 [Rhino 7 接缝连续性](https://docs.mcneel.com/rhino/7/help/en-us/commands/edgecontinuity.htm) · [McNeel 曲面连续性定义](https://developer.rhino3d.com/guides/general/essential-mathematics/parametric-curves-surfaces/)
- 结果在报告 `surface_checks`。`within_limits` 指有效采样范围符合填入的限值，`outside_limits` 附超限位置和计数。`partial` 指有部分测量但存在缺测，`not_measured` 附原因。取 `locations` 或 `minimum_location` 的世界坐标，在 Rhino 工程副本用标注或截面标出最差测点。面编号结合圈图和坐标复核。

### 工程改版后的复核

- 保存可复用的任务时，用 `expected_sha256` 按 `before` 和 `after` 绑定已确认的 3DM 指纹。运行器启动前核对版本。遇到新版时，先核对部件及其测点，再更新任务指纹。部件可加 `expected_name`，面或边的索引可同时加 `verify_pick` 和 `search_radius` 校验位置。
- 有改前改后工程时，可用 `face_changes: true` 扫描有变更的部件，或用 `face_changes: ["部件GUID"]` 指定部件。凸显几何移动的面及其相邻面。邻接顺序可对应时，按模型公差比较边界和双向采样距离。拓扑变动时标出需要重新定位的部件。结果写在 `comparison.face_changes`，供圈定后续量测范围。
- 在任务加 `include_outlines: true` 可留存选中边界的投影数据。运行 `python scripts/render_review_summary.py --report <报告.json> --output <新的报告.html>` 可生成浏览器报告。页首显示改前改后的模型单位、建模公差及差异。量测是否超差按每项结果阅读。`complete` 表示任务跑完。
- Rhino 运行器超时时记录最后已知步骤，停止该次程序启动的进程。临时尝试目录保留任务、进度、标准输出及错误日志，便于针对原输入续查。

### 开模遮挡初筛

在 `surface_checks` 中用 `kind: "undercut"`。沿用拔模的部件、面定位和 `pull_direction`，要求读得到闭合且朝向明确的实体。`sides: "one"` 沿该模侧方向检查。`sides: "both"` 沿主开模轴两侧检查，两侧均被实体挡住的采样点会被标记。默认网格为 7，允许 3 到 31，可按部位加密。

Rhino 先按模型公差网格化实体，再从曲面上略向外偏移的内区样点做射线求交，给出有效采样数、遮挡数、典型遮挡位置与交点。判定用于初筛，窄缝、贴边位置、两模侧交界及真实顶出路径结合截面和模具方案复核。 [FreeCAD DFM 遮挡检测参考](https://github.com/ryankembrey/FreeCAD-DFM-Workbench/blob/main/freecad/DFM/core/analyzers/undercut_analyzer.py)

## 注塑初审

以具体零件、树脂、开模方向和供应商要求为依据。可用 Rhino `DraftAngleAnalysis` 设相同方向复查拔模，再通过采样遮挡和截面定位倒扣、筋位和壁厚疑点。报告写明位置、测量依据、实测值和可能增加的模具动作，缺少方向或材料时标出待确认项。分型、模流和开模放行由模具方复核。 [Rhino 7 拔模角分析](https://docs.mcneel.com/rhino/7/help/en-us/commands/draftangleanalysis.htm)

参考了 CADGenBench 的交付文件读回验证、BaratiLab 的位置与实测依据报告方式，以及 Rhino 用户的开模方向和截面检查经验。具体阈值由工程和模具要求给定。 [CADGenBench](https://github.com/huggingface/cadgenbench/blob/main/src/cadgenbench/baseline/prompt.py) · [BaratiLab 制造评审](https://github.com/BaratiLab/mechanical-engineering-skills/blob/main/skills/dfm-review/SKILL.md) · [McNeel 社区注塑案例](https://discourse.mcneel.com/t/rhino-to-reality-my-workflow-for-designing-injection-moldable-parts/209216) · [Rhino 7 边界检查](https://docs.mcneel.com/rhino/7/help/en-us/commands/showedges.htm)
