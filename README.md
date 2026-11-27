# 产品改款与效果对比 Skills

用 Codex 帮设计和业务同事看配色、比细节、试外形、核对改前改后的尺寸。发产品图或本机工程，再说一句想看什么。部位、色号或尺寸有歧义时，Codex 会请你圈选或确认关键数值。

| Skill | 适用任务 | 所需材料 |
| --- | --- | --- |
| [产品设计评审](product-design-review/SKILL.md) | 原款和改款对照、同位置特写、造型概念、Rhino 改型前后复核 | 对照或概念可从图片开始。尺寸、接缝和拔模检查需要可读的 Rhino `.3dm`。 |
| [KeyShot 产品渲染](keyshot10-product-variants/SKILL.md) | 从场景重出原款、指定部位换色、补视角、出透明底图、排查卡住或崩溃 | 可用的 KeyShot `.bip` 和场景依赖。只有 `.ksp` 时，先用 KeyShot 打开并另存工作 BIP。 |

## 下载与安装

在 Windows 上使用本机 Codex。运行对照和工程脚本时准备 PowerShell 7 与 Python 3。按任务安装 Rhino 7 或带脚本功能的 KeyShot 10 Pro。

1. 在 GitHub 仓库的 **Releases** 下载 `product-design-skills.zip` 并解压。
2. 把完整的 `product-design-review` 和 `keyshot10-product-variants` 文件夹复制到 `%USERPROFILE%\.agents\skills`。把这段路径粘贴到资源管理器地址栏即可定位。目录尚未建立时，在用户目录下新建 `.agents\skills`。
3. 在 Codex 中选择对应技能并发送需求。命令行或编辑器中可用 `$product-design-review` 或 `$keyshot10-product-variants` 调用。技能列表里没看到时，重启 Codex。已有同名技能时，更新现有安装，避免列表出现两份。

安装目录与调用方式见 [OpenAI 技能文档](https://learn.chatgpt.com/docs/build-skills)。

## 第一次怎么说

- **只有效果图** “这三张图是原款和两个改款。把同一侧的边缘放大，排在一张图上给我比较。”
- **有 KeyShot 工程** “用这个 BIP 的原机位出两版。外壳分别用 `#347DB1` 和 `#78AB70`，和原款一起看，附色块。”
- **有 Rhino 工程** “这是改前和改后的两个 3DM。我圈出了同一个圆角，请核对半径是否从 3.0 mm 变成 2.5 mm，允许偏差 ±0.01 mm。”

可以直接附图、圈位置或给文件路径。工程作业在副本上执行，原图、对照板和测量报告按任务另存。

## 如何看结果

- 只有图片时，配色或造型用于视觉评审。需要按实物尺寸核对白模时，提供 CAD 和尺寸基准。
- 指定 HEX 或 RGB 时，KeyShot 流程会核对目标部件的材质回读值，配合平涂色块对照。光照与材质会影响画面观感，量产颜色以确认的实物样板为准。
- Rhino 提供截面实测、接缝、拔模角和沿指定方向的遮挡初筛。开模方案由设计和模具人员结合分型、材料及工艺复核。

详细配置见 [项目与对照板](product-design-review/references/project-review.md)、[Rhino 工程核对](product-design-review/references/engineering-review.md) 和 [KeyShot 任务与操作](keyshot10-product-variants/references/job.md)。
