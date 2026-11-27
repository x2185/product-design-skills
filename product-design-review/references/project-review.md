# 项目与对照板

## 业务输入

“把塑料外壳按上次的角度出青绿和淡紫两版，放大边缘，跟原款一起看”是一条完整需求的常见说法。先从项目记录取得产品、部件、机位和已验证的原版。已有同视角成图时可以直接排版。要补新颜色或新角度，再从当前工程出图。仅缺少目标部位或参考图时，给缩略图或请在图上圈选。

仅在用户确认可复用的项目设置后才写或更新项目记录。使用各项目自己的路径和映射。工程变更后先重新检查零件、机位和依赖，再更新记录。

## 项目记录

在工作目录里保存 JSON。路径可以相对记录文件，也可以使用绝对路径。下面是格式示例，指纹和场景对象来自当前项目，灯光、背景及贴图可先由 KeyShot 的 `inspect` 报告核对。

```json
{
  "project": "产品名称",
  "scene": {
    "path": "工程/原版.bip",
    "sha256": "<确认后的工程 SHA-256>",
    "assets": [
      {"path": "工程/灯光.hdz", "sha256": "<确认后的灯光 SHA-256>"}
    ]
  },
  "parts": {
    "外壳": {
      "id": 100,
      "expected_name": "主壳",
      "expected_material": "Plastic Original",
      "palette": {
        "深蓝原纹理": {"material": "Approved Blue Plastic"},
        "浅绿预览": {"hex": "#78AB70"}
      }
    }
  },
  "views": {"俯视": {"slug": "top", "camera": "Top Review"}},
  "default_views": ["俯视"],
  "defaults": {"width": 1200, "height": 1000, "samples": 32, "transparent": false},
  "original_report": "原版出图/report.json",
  "board": {
    "columns": 3,
    "details": {
      "边缘特写": {"view": "俯视", "rect": [0.62, 0.56, 0.19, 0.29]}
    }
  }
}
```

- `original_report` 是可选的已验收原版渲染，目录里同时保留 `job.json` 和报告列出的原图。仅交付已核验的原版图时可直接成板。有本次渲染时，先筛出可复用的旧图，再由 KeyShot 核对实际软件版本、引擎、机位、照明、资源和规格。条件变化或旧图失效的机位在同一批次重新渲染原材质。旧稿只有图时可用作标明来源的参考图。
- 一个自然名称对应明确的部件 ID、原材质，可再加当前场景的可见名称。多个组合部件逐个映射。与部件另存版本同名的工程以文件指纹和实际结构判定。
- 裁切范围按对应画面的归一化坐标保存，格式为左、上、宽、高，取值在 0 到 1。要做同位置对比，在一致的视图里共用裁切位置。每次裁切前可预览实际位置以免框错。
- 在源场景中用经过外观复核的真实材质作为配色预设。需要看近似色的请求可用 HEX 预览，直接在画面标注。缺失或变动的已登记资产会指出具体文件。

## 本次请求和执行

执行者根据对话生成本轮 JSON，业务同事可以直接给颜色和要求。示例同时跑两组颜色，若 `colors` 下有多个部件，则按这一组一起渲染。

```json
{
  "baseline": "auto",
  "views": ["俯视"],
  "detail": "边缘特写",
  "variants": [
    {"slug": "deep-blue", "label": "A 深蓝原纹理", "colors": {"外壳": "深蓝原纹理"}},
    {"slug": "light-green", "label": "B 浅绿预览", "colors": {"外壳": {"hex": "#78AB70"}}}
  ]
}
```

`baseline` 为 `auto` 时优先复用同条件的原款图，`render` 明确重出，`none` 只做请求的变体。只补原款新角度时可只选择 `render` 和需要的视图。可用 `render_options` 按本轮需求覆盖既有分辨率、采样、透明底或 CPU 线程。

### 指定色号

收到明确颜色值时，在部件的 `colors` 里填字符串 `"#12A4D7"`、`{"hex": "#12A4D7"}` 或 `{"rgb": [18, 164, 215]}`。三种写法对应同一组数字。任务会把指定值与部件 ID 一同写进对照板验收条件。

同事可以说“外壳用客户色卡 SAMPLE-042，这次确认的 HEX 是 #12A4D7”。在该部件的 `colors` 项填 `{"code": "SAMPLE-042", "hex": "#12A4D7"}`，或把 `hex` 换成 `rgb` 三通道。执行按本轮确认值，报告记录编号、实际数值和来源。长期复用的色卡经项目确认后再登记。

项目色表可写 `"color_codes": {"SAMPLE-042": {"hex": "#12A4D7"}}`。有记录时直接填 `"SAMPLE-042"` 或 `{"code": "SAMPLE-042"}` 即可。普通配色预设和色卡编号同名时，用带 `code` 的写法指明色卡。匹配色表或检查重复编号时忽略首尾空白，同批次一个编号须对应同一组数值，报告保留输入的完整编号。缺映射时收集该编号的确认值，完整保留例如 Pantone 的 `C`、`U` 或 `TCX` 后缀。

指定值与回读记录一致时，图板显示完整色卡号及对应的平涂色块。图板按编号长度换行，报告区分本次提供和项目色表两种数值来源。三维效果图的明暗由场景灯光决定，数字色块供同事直接核对色值。

1. 用 Python 3 运行 `scripts/prepare_review.py --profile <项目记录> --request <本轮请求> --output <新任务目录>`。目录里的 `plan.json` 指明工程及是否要渲染。有新图时，`original_views_to_verify` 列出待 KeyShot 核验的旧图机位，最终来源以出图报告与对照板为准。
2. 若有 `render-job.json`，用 KeyShot Skill 的运行器在计划指定的工程上渲染，将输出目录设为 `<新任务目录>/renders`，启用 `-RetryOnRenderInterruption`。
3. 在 Windows 上用 PowerShell 运行 `scripts/Build-ReviewBoard.ps1 -Job <新任务目录>/board-job.json -Output <新图.png>`。已验证 Windows 上的 PowerShell 7。查看实际图面，向同事交付对照板和他们需要的单张原图。

## 已有图片直接成板

在这类任务的板面 JSON 中填 `title`、可选的 `subtitle`、`columns`，以及 `items` 列表。每项填 `label`、可选的 `view` 和 `note`。素材类型用 `source` 标出，`provided` 为同事提供的图，`existing` 为参考图，`preview` 为配色示意，`concept` 为造型概念，`white-model` 为工程白模。这些项填入 `image` 路径。由运行器验证的渲染用 `render` 或 `existing-render`，并填 `report` 和报告中对应的 `file`。报告标为续跑复用的图在板上显示来源。需要按机位另起一行时，把同机位的图排在一起并打开 `group_by_view`。

需要放大时加 `"detail": {"label": "边缘局部", "rect": [0.62, 0.56, 0.19, 0.29]}`。脚本在全图上画框，并将原图相同区域放大。开启 `compare_render_conditions` 时，图面上同名的视角要对应同一实际机位。任务自动写入 `view_slug`，供成板时逐图核对。几何改型对比可使用不同工程版本并记录基准。
