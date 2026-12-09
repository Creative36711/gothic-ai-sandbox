# Этап 2, шаг 1: порт «G1 in G2» на нашей сборке

Состояние на 2026-12-09. Ниже — что именно проверено на ПК и чем это
подтверждено. Задача шага — доказать, что порт первой части запускается на
движке нашей сборки OpenGothic и не требует оригинальной `C:\Games\Gothic II`.

## Что сделано

| шаг | результат |
|---|---|
| Распаковка `G1 in G2.zip` | 78 записей, 902 МБ архива → 1 187 МБ файлов, `extract_ms=39821` |
| Изолированная копия игры | `robocopy C:\Games\Gothic II → g2-g1mod`, 384 файла / 2 090 712 655 Б, `copy_ms=61171` |
| Установка мода в копию | 6 `.MOD` (962 637 601 Б) в `Data\modvdf`, `System\Port.ini`, `_work` из мода поверх копии |
| Запуск | `Gothic2Notr.exe -g <копия> -game:<копия>\System\Port.ini -window -nomenu` |
| Результат | мир Готики 1 загружен, управление работает, меню мода открывается по Esc |

Оригинальная установка `C:\Games\Gothic II` не изменялась: копия лежит в
`C:\Users\Creative\gothic-ai-dev\g2-g1mod`, распакованный мод — в
`C:\Users\Creative\gothic-ai-dev\g1ing2-mod`.

## Состав мода (по факту, а не по описанию)

`G1_Worlds.MOD` содержит пять миров:

```
_WORK/DATA/WORLDS/WORLD.ZEN          # Долина рудников
_WORK/DATA/WORLDS/ORCTEMPEL.ZEN
_WORK/DATA/WORLDS/ORCGRAVEYARD.ZEN
_WORK/DATA/WORLDS/OLDMINE.ZEN
_WORK/DATA/WORLDS/FREEMINE.ZEN
```

`G1_Scripts.MOD` содержит **скомпилированные** данные, а не исходники:

```
_WORK/DATA/GOTHIC.DAT       3 627 381   # вся логика мира (Daedalus)
_WORK/DATA/MENU.DAT           100 685
_WORK/DATA/FIGHT.DAT           50 475
_WORK/DATA/CAMERA.DAT           8 004
_WORK/DATA/MUSIC.DAT           20 112
_WORK/DATA/SFX.DAT            283 144
_WORK/DATA/PARTICLEFX.DAT     658 428
_WORK/DATA/CONTENT/CUTSCENE/OU.BIN  2 145 242
_WORK/DATA/CONTENT/CUTSCENE/OU.CSL  2 580 740
_WORK/DATA/OUINFO.INF         110 087
_WORK/DATA/PRESETS/{DIALOGCAMS,LENSFLARE,LIGHTPRESETS}.ZEN
```

Вывод: `.src` в моде нет и не будет — логика приходит готовым `GOTHIC.DAT`.

## Как движок это читает

`GameModDescriptor(mod, root, workSrc)` (`common/gothic.cpp:36`) разбирает
дескриптор мода: `[FILES] VDF=` (список `.MOD`), `Game=`, `OutputUnits=`,
`[SETTINGS] World=`, `Player=`. Фильтр `.mod` пропускает только перечисленные
файлы; без дескриптора `.MOD` не подхватываются вообще.

Скрипты берутся не из исходников: `GameScript::createVm` →
`Gothic::loadScript(Gothic::defaultGameDatFile(), lang)` — ZenKit открывает
`GOTHIC.DAT` и поднимает `DaedalusVm`. Поэтому скомпилированный мод для
оригинального движка подходит и здесь, включая `C_INFO`, распорядки NPC и
диалоги. `OU.BIN`/`OU.DAT` подхватывает `GameScript::loadDialogOU()` для
камер и реплик (ключ `OutputUnits` из дескриптора).

Важная деталь журнала: при запуске пишется
`no "...\System\Port.ini" file in path - using default settings`, хотя файл на
месте. Мод при этом всё равно загружается (мир, скрипты, меню — из `.MOD`),
значит дескриптор прочитан, а сообщение относится к другому открытию ini.
Причину стоит уточнить при первом же изменении `Port.ini`: если правки
`Settings`/`Files` начнут игнорироваться, это и есть источник.

## Уточнение: первая сцена была не из Колонии

Первый запуск дал комнату с пентаграммой — это **башня Ксардаса из Gothic II**,
а не старт порта. Причина: ключ `[SETTINGS] World` из `System\Port.ini` не
применился, движок взял свой дефолт для второй части — `newworld.zen`.
Внешность героя при этом была готиковская, потому что `.MOD` мода всё равно
смонтированы и перекрывают текстуры/анимации. Отсюда и путаница: мир второй
части с героем первой.

Проверка гипотезы — принудительный мир через ключ командной строки:

```
Gothic2Notr.exe -g <копия> -game:<копия>\System\Port.ini -w WORLD.ZEN -window -nomenu
```

Результат: загружается Долина рудников, ГГ на обменном пункте у ворот Старого
лагеря, **идёт диалог с Диего** (польский текст порта: «Jeśli chcesz jeszcze
trochę pożyć, słuchaj się mnie…»). Журнал вырос с 2,8 КБ до 1,3 МБ: работает
`DaedalusVm`, крутятся распорядки NPC (`Gomez(100) -> ZS_Ebr_HangAround`,
`Diego(1) -> ZS_Position`), инициализируются гильдии, грузятся комнаты мира.
То есть логика первой части полноценно живая, дело только в ключе мира.

Итог: для запуска порта используем `-w WORLD.ZEN`; почему именно ключ
`World` из дескриптора не применяется — отдельная задача (в журнале остаётся
`no "…\System\Port.ini" file in path`, хотя файл на месте). Второй ключ из
дескриптора, `OutputUnits=OU`, тоже не нужен: значение по умолчанию совпадает,
а `GOTHIC.DAT`/`OU.BIN` находятся в `_work`/`Content` мода.

## Наблюдения по содержимому

- Локализация мода — польская (`Nowa gra`, `Wczytaj`, реплики Диего). Для
  ИИ-режиссёра это не преграда: свои реплики мы генерируем сами, но тексты
  движка будут PL.
- В журнале видны безопасные предупреждения: `invalid particle system:
  "INVISIBLE_VOBBOX.3DS"`, `unable to load sound fx: ENV_NIGHT_TONSOFINSECTS`,
  `room not found: NLHU01…`, `1 bytes overflowed in section f590` — мир
  грузится, падений нет.
- На старте ГГ попадает в настоящую сцену первой части: обменный пункт,
  разговор с Диего. Никакого «переноса одного героя» не требуется.

## Кадры

Скриншоты сняты `PrintWindow` на ПК и лежат в `google_drive/`:

- `g1ing2-first-run.png` — башня Ксардаса (мир второй части, ключ мира не применился);
- `g1ing2-walk-b.png` — та же сцена крупнее;
- `g1ing2-advance.png` — меню мода по Esc (польская локализация);
- `g1ing2-worldzen-test.png` — интро-ролик при `-w WORLD.ZEN`;
- `g1ing2-valley-a.png`, `g1ing2-valley-b.png` — **Колония: обменный пункт,
  Диего, живой диалог**.

## Что дальше

1. Мост: C++-клиент внутри нашей сборки (аналог `aibridge.cpp` из GothicAI),
   отправка `snapshot` с NPC и приём `say`/`action`.
2. Первый сквозной диалог: режиссёр → LLM → `say` NPC в игре.
3. Разобраться с ключом `World` из дескриптора (нужен для лаунчера, чтобы не
   требовать `-w` руками).
