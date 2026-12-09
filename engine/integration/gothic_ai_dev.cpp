#include "gothic_ai_dev.h"

#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#include "gothic.h"
#include "world/world.h"
#include "world/waypoint.h"
#include "world/objects/npc.h"

#ifdef _WIN32
#include <windows.h>
#endif

namespace GothicAi {
namespace {

struct Args {
  std::string readyFile;
  std::string teleport;          // имя вейпоинта
  float       pos[3] = {0, 0, 0};
  bool        hasPos = false;
  int         saveAfterSec  = -1; // -1 — не сохранять
  int         exitAfterSec  = -1; // -1 — не закрывать
  };

Args& cfg() {
  static Args a;
  return a;
  }

bool& initDone() {
  static bool v = false;
  return v;
  }

std::vector<std::string> commandLine() {
  std::vector<std::string> out;
#ifdef _WIN32
  int    argc = 0;
  LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
  if(argv == nullptr)
    return out;
  for(int i = 0; i < argc; ++i) {
    const int need = WideCharToMultiByte(CP_UTF8, 0, argv[i], -1, nullptr, 0, nullptr, nullptr);
    std::string s(size_t(need > 0 ? need - 1 : 0), '\0');
    if(need > 1)
      WideCharToMultiByte(CP_UTF8, 0, argv[i], -1, s.data(), need, nullptr, nullptr);
    out.emplace_back(std::move(s));
    }
  LocalFree(argv);
#endif
  return out;
  }

int secondsOrDefault(const std::vector<std::string>& a, size_t i, int def) {
  if(i + 1 < a.size() && a[i + 1].size() > 0 && a[i + 1][0] != '-') {
    try {
      return std::atoi(a[i + 1].c_str());
      } catch(...) {
      return def;
      }
    }
  return def;
  }

void parse(const std::vector<std::string>& a) {
  auto& c = cfg();
  for(size_t i = 1; i < a.size(); ++i) {
    const std::string& s = a[i];
    if(s == "-devready" && i + 1 < a.size()) {
      c.readyFile = a[++i];
      } else if(s == "-devtp" && i + 1 < a.size()) {
      c.teleport = a[++i];
      } else if(s == "-devpos" && i + 3 < a.size()) {
      c.pos[0]  = float(std::atof(a[i + 1].c_str()));
      c.pos[1]  = float(std::atof(a[i + 2].c_str()));
      c.pos[2]  = float(std::atof(a[i + 3].c_str()));
      c.hasPos  = true;
      i += 3;
      } else if(s == "-devsave") {
      c.saveAfterSec = secondsOrDefault(a, i, 5);
      if(i + 1 < a.size() && a[i + 1].size() > 0 && a[i + 1][0] != '-')
        ++i;
      } else if(s == "-devexit") {
      c.exitAfterSec = secondsOrDefault(a, i, 5);
      if(i + 1 < a.size() && a[i + 1].size() > 0 && a[i + 1][0] != '-')
        ++i;
      }
    }
  }

// Отложенные действия: движок не даёт «тика» в нашем распоряжении, а лезть в
// главный цикл ради отладки не хочется. Поэтому ждём в отдельном потоке —
// оба действия (save/exit) просят движок сделать работу сам, а не лезут в мир.
#ifdef _WIN32
DWORD WINAPI delayedProc(LPVOID) {
  const int saveSec = cfg().saveAfterSec;
  const int exitSec = cfg().exitAfterSec;
  if(saveSec >= 0) {
    Sleep(DWORD(saveSec) * 1000);
    Gothic::inst().quickSave();
    }
  if(exitSec >= 0) {
    Sleep(DWORD(exitSec) * 1000);
    std::exit(0);
    }
  return 0;
  }
#endif

void afterWorldLoaded() {
  if(!cfg().teleport.empty())
    teleportToWaypoint(cfg().teleport);
  if(cfg().hasPos)
    teleportToPos(cfg().pos[0], cfg().pos[1], cfg().pos[2]);
  if(!cfg().readyFile.empty())
    writeReadyMarker(cfg().readyFile);
  }

// Tempest::Signal не принимает свободные функции и лямбды — только пару
// «объект + метод». Поэтому подписка идёт через этот маленький трамплин.
struct WorldHook final {
  void onLoaded() { afterWorldLoaded(); }
  };

WorldHook& hook() {
  static WorldHook h;
  return h;
  }

} // namespace

bool teleportToWaypoint(std::string_view waypoint) {
  auto* w = Gothic::inst().world();
  if(w == nullptr || w->player() == nullptr || waypoint.empty())
    return false;
  const WayPoint* wp = w->findWayPoint(waypoint);
  if(wp == nullptr)
    return false;
  auto& pl = *w->player();
  pl.setPosition(wp->pos);
  return true;
  }

bool teleportToPos(float x, float y, float z) {
  auto* w = Gothic::inst().world();
  if(w == nullptr || w->player() == nullptr)
    return false;
  w->player()->setPosition(x, y, z);
  return true;
  }

bool writeReadyMarker(std::string_view path) {
  auto* w = Gothic::inst().world();
  if(w == nullptr || path.empty())
    return false;
  std::ofstream f(std::string(path).c_str(), std::ios::trunc);
  if(!f)
    return false;
  const auto& pl = w->player();
  f << "{\"ready\":true"
    << ",\"world\":\"" << w->name() << "\""
    << ",\"time\":" << int64_t(w->time().hour() * 60 + w->time().minute()) << "}";
  if(pl != nullptr) {
    const auto p = pl->position();
    f << ",\"player\":[" << p.x << "," << p.y << "," << p.z << "]";
    }
  f << "}\n";
  return bool(f);
  }

void initFromCommandLine() {
  if(initDone())
    return;
  initDone() = true;

  parse(commandLine());
  Gothic::inst().onWorldLoaded.bind(&hook(), &WorldHook::onLoaded);

#ifdef _WIN32
  if(cfg().saveAfterSec >= 0 || cfg().exitAfterSec >= 0) {
    HANDLE th = CreateThread(nullptr, 0, &delayedProc, nullptr, 0, nullptr);
    if(th != nullptr)
      CloseHandle(th);
    }
#endif
  }

} // namespace GothicAi
