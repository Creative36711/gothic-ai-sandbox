# Сборка движка: как не сжечь вечер

## 1. Что значит «ночью и инкрементально»

OpenGothic — не «собрать один .exe», а около **250 файлов `.cpp`** плюс
сабмодули (Tempest — графический движок-шаблонщик, ZenKit, bullet3). На
FX-8320E (8 ядер, 2013 год) полная пересборка — это часы, и **первая сборка
почти никогда не проходит с первого раза** (Vulkan SDK, glslang, пути MSYS2).
Поэтому:

**Инкрементально** = компилятор не пересобирает всё, а только изменённые
файлы. Это работает, если каталог сборки (`build/`) сохраняется между
запусками: `cmake -B build` один раз, дальше `cmake --build build` досчитывает
только то, что затронуто. Правила, из-за которых кэш ломается и всё
начинается заново:

| ломает кэш | почему |
|---|---|
| новый каталог сборки (другая папка) | старые `.obj` не находятся |
| смена компилятора/тулчейна (MinGW ↔ MSVC, версия GCC) | несовместимы `.obj` |
| смена `CMAKE_BUILD_TYPE` | другие флаги — другой кэш |
| правка общеиспользуемого заголовка (`npc.h`, `world.h`) | пересобираются все, кто его включает |
| `git clean`/`rm -rf build` | очевидно |

Отсюда практическое правило: **правки в наши новые файлы — секунды, правки в
`npc.h` — минуты**, потому что `npc.h` тянут десятки единиц трансляции.

**«Ночью»** = поставить длинную сборку на время, когда компьютер не нужен:

```powershell
# в VS Developer PowerShell, из корня клона движка
cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build --target Gothic2Notr Spacer 2>&1 | Tee-Object build.log
```

Если что-то упадёт — утром в `build.log` будет видно, на каком файле.

**Чего делать НЕ надо:** собирать всё у себя ради проверки каждой мелочи.
Для этого есть CI (ниже): GitHub собирает на своей машине, а на вашей —
только когда нужно *играть*.

## 2. Две разные сборки, которые легко перепутать

| | чем собирается | когда нужна |
|---|---|---|
| **Upstream OpenGothic** | MinGW64 + Ninja + Vulkan SDK (как в официальном CI) или MSVC 2022 | чтобы запускать игру и проверять наши правки движка |
| **Наш слой** (`engine/integration/`) | любой C++20 компилятор | проверка, что мы не разошлись с upstream; быстрая, без сборки движка |

Наш слой разделён намеренно:

| файл | что проверяет | режим |
|---|---|---|
| `engine_probe.cpp` | API движка (`Npc::attribute`, `World::findWayPoint`, `WayPoint::name`) | строго: `-Wall -Wconversion -Werror` |
| `engine_json.cpp` | кадры протокола на rapidjson | мягко: без `-Werror` |

Причина: rapidjson в дереве движка старый (C++11, `std::iterator`), и при
`-Werror` его собственные предупреждения становятся ошибками сборки. Отключать
`-Werror` на всё — плохо (маскирует наши ошибки), поэтому «наше без чужих
библиотек» отделено от «наше с чужими библиотеками».

⚠️ **Важно про MinGW vs MSVC:** ваша текущая сборка OpenGothic
(`C:\Games\OpenGothic\Gothic2Notr.exe`) собрана **MinGW** — рядом лежат
`libgcc_s_seh-1.dll`, `libstdc++-6.dll`, `libwinpthread-1.dll`. Это значит:
объектные файлы, собранные MSVC, к ней не подходят, и наоборот. Для нашего
форка выбираем **один** тулчейн и держимся его. Рекомендация — MinGW64, как у
авторов: тогда наши сборки можно сравнивать с их релизами и не ловить
разницу в поведении рантайма.

## 3. Проверка совместимости — без форка

Форк не нужен ни для сборки, ни для разработки (см. `docs/DECISIONS.md`).
Вместо этого:

```bash
python tools/engine_check.py check --upstream   # клонирует нужные каталоги, сверяет API
python tools/engine_check.py compile            # компилирует наш слой с -Werror
python tools/engine_check.py pin                # зафиксировать проверенный коммит
```

`engine/upstream_pin.json` хранит SHA, на котором мы проверялись. Если
upstream ушёл вперёд — это не поломка, а сигнал: прогнать `compile` и обновить
пин. Так мы узнаём о несовместимости **до** того, как сядем играть.

## 4. Окружение на вашей машине

Уже есть: VS 2022 Community + BuildTools, git, python 3.12, node.
Нужно поставить: `cmake`, `ninja`, Vulkan SDK.

```powershell
winget install Kitware.CMake
winget install Ninja-build.Ninja
# Vulkan SDK: https://sdk.lunarg.com/sdk/download/1.4.357.0/windows/vulkansdk-windows-X64-1.4.357.0.exe
# (или MSYS2: pacman -S mingw-w64-x86_64-toolchain mingw-w64-x86_64-cmake mingw-w64-x86_64-ninja mingw-w64-x86_64-glslang)
```

Переменные, без которых CMake не соберёт графику:

```powershell
$env:VULKAN_SDK = "C:\VulkanSDK\1.4.357.0"
$env:Path += ";$env:VULKAN_SDK\Bin"
```

## 5. Чек-лист «первая сборка прошла»

1. `cmake --version` и `ninja --version` отвечают.
2. `$env:VULKAN_SDK` задан, `glslangValidator.exe` находится.
3. `cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo` — конфигурация без ошибок.
4. `cmake --build build --target Gothic2Notr` — до конца.
5. `build/opengothic/Gothic2Notr.exe -g "C:\Games\Gothic II"` — игра стартует.
6. `python tools/engine_check.py check --upstream` — все заголовки на месте.
