# Сжать PNG-кадры в JPEG и запушить в docs/shots репозитория.
# Вызывается с ПК мостом после input_check:
#   powershell -File tools\dev\shrink_push.ps1 -Map @{ 'fixv4-1-typed'='2026-12-12-fixv4-type-1.jpg'; ... }
# или с параметрами -Src/-Dst/-From/-To для линейного переименования.
param(
  [string]$Src = 'C:\Users\Creative\gothic-ai-dev\shots',
  [string]$Dst = 'C:\Projects\gothic-ai-sandbox\docs\shots',
  [hashtable]$Map = @{},
  [string]$From = '',
  [string]$To = '',
  [string]$CommitMsg = 'shots: update'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

if ($From -ne '' -and $To -ne '') {
  # линейный режим: все файлы $Src\$From*.png -> $Dst\$To*.jpg с сохранением суффикса
  $idx = 0
  Get-ChildItem $Src -Filter ($From + '*.png') | Sort-Object Name | ForEach-Object {
    $idx++
    $suffix = $_.Name.Substring($From.Length).Replace('.png', '')
    $Map[$suffix] = ($To + $suffix + '.jpg')
  }
}

if ($Map.Count -eq 0) { Write-Output 'пустой map'; exit 1 }

$enc = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
$added = @()
foreach ($k in $Map.Keys) {
  $s = Join-Path $Src ($k + '.png')
  if (-not (Test-Path $s)) { Write-Output ('MISSING ' + $s); continue }
  $img = [System.Drawing.Image]::FromFile($s)
  $w = 960; $h = [int]($img.Height * $w / $img.Width)
  $bmp = New-Object System.Drawing.Bitmap($w, $h)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.InterpolationMode = 'HighQualityBicubic'
  $g.DrawImage($img, 0, 0, $w, $h)
  $g.Dispose(); $img.Dispose()
  $ep = New-Object System.Drawing.Imaging.EncoderParameters(1)
  $ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]75)
  $out = Join-Path $Dst $Map[$k]
  $bmp.Save($out, $enc, $ep)
  $bmp.Dispose()
  Write-Output ('saved ' + $Map[$k])
  $added += $out
}

if ($added.Count -eq 0) { Write-Output 'нет файлов'; exit 1 }

git -C 'C:\Projects\gothic-ai-sandbox' add -- (@($added | ForEach-Object { $_.Replace('C:\Projects\gothic-ai-sandbox\', '').Replace('\', '/') }))
Write-Output '--- git add done ---'
git -C 'C:\Projects\gothic-ai-sandbox' commit -m $CommitMsg
git -C 'C:\Projects\gothic-ai-sandbox' push origin arena/0d913fbb-gothic-ai-sandbox
Write-Output ('--- push rc=' + $LASTEXITCODE)
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Output 'OK'
