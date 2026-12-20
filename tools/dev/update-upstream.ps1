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
  [string]$Root      = "$env:USERPROFILE\gothic-ai-dev",
  [string]$Repo      = '',            # по умолчанию корень этого checkout
  [string]$Upstream  = '',            # по умолчанию $Root\OpenGothic-upstream
  [string]$BuildDir  = '',            # по умолчанию $Root\OpenGothic-build2
  [string]$Branch    = 'gothic-ai-work',
  [int]   $SmokeSec  = 60,
  [switch]$Check,
  [switch]$Apply,
  [switch]$Rollback,
  [switch]$Force        # применять, даже если у upstream нет новых коммитов
)

$ErrorActionPreference = 'Stop'
if(-not $Repo)     { $Repo     = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path }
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
  # В обычной рутине NPC не должен разворачиваться к игроку только из-за
  # близости или пробега мимо. Во время боя, разговора и адресного приветствия
  # поворот остаётся штатным.
  @{ Id='ambient_lookat'; File='common\game\gamescript.cpp';
     Anchor='void GameScript::ai_lookatnpc(std::shared_ptr<zenkit::INpc> selfRef, std::shared_ptr<zenkit::INpc> npcRef) {';
     Marker='// gothic-ai: hook ambient_lookat';
     Code='  auto* gothicLookTarget = findNpc(npcRef); auto* gothicLookSelf = findNpc(selfRef); if(gothicLookSelf!=nullptr && gothicLookTarget!=nullptr && !GothicAi::allowAmbientNpcTurn(*gothicLookSelf,*gothicLookTarget)) return;' },
  @{ Id='ambient_turn'; File='common\game\gamescript.cpp';
     Anchor='void GameScript::ai_turntonpc(std::shared_ptr<zenkit::INpc> selfRef, std::shared_ptr<zenkit::INpc> npcRef) {';
     Marker='// gothic-ai: hook ambient_turn';
     Code='  auto* gothicTurnTarget = findNpc(npcRef); auto* gothicTurnSelf = findNpc(selfRef); if(gothicTurnSelf!=nullptr && gothicTurnTarget!=nullptr && !GothicAi::allowAmbientNpcTurn(*gothicTurnSelf,*gothicTurnTarget)) return;' },
  # Клавиатура, пока открыто поле ввода реплики. Без этого набор текста
  # открывал инвентарь и паузу: буквы уходили и в поле, и в горячие клавиши.
  @{ Id='keys'; File='common\mainwindow.cpp';
     Anchor='void MainWindow::keyDownEvent(KeyEvent &event) {';
     Marker='// gothic-ai: hook keys';
     Code='  if(GothicAi::onWindowKey(event)) { return; }' },
  # Отпускание клавиши — ВТОРОЙ путь движка. Меню (Esc) и инвентарь в
  # `MainWindow::keyUpEvent` открываются именно здесь, при отпускании. Без
  # этого хука нажатие мы съедали, а отпускание открывало меню — отсюда и
  # «Esc не закрывает диалог», и «во время набора открываются окна».
  @{ Id='keys_up'; File='common\mainwindow.cpp';
     Anchor='void MainWindow::keyUpEvent(KeyEvent &event) {';
     Marker='// gothic-ai: hook keys_up';
     Code='  if(GothicAi::onWindowKeyUp(event)) { return; }' },
  @{ Id='main'; File='game\main.cpp';
     Anchor='  Gothic               gothic;';
     Marker='// gothic-ai: hook main';
     Code='  GothicAi::initFromCommandLine();' }
)

function Say([string]$msg, [string]$color = 'Gray') { Write-Host $msg -ForegroundColor $color }
function Fail([string]$msg) { Say "СТОП: $msg" 'Red'; exit 1 }

function Invoke-Git([string[]]$argv, [string]$Where) {
  # НЕ `2>&1`. git пишет прогресс и обычные сообщения в stderr, PowerShell 5.1
  # с `$ErrorActionPreference='Stop'` считает первую же такую строку
  # ошибкой — и скрипт падал на успешном `checkout -B` («Reset branch» в
  # stderr, код возврата 0). Из-за этого переклейка хуков не работала вовсе:
  # ветка сбрасывалась, а сборка не запускалась.
  # Без `2>&1` вообще. PowerShell 5.1 с `$ErrorActionPreference='Stop'` делает
  # ошибку из первой строки stderr, даже когда код возврата 0 и это обычное
  # сообщение git («Reset branch ...»). Проверено трижды на ПК: `2>&1` в любом
  # виде роняет скрипт на успешном checkout, а фильтр по типу записи не успевает
  # сработать. Поэтому stderr отбрасывается, а при реальном коде возврата
  # текст ошибки берётся отдельным вызовом.
  # $ErrorActionPreference='Stop' (стоит в начале скрипта ради падений на
  # файлах) делает исключение из ЛЮБОЙ строки stderr — в том числе когда git
  # пишет туда «Reset branch 'gothic-ai-work'» при успешном checkout и код
  # возврата 0. Из-за этого переклейка хуков не работала вообще: скрипт
  # умирал на переключении ветки. Здесь ожидаемо «шумный» git, поэтому
  # строгий режим снимается только на время вызова, а ошибка определяется по
  # коду возврата, как и положено.
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    $out  = & git -C $Where @argv 2>&1
    $code = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prevEap
  }
  if($code -ne 0) { Fail ("git " + ($argv -join ' ') + "`n" + ($out -join "`n")) }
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
  # `-c core.quotepath=false`: иначе git экранирует кириллицу в путях, и
  # PowerShell 5.1 превращает это в мусор в сообщении об ошибке.
  $prev = (Invoke-Git @('-c','core.quotepath=false','rev-parse','--short','gothic-ai-work@{1}') $Upstream) -join ''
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
  # База переклейки — ЗАФИКСИРОВАННЫЙ коммит из engine/upstream_pin.json, а не
  # origin/master. Живой случай 2026-12-13: ветка ушла на свежий master (ветка
  # upstream переименована, master отстал на 8 коммитов, история переписана),
  # и сборка перестала совпадать с тем, что проверено и вшито в пин.
  $pinFile = Join-Path $Repo 'engine\upstream_pin.json'
  $base = 'origin/master'
  if(Test-Path $pinFile) {
    $pin = Get-Content $pinFile -Raw | ConvertFrom-Json
    if($pin.commit) {
      # Проверка без редиректа в подвыражении: PowerShell 5.1 его не разбирает
      # («неверный токен '2>'»). Вывод гасим присваиванием, код читаем сразу.
      $probe  = & git -C $Upstream rev-parse --verify --quiet "$($pin.commit)^{commit}"
      $hasPin = ($LASTEXITCODE -eq 0) -and ($probe -ne $null)
      if($hasPin) { $base = $pin.commit; Say "база: пин $($pin.commit.Substring(0,8)) из upstream_pin.json" 'Cyan' }
      else { Fail "пина $($pin.commit.Substring(0,8)) нет в клоне; не переключаюсь на другую версию" }
    }
  }
  Say "переключаюсь на ветку $Branch от $base" 'Cyan'
  # Никогда не стираем локальную работу движка. -Force разрешает повторную
  # сборку, но НЕ означает согласия на потерю изменений.
  $dirty = @(Invoke-Git @('status','--porcelain','--untracked-files=normal') $Upstream)
  if($dirty.Count -gt 0) { Fail 'клон движка содержит изменения; сохраните их перед переклейкой. Ничего не сброшено.' }
  Invoke-Git @('checkout','-B',$Branch,$base) $Upstream | Out-Null

  foreach($h in $HOOKS) {
    $path = Join-Path $Upstream $h.File
    if(-not (Test-Path $path)) { Fail "нет файла $($h.File) — upstream переставил файлы, правь скрипт" }
    $text = Get-Content $path -Raw -Encoding UTF8

    if($text.Contains($h.Marker)) {
      # Маркер есть, но код под ним мог устареть: хук мы уже правили
      # (inputCaptured -> onWindowKey). Сверяем строку после маркера с
      # ожидаемым кодом и переписываем её, если различается.
      # Комментарий-метка стоит отдельной строкой, а вызов — следующей. Ищем
      # маркер вместе с завершающим переводом строки: иначе «строка после
      # маркера» — это остаток комментария, сравнение с кодом всегда даёт
      # «устарело», и вызов вставляется ещё раз в ТУ ЖЕ строку. Проверено на
      # ПК: в gamescript.cpp получилось два вызова подряд, а сборка с
      # -Werror=misleading-indentation встала.
      $mi     = $text.IndexOf($h.Marker)
      $lineStart = $text.LastIndexOf("`n", $mi)
      $lineStart = if($lineStart -lt 0) { 0 } else { $lineStart + 1 }
      $lineEnd   = $text.IndexOf("`n", $mi)
      $lineEnd   = if($lineEnd -lt 0) { $text.Length } else { $lineEnd }
      $nextStart = if($lineEnd -lt $text.Length) { $lineEnd + 1 } else { $lineEnd }
      $nextEnd   = $text.IndexOf("`n", $nextStart)
      $nextEnd   = if($nextEnd -lt 0) { $text.Length } else { $nextEnd }
      $next      = $text.Substring($nextStart, $nextEnd - $nextStart)
      if($next.Trim() -eq $h.Code.Trim()) { Say "  $($h.Id): уже на месте"; continue }
      Say "  $($h.Id): код хука устарел — переписываю" 'Yellow'
      $head = $text.Substring(0, $nextStart)
      $tail = if($nextEnd -lt $text.Length) { $text.Substring($nextEnd) } else { '' }
      $text = $head + "  " + $h.Code + $tail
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
    # include — один раз на файл, и ОТДЕЛЬНОЙ строкой перед первым #include.
    # Раньше он вставлялся в середину слова: `IndexOf('#include')` попадает в
    # первый символ директивы, и получалось `#include "ai/..."#include ...` —
    # компилятор ругался на «extra tokens at end of #include directive».
    if($text -notmatch [regex]::Escape('ai/gothic_ai_dev.h')) {
      $firstInc = $text.IndexOf('#include')
      if($firstInc -lt 0) { Fail "нет ни одного #include в $($h.File)" }
      $lineStartInc = $text.LastIndexOf("`n", $firstInc)
      $lineStartInc = if($lineStartInc -lt 0) { 0 } else { $lineStartInc + 1 }
      $inc = "#include `"ai/gothic_ai_dev.h`"`r`n"
      $text = $text.Insert($lineStartInc, $inc)
    }
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
    Say "  $($h.Id): вставлен" 'Green'
  }

  # Проверка после переклейки: битая директива не должна дойти до компилятора.
  # Ошибка «extra tokens at end of '#include' directive» стоит минуты сборки,
  # а ловится одной строкой здесь.
  foreach($h in $HOOKS) {
    $path = Join-Path $Upstream $h.File
    $line = (Get-Content $path -Encoding UTF8 | Where-Object { $_ -match 'gothic_ai_dev\.h.*#include' })
    if($line) { Fail "после переклейки в $($h.File) склеенная директива: $line" }
    if(-not ((Get-Content $path -Encoding UTF8) -match [regex]::Escape('#include "ai/gothic_ai_dev.h"'))) {
      Fail "в $($h.File) нет include нашего заголовка — переклейка не сработала"
    }
  }
  Say '  проверка вставок: директива include отдельной строкой' 'Green'

  # --- 2b. линковка ws2_32 (bridge_net) ------------------------------------
  # Наш `bridge_net.cpp` работает с сокетами. Под MSVC ссылку даёт
  # `#pragma comment(lib,"ws2_32.lib")` в самом файле, а MinGW прагму
  # игнорирует — и линковка требует ws2_32 явно, иначе
  # `undefined reference to __imp_send/__imp_recv/__imp_select`. Проверено на
  # ПК 2026-12-13: скрипт собирал объектники, а падал на линковке, потому что
  # этот шаг потерялся при переписывании скрипта (был в `7eb0abf`).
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
  foreach($f in 'gothic_ai_dev.h','gothic_ai_dev.cpp','bridge_net.h','bridge_net.cpp','bridge_game.h','bridge_game.cpp','player_input.h','player_input.cpp',
            'game_shot.h','game_shot.cpp','line_board.h','line_board.cpp','key_capture.h','engine_json.cpp') {
    Copy-Item (Join-Path $src $f) $dst -Force
  }
  Say "  наш слой скопирован в common\ai" 'Green'

  # --- 4. сборка -----------------------------------------------------------
  Say ''
  Say 'повторная конфигурация (CMake GLOB не видит новые файлы без неё)' 'Cyan'
  # cmake/ninja пишут предупреждения в stderr, и при $ErrorActionPreference=Stop
  # это ошибка ещё до проверки кода возврата: «CMake Warning (deprecated)» ронял
  # скрипт на успешной конфигурации. Тот же приём, что в Invoke-Git: строгий
  # режим снимается вокруг внешней команды, успех определяется кодом возврата.
  $prevEap2 = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    & cmake -S $Upstream -B $BuildDir -G Ninja -DCMAKE_BUILD_TYPE=Release 2>&1 | Select-Object -Last 3 | ForEach-Object { Say "  $_" }
  } finally { $ErrorActionPreference = $prevEap2 }
  if($LASTEXITCODE -ne 0) { Fail 'cmake не прошёл' }

  Say 'сборка…' 'Cyan'
  $t0 = Get-Date
  $prevEap3 = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    & cmake --build $BuildDir 2>&1 | Select-Object -Last 15 | ForEach-Object { Say "  $_" }
  } finally { $ErrorActionPreference = $prevEap3 }
  if($LASTEXITCODE -ne 0) { Fail 'сборка не прошла: смотри ошибки выше (это штатный сигнал — upstream сменил API)' }
  Say ("  собрано за {0:N0} с" -f ((Get-Date) - $t0).TotalSeconds) 'Green'

  # --- 5. smoke ------------------------------------------------------------
  Say ''
  Say 'smoke: игра + мост' 'Cyan'
  $prevEap4 = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    & (Join-Path $Repo 'tools\dev\update-upstream-smoke.ps1') -Root $Root -BuildDir $BuildDir -Sec $SmokeSec
  } finally { $ErrorActionPreference = $prevEap4 }
  if($LASTEXITCODE -ne 0) { Fail 'smoke не прошёл — смотри вывод выше. Откат: -Rollback' }

  Say ''
  Say 'ГОТОВО. Не забудь: обнови пин upstream в docs/ENVIRONMENT.md и строку в журнале docs/ENGINE_UPGRADE.md' 'Green'
  exit 0
}

Say ''
Say 'укажи -Check, -Apply или -Rollback'
exit 2
