# 崩溃和窗口排查

用户提到卡住、闪退或弹窗时，先收集现有证据。把 KeyShot 主窗口、运行中的批处理和名为 Report Problem 的崩溃报告窗口分开确认。连续启动会使未关闭的报告窗口累积，先清理确认的窗口再考虑续跑。

## 出图前减少故障

- 先确认工程版本、外部贴图和场景材质。能够从同版本的已核验图做出对照时复用这些图。需要补图时只安排缺的角度或颜色。同一 KeyShot 桌面会话下，运行器会串行使用自动任务。
- 用已通过验证的 CPU 设置出图。对刚改过工程、材质或机位的异常场景，先用同一部件和机位出一张低分辨率验证图。通过后再扩大图片数量和分辨率。按尺寸、采样和历史耗时给批次留足时限。
- 同一个场景在渲染阶段曾超时或退出，又有初始化成功的记录时，可在运行器加 `-InitializeBeforeRender`。它调用已有的首轮初始化路径，在工程副本中使用临时色样并隐藏，核对可见零件、材质和包围盒后继续。检查报告的 `renderer_initialization`。配置错误、工程版本不匹配和贴图缺失按对应错误处理。
- 首轮已初始化但仍发生原生渲染中断时，先查看该轮的报告和事件，再决定是否改一个条件做隔离验证。现有转储可用于定位异常和模块，具体引擎内部原因取决于可用证据。

## 先读本地证据

```powershell
$evidence = & '<Skill目录>/scripts/Get-KeyShotDiagnostics.ps1' `
  -KeyShotExe '<KeyShot 安装目录>/bin/keyshot.exe' `
  -Report '<本轮运行器提示的尝试目录或 report.json>' `
  -Since (Get-Date).AddHours(-2)
$evidence | ConvertTo-Json -Depth 16
```

- `-Report` 可省略。优先用运行器本轮提示的目录。交付报告带有 `retry.first_stage` 时会一并读首轮报告。看 `last_step`、要出的图或材质、首轮是否退出、是否已有通过验收的图。
- 看诊断结果中的 `selected_run.status` 和 `runtime.verified_images` 判断出图验收，`worker_status` 记录 KeyShot 报告的原始阶段。即使引擎完成，空白图仍记为 `invalid_images`。轮询时捕获的报告窗口在 `runtime.observed_reporters`。尝试目录只有运行记录时，诊断仍可读取。
- `-LogPath` 可指定 KeyShot 本机日志。默认查当前安装主版本对应的 KeyShot.log，并按 `-Since` 查询 Windows 应用日志。对照同一次启动和故障时间，注意 Windows 应用日志可能没有 KeyShot 的匹配记录。
- 弹窗列出转储文件名。按时间核对后，可给 `-Dump '<本机转储.dmp>'` 读取 Windows 迷你转储的时间、异常码、操作和出错模块。转储找不到、无异常流或版本格式不同，记录为证据缺失。保留本地文件供复核。

| 看到的证据 | 怎么定位 |
|---|---|
| `opening-scene` 报错，并明确提示版本、资源路径或许可 | 说明报错所指的对象和错误，核对 KeyShot 版本或工作副本依赖。 |
| `prepare_material` 记录临时色样未登记 | 说明卡在准备某一配色，查看原场景材质、临时材料和错误信息。 |
| 最后一步是 `render_png`，运行器记录超时或提前退出 | 说明哪张图在哪个阶段中断，结合 Windows 事件或转储判断是否发生原生崩溃。 |
| 同时段转储有 `0xC0000005` | 可以报告发生内存访问异常，并列出可识别的模块和操作类型。要确定由某个工程、材质或硬件触发，还需用副本隔离验证。 |
| 有成功报告，也出现崩溃弹窗 | 分别记录是否出图和是否弹窗。PNG 指纹与验收结果用于确认该批是否出完。按时间和转储名匹配崩溃记录。 |

用日常说法告诉同事出错环节、具体文件或方案、现在还有多少有效图，以及可继续的条件。把已证实的现象与待验证的触发条件写清楚。定位到模块后，有需要时用一个工程副本、一张图和一个变量验证。

复测弹窗时尽量观察启动、渲染和退出三个阶段。若只有收尾时的一次检查，写清“收尾检查未发现仍开着的窗口”。用户亲眼看到并关过窗口时，记录“出现过弹窗，用户已关闭”，并单独核验该次成图。没有匹配的事件或转储时，将弹窗来源标为待确认。

## 关闭已经确认的报告窗口

用户要清理弹窗时，先确认标题和应用。需要转储用于复核时，先在本机保留可读的转储。用桌面交互时，对准确的 Report Problem 窗口选择 **Don't Send**，再复核是否关闭。遇到窗口重叠或桌面按钮不可操作时，可按同一安装路径和桌面会话列出的 PID 处理。

```powershell
$diagnostics = '<Skill目录>/scripts/Get-KeyShotDiagnostics.ps1'
$keyshot = '<KeyShot 安装目录>/bin/keyshot.exe'
(& $diagnostics -KeyShotExe $keyshot).reporters_before
& $diagnostics -KeyShotExe $keyshot -CloseReporterId @(1234, 5678) |
  Select-Object closed_reporter_ids, remaining_reporters, unverified_requested_ids
```

用本次读到且属于用户指定范围的实际 PID 替换示例数字。脚本只匹配当前安装目录的 `crashreporter.exe`，并核对同一会话。关窗后复核剩余数。报告及转储留在本机，需要续跑时用同一工程、同一任务和首轮报告调用 `-ResumeFrom`。

日志与转储的厂商路径，以及异常字段含义见官方说明。 [KeyShot 文件路径](https://support.keyshot.com/en/knowledge-base/keyshot-file-paths) · [Microsoft 转储异常流](https://learn.microsoft.com/en-us/windows/win32/api/minidumpapiset/ns-minidumpapiset-minidump_exception_stream) · [Microsoft 内存访问异常](https://learn.microsoft.com/en-us/shows/Inside/C0000005)
