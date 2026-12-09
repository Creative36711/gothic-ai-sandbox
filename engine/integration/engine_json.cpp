// Кадры протокола (protocols/bridge.md) на rapidjson — он уже лежит в lib/ движка.
//
// Это НЕ форк движка: файл живёт отдельно и подключается в CMakeLists одним
// исходником. Компилируется без -Werror намеренно: rapidjson в дереве движка
// старый, и его собственные предупреждения при -Werror становятся ошибками
// (см. docs/BUILD.md). Наш код здесь проверяется -Wall -Wconversion, а строгий
// -Werror применяется к engine_types.cpp, где нет внешних библиотек.
//
// Что здесь есть:
//   1. кадры протокола (protocols/bridge.md) на rapidjson — уже лежит в lib/ движка;
//   2. снимок мира из реальных типов движка (Npc, World) — только чтение;
//   3. разбор батча команд с честным отказом на неизвестный инструмент.
//
// Куда вешать хуки (этап 2, по одному шагу):
//   Gothic::onWorldLoaded   -> hello + первый world_snapshot
//   Npc::takeDamage(...)    -> event damage / death
//   активация NPC игроком   -> event npc_focus
//   тик                     -> применение Command через Npc::setPosition и пр.

#include <rapidjson/document.h>
#include <rapidjson/stringbuffer.h>
#include <rapidjson/writer.h>

#include <cstdint>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace GothicAi {

using JsonAlloc = rapidjson::Document::AllocatorType;

// Значение-строка с явной длиной: std::string_view может не быть
// NUL-терминированным, а стирать это в угоду API незачем.
inline auto jstr(std::string_view v, JsonAlloc& a) -> rapidjson::Value {
  return rapidjson::Value(v.data(), static_cast<rapidjson::SizeType>(v.size()), a);
  }

// Ключ члена: rapidjson принимает только StringRef, а не Value.
inline auto jkey(std::string_view v) -> rapidjson::Value::StringRefType {
  return rapidjson::StringRef(v.data(), static_cast<rapidjson::SizeType>(v.size()));
  }

// ------------------------------------------------------------------ кадры

struct Vec3d {
  double x = 0;
  double y = 0;
  double z = 0;
  };

struct NpcRow {
  std::string npcId;
  std::string scriptName;
  std::string displayName;
  std::string guild;
  std::string attitude   = "NEUTRAL";
  int32_t     hp         = 0;
  Vec3d       pos;
  std::string waypoint;
  bool        dead       = false;
  bool        inCombat   = false;
  };

struct Command {
  std::string tool;
  std::string cmdId;
  std::string argsJson;
  int32_t     delayMs = 0;
  };

class Frame {
  public:
    Frame() {
      doc.SetObject();
      }

    auto alloc() -> JsonAlloc& { return doc.GetAllocator(); }

    template<class T>
    Frame& value(std::string_view key, T v) {
      doc.AddMember(jkey(key), v, alloc());
      return *this;
      }

    Frame& str(std::string_view key, std::string_view v) {
      doc.AddMember(jkey(key), jstr(v, alloc()), alloc());
      return *this;
      }

    // Вставляет готовое значение (массив/объект), построенное на том же
    // аллокаторе. Копирование в rapidjson запрещено — только перемещение.
    Frame& raw(std::string_view key, rapidjson::Value&& v) {
      doc.AddMember(jkey(key), v, alloc());
      return *this;
      }

    auto take() -> std::string {
      rapidjson::StringBuffer buf;
      rapidjson::Writer<rapidjson::StringBuffer> w(buf);
      doc.Accept(w);
      return std::string(buf.GetString(), buf.GetSize());
      }

  private:
    rapidjson::Document doc;
  };

// Первый кадр после подключения: кто мы, какие миры знаем, что умеем.
inline auto buildHello(std::string_view profileId, std::string_view build,
                       const std::vector<std::string>& worlds,
                       const std::vector<std::string>& capabilities) -> std::string {
  Frame f;
  auto& a = f.alloc();

  rapidjson::Value engine(rapidjson::kObjectType);
  engine.AddMember(jkey("name"), jstr("OpenGothic", a), a);
  engine.AddMember(jkey("build"), jstr(build, a), a);

  rapidjson::Value worldArr(rapidjson::kArrayType);
  for(const auto& w: worlds) {
    rapidjson::Value item(rapidjson::kObjectType);
    item.AddMember(jkey("world_name"), jstr(w, a), a);
    item.AddMember(jkey("active"), false, a);
    worldArr.PushBack(item, a);
    }

  rapidjson::Value capArr(rapidjson::kArrayType);
  for(const auto& c: capabilities)
    capArr.PushBack(jstr(c, a), a);

  f.str("type", "hello");
  f.str("protocol", "0.1");
  f.str("profile_id", profileId);
  f.raw("engine", std::move(engine));
  f.raw("worlds", std::move(worldArr));
  f.raw("capabilities", std::move(capArr));
  return f.take();
  }

// Снимок мира. Принимает уже подготовленные строки: функция обязана быть
// тестируемой без VDF с игрой (в CI игровых данных нет и не будет).
// Игрок передаётся отдельным полем `player`: если он попадал в npcs_nearby,
// режиссёр адресовал реплики самому герою (NPC:0).
inline auto buildSnapshot(std::string_view worldName, int32_t gameTime, int32_t day,
                          std::string_view weather, const std::vector<NpcRow>& npcs,
                          const NpcRow* player = nullptr) -> std::string {
  Frame f;
  auto& a = f.alloc();

  rapidjson::Value arr(rapidjson::kArrayType);
  for(const auto& n: npcs) {
    rapidjson::Value o(rapidjson::kObjectType);
    o.AddMember(jkey("npc_id"),       jstr(n.npcId, a),       a);
    o.AddMember(jkey("script_name"),  jstr(n.scriptName, a),  a);
    o.AddMember(jkey("display_name"), jstr(n.displayName, a), a);
    o.AddMember(jkey("guild"),        jstr(n.guild, a),       a);
    o.AddMember(jkey("attitude"),     jstr(n.attitude, a),    a);
    o.AddMember(jkey("waypoint"),     jstr(n.waypoint, a),    a);
    o.AddMember(jkey("hp"),           n.hp,                   a);
    o.AddMember(jkey("is_dead"),      n.dead,                 a);
    o.AddMember(jkey("is_in_combat"), n.inCombat,             a);

    rapidjson::Value pos(rapidjson::kArrayType);
    pos.PushBack(n.pos.x, a);
    pos.PushBack(n.pos.y, a);
    pos.PushBack(n.pos.z, a);
    o.AddMember(jkey("pos"), pos, a);
    arr.PushBack(o, a);
    }

  if(player != nullptr) {
    rapidjson::Value o(rapidjson::kObjectType);
    o.AddMember(jkey("npc_id"),       jstr(player->npcId, a),       a);
    o.AddMember(jkey("display_name"), jstr(player->displayName, a), a);
    o.AddMember(jkey("guild"),        jstr(player->guild, a),       a);
    o.AddMember(jkey("hp"),           player->hp,                   a);
    rapidjson::Value pos(rapidjson::kArrayType);
    pos.PushBack(player->pos.x, a);
    pos.PushBack(player->pos.y, a);
    pos.PushBack(player->pos.z, a);
    o.AddMember(jkey("pos"), pos, a);
    f.raw("player", std::move(o));
    }

  f.str("type", "world_snapshot");
  f.str("world_name", worldName);
  f.value("game_time", gameTime);
  f.value("day", day);
  f.str("weather", weather);
  f.raw("npcs_nearby", std::move(arr));
  return f.take();
  }

struct ParseStats {
  std::vector<Command> commands;
  std::vector<std::string> rejected;   // "cmd_id:unknown_tool" — уходят в command_result
  };

// Разбор батча. Неизвестный инструмент обязан стать явным отказом, а не
// молчаливым игнором: иначе режиссёр не узнает, что его ход не применён.
inline auto parseCommands(std::string_view json,
                          const std::vector<std::string>& knownTools) -> ParseStats {
  ParseStats out;
  rapidjson::Document doc;
  doc.Parse(json.data(), static_cast<size_t>(json.size()));
  if(doc.HasParseError() || !doc.IsObject())
    return out;

  auto it = doc.FindMember("commands");
  if(it == doc.MemberEnd() || !it->value.IsArray())
    return out;

  for(const auto& c: it->value.GetArray()) {
    if(!c.IsObject())
      continue;
    Command cmd;
    if(auto t = c.FindMember("tool"); t != c.MemberEnd() && t->value.IsString())
      cmd.tool.assign(t->value.GetString(), t->value.GetStringLength());
    if(auto t = c.FindMember("cmd_id"); t != c.MemberEnd() && t->value.IsString())
      cmd.cmdId.assign(t->value.GetString(), t->value.GetStringLength());
    if(auto t = c.FindMember("delay_ms"); t != c.MemberEnd() && t->value.IsInt())
      cmd.delayMs = t->value.GetInt();
    if(auto t = c.FindMember("args"); t != c.MemberEnd() && t->value.IsObject()) {
      rapidjson::StringBuffer buf;
      rapidjson::Writer<rapidjson::StringBuffer> w(buf);
      t->value.Accept(w);
      cmd.argsJson.assign(buf.GetString(), buf.GetSize());
      }

    bool known = false;
    for(const auto& k: knownTools)
      known = known || (k == cmd.tool);

    if(cmd.tool.empty() || !known)
      out.rejected.push_back(cmd.cmdId + ":unknown_tool");
    else
      out.commands.emplace_back(std::move(cmd));
    }
  return out;
  }

} // namespace GothicAi
