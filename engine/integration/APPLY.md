# Как подключить наш слой к сборке OpenGothic

Сборка на ПК: `C:\Users\Creative\gothic-ai-dev\OpenGothic-upstream` (исходники),
`C:\Users\Creative\gothic-ai-dev\OpenGothic-build2` (каталог сборки).

## 1. Файлы

```
engine/integration/gothic_ai_dev.h    -> common/ai/gothic_ai_dev.h
engine/integration/gothic_ai_dev.cpp  -> common/ai/gothic_ai_dev.cpp
engine/integration/bridge_net.h       -> common/ai/bridge_net.h
engine/integration/bridge_net.cpp     -> common/ai/bridge_net.cpp
engine/integration/bridge_game.h      -> common/ai/bridge_game.h
engine/integration/bridge_game.cpp    -> common/ai/bridge_game.cpp
engine/integration/player_input.h     -> common/ai/player_input.h
engine/integration/player_input.cpp   -> common/ai/player_input.cpp
engine/integration/game_shot.h        -> common/ai/game_shot.h
engine/integration/game_shot.cpp      -> common/ai/game_shot.cpp
```

`game_shot.*` — съёмка кадра окна для проверки «что видит человек»
(`-bridge-shot <файл.png>`). Почему такой путь: `PrintWindow` на Vulkan-окне
отдаёт белый прямоугольник, `CopyFromScreen` ловит верхнее окно (у агента —
консоль). Работает через `BitBlt` на GDI-совместимом бэкенде, поэтому кадр
снимают после запуска с `-dx12`.

`player_input.*` — поле ввода реплики игрока (шаг ③, см. `docs/PLAYER_INPUT.md`).
Список для копирования продублирован в `tools/dev/update-upstream.ps1`; новый
файл слоя надо добавить в оба места, иначе он не попадёт в сборку на ПК.

`CMakeLists.txt` править не нужно: `file(GLOB_RECURSE OPENGOTHIC_SOURCES
"common/*.h" "common/*.cpp")` подхватывает новые файлы сам, но только при
повторной конфигурации — после копирования нужно один раз прогнать `cmake` по
существующему каталогу сборки.

## 2. Правки движка — две строки в `game/main.cpp` и одна в `common/gothic.cpp`

```diff
 #include "commandline.h"
+#include "ai/gothic_ai_dev.h"
@@
   Gothic               gothic;
+  GothicAi::initFromCommandLine();
   GameMusic            music;
```

И один вызов в тике — единственное место, откуда можно безопасно отложенно
сохраняться (save делает снимок кадра через `device.readPixels`, поэтому
из отдельного потока он роняет игру):

```diff
 #include "gothic.h"
+#include "ai/gothic_ai_dev.h"
@@
 void Gothic::tick(uint64_t dt) {
+  GothicAi::onTick();
   if(pendingChapter){
```

Больше ничего не меняется: всё остальное — подписка на существующий
`Gothic::onWorldLoaded` внутри `gothic_ai_dev.cpp`.

## 3. Ключи, которые появляются после сборки

| ключ | что делает |
|---|---|
| `-devready <path>` | пишет JSON-маркер, когда мир загружен (вместо `sleep`) |
| `-devtp <waypoint>` | переносит героя на вейпоинт сразу после загрузки |
| `-devpos x y z` | переносит героя в точку |
| `-devsave [сек]` | сохраняет игру через N секунд после загрузки (по умолчанию 5) |
| `-devexit [сек]` | закрывает игру через N секунд (для авто-тестов) |

Пример автопрогона:

```
Gothic2Notr.exe -g <копия> -w WORLD.ZEN -window -nomenu ^
  -devready C:\tmp\ready.json -devtp OCC_GATE_OUTSIDE -devexit 90
```

Появился `ready.json` — мир готов, герой уже на точке, ждать вслепую не нужно.
