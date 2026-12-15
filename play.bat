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

rem Консоль намеренно не сворачиваем: оставляем обычный запуск из Explorer.
%PY% launcher\launcher.py play %*
set RC=%errorlevel%

if not %RC%==0 (
    echo.
    echo   Запуск завершился с кодом %RC%.
    echo   Что делать — docs\PLAY.md, раздел "Если что-то не так".
    echo.
)
pause
exit /b %RC%
