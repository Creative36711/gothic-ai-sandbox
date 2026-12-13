# Правки моста `supabase-local-bridge` — применить с ПК

Пуш из песочницы в `Creative36711/supabase-local-bridge` не проходит: GitHub
отвечает `403`, хотя токен видит репозиторий с правами `push: true`. Перенос
делается за три команды на любой машине, где GitHub-доступ обычный (тот же
рабочий ПК).

## Что меняется

1. **Задача больше не «убивает сама себя».** 2026-12-13 шаг теста вызывал
   `taskkill /IM cmd.exe`; под фильтр попал наш же агент — ПК ушёл в
   `offline`, задачи перестали выдаваться (`no available computer`), а задача
   провисела в `claimed` 10 минут, пока её не вернула страховка сервера.
   Теперь после шагов мост гасит **только свои дочерние процессы** и никогда
   не трогает свой PID и его предков.
2. **Остатки шагов гасятся до отчёта.** Шаг, запустивший `play.bat`, иначе
   держит задачу в `claimed`, пока жива игра.
3. **Поле `repo` у `exec`.** Вместо `["-C", "C:/projects/...", "status"]` с
   ручным экранированием кавычек (источник ошибок `22P02`):
   `{"action":"exec","file":"git","repo":"C:/projects/gothic-ai-sandbox","args":["status","--short"]}`.

## Как применить

```bat
cd C:\projects\supabase-local-bridge

REM 1. патч из этого репозитория (файл уже подтянут вместе с веткой)
git checkout -b fix/task-child-cleanup-and-repo
git am "C:\projects\gothic-ai-sandbox\docs\bridge\0001-task-child-cleanup.patch"

REM 2. локальные проверки (без Windows-сети, синтаксис PowerShell тоже)
python tools\check.py

REM 3. отправить
git push -u origin fix/task-child-cleanup-and-repo
```

Дальше — обычный pull request на `main`. После слияния:

```bat
cd C:\projects\supabase-local-bridge
git checkout main
git pull --ff-only
python bridge\bridge.ps1 selfcheck
```

и перезапустить окно агента (`stop.bat`, затем `start.bat`).

## Что проверить после обновления

1. `state` у машины снова `idle` (а не `busy` навсегда).
2. Задача с шагом, который запускает `play.bat`, закрывается сама: в
   `relay_steps` появляется строка `cleanup` → «погашено: N».
3. Агент переживает такую задачу: в окне моста нет разрыва, ПК не уходит в
   `offline`.

`tools/check.py` до правки: 1376 строк кода ядра, бюджет 1400. После правки:
1398 — в бюджет укладывается, но следующая правка ядра уже не влезет: место
для нового — плагин (`plugins/`), как и задумано.
