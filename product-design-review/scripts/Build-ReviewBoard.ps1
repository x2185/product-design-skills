[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Job,
    [Parameter(Mandatory)][string]$Output
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$jobFile = Get-Item -LiteralPath $Job
$config = Get-Content -LiteralPath $jobFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
if ([IO.Path]::GetExtension($destination) -ne '.png' -or (Test-Path -LiteralPath $destination)) {
    throw 'Choose a new PNG destination.'
}
if (-not $config.title -or -not $config.items.Count) { throw 'Give the board a title and at least one item.' }
$columns = if ($null -ne $config.columns) { [int]$config.columns } else { 3 }
if ($columns -lt 1 -or $columns -gt 4) { throw 'Use between one and four columns.' }
$columns = [Math]::Min($columns, $config.items.Count)
$labels = @{
    'render' = '本次 KeyShot 渲染'
    'existing-render' = '复用旧 KeyShot 渲染'
    'existing' = '原始参考图'
    'provided' = '同事提供的参考图'
    'preview' = '配色示意'
    'concept' = '造型概念'
    'white-model' = '工程白模'
}

function Get-VerifiedBoardColors($item, $render) {
    $assignments = @($render.target_assignments | Where-Object color_verification)
    $checks = @($item.expected_colors | Where-Object { $null -ne $_ })
    if (-not $checks.Count) { $checks = $assignments }
    foreach ($check in $checks) {
        if ($check.hex -cnotmatch '^#[0-9A-F]{6}$') { throw "Invalid exact color in '$($item.label)'." }
        $matching = @($assignments | Where-Object target_id -EQ $check.target_id)
        $actual = $matching[0]
        $color = [Drawing.ColorTranslator]::FromHtml($check.hex)
        $rgb = @($color.R, $color.G, $color.B) -join ','
        if ($matching.Count -ne 1 -or $actual.hex -cne $check.hex -or
            $actual.color_code -cne $check.color_code -or
            ($check.color_source -and $actual.color_source -cne $check.color_source) -or
            $actual.color_verification.method -ne 'keyshot_mtl_diffuse_rgb8' -or
            ($actual.color_verification.readback_rgb -join ',') -cne $rgb) {
            throw "KeyShot color verification differs for '$($item.label)' part $($check.target_id)."
        }
        $label = (@($check.hex, $check.part) | Where-Object { $_ }) -join ' '
        if ($check.color_code) { $label += "`n$($check.color_code)" }
        [pscustomobject]@{
            Color = $color
            Text = $label
        }
    }
}

function Resolve-BoardInput([string]$path) {
    if (-not $path) { throw 'One of the image or report paths is missing.' }
    if (-not [IO.Path]::IsPathRooted($path)) { $path = Join-Path $jobFile.DirectoryName $path }
    $file = Get-Item -LiteralPath $path
    if ($file.PSIsContainer) { throw "Expected a file: $path" }
    $file
}

$reports = @{}
$conditionsByView = @{}
$viewSlugsByLabel = @{}
$items = @(
    foreach ($item in $config.items) {
        if (-not $item.label -or -not $item.source -or -not $labels.ContainsKey($item.source)) {
            throw 'Each item needs a label and recognized source.'
        }
        $path = $null
        $itemLabel = $item.label
        $sourceLabel = $labels[$item.source]
        $swatches = @()
        if ($item.source -in @('render', 'existing-render')) {
            $reportFile = Resolve-BoardInput $item.report
            if (-not $reports.ContainsKey($reportFile.FullName)) {
                $reports[$reportFile.FullName] = Get-Content -LiteralPath $reportFile.FullName -Raw -Encoding UTF8 |
                    ConvertFrom-Json
            }
            $report = $reports[$reportFile.FullName]
            $renderEntries = @($report.renders | Where-Object file -CEQ $item.file)
            if ($report.status -ne 'complete' -or $renderEntries.Count -ne 1 -or
                $item.file -cnotmatch '^[a-z0-9-]+--[a-z0-9-]+\.png$') {
                throw "Image is missing from a completed KeyShot report: $($item.file)"
            }
            $viewSlug = $renderEntries[0].view
            if ($item.view_slug -and $item.view_slug -cne $viewSlug) {
                throw "Image '$($item.file)' has view '$viewSlug', expected '$($item.view_slug)'."
            }
            $path = Join-Path $reportFile.DirectoryName $item.file
            if ($renderEntries[0].sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                (Get-FileHash -LiteralPath $path).Hash -ne $renderEntries[0].sha256) {
                throw "Render fingerprint does not match the report: $path"
            }
            $swatches = @(Get-VerifiedBoardColors $item $renderEntries[0])
            if ($item.source -eq 'render') {
                if ($renderEntries[0].reused_original) {
                    $sourceLabel = $labels['existing-render']
                    if ($itemLabel -eq '原材质') { $itemLabel = '原材质（复用）' }
                }
                elseif ($renderEntries[0].reused) {
                    $sourceLabel = '本任务续跑复用的 KeyShot 图'
                }
                elseif ($itemLabel -eq '原材质' -and $renderEntries[0].variant -eq 'original') {
                    $itemLabel = '原材质重新渲染'
                }
            }
            if ($config.compare_render_conditions) {
                if (-not $viewSlug) { throw "Missing camera view in the report: $path" }
                $viewLabel = ([string]$item.view).Trim()
                if ($viewLabel) {
                    if ($viewSlugsByLabel.ContainsKey($viewLabel) -and $viewSlugsByLabel[$viewLabel] -cne $viewSlug) {
                        throw "The comparison group '$viewLabel' contains different render views: $($viewSlugsByLabel[$viewLabel]) and $viewSlug."
                    }
                    $viewSlugsByLabel[$viewLabel] = $viewSlug
                }
                $camera = $report.cameras.PSObject.Properties[$viewSlug].Value
                if (-not $camera -or -not $report.source_scene_sha256) {
                    throw "Missing camera or scene evidence: $path"
                }
                $conditions = [ordered]@{
                    scene = $report.source_scene_sha256; engine = $report.render_engine
                    version = $report.keyshot_version; lighting = $report.lighting_preset
                    model_sets = $report.model_sets; assets = $report.input_assets
                    scene_assets = $report.external_files
                    resolution = $report.resolution; samples = $report.samples
                    transparent = [bool]$report.transparent; camera = $camera
                } | ConvertTo-Json -Depth 18 -Compress
                if ($conditionsByView.ContainsKey($viewSlug) -and $conditionsByView[$viewSlug] -cne $conditions) {
                    throw "The renders for '$viewSlug' use different settings. Verify the baseline or render it again."
                }
                $conditionsByView[$viewSlug] = $conditions
            }
        } else {
            if ($item.expected_colors) { throw 'Exact render colors require a verified KeyShot report.' }
            $path = (Resolve-BoardInput $item.image).FullName
        }
        $detail = $item.detail
        if ($detail) {
            $rect = $detail.rect
            if ($rect.Count -ne 4 -or -not $detail.label -or
                @($rect | Where-Object { $_ -isnot [ValueType] -or $_ -lt 0 -or $_ -gt 1 }).Count -or
                $rect[2] -le 0 -or $rect[3] -le 0 -or ($rect[0] + $rect[2]) -gt 1.000000001 -or
                ($rect[1] + $rect[3]) -gt 1.000000001) {
                throw "Detail needs a label and normalized [left, top, width, height]: $($item.label)"
            }
        }
        [pscustomobject]@{
            path = $path
            label = $itemLabel
            source = $sourceLabel
            view = $item.view
            note = $item.note
            detail = $detail
            swatches = $swatches
        }
    }
)

$margin = 38
$gap = 20
$tileWidth = 446
$bodyWidth = $tileWidth - 28
$swatchColumnWidth = [int]($bodyWidth / 2)
$swatchTextWidth = $swatchColumnWidth - 30
$headerHeight = 108
$baseHeight = if ($items | Where-Object detail) { 535 } else { 350 }
$swatchCount = ($items | ForEach-Object { $_.swatches.Count } | Measure-Object -Maximum).Maximum
$slot = 0
$previousView = $null
$slots = @(
    foreach ($item in $items) {
        $unused = $slot % $columns
        if ($config.group_by_view -and $unused -and $item.view -ne $previousView) {
            $slot += $columns - $unused
        }
        $slot
        $slot += 1
        $previousView = $item.view
    }
)
$rows = [int][Math]::Ceiling($slot / $columns)
$width = 2 * $margin + $columns * $tileWidth + ($columns - 1) * $gap

function Draw-Fit([Drawing.Image]$image, [Drawing.Rectangle]$source, [Drawing.Rectangle]$frame) {
    $scale = [Math]::Min($frame.Width / $source.Width, $frame.Height / $source.Height)
    $w = [Math]::Max(1, [int][Math]::Floor($source.Width * $scale))
    $h = [Math]::Max(1, [int][Math]::Floor($source.Height * $scale))
    $rect = [Drawing.Rectangle]::new($frame.X + [int](($frame.Width - $w) / 2),
        $frame.Y + [int](($frame.Height - $h) / 2), $w, $h)
    $graphics.DrawImage($image, $rect, $source, [Drawing.GraphicsUnit]::Pixel)
    $rect
}

function Write-BoardText($value, $font, $brush, [int]$x, [int]$y, [int]$w, [int]$h) {
    if ($value) {
        $rect = [Drawing.RectangleF]::new($x, $y, $w, $h)
        $graphics.DrawString([string]$value, $font, $brush, $rect, $textLayout)
    }
}

function Measure-SwatchRowHeight([Drawing.Font]$font, [int]$textWidth) {
    $rowHeight = 28
    $preview = [Drawing.Bitmap]::new(1, 1)
    try {
        $measure = [Drawing.Graphics]::FromImage($preview)
        try {
            $measure.TextRenderingHint = [Drawing.Text.TextRenderingHint]::AntiAliasGridFit
            foreach ($item in $items) {
                foreach ($swatch in $item.swatches) {
                    $size = $measure.MeasureString([string]$swatch.Text, $font, $textWidth)
                    $rowHeight = [Math]::Max($rowHeight, [int][Math]::Ceiling($size.Height) + 8)
                }
            }
        }
        finally { $measure.Dispose() }
    }
    finally { $preview.Dispose() }
    return $rowHeight
}

$resources = @()
$pending = Join-Path ([IO.Path]::GetDirectoryName($destination)) ('.review-' + [guid]::NewGuid().ToString('N') + '.png')
try {
    $body = [Drawing.Font]::new('Microsoft YaHei UI', 16, [Drawing.FontStyle]::Regular, [Drawing.GraphicsUnit]::Pixel)
    $resources += $body
    $swatchRowHeight = if ($swatchCount) { Measure-SwatchRowHeight $body $swatchTextWidth } else { 28 }
    $tileHeight = $baseHeight + $swatchRowHeight * [int][Math]::Ceiling($swatchCount / 2)
    $height = $headerHeight + $rows * $tileHeight + ($rows - 1) * $gap + $margin
    if ($height -gt 8192) { throw 'Split the images across smaller boards.' }
    $canvas = [Drawing.Bitmap]::new($width, $height, [Drawing.Imaging.PixelFormat]::Format24bppRgb)
    $resources += $canvas
    $graphics = [Drawing.Graphics]::FromImage($canvas)
    $resources += $graphics
    $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $graphics.TextRenderingHint = [Drawing.Text.TextRenderingHint]::AntiAliasGridFit
    $graphics.Clear([Drawing.ColorTranslator]::FromHtml('#ECF1F4'))
    $textLayout = [Drawing.StringFormat]::new()
    $resources += $textLayout
    $textLayout.Trimming = [Drawing.StringTrimming]::EllipsisCharacter
    $textLayout.FormatFlags = [Drawing.StringFormatFlags]::LineLimit
    $ink = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#132832'))
    $muted = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#415866'))
    $white = [Drawing.SolidBrush]::new([Drawing.Color]::White)
    $frame = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml('#F4F6F7'))
    $pen = [Drawing.Pen]::new([Drawing.ColorTranslator]::FromHtml('#EC7837'), 2)
    $titleFont = [Drawing.Font]::new('Microsoft YaHei UI', 29, [Drawing.FontStyle]::Bold, [Drawing.GraphicsUnit]::Pixel)
    $labelFont = [Drawing.Font]::new('Microsoft YaHei UI', 20, [Drawing.FontStyle]::Bold, [Drawing.GraphicsUnit]::Pixel)
    $resources += @($ink, $muted, $white, $frame, $pen, $titleFont, $labelFont)
    Write-BoardText $config.title $titleFont $ink $margin 27 ($width - 2 * $margin) 45
    Write-BoardText $config.subtitle $body $muted $margin 70 ($width - 2 * $margin) 28

    $orientation = @{
        2 = 'RotateNoneFlipX'; 3 = 'Rotate180FlipNone'; 4 = 'Rotate180FlipX'
        5 = 'Rotate90FlipX'; 6 = 'Rotate90FlipNone'; 7 = 'Rotate270FlipX'; 8 = 'Rotate270FlipNone'
    }
    for ($i = 0; $i -lt $items.Count; $i++) {
        $item = $items[$i]
        $x = $margin + ($slots[$i] % $columns) * ($tileWidth + $gap)
        $y = $headerHeight + [int][Math]::Floor($slots[$i] / $columns) * ($tileHeight + $gap)
        $graphics.FillRectangle($white, $x, $y, $tileWidth, $tileHeight)
        $image = [Drawing.Image]::FromFile($item.path)
        try {
            if ($image.PropertyIdList -contains 274) {
                $tag = [BitConverter]::ToUInt16($image.GetPropertyItem(274).Value, 0)
                if ($orientation.ContainsKey([int]$tag)) { $image.RotateFlip($orientation[[int]$tag]) }
            }
            $full = [Drawing.Rectangle]::new(0, 0, $image.Width, $image.Height)
            $fullFrame = [Drawing.Rectangle]::new($x + 14, $y + 14, $tileWidth - 28, 234)
            $graphics.FillRectangle($frame, $fullFrame)
            $fullPlaced = Draw-Fit $image $full $fullFrame
            Write-BoardText $item.label $labelFont $ink ($x + 14) ($y + 255) $bodyWidth 31
            $sourceLine = (@($item.view, $item.source) | Where-Object { $_ }) -join ' · '
            Write-BoardText $sourceLine $body $muted ($x + 14) ($y + 284) $bodyWidth 25
            Write-BoardText $item.note $body $ink ($x + 14) ($y + 308) $bodyWidth 43
            if ($item.detail) {
                $detail = $item.detail.rect
                $left = [int][Math]::Floor($image.Width * $detail[0])
                $top = [int][Math]::Floor($image.Height * $detail[1])
                $right = [Math]::Min($image.Width, [Math]::Ceiling($image.Width * ($detail[0] + $detail[2])))
                $bottom = [Math]::Min($image.Height, [Math]::Ceiling($image.Height * ($detail[1] + $detail[3])))
                $crop = [Drawing.Rectangle]::new($left, $top, $right - $left, $bottom - $top)
                $focus = [Drawing.RectangleF]::new(
                    $fullPlaced.X + $fullPlaced.Width * $left / $image.Width,
                    $fullPlaced.Y + $fullPlaced.Height * $top / $image.Height,
                    $fullPlaced.Width * $crop.Width / $image.Width,
                    $fullPlaced.Height * $crop.Height / $image.Height)
                $graphics.DrawRectangle($pen, $focus.X, $focus.Y, $focus.Width, $focus.Height)
                Write-BoardText $item.detail.label $body $muted ($x + 14) ($y + 353) $bodyWidth 26
                $detailFrame = [Drawing.Rectangle]::new($x + 14, $y + 381, $bodyWidth, 140)
                $graphics.FillRectangle($frame, $detailFrame)
                Draw-Fit $image $crop $detailFrame | Out-Null
            }
            for ($j = 0; $j -lt $item.swatches.Count; $j++) {
                $swatch = $item.swatches[$j]
                $sx = $x + 14 + ($j % 2) * $swatchColumnWidth
                $sy = $y + $baseHeight + $swatchRowHeight * [int][Math]::Floor($j / 2)
                $fill = [Drawing.SolidBrush]::new($swatch.Color)
                try { $graphics.FillRectangle($fill, $sx, $sy, 21, 17) }
                finally { $fill.Dispose() }
                $graphics.DrawRectangle([Drawing.Pens]::Gray, $sx, $sy, 21, 17)
                $labelArea = [Drawing.RectangleF]::new($sx + 26, $sy - 1, $swatchTextWidth, $swatchRowHeight)
                $graphics.DrawString([string]$swatch.Text, $body, $ink, $labelArea)
            }
        }
        finally { $image.Dispose() }
    }
    $canvas.Save($pending, [Drawing.Imaging.ImageFormat]::Png)
    [IO.File]::Move($pending, $destination)
}
finally {
    for ($i = $resources.Count - 1; $i -ge 0; $i--) { $resources[$i].Dispose() }
    if ([IO.File]::Exists($pending)) { [IO.File]::Delete($pending) }
}

[pscustomobject]@{ Output = $destination; Images = $items.Count }
