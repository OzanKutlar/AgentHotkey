# AgentHotkey Windows 10/11 DPI-aware Screen Capture + Built-in Windows OCR
param(
    [long]$WindowHandle = 0,
    [int]$X = 0,
    [int]$Y = 0,
    [int]$Width = 0,
    [int]$Height = 0,
    [int]$MaxWidth = 1280,
    [int]$Quality = 80,
    [string]$ImageOutPath = "",
    [switch]$IncludeOcr,
    [int]$OcrMinWidth = 1200
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Drawing

Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class AgentHotkeyNative {
    [DllImport("user32.dll")]
    public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdc, uint flags);
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")]
    public static extern int GetSystemMetrics(int nIndex);
}
"@

try {
    [void][AgentHotkeyNative]::SetProcessDpiAwarenessContext([IntPtr](-4))
} catch {
    try { [void][AgentHotkeyNative]::SetProcessDPIAware() } catch {}
}

$screenW = [AgentHotkeyNative]::GetSystemMetrics(0)
$screenH = [AgentHotkeyNative]::GetSystemMetrics(1)

if ($Width -le 0 -or $Height -le 0) {
    $X = 0
    $Y = 0
    $Width = $screenW
    $Height = $screenH
}

$Width = [Math]::Max(40, [Math]::Min($Width, 7680))
$Height = [Math]::Max(40, [Math]::Min($Height, 4320))
$MaxWidth = [Math]::Max(320, [Math]::Min($MaxWidth, 1920))
$Quality = [Math]::Max(30, [Math]::Min($Quality, 95))

function Save-JpegResized {
    param(
        [System.Drawing.Bitmap]$Source,
        [int]$TargetMaxWidth,
        [int]$JpegQuality,
        [string]$OutPath
    )
    $outW = $Source.Width
    $outH = $Source.Height
    if ($outW -gt $TargetMaxWidth) {
        $scale = $TargetMaxWidth / [double]$outW
        $outW = [int][Math]::Round($outW * $scale)
        $outH = [int][Math]::Max(1, [Math]::Round($outH * $scale))
    }
    $resized = New-Object System.Drawing.Bitmap($outW, $outH)
    try {
        $g = [System.Drawing.Graphics]::FromImage($resized)
        try {
            $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
            $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
            $g.DrawImage($Source, 0, 0, $outW, $outH)
        } finally {
            $g.Dispose()
        }
        $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq "image/jpeg" } | Select-Object -First 1
        $encParams = New-Object System.Drawing.Imaging.EncoderParameters(1)
        $encParams.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]$JpegQuality)
        $resized.Save($OutPath, $codec, $encParams)
        return @{ width = $outW; height = $outH }
    } finally {
        $resized.Dispose()
    }
}

function Invoke-WindowsOcr {
    param(
        [System.Drawing.Bitmap]$Source,
        [int]$OriginX,
        [int]$OriginY,
        [int]$MinWidth
    )
    $ocrLines = New-Object System.Collections.ArrayList
    $scale = 1.0
    $workBmp = $Source
    $ownsWorkBmp = $false
    if ($Source.Width -lt $MinWidth -and $Source.Width -gt 0) {
        $scale = [Math]::Min(2.0, $MinWidth / [double]$Source.Width)
        $upW = [int][Math]::Round($Source.Width * $scale)
        $upH = [int][Math]::Round($Source.Height * $scale)
        $workBmp = New-Object System.Drawing.Bitmap($upW, $upH)
        $ownsWorkBmp = $true
        $g = [System.Drawing.Graphics]::FromImage($workBmp)
        try {
            $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $g.DrawImage($Source, 0, 0, $upW, $upH)
        } finally {
            $g.Dispose()
        }
    }

    try {
        Add-Type -AssemblyName System.Runtime.WindowsRuntime
        $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
        $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
        $null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType = WindowsRuntime]
        $null = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType = WindowsRuntime]

        $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
            $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation``1"
        })[0]

        function Await-WinRtOp($WinRtOp, $ResultType) {
            $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
            $netTask = $asTask.Invoke($null, @($WinRtOp))
            $netTask.Wait(-1) | Out-Null
            return $netTask.Result
        }

        $ocrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        if ($null -eq $ocrEngine) {
            return @{ status = "no_ocr_language"; lines = @() }
        }

        $ms = New-Object System.IO.MemoryStream
        try {
            $workBmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
            $ms.Position = 0
            $ras = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
            $decoder = Await-WinRtOp ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $softBmp = Await-WinRtOp ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $result = Await-WinRtOp ($ocrEngine.RecognizeAsync($softBmp)) ([Windows.Media.Ocr.OcrResult])
            foreach ($line in $result.Lines) {
                $words = $line.Words
                if ($null -eq $words -or $words.Count -eq 0) { continue }
                $minX = [double]::PositiveInfinity
                $minY = [double]::PositiveInfinity
                $maxX = [double]::NegativeInfinity
                $maxY = [double]::NegativeInfinity
                foreach ($w in $words) {
                    $r = $w.BoundingRect
                    if ($r.X -lt $minX) { $minX = $r.X }
                    if ($r.Y -lt $minY) { $minY = $r.Y }
                    if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                    if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
                }
                $pxX = $OriginX + [int][Math]::Round($minX / $scale)
                $pxY = $OriginY + [int][Math]::Round($minY / $scale)
                $pxW = [int][Math]::Max(1, [Math]::Round(($maxX - $minX) / $scale))
                $pxH = [int][Math]::Max(1, [Math]::Round(($maxY - $minY) / $scale))
                [void]$ocrLines.Add(@{
                    text = [string]$line.Text
                    x = $pxX
                    y = $pxY
                    w = $pxW
                    h = $pxH
                })
            }
            return @{ status = "ok"; lines = $ocrLines }
        } finally {
            $ms.Dispose()
        }
    } finally {
        if ($ownsWorkBmp) { $workBmp.Dispose() }
    }
}

$bmp = New-Object System.Drawing.Bitmap($Width, $Height, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
try {
    $gfx = [System.Drawing.Graphics]::FromImage($bmp)
    try {
        if ($WindowHandle -eq 0) { throw "A target window is required" }
        $dc = $gfx.GetHdc()
        try {
            if (-not [AgentHotkeyNative]::PrintWindow([IntPtr]$WindowHandle, $dc, 2)) {
                throw "Window cannot be captured"
            }
        } finally {
            $gfx.ReleaseHdc($dc)
        }
    } finally {
        $gfx.Dispose()
    }

    $outDims = @{ width = $Width; height = $Height }
    if ($ImageOutPath -ne "") {
        $outDims = Save-JpegResized -Source $bmp -TargetMaxWidth $MaxWidth -JpegQuality $Quality -OutPath $ImageOutPath
    }

    $ocrStatus = "skipped"
    $lines = @()
    if ($IncludeOcr) {
        try {
            $ocr = Invoke-WindowsOcr -Source $bmp -OriginX $X -OriginY $Y -MinWidth $OcrMinWidth
            $ocrStatus = $ocr.status
            $lines = $ocr.lines
        } catch {
            $ocrStatus = "unavailable: " + $_.Exception.Message
            $lines = @()
        }
    }

    $payload = @{
        ok = $true
        width = $outDims.width
        height = $outDims.height
        region = @{ x = $X; y = $Y; width = $Width; height = $Height }
        ocr_status = $ocrStatus
        lines = $lines
    }
    $payload | ConvertTo-Json -Depth 5 -Compress
} finally {
    $bmp.Dispose()
}
