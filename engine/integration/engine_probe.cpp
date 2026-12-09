// Минимальная проверка API движка — без Tempest, без rapidjson.
//
// Отдельный файл, потому что он единственный строгий: здесь -Werror имеет
// смысл, наших зависимостей нет вообще. Всё остальное (JSON, снимки мира)
// живёт в engine_json.cpp и компилируется мягче — см. docs/BUILD.md.
//
// Если upstream переименует метод, этот файл перестанет компилироваться.

#include "game/constants.h"
#include "game/gamesession.h"
#include "world/objects/npc.h"
#include "world/world.h"

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

namespace GothicAi {

// Что движок обязан отдать мосту про одного NPC.
struct NpcView {
  uint32_t    engineId = 0;      // стабильный id внутри мира
  std::string npcId;             // "NPC:<engineId>" для протокола
  int32_t     hp       = 0;      // ATR_HITPOINTS
  bool        dead     = false;
  };

inline auto readNpc(World& world, Npc& npc) -> NpcView {
  NpcView v;
  v.engineId = world.npcId(&npc);
  v.npcId    = "NPC:" + std::to_string(v.engineId);
  v.dead     = npc.isDead();
  v.hp       = npc.attribute(ATR_HITPOINTS);
  return v;
  }

// Идентификатор вейпоинта, к которому привязан NPC: мост адресует всё парой
// (world_name, waypoint_name), поэтому имя обязано быть доступно.
inline auto waypointOf(World& world, const Npc& npc) -> std::string {
  const Tempest::Vec3 p  = npc.position();
  const WayPoint*     wp = world.findWayPoint(p, [](const WayPoint&) { return true; });
  if(wp == nullptr)
    return {};
  return wp->name;   // публичное поле, не метод (common/world/waypoint.h:35)
  }

} // namespace GothicAi
