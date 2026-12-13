# Протокол моста «OpenGothic ⇄ ai_director»

Версия: **0.1-draft**. Это единственный контракт между C++ и Python.
Всё остальное (LLM, TTS, БД) — внутреннее дело `ai_director`.

Носитель: **WebSocket** (JSON-текст, один объект = один кадр), по умолчанию
`ws://127.0.0.1:8770/ws`. Движок — клиент, `ai_director` — сервер.
Реализованный транспорт: WebSocket `/ws`; HTTP предоставляет только
`GET /health`, `/metrics` и `/route`. HTTP-доставка событий и команд пока не реализована.

**Текущее ограничение реализации:** `hello.profile_id` обязателен. Команды
сначала сохраняются в SQLite, а эффекты и журнал реплик фиксируются только
после `command_result: ok`. Пока есть неподтверждённые команды профиля, новый
`event` получает `error: pending_commands` (движок должен повторить событие
после разрешения команд). При новом `hello` возвращаются `pending_cmd_ids`;
автоматической переотправки нет, пока в движке не реализована идемпотентность.
Неизвестный или противоречивый результат вызывает `error`, повтор того же
статуса не применяет эффект повторно. Полноценное восстановление после обрыва
и подтверждённая доставка отображаемой реплики ещё не реализованы.

## 1. Общие правила

* Все координаты и NPC адресуются **составным ключом**: `(world_name, waypoint_name)`.
  `world_name` — имя `.zen` в верхнем регистре (`WORLD.ZEN`, `NEWWORLD.ZEN`, `ADDONWORLD.ZEN`).
* `npc_id` — стабильный игровой идентификатор (`Instance`/`Vob` id из движка), строка.
  Имена вида `SLD_101_Diego` — это `script_name`, он не уникален в мире (клоны), но удобен для отладки.
* Время: `game_time` — минуты игровых суток от 00:00 первого дня (как `world.time` в ZenGin), плюс `tick` — кадровый счётчик.
* Любая команда идемпотентна по `cmd_id` (uuid4). Повторная доставка не должна применяться дважды.
* Ответ на команду обязателен: `command_result` с тем же `cmd_id` и статусом
  `ok` / `rejected` / `failed`. Пока результата нет, движок держит команду в очереди и **не блокирует** кадр.

## 2. Кадры движок → director

### 2.1 `hello` (первый кадр после подключения)

```json
{
  "type": "hello",
  "protocol": "0.1",
  "engine": {"name": "OpenGothic", "build": "g1on2-dev", "script_version": "0.8"},
  "profile_id": "profile-uuid",
  "worlds": [
    {"world_name": "WORLD.ZEN",     "display": "Долина Рудников", "active": true},
    {"world_name": "NEWWORLD.ZEN",  "display": "Хоринис",         "active": false}
  ],
  "capabilities": ["npc_say", "transfer_item", "move_to_waypoint", "spawn_entity", "set_world_flag", "start_combat"]
}
```

`capabilities` — какие примитивы реально реализованы этим билдом движка.
Director обязан фильтровать вызовы LLM по этому списку.

### 2.2 `world_snapshot` (срез мира, раз в N секунд и при смене локации)

```json
{
  "type": "world_snapshot",
  "seq": 1421,
  "world_name": "WORLD.ZEN",
  "game_time": 735,
  "day": 1,
  "hour": 12,
  "weather": "SUNNY",
  "player": {
    "npc_id": "PLAYER", "name": "Безымянный", "hp": 86, "hp_max": 100, "mana": 0, "mana_max": 0,
    "pos": [1240.5, -320.0, 8831.2], "yaw": 1.57,
    "guild": "NONE", "level": 0, "xp": 0, "gold": 12,
    "inventory": [{"code": "ITAROCK", "count": 4}, {"code": "ITMISWORD", "count": 1}],
    "equipped": {"melee": "ITMISWORD", "armor": null, "ranged": null}
  },
  "npcs_nearby": [
    {
      "npc_id": "NPC:2211", "script_name": "SLD_101_Diego", "display_name": "Диего",
      "guild": "SLD", "attitude": "FRIEND", "hp": 100,
      "pos": [1230.0, -320.0, 8820.0], "distance": 13.4,
      "waypoint": "OC_GATE_GUARD", "routine": "Rtn_Start_1",
      "is_dead": false, "is_unconscious": false, "is_in_combat": false,
      "weapon_drawn": false, "held_item": null
    }
  ],
  "world_flags": {"OC_ORC_ATTACK": false, "CHAPTER": 1}
}
```

Ограничение: `npcs_nearby` — только радиус восприятия игрока (обычно ≤ 30 NPC).
Полный список живёт в БД движка и в `ai_director` не передаётся.

`attitude` — отношение **к игроку**, из `Npc::attitude()` (это `permAttitude`,
его же читает `GameScript::personAttitude`). Значения — ровно те, что есть в
движке: `HOSTILE`, `ANGRY`, `NEUTRAL`, `FRIEND`; `ATT_NULL` (личного отношения
нет, работает таблица гильдий) отдаётся как `NEUTRAL`. `is_in_combat` — это
состояние `ZS_Attack`, а не намерение. До 2026-12-13 оба поля были константами
в снимке (`NEUTRAL` / `false`): режиссёр не видел ни вражды, ни драки.

### 2.3 `event` (то, на что реагирует режиссёр)

```json
{"type": "event", "event_id": "e-9931", "seq": 1422, "kind": "npc_focus", ...}
```

| `kind` | payload | когда | статус |
|---|---|---|---|
| `npc_focus` | `npc_id`, `distance` | игрок навёл фокус на NPC | **есть** |
| `dialog_open` | `npc_id`, `topic_hint` | начат диалог | **есть** |
| `player_line` | `npc_id`, `text` | игрок сказал реплику (свободный ввод) | шлётся только из `tools/ws_smoke.py` |
| `damage` | `attacker_id`, `victim_id`, `amount`, `lethal` | удар/урон | нет |
| `death` | `victim_id`, `killer_id` | смерть NPC/игрока | нет |
| `theft` | `owner_id`, `item_code`, `witness_ids[]` | кража из сундука/карман | нет |
| `weapon_drawn` | `npc_id` | достал/убрал оружие | нет |
| `zone_enter` / `zone_exit` | `zone_name`, `world_name` | триггерная зона | нет |
| `world_transition` | `from_world`, `to_world` | переход между `.zen` | нет |
| `time_of_day` | `day`, `hour`, `phase` | смена фазы (утро/день/ночь) | нет |
| `trade_open` | `npc_id` | открыт торговый обмен | нет |
| `item_taken` / `item_given` | `npc_id`, `item_code`, `count` | обмен предметами | нет |

Обязательные поля, помимо `kind`: `event_id` (уникальный, режиссёр пишет по
нему в базу с REPLACE) и `world_name` (иначе событие ляжет в активный мир,
который мог смениться). `seq` — номер последнего снимка, только для
диагностики; **не** использовать как `event_id`: снимки идут раз в 500 мс и
два события в одном окне получили бы один id.

`npc_focus` не требует ответа: взгляд — не разговор. `dialog_open` требует
как минимум `npc_say`, иначе игроку нечем продолжить диалог.

### 2.4 `command_result`, `dialog_line`, `speech_request`

```json
{"type": "command_result", "cmd_id": "...", "status": "rejected", "reason": "npc_out_of_range", "detail": "distance=42.1 > 20"}
{"type": "dialog_line", "npc_id": "NPC:2211", "text": "Ты новенький?", "emotion": "SUSPICIOUS", "anim": "TALK", "voice_id": "diego_v1"}
{"type": "speech_request", "utterance_id": "u-881", "npc_id": "NPC:2211", "text": "Ты новенький?", "emotion": "SUSPICIOUS", "lang": "ru"}
```

`dialog_line` отправляется только после `ok` для команды реплики и содержит её
`cmd_id`. Кроме текста, он несёт озвучку:

| поле | смысл |
|---|---|
| `voice_id` | стабильный ключ голоса, выводится из `npc_id` (`npc_NPC13`) |
| `voice_ready` | `true` — файл уже в кэше, движку есть что играть |
| `voice_file` | абсолютный путь к `.ogg` в кэше; пусто, если файла нет |

Движок играет `voice_file` только при `voice_ready`. Нет файла — нет и
ожидания: субтитр печатается сразу, реплика не блокируется сетью. Путь
передаётся, а не байты, потому что ogg/opus на фразу — это десятки килобайт,
и Tempest умеет грузить ogg с диска сам.

`voice_ready=false` — это не ошибка, а честное «озвучки ещё нет». Синтез в
тот же ход (`speech_request` → `speech_ready`) — следующий шаг; сейчас кэш
пополняется отдельным прогоном. `speech_request` нужен и в гибридном режиме,
когда озвучку генерирует движок.

## 3. Кадры director → движок

### 3.1 `commands`

```json
{
  "type": "commands",
  "cmd_batch_id": "b-18",
  "commands": [
    {"cmd_id": "c-1", "tool": "npc_say", "args": {"npc_id": "NPC:2211", "text": "Ты новенький?", "emotion_anim": "TALK"}},
    {"cmd_id": "c-2", "tool": "set_attitude", "args": {"npc_id": "NPC:2211", "target_id": "PLAYER", "value": "FRIEND"}}
  ]
}
```

Порядок в массиве = порядок применения. Движок вправе переупорядочить
внутри батча только команды с `"parallel": true` в аргументах.

### 3.2 `commands` c задержкой (режиссура сцен)

```json
{"cmd_id": "c-9", "tool": "npc_say", "delay_ms": 1500, "args": {...}}
```

### 3.3 Служебное

```json
{"type": "ack", "seq": 1421}
{"type": "error", "cmd_id": "c-7", "reason": "unknown_tool"}
{"type": "bye", "reason": "shutdown"}
```

## 4. Примитивы (tools.json, OpenAI function calling)

Черновик 32 функций. Полная JSON-схема — `scripts_tools/tools.json`
(`python scripts_tools/gen_tools.py`; правится только генератор).

| группа | tool | ключевые аргументы |
|---|---|---|
| коммуникация | `npc_say` — **исполняется движком** | `npc_id`, `text`, `emotion_anim` |
| | `ask_player` — **исполняется движком** | `npc_id`, `hint` |
| | `npc_whisper_or_shout` | `npc_id`, `text`, `radius` |
| | `npc_emote` | `npc_id`, `emotion_anim` |
| | `dialog_choice` | `npc_id`, `options[]` |
| инвентарь | `transfer_item` | `from_id`, `to_id`, `item_code`, `count` |
| | `open_trade_window` | `npc_id`, `multiplier` |
| | `equip_item` | `npc_id`, `item_code`, `slot` |
| | `spawn_item` | `world_name`, `waypoint_name`, `item_code`, `count` |
| отношения | `set_attitude` — **исполняется движком** | `npc_id`, `target_id`, `value` |
| | `set_guild_relation` | `guild_a`, `guild_b`, `value` |
| | `start_combat` | `npc_id`, `target_id`, `lethal` |
| | `stop_combat` | `npc_id` |
| | `flee_from` | `npc_id`, `from_id` |
| движение | `move_to_waypoint` | `world_name`, `waypoint_name`, `npc_id`, `run` |
| | `move_to_pos` | `world_name`, `pos[3]`, `npc_id` |
| | `follow_target` | `npc_id`, `target_id`, `distance` |
| | `change_routine` | `npc_id`, `routine`, `from_hour`, `to_hour` |
| | `play_anim` | `npc_id`, `anim` |
| режиссура | `spawn_entity` | `world_name`, `template_code`, `waypoint_name`, `count` |
| | `despawn_entity` | `npc_id` |
| | `set_world_flag` | `world_name`, `flag`, `value` |
| | `set_weather` | `world_name`, `weather` |
| | `set_time` | `world_name`, `hour` |
| | `spawn_particles` / `play_sound_at` | `world_name`, `waypoint_name` |
| квесты/инфо | `set_quest_state` | `quest_code`, `state` |
| | `reveal_map_area` | `world_name`, `area` |
| | `give_xp` | `npc_id`, `amount` |
| | `teleport_player` | `world_name`, `waypoint_name` |
| | `camera_hint` | `kind`, `target_id` |
| диагностика | `log_thought` | `text` (не влияет на мир, для отладки) |

**Правило валидатора:** любая команда проходит проверку в Python до отправки:
существование `npc_id`, `item_code`, `waypoint_name` в `(world_name, ...)`,
дистанцию (≤ 20 м для реплик, ≤ 3 м для передачи предмета), права
(торговец/страж/учитель), лимиты шума, «жив ли NPC». Отказ возвращается
модели как `tool_error`, а не как исключение.

## 5. Версионирование

* `protocol` — SemVer-подобная строка. Мажор меняется при несовместимости.
* Неизвестные поля игнорируются; неизвестный `type` → `error`, но соединение живёт.
* Неизвестный `tool` → `rejected` с `reason=unknown_tool`; director сам решает, перегенерировать или нет.
