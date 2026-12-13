# Правки моста `supabase-local-bridge`

Пуш из песочницы в `Creative36711/supabase-local-bridge` GitHub отклоняет:
`403` («Permission ... denied»), хотя токен видит репозиторий. Поэтому правки
применяются **с рабочего ПК** — скриптом из этого каталога.

## Почему скрипт, а не патч

`git apply` с обычным `.patch` здесь не работает: в мосте `.gitattributes`
держит `.ps1` как `-text`, и при клонировании CRLF в патче нормализуется —
патч перестаёт совпадать с файлом (`patch does not apply`). Поэтому изменения
описаны в `patch-manifest.json` как операции над строками, а
`apply_bridge_fix.py` собирает файл заново с BOM и CRLF — как требует
PowerShell 5.1.

## Что меняется

1. **Задача больше не убивает сам мост.** 2026-12-13 шаг теста вызывал
   `taskkill /IM cmd.exe`; под фильтр попал наш же агент — ПК ушёл в
   `offline`, новые задачи перестали выдаваться (`no available computer`), а
   задача провисела в `claimed` 10 минут, пока её не вернула страховка сервера.
   Теперь после шагов мост гасит **только свои дочерние процессы** и никогда не
   трогает свой PID и его предков.
2. **Остатки шагов гасятся до отчёта.** Иначе шаг с `play.bat` держит задачу в
   `claimed`, пока жива игра.
3. **Поле `repo` у `exec`.** Вместо `["-C", "C:/projects/...", "status"]` с
   ручным экранированием кавычек (источник ошибок `22P02`):
   `{"action":"exec","file":"git","repo":"C:/projects/gothic-ai-sandbox","args":["status","--short"]}`.

## Как применить

Сначала подтянуть этот репозиторий (в нём лежит скрипт):

```bat
git -C C:\projects\gothic-ai-sandbox pull --ff-only
```

Проверить, ничего не меняя:

```bat
py -3 C:\projects\gothic-ai-sandbox\docs\bridge\apply_bridge_fix.py --check
```

Применить и отправить ветку:

```bat
py -3 C:\projects\gothic-ai-sandbox\docs\bridge\apply_bridge_fix.py --push
```

Скрипт делает ветку от `origin/main`, применяет правки, проверяет
`tools/check.py` (бюджет ядра 1400 строк — после правки 1398), проверяет
BOM+CRLF и коммитит. **Ничего не пушит без `--push` и не мержит.**

Вернуть как было (если что-то пошло не так):

```bat
py -3 C:\projects\gothic-ai-sandbox\docs\bridge\apply_bridge_fix.py --undo
```

Другой путь к репозиторию моста — переменной окружения `RELAY_BRIDGE_REPO`.

## После отправки

1. На GitHub → Pull request `fix/task-child-cleanup-and-repo` → `main`.
2. На ПК обновить рабочую копию моста и перезапустить окно агента:

```bat
cd C:\projects\supabase-local-bridge
git checkout main
git pull --ff-only
stop.bat
start.bat
```

## Что проверить потом

* `state` у машины снова `idle`, а не `busy` навсегда.
* Задача с шагом, который запускает `play.bat`, закрывается сама: в
  `relay_steps` появляется строка `cleanup` → «погашено: N».
* Агент переживает такую задачу: ПК не уходит в `offline`.

Бюджет ядра до правки — 1376 строк, после — 1398 из 1400. Следующая правка
ядра уже не влезет: новое место для логики — плагин (`plugins/`).
