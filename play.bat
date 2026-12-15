@echo off
rem ---------------------------------------------------------------- play.bat
rem Запуск игры одной кнопкой: двойной клик по этому файлу.
rem
rem Здесь нет магии, только три вещи, которые иначе надо помнить:
rem  1. запускать python в UTF-8, иначе кириллица в консоли превращается в мусор;
rem  2. при первом запуске доделать setup (конфиг, пути, проверка шлюза);
rem  3. не закрывать окно при ошибке, иначе человек не увидит причину.
rem
rem Аргументы пробрасываются: play.bat --fake    (заглушка вместо LLM)
rem                             play.bat --fresh  (новая сессия)
rem                             play.bat --window (окно вместо полного экрана)
chcp 65001 >nul
setlocal
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    set PY=py -3
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set PY=python
    ) else (
        echo.
        echo   Не найден Python. Поставь Python 3.11+ с python.org
        echo   и при установке отметь "Add python.exe to PATH".
        echo.
        pause
        exit /b 1
    )
)

if not exist "launcher\config.json" (
    echo Первый запуск: ищу игру и проверяю шлюз...
    %PY% launcher\launcher.py setup
    echo.
)

rem ---------------------------------------------------------------- окно
rem Жалоба 2026-12-13 (рабочий ПК): «консоль мешает переключиться на игру».
rem Само окно выводит наверх launcher (Alt-хак: Windows не даёт фоновому
rem процессу менять активное окно), а консоль мы **сворачиваем** — иначе она
rem висит перед игрой. Свёрнутая консоль остаётся живой: лаунчер в этом же
rem окне держит мост, и Ctrl+C по-прежнему останавливает всё. Развернуть
rem обратно — кнопка на панели задач.
rem
rem Через PowerShell, а не через `start /min`: `start /min` отдаёт управление
rem и запускает команду в новом окне, теряя код возврата, а нам он нужен для
rem сообщения об ошибке. Настройку "QuickEdit" это не трогает: если человек
rem выделял текст мышью, консоль останется на месте и ничего не сломается.
if /i not "%~1"=="--window" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "try { Add-Type -Namespace W -Name K -MemberDefinition '[DllImport(\"kernel32.dll\")] public static extern System.IntPtr GetConsoleWindow(); [DllImport(\"user32.dll\")] public static extern bool ShowWindow(System.IntPtr h, int c);'; [void][W.K]::ShowWindow([W.K]::GetConsoleWindow(), 6) } catch { }" >nul 2>nul
)

%PY% launcher\launcher.py play %*
set RC=%errorlevel%

if not %RC%==0 (
    rem Ошибку надо показать: свёрнутую консоль разворачиваем обратно (9 =
    rem SW_RESTORE), иначе человек увидит только «мигнуло» и `pause` будет
    rem ждать в невидимом окне.
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "try { Add-Type -Namespace W -Name R -MemberDefinition '[DllImport(\"kernel32.dll\")] public static extern System.IntPtr GetConsoleWindow(); [DllImport(\"user32.dll\")] public static extern bool ShowWindow(System.IntPtr h, int c);'; [void][W.R]::ShowWindow([W.R]::GetConsoleWindow(), 9) } catch { }" >nul 2>nul
    echo.
    echo   Запуск завершился с кодом %RC%.
    echo   Что делать — docs\PLAY.md, раздел "Если что-то не так".
    echo.
)
pause
exit /b %RC%
