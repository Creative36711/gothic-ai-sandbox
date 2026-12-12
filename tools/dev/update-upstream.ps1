<#
  Обновление upstream OpenGothic: посмотреть / применить / откатить.

  Правила и почему именно так — docs/ENGINE_UPGRADE.md. Коротко:
  у нас две вставки-хука в чужом коде, всё остальное — подписки на сигналы.
  Скрипт не «делает всё и потом смотрит»: на первом же расхождении стоп.

    .\tools\dev\update-upstream.ps1 -Check      # только показать, ничего не трогать
    .\tools\dev\update-upstream.ps1 -Apply      # обновить, переклеить хуки, собрать, smoke
    .\tools\dev\update-upstream.ps1 -Rollback   # вернуть прошлую рабочую ветку

  Требует: git, cmake/ninja из VS BuildTools, собранный один раз движок.
#>
[CmdletBinding(DefaultParameterSetName = 'Check')]
param(
  [string]$Root      = 'C:\Users\Creative\gothic-ai-dev',
  [string]$Repo      = '',            # по умолчанию $Root\gothic-ai-sandbox
  [string]$Upstream  = '',            # по умолчанию $Root\OpenGothic-upstream
  [string]$BuildDir  = '',            # по умолчанию $Root\OpenGothic-build2
  [string]$Branch    = 'gothic-ai-work',
  [string]$Game      = '',            # папка ресурсов для smoke (иначе дефолт скрипта)
  [int]   $SmokeSec  = 60,
  [switch]$Check,
  [switch]$Apply,
  [switch]$Rollback,
  [switch]$Force,       # применять, даже если у upstream нет новых коммитов
  [switch]$NoSmoke     # собрать без прогона игры (smoke — отдельной задачей)
)

# Continue: stderr cmake/git (предупреждения) при Stop — исключение и обрыв
# сборки. rc-проверки и Fail() в скрипте явные.
$ErrorActionPreference = 'Continue'
if(-not $Repo)     { $Repo     = Join-Path $Root 'gothic-ai-sandbox' }
if(-not $Upstream) { $Upstream = Join-Path $Root 'OpenGothic-upstream' }
if(-not $BuildDir) { $BuildDir = Join-Path $Root 'OpenGothic-build2' }

# Якоря вставок. Якорь — это точный текст строки, ПОСЛЕ которой ставится вызов.
# Если якорь не найден, скрипт падает с текстом ожидаемой строки: это сигнал,
# что upstream переписал функцию, а не повод «вставить как-нибудь».
$HOOKS = @(
  @{ Id='tick'; File='common\gothic.cpp';
     Anchor='void Gothic::tick(uint64_t dt) {';
     Marker='// gothic-ai: hook tick';
     Code='  GothicAi::onTick();' },
  @{ Id='dialog'; File='common\ui\dialogmenu.cpp';
     Anchor='void DialogMenu::openPipe(Npc &player, Npc &npc, AiOuputPipe *&out) {';
     Marker='// gothic-ai: hook dialog';
     Code='  if(GothicAi::takeDialog(player,npc,out)) return;' },
  # Разговор с NPC. Рельсы режем здесь, на входе: `startDialog` запускает
  # скриптовый info-диалог (меню + `КОНЕЦ`), а нам нужен наш разговор.
  @{ Id='talk'; File='common\game\playercontrol.cpp';
     Anchor='    if((state&BS_MAX)!=BS_NONE)';
     Marker='// gothic-ai: hook talk';
     Code='    if(GothicAi::playerTalk(other)) return true;' },
  # `AI_ProcessInfos` — единственная дверь, через которую скрипт начинает
  # разговор. Закрываем её здесь: info-диалога не существует, а NPC всё равно
  # зовёт режиссёра через `npcWantsTalk`.
  @{ Id='talk_rails'; File='common\game\gamescript.cpp';
     Anchor='    aiOutOrderId=0;';
     Marker='// gothic-ai: hook talk_rails';
     Code='    if(npc!=nullptr && GothicAi::npcWantsTalk(*npc)) return;' },
  # Клавиатура, пока открыто поле ввода реплики. Без этого набор текста
  # открывал инвентарь и паузу: буквы уходили и в поле, и в горячие клавиши.
  @{ Id='keys'; File='common\mainwindow.cpp';
     Anchor='void MainWindow::keyDownEvent(KeyEvent &event) {';
     Marker='// gothic-ai: hook keys';
     Code='  if(GothicAi::onWindowKey(event)) { return; }' },
  @{ Id='main'; File='game\main.cpp';
     Anchor='  Gothic               gothic;';
     Marker='// gothic-ai: hook main';
     Code='  GothicAi::initFromCommandLine();' }
)

function Say([string]$msg, [string]$color = 'Gray') { Write-Host $msg -ForegroundColor $color }
function Fail([string]$msg) { Say "СТОП: $msg" 'Red'; exit 1 }

function Invoke-Git([string[]]$argv, [string]$Where) {
  $out = & git -C $Where @argv 2>&1
  if($LASTEXITCODE -ne 0) { Fail ("git " + ($argv -join ' ') + "`n" + ($out -join "`n")) }
  return $out
}

# --- 0. проверки окружения ---------------------------------------------------
if(-not (Test-Path $Upstream)) { Fail "нет $Upstream (клон upstream не найден)" }
if(-not (Test-Path $Repo))     { Fail "нет $Repo" }

$curBranch = (Invoke-Git @('rev-parse','--abbrev-ref','HEAD') $Upstream) -join ''
$curSha    = (Invoke-Git @('rev-parse','--short','HEAD') $Upstream) -join ''
Say "upstream: $curBranch @ $curSha"

# --- Rollback ----------------------------------------------------------------
if($Rollback) {
  $prev = (Invoke-Git @('rev-parse','--short','gothic-ai-work@{1}') $Upstream) -join ''
  if(-not $prev) { Fail 'нет предыдущего состояния ветки gothic-ai-work' }
  Say "откат на $prev" 'Yellow'
  Invoke-Git @('checkout','-B',$Branch,$prev) $Upstream | Out-Null
  Say 'ВНИМАНИЕ: исходники откатены, но build2 не пересобран. Прогони -Apply заново.' 'Yellow'
  exit 0
}

# --- 1. что приходит ---------------------------------------------------------
Invoke-Git @('fetch','--quiet','origin') $Upstream | Out-Null
$log = & git -C $Upstream log --oneline "HEAD..origin/master" 2>&1
$count = (& git -C $Upstream rev-list --count "HEAD..origin/master" 2>&1) -join ''

Say ''
if($count -eq '0') {
  if(-not $Force) { Say 'новых коммитов нет — обновлять нечего (для пересборки слоя: -Force)' 'Green'; exit 0 }
  Say '-Force: коммитов у upstream нет, но слой и хуки применяю заново' 'Yellow'
}
Say "новых коммитов: $count" 'Cyan'
$log | Select-Object -First 25 | ForEach-Object { Say "  $_" }
if([int]$count -gt 25) { Say "  … и ещё $([int]$count - 25)" }

# Трогает ли upstream наши больные файлы — это первое, что надо знать.
Say ''
Say 'затронуты ли файлы, куда мы вставляем хуки:' 'Cyan'
foreach($h in $HOOKS) {
  $n = (& git -C $Upstream rev-list --count "HEAD..origin/master" -- $h.File 2>&1) -join ''
  $mark = if($n -eq '0') { 'не трогали' } else { "коммитов: $n" }
  Say ("  {0,-22} {1}" -f $h.File, $mark) $(if($n -eq '0') { 'Green' } else { 'Yellow' })
}

if($Check) { Say ''; Say '-Check: больше ничего не делаю'; exit 0 }

# --- 2. ветка и переклейка хуков --------------------------------------------
if($Apply) {
  Say ''
  if($Force) {
    # -Force = «применить слой к текущему состоянию upstream»: на пине
    # cold-start (новый клон) или когда пересборка нужна без апдейта.
    # Checkout на origin/master здесь увёл бы с проверенного пина.
    Say '-Force: upstream не переключаю, работаю с текущим состоянием' 'Yellow'
  } else {
    Say "переключаюсь на ветку $Branch от origin/master" 'Cyan'
    Invoke-Git @('checkout','-B',$Branch,'origin/master') $Upstream | Out-Null
  }

  # Сброс к пину: хуки и копирование применяются СВЕЖО каждый прогон.
  # Без этого повторный -Apply (или retry после сбоя сборки) вставляет вызовы
  # повторно: строки хуков удваивались, include склеивался с соседним.
  Invoke-Git @('checkout','--','.') $Upstream | Out-Null

  foreach($h in $HOOKS) {
    $path = Join-Path $Upstream $h.File
    if(-not (Test-Path $path)) { Fail "нет файла $($h.File) — upstream переставил файлы, правь скрипт" }
    $text = Get-Content $path -Raw -Encoding UTF8

    if($text.Contains($h.Marker)) {
      # Маркер есть, но код под ним мог устареть: хук мы уже правили
      # (inputCaptured -> onWindowKey). Сверяем строку после маркера с
      # ожидаемым кодом и переписываем её, если различается.
      $mi     = $text.IndexOf($h.Marker)
      $after  = $text.Substring($mi + $h.Marker.Length)
      # Маркер кончается строкой: without этого $cur="\r" (CRLF) и путь
      # «переписываю» срабатывал каждый прогон, вставляя код хука снова.
      $after  = $after -replace '^\r?\n',''
      $nl     = $after.IndexOf("`n")
      $cur    = if($nl -ge 0) { $after.Substring(0, $nl) } else { $after }
      $cur    = $cur.TrimEnd("`r")
      if($cur.Contains($h.Code.Trim())) { Say "  $($h.Id): уже на месте"; continue }
      Say "  $($h.Id): код хука устарел — переписываю" 'Yellow'
      $head   = $text.Substring(0, $mi + $h.Marker.Length)
      $tail   = if($nl -ge 0) { $after.Substring($nl + 1) } else { '' }
      $text   = $head + "`r`n  " + $h.Code + "`r`n" + $tail
      [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
      continue
      }

    # Хук мог быть вставлен руками, до появления меток. Тогда вызов уже есть, и
    # вторая вставка дала бы двойной GothicAi::onTick() в тике — это не «шум»,
    # а удвоенная частота снимков. Поэтому проверяем сам вызов.
    if($text.Contains($h.Code.Trim())) {
      Say "  $($h.Id): вызов уже есть без метки — добавляю метку, второй раз не вставляю" 'Yellow'
      $ci = $text.IndexOf($h.Code.Trim())
      $text = $text.Insert($ci, "  $($h.Marker)`r`n  ")
      [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
      continue
    }

    $idx = $text.IndexOf($h.Anchor)
    if($idx -lt 0) {
      Fail ("не нашёл якорь для хука $($h.Id).`n" +
            "ожидалась строка: $($h.Anchor)`n" +
            "файл: $($h.File)`n" +
            'Похоже, upstream переписал это место. Посмотри diff и обнови якорь в скрипте, ' +
            'а не вставляй «на глаз».')
    }
    $insertAt = $idx + $h.Anchor.Length
    $patch = "`r`n  " + $h.Marker + "`r`n" + $h.Code
    $text = $text.Insert($insertAt, $patch)
    # include — один раз на файл
    if($text -notmatch [regex]::Escape('ai/gothic_ai_dev.h')) {
      $firstInc = $text.IndexOf('#include')
      if($firstInc -lt 0) { Fail "нет ни одного #include в $($h.File)" }
      # Свой перевод строки ПОСЛЕ вставки: старый include должен начать новую
      # строку. Склейка "#include "a.h"#include "b.h"" — лишние токены при -Werror.
      $text = $text.Insert($firstInc, ('#include "ai/gothic_ai_dev.h"' + "`r`n"))
    }
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
    Say "  $($h.Id): вставлен" 'Green'
  }

  # ws2_32 для bridge_net (Winsock): у пина CMake в WIN32-ветке линкует
  # только shlwapi DbgHelp, а #pragma comment понимает лишь MSVC — MinGW
  # падал на __imp_select/recv/send/closesocket. Сброс перед хуками (выше)
  # возвращает CMakeLists к пину, вставка каждый прогон свежая.
  $cmPath = Join-Path $Upstream 'CMakeLists.txt'
  $cmText = [System.IO.File]::ReadAllText($cmPath)
  $cmOld  = 'target_link_libraries(${PROJECT_NAME} shlwapi DbgHelp)'
  $cmNew  = 'target_link_libraries(${PROJECT_NAME} shlwapi DbgHelp ws2_32)'
  if($cmText.Contains($cmNew)) {
    Say '  CMakeLists: ws2_32 уже есть'
  } elseif($cmText.Contains($cmOld)) {
    [System.IO.File]::WriteAllText($cmPath, $cmText.Replace($cmOld, $cmNew), (New-Object System.Text.UTF8Encoding($false)))
    Say '  CMakeLists: + ws2_32 (bridge_net)' 'Green'
  } else {
    Fail 'не нашёл WIN32 target_link_libraries(shlwapi DbgHelp) в корневом CMakeLists — обнови скрипт'
  }

  # --- 3. наш слой в common/ai ---------------------------------------------
  $dst = Join-Path $Upstream 'common\ai'
  New-Item -ItemType Directory -Path $dst -Force | Out-Null
  $src = Join-Path $Repo 'engine\integration'
  foreach($f in 'gothic_ai_dev.h','gothic_ai_dev.cpp','bridge_net.h','bridge_net.cpp','bridge_game.h','bridge_game.cpp','engine_json.cpp','player_input.h','player_input.cpp',
            'game_shot.h','game_shot.cpp','line_board.h','line_board.cpp') {
    Copy-Item (Join-Path $src $f) $dst -Force
  }
  Say "  наш слой скопирован в common\ai" 'Green'

  # --- 4. сборка -----------------------------------------------------------
  Say ''
  Say 'повторная конфигурация (CMake GLOB не видит новые файлы без неё)' 'Cyan'
  # gcc16 против старого кода пина (rapidjson, gamemenu и т.п.).
  # ТОЛЬКО пер-warning -Wno-error=X: глобальный -Wno-error не работает —
  # target-овый -Werror идёт после CMAKE_CXX_FLAGS и переключает обратно,
  # а per-warning селектор поздний -Werror не отменяет.
  # Настоящие ошибки компиляции (синтаксис, нет файла) остаются ошибками.
  & cmake -S $Upstream -B $BuildDir -G Ninja -DCMAKE_BUILD_TYPE=Release "-DCMAKE_CXX_FLAGS=-Wno-error=deprecated-declarations -Wno-error=array-bounds -Wno-template-body" 2>&1 | Select-Object -Last 3 | ForEach-Object { Say "  $_" }
  if($LASTEXITCODE -ne 0) { Fail 'cmake не прошёл' }

  Say 'сборка…' 'Cyan'
  $t0 = Get-Date
  & cmake --build $BuildDir 2>&1 | Select-Object -Last 15 | ForEach-Object { Say "  $_" }
  if($LASTEXITCODE -ne 0) { Fail 'сборка не прошла: смотри ошибки выше (это штатный сигнал — upstream сменил API)' }
  Say ("  собрано за {0:N0} с" -f ((Get-Date) - $t0).TotalSeconds) 'Green'

  # --- 5. smoke ------------------------------------------------------------
  Say ''
  if($NoSmoke) {
    Say '-NoSmoke: прогон игры пропущен (запусти smoke отдельно)' 'Yellow'
  } else {
    Say 'smoke: игра + мост' 'Cyan'
    $smokeArgs = @('-Root', $Root, '-BuildDir', $BuildDir, '-Sec', "$SmokeSec")
    if($Game) { $smokeArgs += @('-Game', $Game) }
    & (Join-Path $Repo 'tools\dev\update-upstream-smoke.ps1') @smokeArgs
    if($LASTEXITCODE -ne 0) { Fail 'smoke не прошёл — смотри вывод выше. Откат: -Rollback' }
  }

  Say ''
  Say 'ГОТОВО. Не забудь: обнови пин upstream в docs/ENVIRONMENT.md и строку в журнале docs/ENGINE_UPGRADE.md' 'Green'
  exit 0
}

Say ''
Say 'укажи -Check, -Apply или -Rollback'
exit 2
