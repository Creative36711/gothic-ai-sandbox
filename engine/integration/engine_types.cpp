// Совместимость с типами upstream OpenGothic — без JSON и внешних библиотек.
//
// Смысл файла: доказать, что наш код понимает публичные типы движка и что их
// API не уехал. Компилируется с -Werror: любое предупреждение здесь — наше.
// Если поле исчезнет из Npc/World, файл перестанет компилироваться — это и
// есть автоматическая проверка совместимости (python tools/engine_check.py compile).
//
// Реальные имена API (проверено `python tools/engine_check.py introspect`):
//   Npc::position()            -> Tempest::Vec3
//   Npc::isDead()              -> bool
//   Npc::attribute(Attribute)  -> int32_t   (ATR_* живут в common/game/constants.h)
//   Npc::setPosition(x,y,z)    -> bool
//   Npc::takeDamage(Npc&, ...) -> void
//   World::npcId(const Npc*)   -> uint32_t
//   World::detectNpcNear(fn)   -> обход ближайших NPC
//   World::detectNpc(pos,r,fn) -> обход NPC в радиусе
//   World::findWayPoint(pos, name) -> const WayPoint*
//   GameSession::player()      -> Npc*

#include "game/constants.h"   // Attribute, ATR_HITPOINTS — глобальный enum движка
#include "game/gamesession.h"
#include "world/objects/npc.h"
#include "world/world.h"

#include <cstdint>
#include <functional>
#include <string>
#include <string_view>
#include <vector>

namespace GothicAi {

// Что движок обязан отдать мосту про одного NPC.
struct NpcView {
  uint32_t             engineId   = 0;      // стабильный id внутри мира
  std::string          npcId;               // "NPC:<engineId>" для протокола
  int32_t              hp         = 0;      // атрибут ATRIB_HITPOINTS
  bool                 dead       = false;
  float                x          = 0;
  float                y          = 0;
  float                z          = 0;
  };

// Приводим float->float без предупреждений, но явно: position() может
// вернуть Vec3 другой точности между версиями Tempest.
inline auto toFloat(double v) -> float { return static_cast<float>(v); }

inline auto readNpc(World& world, Npc& npc) -> NpcView {
  NpcView v;
  v.engineId = world.npcId(&npc);
  v.npcId    = "NPC:" + std::to_string(v.engineId);
  v.dead     = npc.isDead();
  v.hp       = npc.attribute(ATR_HITPOINTS);

  const Tempest::Vec3 pos = npc.position();
  v.x = toFloat(pos.x);
  v.y = toFloat(pos.y);
  v.z = toFloat(pos.z);
  return v;
  }

// Срез окружения игрока: то, что протокол называет npcs_nearby.
// Радиус намеренно маленький: мосту не нужен весь мир, только восприятие.
inline auto nearbyNpcs(World& world, const Npc& player, float radius)
    -> std::vector<NpcView> {
  std::vector<NpcView> out;
  const Tempest::Vec3 p = player.position();
  world.detectNpc(p, radius, [&](Npc& npc) {
    if(&npc == &player)
      return;
    out.emplace_back(readNpc(world, npc));
    });
  return out;
  }

// Проверка, что игрок есть и мир его знает.
inline auto playerOf(GameSession& session) -> Npc* {
  World* w = session.world();
  if(w == nullptr)
    return nullptr;
  return w->player();
  }

// Движение к вейпоинту — то, что делает move_to_waypoint в протоколе.
// Возвращаем false, если вейпоинта нет: это станет command_result rejected,
// а не тихим «ничего не произошло».
inline auto sendToWaypoint(World& world, Npc& npc, std::string_view waypointName) -> bool {
  const Tempest::Vec3 p = npc.position();
  const WayPoint* wp = world.findWayPoint(p, waypointName);
  if(wp == nullptr)
    return false;
  const Tempest::Vec3 dst = wp->position();
  return npc.setPosition(dst.x, dst.y, dst.z);
  }

// Урон: единственный путь, которым мост инициирует бой по команде start_combat.
// Сигнатура повторяет публичный API, поэтому не компилируется, если он изменится.
inline void applyDamage(Npc& victim, Npc& attacker) {
  victim.takeDamage(attacker, nullptr);
  }

} // namespace GothicAi
