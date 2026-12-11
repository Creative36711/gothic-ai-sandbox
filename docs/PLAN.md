# План: с чего начинаем и в каком порядке

Состояние на 2026-12-08. Ниже — порядок работ, а не пожелания: каждый этап
имеет проверяемый результат и не требует следующего.

## Этап 0 — фундамент (сделано в этом коммите)

| что | где | чем проверяется |
|---|---|---|
| Протокол моста C++ ⇄ Python | `protocols/bridge.md` | тесты `TestBridge` |
| 31 примитив в формате function calling | `scripts_tools/gen_tools.py` → `tools.json` | `test_tools_file_is_valid` |
| Мульти-локационное состояние (ключ = `world_name` + `waypoint_name`) | `ai_director/worldstate.py` | `TestMultiLocation` |
| Валидатор галлюцинаций | `ai_director/validator.py` | `TestValidator` (12 тестов) |
| Режиссёр + Prompt Caching | `ai_director/director.py`, `prompts.py` | `test_prompt_caching_prefix_is_stable` |
| Векторная память NPC без внешних зависимостей | `ai_director/memory.py` | `test_memory_recall` |
| TTS с трёхслойным кэшем | `ai_director/tts.py` | `test_three_layer_cache` |
| Пресеты и роутинг моделей | `ai_director/presets.py` | `TestPresets` |
| Мост (WS + HTTP) | `ai_director/bridge.py` | `TestBridge` |
| Консольный мок движка | `ai_director/simulator.py` | `python -m ai_director.simulator` |
| Читатель VDF | `tools/vdf.py` | прогон на реальных `.vdf` (см. `docs/ENVIRONMENT.md`) |
| WS-дым-тест без движка | `tools/ws_smoke.py` | `python -m ai_director serve --fake` + `tools/ws_smoke.py` |
| Картотеки трёх миров | `scripts_tools/worlds/*.json` | `python -m ai_director ingest` |
| Импорт WayNet из настоящего `.zen` | `tools/zen_waypoints.py` | `tools/tests/test_zen_waypoints.py`, `worlds/valley_of_mines/waypoints.json` |
| Полный WayNet в репозитории | `tools/waynet_pack.py`, `worlds/valley_of_mines/waynet.txt.gz` | `tools/tests/test_waynet_pack.py` |
| Навигация в режиссёре | `ai_director/navigation.py`, `GET /route` | `ai_director/tests/test_navigation.py`, `TestBridge.test_route_*` |
| Индекс NPC из скриптов | `tools/npc_index.py`, `worlds/npc_instances.json` | `tools/tests/test_npc_index.py` |

Проверка: `python -m ai_director selftest` (66 тестов) и `python -m unittest discover -s tools/tests -t .` (65 тестов) — без сети и ключей.

Дополнительно к этапу 0: GitHub Actions (`docs/CI.md`) проверяет ядро,
протокол и **совместимость нашего C++-слоя с upstream OpenGothic** — без
форка и без полной сборки движка (`docs/DECISIONS.md`).

## Этап 1 — данные вместо заглушек (начат, ПК)

Без этого режиссёр играет в придуманную Долину, а не в вашу.

1. ✅ **Импорт WayNet.** Сделано на реальных файлах: `worlds.VDF` G1 →
   `WORLD.ZEN` → 2784 вейпоинта и 3500 связей через ZenKit
   (`tools/zen_waypoints.py`). Топология целиком лежит в
   `worlds/valley_of_mines/waynet.txt.gz` (3496 связей после чистки, 60 КБ) —
   по ней режиссёр прокладывает маршруты BFS'ом (`ai_director/navigation.py`,
   `GET /route?world=WORLD.ZEN&from=GAME_START&to=CASTLE` → 81 переход).
   Отдельно картотека из 342 ориентиров без путей/спавнов —
   `worlds/valley_of_mines/waypoints.json`, 340 из них дописаны с настоящими
   координатами в `scripts_tools/worlds/world_zen.json`.
   ✅ **Все три мира.** Готово: `WORLD.ZEN` 2784/3486, `NEWWORLD.ZEN`
   2792/3202 (`worlds/horinis/`), `ADDONWORLD.ZEN` 1510/1712
   (`worlds/kharkov/`). Экспорт идёт на ПК одним скриптом, каждый мир —
   отдельным процессом: `zenkit` на некоторых мирах валит процесс с
   `0xC0000374` (порча кучи), и изоляция не даёт одному миру унести остальные.
   Связность: Долина 2783/2784 в одной компоненте, Хоринис 2786/2792,
   аддон 1506/1510 — изолированные точки есть в самих `.ZEN`.
2. 🟢 **Картотека NPC.** Сделаны обе половины.
   *Стабильные имена:* 310 идентификаторов персонажей из `GOTHIC.DAT`
   (`worlds/npc_instances.json`, `tools/npc_index.py`) — режиссёр ссылается
   на `THORUS`, а не на «Торуса».
   *Живые поля:* 1026 записей из настоящего сохранения игры
   (`worlds/npc_horinis_from_save.json`, `tools/save_npc.py`) — отображаемое
   имя, гильдия, уровень, waypoint и координата на каждого персонажа, из них
   440 уже склеены с именем инстанса через таблицу `game/daedalus`. Монстров
   (586) в этой таблице нет по устройству движка, они помечены отдельно.
   Достоверность проверена не на глаз: 1019 из 1026 waypoint'ов нашлись в
   упакованном waynet'е Долины, медиана расстояния до точки — 338 игровых
   единиц (`docs/ENVIRONMENT.md`).
   Отображаемые имена, гильдии, уровни, `Rtn_Start_*` и стартовый вейпоинт
   лежат в полях инстанса, и прочитать их можно только исполнив Daedalus VM.
   Тонкость: падение zenkit (`0xC0000374`) лечится регистрацией внешних
   функций-заглушек по типу возврата, но адреса инструкций в zenkit 1.3 для
   инстансов приходят нулевые, поэтому инициализатор всё равно не
   исполняется и поля остаются пустыми. Поэтому источник полей — не файл, а
   игра: `F5` пишет сохранение, где на каждого NPC лежит сериализованный
   `zenkit::INpc` целиком, а `game/daedalus` связывает его с именем
   инстанса. Сборка движка для этого не нужна.
3. **Экстрактор голосов.** `Speech*.vdf` → 10-20-секундные чистые сэмплы
   именных NPC для клонирования. Нужен маппинг `voice_id` → файл, он лежит в
   `CutsceneLibrary` (`.DAT`) и в `Speech.vdf` по именам `*.WAV`.
4. **Сборка `.mod`.** Убрать `Story/Dialoge/`, `Story/Missions/`, оставить
   `AI/`, `NPC/`, `Items/`. Проверка: игра стартует, NPC ходят по распорядкам,
   сюжетных диалогов нет.

## Этап 2 — мост в движке (C++)

Порядок минимальных изменений в форке OpenGothic:

1. `common/game/bridge/` — новый каталог: WebSocket-клиент (или TCP+length-prefix,
   чтобы не тащить TLS-зависимости), очередь кадров, JSON через уже подключённый `rapidjson`.
2. `Gothic::onWorldLoaded` → `hello` + первый `world_snapshot`.
3. Тик раз в 0.5 с: диф среза мира → `world_snapshot`, если изменился.
4. Хуки событий: `Npc::onFocus`, `Npc::onDamage`, `World::onZoneEnter`,
   открытие диалога, кража (`Interactive::onSteal`), `dialogs`.
5. Исполнитель команд: `commands` → перебор `tool` → вызовы существующих
   методов (`Npc::setPosition`, `Npc::changeRoutine`, `GameScript::spawnNpc`, …).
   Неизвестный инструмент → `command_result: rejected/unknown_tool`.

Компилятор и SDK на ПК есть (VS 2022 Community + BuildTools), `cmake`/`ninja`
нужно поставить — это первое действие на ПК.

## Этап 3 — лаунчер (2/3 сделано)

Сделано 2026-12-09/11:

* «одна кнопка» `play.bat` → `launcher.py play`: мост, порт, маркер мира,
  проверка hello, предупреждения вместо падений;
* человеческий UX первого запуска: полный экран по умолчанию (в окне движок
  показывает курсор и не крутит камеру мышью), шпаргалка в консоли, подсказка
  в игре через 4 с после загрузки мира, `probe --free` — каким бесплатным
  шлюзом играть сейчас;
* бесплатные шлюзы без ключа: OVH, Pollinations, GrexLabs + автопереключение
  при 429 (`FailoverLlm`), см. `docs/FREE_API.md`.

Осталось: установка игровой базы (распаковка `.mod`, хеши, «холодные паки»).

* Хранение ключей BYOK локально (Windows DPAPI / libsecret / Keychain), не в репозитории.
* Выбор пресета, проверка ключа дешёвым запросом, счётчик расхода.
* Установка игровой базы: распаковка `.mod`, проверка хешей, скачивание
  «холодных паков» из GitHub Releases.

## Этап 4 — экономика и краудсорсинг

* S3-пул фраз + сервер-валидатор (`tools/vdf.py` уже даёт базу для работы с контейнерами).
* Недельная упаковка в GitHub Releases.
* Счётчик попаданий в кэш → витрина «сколько сэкономил сообществу».

## Что решено и почему (коротко)

* **OpenGothic, а не Union/Daedalus-плагины.** Нам нужен контроль над тиком мира
  и доступ к NPC из C++; плагины Union дают только скриптовый слой.
* **G2: НВ как база, G1-контент как `.mod`.** Union-плагины из `G1 in G2.zip`
  не используются: они бинарные и закрывают нас в Windows-only.
* **Свой WS-сервер на stdlib.** Игрок не должен ставить pip-пакеты, чтобы поиграть;
  при росте трафика подменяется на uvicorn без изменения протокола.
* **SQLite, а не Postgres, в клиенте.** Мир одного игрока — мегабайты. Postgres/Supabase
  остаются для облачного пула фраз и краудсорсинга.
* **Хешированные эмбеддинги по умолчанию.** Бесплатно и офлайн; интерфейс
  `Embedder` позволяет переключиться на HTTP-эмбеддинги, когда качество станет узким местом.
