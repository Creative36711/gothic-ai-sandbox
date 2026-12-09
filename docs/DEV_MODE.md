# Быстрый цикл разработки в игре

Цель: от «правка» до «увидел результат в игре» — минута, а не пять. Всё ниже
проверено на ПК, а не взято из документации движка.

## Копии игры

| путь | что это |
|---|---|
| `C:\Games\Gothic II` | оригинал, **не трогаем** |
| `C:\Users\Creative\gothic-ai-dev\g2-g1mod` | копия + польский порт G1 in G2 |
| `C:\Users\Creative\gothic-ai-dev\g2-g1mod-ru` | то же + руссификатор и озвучка (`G1-G2-rus.zip`) |

Русская версия — рабочая: журнал скриптов пишет «Стражник у ворот(829)»,
«Вор(831)» вместо польских имён.

## Запуск

```
Gothic2Notr.exe -g <копия> -game:<копия>\System\Port.ini -w WORLD.ZEN -devmode -window -nomenu
```

* `-w WORLD.ZEN` — сразу Долина. **Обязателен**: ключ `World` из `Port.ini`
  движок не применяет и без `-w` стартует `newworld.zen` (башня Ксардаса).
  Это известный дефект, см. `docs/STAGE2_PORT.md`.
* `-devmode` — включает Marvin: консоль и отладочные клавиши.
* `-nomenu` — без главного меню.

Готовый скрипт: `C:\Users\Creative\gothic-ai-dev\run-dev.bat`.

## Катсцены выключены совсем

В `Gothic.ini` рядом с исполняемым файлом:

```ini
[GAME]
scaleVideos=-1
```

`VideoWidget::pushVideo` при `scaleVideos<0` выходит сразу — ни интро, ни
главы, ни финальных роликов. Это дешевле, чем вырезать `.bik` из `_work`
(там же лежат ролики, которые движок может открыть при переходах).

## Телепорт вместо ходьбы

Консоль Marvin открывается **F2** и принимает команды:

| команда | что делает |
|---|---|
| `goto waypoint <NAME>` | герой на вейпоинт WayNet (`OCC_GATE_OUTSIDE`, `CASTLE`, `PSI_START`, …) |
| `goto pos <x> <y> <z>` | точные координаты |
| `goto vob <class> <id>` | к объекту |
| `cheat god` / `cheat full` / `kill` | режимы отладки |
| `set time <h> <m>` | время суток |
| `ztimer multiplyer <f>` | ускорение игрового времени |
| `toggle frame` | счётчик кадров |
| `p %v` | значение скриптовой переменной |

Имена вейпоинтов лежат в репозитории: `worlds/valley_of_mines/waypoints.json`
(2784 точки) и полная топология — `worlds/valley_of_mines/waynet.txt.gz`.

## Отправка команд из релея

`tools/dev/console.ps1` (копия на ПК — `C:\Users\Creative\gothic-ai-dev\dev\console.ps1`):

```powershell
. C:\Users\Creative\gothic-ai-dev\dev\console.ps1
Invoke-DevTeleport 'OCC_GATE_OUTSIDE'     # goto waypoint
Invoke-DevPos 1234.5 0 5678.9              # goto pos
Send-DevCommand 'cheat god'
```

Как это работает: `ShowWindow(SW_RESTORE)` → `BringWindowToTop` +
`SetForegroundWindow` → `F2` → посимвольный ввод → `Enter` → `F2`.

Важная деталь, найденная опытом: **консоль принимает только юникод-события**.
`keybd_event` с `KEYEVENTF_UNICODE` (vk=0, scan=символ) работает,
а обычные VK-коды (`VkKeyScan` + `keybd_event`) — нет: обработчик консоли
читает `KeyEvent.code` (символ), а не `KeyEvent.key`. Игровые хоткеи при этом
на VK работают, поэтому легко обмануться: буквы «доходят» до игры (открывают
журнал заданий), но не до консоли. `SendKeys` не годится вовсе.

Второе: **F2 не открывает консоль, пока идёт диалог** — сначала закройте его
Esc. Иначе набранный текст уйдёт в игру как хоткеи.

Проверено вживую: `goto waypoint CASTLE` открывает консоль, набирается,
исполняется, герой оказывается у замка.

## Скриншоты

`PrintWindow(hwnd, hdc, 2)` в `System.Drawing.Bitmap`, затем
`ShowWindow(hwnd, 6)` — свернуть. Свёрнутое окно даёт чёрный кадр, поэтому
перед съёмкой обязателен `ShowWindow(hwnd, 9)`.

## Ключи нашей сборки (патч движка, `engine/integration/gothic_ai_dev.*`)

После сборки с патчем (см. `engine/integration/APPLY.md`) доступны:

| ключ | что делает |
|---|---|
| `-devready <path>` | пишет JSON-маркер, когда мир загружен — вместо `sleep` |
| `-devtp <waypoint>` | переносит героя на вейпоинт сразу после загрузки |
| `-devpos x y z` | переносит героя в точку |
| `-devsave [сек]` | сохраняет игру через N секунд (по умолчанию 5) |
| `-devexit [сек]` | закрывает игру через N секунд — для авто-прогонов |

Пример: `-devready C:\tmp\ready.json -devtp OCC_GATE_OUTSIDE -devexit 90`.
Это убирает и клавиатуру, и ожидание «на глазок».

## Быстрый старт без вступления (замерено)

Мир грузится **11 секунд** — прежние 150 секунд были слепым ожиданием в логе, а
не реальной загрузкой. Готовность ловим файлом-маркером:

```
run-devgame.ps1 -DevSave 5 -DevExit 90      # -> ready_s=11
```

Сохранить игру сразу после загрузки нельзя: `MainWindow::saveGame` выходит без
сохранения, пока открыт диалог (`if(dialogs.isActive()) return;`), а на старте
висело вступление Диего. Поэтому порядок такой:

```
run-devgame.ps1 -Teleport OCC_GATE_OUTSIDE -DevSave 8 -DevExit 120
# -> save_slot_0.sav (7.9 МБ) в каталоге процесса (opengothic\)
```

Телепорт уводит героя от Диего, вступление не запускается, сохранение проходит.
Дальше игра стартует **сразу в Колонии**:

```
run-devgame.ps1 -LoadQuick     # = -save q, ready_s=11
```

То же руками:

```
Gothic2Notr.exe -g <копия> -game:<копия>\System\Port.ini -save q -window
```

`-save q` — штатный ключ движка (`commandline.cpp`): грузит `save_slot_0.sav из
текущего каталога, меню и вступление пропускаются. Сохранение пишется туда же,
где лежит exe, — то есть `OpenGothic-build2\opengothic\save_slot_0.sav`.

## Что ещё стоит добавить в движок

1. `-devtp <waypoint>` и `-devpos x y z` — уже сделано в патче выше.
2. `-devskipdialogs` — автопрокрутка диалогов (сейчас помогает только Enter).
3. `-devtime <h:m>` — сразу нужное время суток, чтобы не ждать смены распорядков.
4. Команды протокола `teleport_hero`, `set_game_time` — те же действия, но из
   режиссёра, без консоли.
5. `-devlog <path>` — журнал только наших событий (фокус NPC, реплики, команды)
   вместо 1,3 МБ zspy-шума.
