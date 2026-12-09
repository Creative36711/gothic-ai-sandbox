#include "gothic_ai_dev.h"

#include <chrono>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#include "bridge_game.h"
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

struct State {
  bool                        armed   = false; // мир загружен, отсчёт пошёл
  std::chrono::steady_clock::time_point start;
  bool                        saved   = false;
  bool                        exited  = false;
  };

State& state() {
  static State s;
  return s;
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

// Отложенные действия выполняются из Gothic::tick — то есть в главном
// потоке и в кадре. Отдельный поток для этого не годится: save() делает
// снимок кадра через device.readPixels, а GPU-вызовы из чужого потока
// роняют процесс.
void afterWorldLoaded() {
  bridgeOnWorldLoaded();
  state().armed = true;
  state().start = std::chrono::steady_clock::now();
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
    << ",\"time\":" << int64_t(w->time().hour() * 60 + w->time().minute());
  if(pl != nullptr) {
    const auto p = pl->position();
    f << ",\"player\":[" << p.x << "," << p.y << "," << p.z << "]";
    }
  f << "}\n";
  return bool(f);
  }

void onTick() {
  bridgeOnTick();

  auto& st = state();
  if(!st.armed)
    return;
  const int64_t ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::steady_clock::now() - st.start).count();

  if(!st.saved && cfg().saveAfterSec >= 0 && ms >= int64_t(cfg().saveAfterSec) * 1000) {
    st.saved = true;
    Gothic::inst().quickSave();
    }

  if(!st.exited && cfg().exitAfterSec >= 0 && ms >= int64_t(cfg().exitAfterSec) * 1000) {
    st.exited = true;
    std::exit(0);
    }
  }

void initFromCommandLine() {
  if(initDone())
    return;
  initDone() = true;

  parse(commandLine());
  bridgeInitFromCommandLine();
  Gothic::inst().onWorldLoaded.bind(&hook(), &WorldHook::onLoaded);
  }

} // namespace GothicAi
