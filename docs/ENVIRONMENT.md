# Окружение: что реально есть на рабочей машине

Проверено через мост (`supabase-local-bridge`) 2026-12-08. Это не пожелания,
а факты — на них опирается `docs/PLAN.md`.

## Железо и ОС

| | |
|---|---|
| Хост | `DESKTOP-SSQ5QLF` (Windows 10 Pro 10.0.18362) |
| CPU | AMD FX-8320E, 8 ядер |
| RAM | 16 ГБ |
| GPU | NVIDIA GeForce GTX 1050 Ti |
| Диск C: | 207 ГБ свободно |

## Что установлено

| инструмент | статус |
|---|---|
| Visual Studio 2022 Community + BuildTools (MSBuild) | **есть** |
| `git` | есть (`C:\Program Files\Git`) |
| `python` 3.12 | есть |
| `node` | есть |
| `cmake`, `ninja` | **нет** — нужны для сборки OpenGothic |
| `ffmpeg`/`ffprobe` | нет — нужны для замера длительности TTS (сейчас проверка опциональна) |

`Gothic2Notr.exe` (OpenGothic, 498 МБ) уже собран и запускается: в
`log.txt` видно загрузку мира, `WayNet`, NPC и `LEAVE_GAME` по действию предмета.
То есть запуск игры через OpenGothic на этой машине **уже работает** — это
снимает главный риск.

## Игровые данные

```
C:\Games\Gothic II\          1.5 ГБ данных, System/G2 MDK на месте
  Data\Worlds.vdf             96 МБ   NEWWORLD, OLDWORLD, DRAGONISLAND
  Data\Worlds_Addon.vdf      129 МБ   ADDONWORLD (Яркендар)
  Data\Speech1.vdf           428 МБ   15 497 WAV
  Data\Speech_Addon.vdf      145 МБ
C:\Games\Gothic\             G1 целиком
  Data\worlds.VDF             64 МБ   WORLD.ZEN — 27 МБ, ~8 300 уникальных имён
  Data\speech.vdf            639 МБ   7 344 WAV
C:\Games\OpenGothic\         сборка движка + Gothic.ini
C:\Users\Creative\Downloads\Gothic\
  G1 in G2.zip               860 МБ   G1_Anims/Scripts/Worlds/Sounds/Textures .mod
                                      + System/Plugin.dll (Union) — не используем
  Gothic II.zip             1 446 МБ
```

`Data/modvdf/` в `Gothic II` пуст: G1-on-G2 пока лежит только в архиве.
Мод-файлы внутри `G1 in G2.zip` — это VDF-контейнеры (тот же формат `.mod`),
их читает `tools/vdf.py` без распаковки на диск.

## Что это значит для протокола

1. **Мульти-локационность подтверждена данными.** В `WORLD.ZEN` — префиксы
   `OC_`, `OCC_`, `OCR_`, `OW_`, `FP_`, `LOCATION_`, `SPAWN_`, `PC_`, `CASTLE_`;
   в `NEWWORLD.ZEN` — `NW_`, `BNW_`, `SHIP_`, `MOBNAME_`. Пространства имён
   вейпоинтов не пересекаются по смыслу, но пересекаются по строке — поэтому
   ключ обязан быть парой. Это уже реализовано и покрыто тестом.
2. **Картотеку вейпоинтов можно строить автоматически.** Из `.zen` достаются
   имена; координаты — из `zCWaypoint`-объектов. Скрипт-импортёр — следующий шаг.
3. **Голоса для клонирования есть в достатке.** 22 800 WAV на двух играх;
   имена файлов кодируют NPC и эмоцию: `B_GRAVO_HELPATTITUDE_ANGRY_04_00.WAV`,
   `B_ABUYIN_WEISSAGUNG_13_01.WAV` — по ним строится `voice_id` → модель.
4. **`G1 in G2.zip` содержит две `.mod`-сборки мира** (`G1_Worlds.mod` 129 МБ),
   но `Data/modvdf` пуст — при установке мода нужен только скриптовый слой
   и миры, без `Plugin.dll`/`Union.patch` (они бинарные и Windows-only).

## Импорт WayNet: что проверено на реальных файлах (2026-12-08)

Прогон шёл на машине игрока через мост, песочница только собирала результат.

| Что | Значение |
| --- | --- |
| Архив G1 | `C:\Games\Gothic\Data\worlds.VDF`, 16 записей, 13 `.ZEN` |
| Архив G2 | `C:\Games\Gothic II\Data\Worlds.vdf`, 12 записей, 7 `.ZEN` |
| `WORLD.ZEN` (G1) | 2784 вейпоинта, 3500 связей |
| `NEWWORLD.ZEN` (G2) | 2792 вейпоинта, 3202 связи |
| `OLDWORLD.ZEN` (G2) | 1391 вейпоинт, 1743 связи |
| Префиксы G1 | `OW`=743, `OCR`=372, `PSI`=358, `NC`=344, `OCC`=218, `LOCATION`=153, `PATH`=137 |

Что выяснилось по инструментам (важно для следующих импортов):

1. **`zenkit` 1.3.0.4 нельзя поставить на машину игрока обычным `pip install`:**
   pip там сломан (`ModuleNotFoundError: pip._vendor.rich._emoji_codes`).
   Рабочий обход — скачать wheel и распаковать в каталог, `sys.path.insert` на него.
   `ctypes` не грузит DLL из zip, поэтому распаковка обязательна.
2. **`zenkit.Vfs` для VDF не годится:** каталог разбирается в плоский список имён,
   `find()` по `_WORK/DATA/WORLDS/WORLD.ZEN` возвращает `None`. Свой читатель
   `tools/vdf.py` разбирает каталог правильно — им и берём `.zen` из архива,
   а `zenkit.World.load(bytes)` принимает содержимое напрямую.
3. **В zenkit 1.3 API отличается от документации:** `World.load()` (не `parse`),
   `WayPoint.free_point` (не `is_free_point`), `WayNet.points`/`edges`.
4. **Перегонка файлов — через Google Drive, не через мост.** Ответ шага
   обрезается (~12 КБ), `relay_uploads` отдаёт не больше ~4.5 КБ за SELECT, а
   POST в песочницу снаружи закрыт прокси (403). Рабочая схема проверена:
   несъёмная сессия Drive → `tools/drive-put.ps1` на ПК → `download_file`.
   Так приехал полный дамп `WORLD.ZEN` (273 КБ) за 3.5 с.

Итог в репозитории: `worlds/valley_of_mines/waypoints.json` — 342 ориентира
с настоящими координатами, `scripts_tools/worlds/world_zen.json` — 340 из них
дописаны к ручной картотеке. Полный WayNet теперь тоже коммитится, но **не
как JSON**: `tools/waynet_pack.py pack` кладёт текст `ИМЯ|x|y|z|fp` + рёбра в
gzip с `mtime=0` — 60 КБ вместо 273 КБ и байт-в-байт воспроизводимо, поэтому
диффы не шумят. Сырые выгрузки Drive в `.gitignore`.

Пакеты всех трёх миров: `worlds/valley_of_mines/` (WORLD.ZEN, 2784 точки),
`worlds/horinis/` (NEWWORLD.ZEN, 2792), `worlds/kharkov/` (ADDONWORLD.ZEN,
1510). Итого 150 КБ на всё — против 0.8 МБ сырых JSON.

Ловушка: `zenkit.World.load()` на части миров падает нативно с
`-1073740940` (`0xC0000374`, порча кучи) и уносит весь процесс. Поэтому
экспорт на ПК запускается по одному миру за процесс, а отчёт пишется после
каждого мира — падение одного не прячет результаты остальных.

## Риски, которые видны уже сейчас

* **GTX 1050 Ti + mesh shaders.** OpenGothic рассчитан на современные GPU;
  запуск идёт, но на тяжёлых сценах возможны просадки. Для разработки это не
  блокер, для «играбельно у игрока» — надо мерить FPS на Долине.
* **FX-8320E.** Компиляция OpenGothic (MSVC, тяжёлые шаблоны Tempest) на 8
  старых ядрах — это десятки минут и много RAM. Сборку лучше ставить на ночь,
  инкрементально.
* **Нет `cmake`/`ninja`.** Первое действие на ПК: `winget install Kitware.CMake`,
  `winget install Ninja-build.Ninja` (или сборка через `CMakeSettings.json` в VS).
* **G1-on-G2 под G2: НВ без Union.** Проверять надо на реальном `.mod`, а не
  на предположениях: часть миров может требовать движковых расширений Union.
  Если мир не загрузится в ванильном OpenGothic — план Б: `WORLD.ZEN` из
  оригинальной G1 (у нас есть) как отдельный мир, а не через порт.
