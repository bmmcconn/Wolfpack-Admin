<#
.SYNOPSIS
  Render .docx files through Word: page count, a tagged PDF, and one PNG per page.

.DESCRIPTION
  Called by build_sdc.py; it can also be run by hand. Starts its own hidden Word instance, opens each
  file read-only, and never saves it. Quits only the instance it started: if Word hands back an
  instance that already has documents open (your own), it closes just its files and leaves
  Word running. It never kills WINWORD.EXE. The caller enforces the timeout.

  One file:   -Docx a.docx [-Pdf a.pdf] [-ImageDir dir] [-ImagePrefix name]
  Several:    -JobFile jobs.json, a JSON list of {"docx", "pdf", "image_dir", "image_prefix"}

  Prints "WORD_PID: <pid>" as soon as Word starts, then "RESULT: <json>" at the end:
  {"jobs": [{docx, pages, words, pdf, images, first_lines, paras, bookmarks}], own_instance, word_left_running,
  cleanup_errors}. bookmarks lists the builder's LH_* bookmarks with the page each starts on. With -Measure, each job also lists every paragraph's page and position (points from
  the page's top-left corner) and each page's first line.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File word_render.ps1 -Docx C:\tmp\a.docx -Pdf C:\tmp\a.pdf -ImageDir C:\tmp\img
#>
param(
  [string]$Docx = "",
  [string]$Pdf = "",
  [string]$ImageDir = "",
  [string]$ImagePrefix = "page",
  [string]$JobFile = "",
  [int]$Dpi = 120,
  [switch]$Measure
)

$ErrorActionPreference = "Stop"
if ($JobFile) {
  # PowerShell 5.1 hands back a JSON list as one object; the pipeline unrolls it
  $parsed = Get-Content -LiteralPath $JobFile -Raw -Encoding UTF8 | ConvertFrom-Json
  $jobs = @($parsed | ForEach-Object { $_ })
} elseif ($Docx) {
  $jobs = @([pscustomobject]@{ docx = $Docx; pdf = $Pdf; image_dir = $ImageDir; image_prefix = $ImagePrefix })
} else {
  throw "Give -Docx or -JobFile"
}
foreach ($j in $jobs) {
  $j.docx = [IO.Path]::GetFullPath($j.docx)
  if (-not (Test-Path -LiteralPath $j.docx)) { throw "No such file: $($j.docx)" }
}

function Render-One($word, $job) {
  $r = [ordered]@{ docx = $job.docx; pages = 0; words = 0; pdf = ""; images = @(); first_lines = @(); paras = @(); bookmarks = @() }
  # FileName, ConfirmConversions, ReadOnly, AddToRecentFiles
  $doc = $word.Documents.Open($job.docx, $false, $true, $false)
  try {
    $doc.ActiveWindow.View.Type = 3          # print layout, so pages and positions are real
    $doc.Repaginate()
    foreach ($sec in $doc.Sections) {
      foreach ($i in 1..3) {
        try { [void]$sec.Footers.Item($i).Range.Fields.Update() } catch { }
      }
    }
    $r.pages = $doc.ComputeStatistics(2)   # wdStatisticPages
    $r.words = $doc.ComputeStatistics(0)   # wdStatisticWords
    # The builder's bookmarks (LH_Encl1, ...): the page each enclosure starts on, so max_pages can count
    # the memo alone
    $r.bookmarks = @()
    foreach ($bm in $doc.Bookmarks) {
      if ($bm.Name -like "LH_*") { $r.bookmarks += [ordered]@{ name = $bm.Name; page = $bm.Range.Information(3) } }
    }

    if ($job.pdf) {
      $out = [IO.Path]::GetFullPath($job.pdf)
      # OutputFileName, ExportFormat (17 = PDF), OpenAfterExport, OptimizeFor (print), Range (all), From, To,
      # Item (content), IncludeDocProps, KeepIRM, CreateBookmarks (none), DocStructureTags (tagged PDF),
      # BitmapMissingFonts, UseISO19005_1
      $doc.ExportAsFixedFormat($out, 17, $false, 0, 0, 1, 1, 0, $true, $true, 0, $true, $true, $false)
      $r.pdf = $out
    }

    if ($Measure) {
      for ($p = 1; $p -le $r.pages; $p++) {
        $g = $doc.GoTo(1, 1, $p)               # wdGoToPage, wdGoToAbsolute
        $r.first_lines += [ordered]@{ page = $p; top = [math]::Round($g.Information(6), 2); left = [math]::Round($g.Information(5), 2) }
      }
      $n = 0
      foreach ($para in $doc.Paragraphs) {
        $n++
        if ($n -gt 400) { break }
        $rng = $para.Range
        $text = $rng.Text
        if ($text.Length -gt 60) { $text = $text.Substring(0, 60) }
        $r.paras += [ordered]@{
          n = $n; page = $rng.Characters.First.Information(3); top = [math]::Round($rng.Information(6), 2)
          left = [math]::Round($rng.Information(5), 2); end_left = [math]::Round($rng.Characters.Last.Information(5), 2)
          text = $text.TrimEnd("`r", "`a")
        }
      }
    }

    if ($job.image_dir) {
      $dir = [IO.Path]::GetFullPath($job.image_dir)
      $prefix = if ($job.image_prefix) { $job.image_prefix } else { "page" }
      New-Item -ItemType Directory -Force -Path $dir | Out-Null
      Get-ChildItem -LiteralPath $dir -Filter "$prefix-*.png" -ErrorAction SilentlyContinue | Remove-Item -Force
      Add-Type -AssemblyName System.Drawing
      $wpx = [int]([math]::Round($doc.PageSetup.PageWidth / 72 * $Dpi))
      $hpx = [int]([math]::Round($doc.PageSetup.PageHeight / 72 * $Dpi))
      $pane = $doc.ActiveWindow.ActivePane
      for ($i = 1; $i -le $pane.Pages.Count; $i++) {
        $emf = Join-Path $dir ("{0}-{1}.emf" -f $prefix, $i)
        $png = Join-Path $dir ("{0}-{1}.png" -f $prefix, $i)
        [IO.File]::WriteAllBytes($emf, $pane.Pages.Item($i).EnhMetaFileBits)
        $img = [System.Drawing.Image]::FromFile($emf)
        # Draw at twice the size, then scale down: half-point rules (the footnote separator, link
        # underlines) vanish when the metafile is drawn straight at 120 dpi.
        $big = New-Object System.Drawing.Bitmap ($wpx * 2), ($hpx * 2)
        $gb = [System.Drawing.Graphics]::FromImage($big)
        $gb.Clear([System.Drawing.Color]::White)
        $gb.SmoothingMode = 'HighQuality'; $gb.TextRenderingHint = 'AntiAliasGridFit'
        $gb.DrawImage($img, 0, 0, ($wpx * 2), ($hpx * 2))
        $bmp = New-Object System.Drawing.Bitmap $wpx, $hpx
        $gr = [System.Drawing.Graphics]::FromImage($bmp)
        $gr.InterpolationMode = 'HighQualityBicubic'; $gr.PixelOffsetMode = 'HighQuality'
        $gr.DrawImage($big, 0, 0, $wpx, $hpx)
        $bmp.Save($png, [System.Drawing.Imaging.ImageFormat]::Png)
        $gr.Dispose(); $bmp.Dispose(); $gb.Dispose(); $big.Dispose(); $img.Dispose()
        Remove-Item -LiteralPath $emf -Force
        $r.images += $png
      }
    }
  }
  finally {
    # Close() takes its arguments by reference, so call it bare: Saved = true means nothing is written
    # and nothing prompts. Word can refuse calls for a moment ("application is busy"), so retry.
    for ($k = 0; $k -lt 20; $k++) {
      try { $doc.Saved = $true; $doc.Close(); break } catch { $script:errors += $_.Exception.Message; Start-Sleep -Milliseconds 250 }
    }
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($doc)
  }
  return $r
}

$script:errors = @()
$before = @(Get-Process WINWORD -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$word = New-Object -ComObject Word.Application
$after = @(Get-Process WINWORD -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$newPids = @($after | Where-Object { $before -notcontains $_ })
$ownInstance = ($newPids.Count -eq 1) -and ($word.Documents.Count -eq 0)
$wordPid = if ($newPids.Count -eq 1) { $newPids[0] } else { 0 }
Write-Output "WORD_PID: $wordPid"

$result = [ordered]@{ jobs = @(); own_instance = $ownInstance; word_left_running = $false; cleanup_errors = @() }
try {
  if ($ownInstance) { $word.Visible = $false }
  $word.DisplayAlerts = 0
  foreach ($job in $jobs) { $result.jobs += (Render-One $word $job) }
}
finally {
  $quit = $false
  if ($ownInstance) {
    for ($k = 0; $k -lt 20 -and -not $quit; $k++) {
      try { if ($word.Documents.Count -eq 0) { $word.Quit() }; $quit = $true }
      catch { $script:errors += $_.Exception.Message; Start-Sleep -Milliseconds 250 }
    }
  }
  [void][Runtime.InteropServices.Marshal]::ReleaseComObject($word)
  [GC]::Collect(); [GC]::WaitForPendingFinalizers()
  if ($quit -and $wordPid) {
    try { [void](Get-Process -Id $wordPid -ErrorAction Stop).WaitForExit(15000) } catch { }
  }
  $result.word_left_running = [bool]($wordPid -and $ownInstance -and (Get-Process -Id $wordPid -ErrorAction SilentlyContinue))
  $result.cleanup_errors = @($script:errors | Select-Object -Unique)
}
Write-Output ("RESULT: " + ($result | ConvertTo-Json -Compress -Depth 5))
