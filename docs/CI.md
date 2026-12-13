# CI: что проверяется автоматически

`.github/workflows/ci.yml` запускается на каждый push в любую ветку и на PR.
Правило: **на вашем ПК не должно быть «зелёной галочки, потому что я проверил
руками»**. Всё, что можно проверить без игры, проверяет CI.

## Job `director` (ubuntu, ~1 минута)

| шаг | что ловит |
|---|---|
`unittest discover` | 43 теста ядра: валидатор, память, TTS-кэш, протокол, роутинг
`gen_tools.py` + `git diff --exit-code` | **`tools.json` рассинхронизирован с генератором** — классика, когда правили схему руками
`ai_director.simulator` | режиссёр падает на сценарном прогоне (включая отказы валидатора)
`ai_director ingest` | картотеки миров перестали читаться
`serve --fake` + `tools/ws_smoke.py` | **протокол моста**: hello → snapshot → event → commands/dialog_line
`tools/win_grab.py` (unittest) | PNG-кодировщик кадра и отказ на не-Windows: кадр — часть проверки шагов, а не «на глаз»
`compileall` | синтаксис в файлах, которые тесты не импортируют

## Job `engine` (windows, ~10 минут)

| шаг | что ловит |
|---|---|
`engine-setup` | клонирует upstream **без форка** (sparse checkout `common`, `game`, `lib`) + Vulkan SDK из кэша
`engine_check.py check --upstream` | исчез заголовок, изменился стандарт C++, пропала цель сборки `Gothic2Notr`
`engine_check.py compile` | **наш C++-слой перестал компилироваться рядом с upstream**: `engine_probe.cpp` строго (`-Werror`), `engine_json.cpp` мягко (рядом vendored rapidjson)

Это дешёвая проверка вместо полной сборки движка на раннере: полная сборка
OpenGothic в CI — отдельный, ночной workflow, который имеет смысл включать,
когда наш слой вырастет (см. ниже «Что добавим позже»).

## Job `encoding` (windows)

Тесты и симулятор на Windows PowerShell: кириллица в путях, `utf8` vs `1251`,
различия `python`/`py`. Дешевле поймать здесь, чем в игре.

## Как читать логи, если job упал

GitHub иногда не отдаёт логи job-а — та же проблема, что решена в
`supabase-local-bridge`. Читаем аннотации check-run:

```bash
gh api repos/Creative36711/gothic-ai-sandbox/commits/<sha>/check-runs \
  --jq '.check_runs[] | {name, conclusion}'
gh api repos/Creative36711/gothic-ai-sandbox/check-runs/<id>/annotations \
  --jq '.[] | .message'
```

## Проверено на практике

Первый результат job-а `engine` читался **только по аннотациям** — логи job-ов
недоступны (EOF при скачивании артефакта логов). Поэтому скрипт печатает свои
ошибки в аннотации check-run, и каждая итерация была видна без логов:

| что показала аннотация | что исправили |
|---|---|
| `UnicodeEncodeError` на кириллице | `make_output_safe()` + `PYTHONUTF8` |
| `pwsh` не найден в MSYS2-оболочке | `shell: cmd` для setup-шага |
| `::errortitle=…` (битый синтаксис) | `::error title=…::` |
| `Tempest/Matrix4x4: No such file` | вернули `git submodule update` для `lib/*` |
| `Npc has no member named hp` / `World::npcs` | `introspect` + реальный API: `Npc::attribute(ATR_HITPOINTS)`, `World::detectNpc` |
| `-Wtemplate-body` в rapidjson | разделили слой: strict `engine_probe.cpp` / soft `engine_json.cpp` |

Итог: три job-а зелёные, и регрессии API движка теперь ловятся автоматически.

## Что добавим позже

1. **Ночная полная сборка движка** (расписание `cron`) с артефактом `.exe` —
   когда наш слой потребует реальной линковки.
2. **Игровые тесты без игры**: прогон 100 синтетических ходов через мост с
   проверкой, что ни один отказ валидатора не «протёк» в команды.
3. **Контрактные тесты на регрессии промпта**: фиксируем хеш неизменяемого
   префикса и падаем, если он изменился без явного обновления.
4. **Замер стоимости пресетов** на записанных транскриптах: `usage` из
   `metrics` сравнивается с эталоном «₽ на 10 часов».
5. **Сборка `.mod`-пакета** в CI — когда появится пайплайн очистки скриптов
   (нужны игровые ассеты, поэтому только self-hosted runner).
