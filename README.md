# Gothic AI Sandbox

Песочница по вселенной «Готики» с ИИ-режиссёром: мир живёт по распорядкам,
NPC говорят и действуют через LLM, реплики озвучиваются нейросетью, а всё
состояние адресуется парами `(world_name, waypoint_name)` — поэтому Хоринис и
Яркендар подключаются как данные, а не как переписывание ядра.

> **Состояние: можно играть (прототип).** Мост в движке работает на живой игре:
> NPC говорят субтитром, реплика игрока вводится в поле «Сказать:», режиссёр
> отвечает на неё. Бесплатных шлюзов без ключа и регистрации достаточно, чтобы
> всё это проверить. Как попробовать — `docs/PLAY.md`; где мы — `docs/HANDOFF.md`,
> раздел «Где мы и когда это можно дать человеку».
> Игровая база (`.mod`) ещё не собрана: играем на G2 NoTR с распорядками, без
> сюжетных диалогов. Никаких ассетов THQ Nordic в репозитории нет и не будет:
> только имена вейпоинтов и координаты, извлечённые из файлов игрока.

## Правило №1 для агентов: игру не держим открытой

Игра запускается только на время живого прогона и **закрывается сразу после**
— и при успехе, и при ошибке, и при прерванном тесте. Если прогон ещё идёт, но
игре сейчас делать нечего, окно **сворачивается**, а не остаётся на переднем
плане. Гасится только свой процесс: чужая копия игры у человека — не наше дело.

Полностью: [`AGENTS.md`](AGENTS.md). Проверка после любого прогона:

```powershell
Get-Process Gothic2Notr -ErrorAction SilentlyContinue   # игры быть не должно
Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue
```

## Что уже есть

```
protocols/bridge.md      протокол C++ ⇄ Python (единственный контракт)
scripts_tools/
  gen_tools.py           31 примитив в формате OpenAI function calling
  tools.json             сгенерированный справочник (не править руками)
  worlds/                картотеки локаций (world_name → вейпоинты, шаблоны NPC)
ai_director/
  worldstate.py          SQLite: NPC, флаги, вейпоинты, диалоги, память
  validator.py           отсев галлюцинаций: NPC, предметы, дистанция, права
  director.py            ход: событие → LLM → валидация → команды
  prompts.py             промпты с фиксированным кэшируемым префиксом
  memory.py              RAG-память NPC (хешированные эмбеддинги, офлайн)
  tts.py                 Fish Audio + трёхслойный кэш OGG/Opus
  presets.py             «Путник» / «Наёмник» / «Маг Круга» / «Избранный»
  navigation.py          граф waynet'а: BFS-маршруты, поиск мира по точке
  bridge.py              WebSocket-мост (stdlib), /health, /metrics, /route
  simulator.py           мок движка: сценарий или ручной ввод
  tests/                 66 тестов без сети и без ключей
tools/
  vdf.py                 читатель .vdf/.mod (проверен на реальных архивах)
  zen_waypoints.py       импорт waynet из .zen/.vdf → картотека (ZenKit)
  waynet_pack.py         упаковка полного waynet'а в .txt.gz + маршруты из CLI
  npc_index.py           индекс NPC-инстансов из GOTHIC.DAT + разбор имён
worlds/
  valley_of_mines/       Долина: картотека + сжатый waynet (2784 точки)
  horinis/               Хоринис (NEWWORLD.ZEN, 2792 точки)
  kharkov/               аддон (ADDONWORLD.ZEN, 1510 точек)
  npc_instances.json     310 идентификаторов NPC из скриптов
launcher/
  launcher.py            ключи (DPAPI), пресеты, doctor, probe, play
tools/engine_check.py    сверка с upstream OpenGothic без форка
docs/CONCEPT.md          задумка целиком: герой, Устав мира, режиссёр, что умеет движок
docs/PLAN.md             порядок работ и почему так
docs/HANDOFF.md          передача работы: состояние, что делать дальше, ловушки
docs/BUILD.md            сборка движка: инкрементальность, тулчейн, чек-лист
docs/CI.md               что и зачем проверяет GitHub Actions
docs/DECISIONS.md        клонировать или форкать (и три уровня интеграции)
docs/ENVIRONMENT.md      что найдено на рабочей машине
engine/
  integration/           наш C++-слой, компилируется рядом с upstream
  upstream_pin.json      коммит OpenGothic, на котором проверялись
.github/workflows/ci.yml CI: тесты, протокол, совместимость с движком
```

## Быстрый старт (без игры и без ключей)

```bash
python -m ai_director selftest            # 66 тестов
python -m ai_director.simulator           # сценарный прогон Долины
python -m ai_director.simulator --interactive
python -m ai_director serve --fake          # мост; маршрут можно спросить так:
curl "localhost:8770/route?world=WORLD.ZEN&from=GAME_START&to=CASTLE"
```

Симулятор показывает и хорошие ходы, и отказы валидатора: модель «звонит»
несуществующему NPC и посылает Диего в вейпоинт Хориниса — оба действия
отклоняются с причиной, после чего ход перегенерируется.

## Если работу продолжает другой агент

Начни с `docs/HANDOFF.md`: там текущее состояние, порядок следующих шагов,
жёсткие правила и таблица ловушек, каждая из которых уже стоила времени.
Короткая версия — в конце файла, её можно вставить в первое сообщение.

## Запустить

Двойной клик по **`play.bat`** — или `python launcher/launcher.py play`.
Пошагово, с разбором ошибок и ручным способом — `docs/LAUNCH.md`.
Что увидит игрок и что ему можно — `docs/PLAY.md`.

## Попробовать (10 шагов, без ключей)

`docs/PLAY.md` — короткая инструкция для человека: что поставить один раз,
какие три команды вводить и что делать в игре. Ниже — те же команды без
объяснений.

## Без ключа и без регистрации

Аккаунт OpenRouter может быть недоступен — тогда работает шлюз, которому ключ
не нужен вообще:

```
python launcher/launcher.py preset anonym     # OVHcloud gpt-oss-20b, ~2 зап./мин
python launcher/launcher.py probe             # проверяет именно tool calling
python launcher/launcher.py play --detach
```

`anonym_slow` — то же на Pollinations (~7 с на ответ, без лимита 2/мин).
Проверено живьём: обе модели возвращают вызов `npc_say` на русском.

## С настоящей моделью

```bash
python launcher/launcher.py doctor
python launcher/launcher.py key set --provider proxyapi
python launcher/launcher.py preset naemnik
python launcher/launcher.py probe                 # дешёвый запрос: жив ли ключ
python -m ai_director sim --live                  # режиссёр на живой LLM
python -m ai_director serve --port 8770           # мост для движка
python launcher/launcher.py play                  # мост + игра одной командой
```

`play` поднимает мост, ждёт, что порт реально слушает, запускает
`Gothic2Notr.exe -bridge 127.0.0.1:<port>` и ждёт маркер `-devready` от самого
движка — то есть «мир загружен», а не «прошло N секунд». Мост, поднятый
лаунчером, лаунчер и гасит; уже работающий мост он не трогает. Путь к игре —
`game.opengothic_exe` в `launcher/config.json`. Без ключа добавь `--fake`:
режиссёр ответит одной фразой, но весь круг «фокус на NPC → реплика в игре»
замкнётся, и это можно дать человеку.

Ключи хранятся в `%LOCALAPPDATA%\GothicAI\secrets.bin` под DPAPI
(Linux/macOS — `~/.config/gothic-ai/secrets.json`, 0600) и в репозиторий не
попадают. `launcher/config.json` — единственный файл настроек.

## Движок: без форка

OpenGothic не форкается. Нужные каталоги клонируются sparse-клоном (~9 МБ),
наш C++-слой лежит отдельно и компилируется вместе с их заголовками в CI:

```bash
python tools/engine_check.py check --upstream   # сверить API
python tools/engine_check.py compile            # наш слой рядом с их API
python tools/engine_check.py introspect        # что реально есть в Npc/World
python tools/engine_check.py pin                # зафиксировать коммит
```

Подробно — `docs/DECISIONS.md` (три уровня интеграции и когда форк всё-таки
понадобится) и `docs/BUILD.md` (что значит «инкрементально», MinGW vs MSVC).

## Принципы, которые не обсуждаются

1. **Никакого кода на лету.** LLM вызывает только 31 заранее объявленный
   примитив; всё, что не проходит валидатор, не доходит до движка.
2. **Мир — это данные.** `(world_name, waypoint_name)` везде; новый `.zen`
   добавляется JSON-картотекой.
3. **Экономия на кэше.** Неизменяемые блоки промпта идут первыми и байт-в-байт
   не меняются; в досье NPC нет полей, которые дрожат каждый ход.
4. **Клиент ставится без pip.** Ядро на stdlib: сеть через `urllib`, сервер на
   `socketserver`, БД — SQLite.

## Документация

| файл | о чём |
|---|---|
| `protocols/bridge.md` | кадры, поля, правила доставки команд |
| `docs/PLAN.md` | этапы, что делаем на ПК в первую очередь |
| `docs/ENVIRONMENT.md` | что найдено на рабочей машине (пути, архивы, пробелы) |
