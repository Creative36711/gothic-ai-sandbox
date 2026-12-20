#include "bridge_game.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include <Tempest/Log>
#include <Tempest/Sound>
#include <Tempest/SoundEffect>

#include "bridge_net.h"
#include "game_shot.h"
#include "gothic_ai_dev.h"
#include "line_board.h"
#include "key_capture.h"
#include "player_input.h"
#include "engine_json.cpp"   // кадры протокола: hello / world_snapshot / parseCommands

#include "gothic.h"
#include "world/world.h"
#include "world/waypoint.h"
#include "world/objects/npc.h"
#include "world/aiqueue.h"
#include "game/constants.h"
#include "game/aiouputpipe.h"
#include "game/gamesession.h"
#include "game/gamescript.h"

#ifdef _WIN32
#include <windows.h>
#endif

namespace GothicAi {
namespace {

// Ближе этого NPC попадают в снимок: мост адресует разговор только тех,
// кого игрок реально видит рядом.
constexpr float kNearbyRadius = 2500.f;   // игровые единицы (~25 м)
// Мост говорит в метрах, движок — в сантиметрах. Без пересчёта валидатор
// видит дистанцию в 100 раз больше и отклоняет любую реплику.
constexpr double kUnitsToMeters = 0.01;
constexpr size_t kNearbyLimit = 10;
constexpr int64_t kSnapshotMs = 500;
constexpr int64_t kReconnectMs = 5000;
// Не чаще одного `npc_focus` на смену цели: иначе каждый взгляд по стороне
// тратит ход режиссёра.
constexpr int64_t kFocusEventMs = 1500;

struct State {
  bool        enabled = false;
  bool        tickLogged = false;
  bool        connectFailureLogged = false;
  std::string host   = "127.0.0.1";
  uint16_t port      = 8770;
  std::string addr;

  WebSocketClient ws;
  bool     helloDone = false;
  int64_t  nextConnectMs = 0;
  int64_t  lastSnapshotMs = 0;
  int32_t  seq = 0;
  std::string worldName;
  // Кого видели в последнем снимке: по этому списку находим адресата реплики,
  // не перебирая весь мир.
  std::vector<std::pair<std::string, Npc*>> nearby;
  bool     eventSent = false;

  // Наблюдение за диалогом. `Npc::startDialog` не зовёт наш код, но ставит
  // собеседника в `lookAtTarget` — по этому полю и видно, что игрок с кем-то
  // заговорил. Пара (id собеседника, тик) нужна, чтобы не отправлять событие
  // каждый кадр: режиссёр должен получать одно `dialog_open` на диалог.
  int32_t     eventSeq = 0;        // счётчик id событий (не путать со снимками)
  bool        dialogBound = false; // подписка на onDialogPipe уже сделана
  bool        dialogStateHooked = false;
  PlayerInput playerInput;         // поле ввода реплики игрока (шаг ③)
  LineBoard   lineBoard;           // строка разговора: имя + реплика
  std::string autoSay;             // -bridge-autosay: за игрока вводит тест
  bool        autoDone    = false; // тест уже прогнан: второй раз не надо
  bool        autoHold    = false; // -bridge-holdinput: открыть и не подтверждать
  int         autoCancelMs = 0;    // -bridge-autocancel N: автотест нажатия Esc
  int64_t     autoStartMs = 0;     // когда заметили загруженный мир
  std::string dialogNpc;           // "NPC:<id>" открытого диалога ("" — нет)
  std::string lastSayId;           // кому адресован последний npc_say
  // Показанная реплика: когда догрузится озвучка, перерисуем её по настоящей
  // длине звука, чтобы текст не гас раньше голоса.
  std::string lastLineText;
  std::string lastLineSpeaker;
  std::string lastSayText;         // его текст — нужен, если озвучка придёт позже
  Tempest::SoundEffect voice;      // проигрывается в тике, не в потоке сокета
  std::string voicePath;           // ждёт тика, чтобы загрузиться в главном потоке
  std::string voiceNpc;

  // Фокус игрока: на кого он смотрит. `npc_focus` — самое частое событие и
  // главный вход режиссёра, поэтому шлём только при смене цели и не чаще
  // kFocusEventMs, иначе очередь команд забьётся пустыми ходами.
  std::string focusNpc;
  int64_t     lastFocusEventMs = 0;

  // `ask_player` нельзя обслуживать внутри тика: тик — часть кадра, и пока он
  // крутит цикл событий, `MainWindow` не рисует. Поле ввода появлялось бы
  // «в никуда». Поэтому команда запоминается и живёт до Enter в `bridgeOnTick`.
  // Панель «Сказать:» открывается сама, как только движок начал диалог.
  // Опираться на `ask_player` нельзя: его присылает модель, а бесплатные
  // шлюзы регулярно отвечают одной репликой NPC и забывают про ask_player —
  // человек при этом остаётся без поля ввода и не понимает, что делать.
  int64_t     talkDueMs = 0;       // когда открыть поле (0 — не надо)
  std::string talkNpc;             // с кем говорит игрок в этом поле
  // «Рельсы вырезаны»: скриптовые диалоги не открываются, меню с готовыми
  // вариантами не появляется, разговор ведёт режиссёр. Включено по умолчанию —
  // ванильные диалоги в проекте не нужны и мешают играть: готовые варианты
  // отвечают за игрока и сбивают с мысли. `play --scripted` возвращает
  // поведение оригинала (и `-bridge-scripted` для запуска мимо лаунчера).
  bool        aiDialogs = true;
  bool        scriptedDialogs = false;
  bool        hardRails = false;   // -bridge-hard-rails: забирать трубу диалога
  uint32_t    scriptDialogNpc = ~0u;  // с кем шёл перехваченный диалог
  int64_t     aiDialogUntilMs = 0;    // до какого момента считаемся «в диалоге»
  int64_t     quietAfterEscMs = 0;    // до какого момента Esc не открывает меню
  bool        dlgTaken   = false;     // труба диалога у нас, ответ ещё не дан
  int         dlgAnswers = 0;         // сколько вариантов мы уже выбрали
  int64_t     dlgNextMs  = 0;         // когда отвечать (даём скрипту договорить)
  // Скрипт портовой версии умеет перезапускать вступление десятки раз в
  // минуту. Не запускаем его модальный info-диалог: одно событие режиссёру
  // превращает это в короткое приветствие, пока игрок сохраняет управление.
  std::map<std::string,int64_t> greetedMs;
  std::string ambientGreetingNpc;
  int64_t     ambientGreetingUntilMs = 0;
  int64_t     lastAmbientGreetingMs = 0;
  uint32_t    aiDialogPlayer  = ~0u;
  int         scriptLines = 0;        // сколько реплик скрипта ушло в лог
  bool        talkFree = false;    // поле открыто хуком, а не командой
  std::string talkFreeNpc;
  std::string pendingAsk;          // cmd_id команды `ask_player`, ждущей ответа
  std::string pendingAskNpc;       // кому адресована реплика
  bool        pendingAskAuto = false; // текст для этого ввода — из -bridge-autosay

  // `-bridge-shot <файл>`: снять кадр окна игры. PrintWindow на Vulkan-окне
  // отдаёт белый прямоугольник, а CopyFromScreen ловит верхнее окно; поэтому
  // снимаем через BitBlt после `-dx12` и паузы — иначе проверять изменения
  // глазами приходится догадками.
  std::string shotPath;
  bool        shotDone  = false;
  int64_t     shotDueMs = 0;       // 0 — ждём загрузки мира, потом считаем от неё
  // Кадр «поле открыто»: первый кадр снимается сразу по реплике NPC, а поле к
  // этому моменту ещё закрыто. Для проверки вида поля нужен второй, позже.
  int64_t     shot2DueMs = 0;
  bool        shot2Done  = false;
  int64_t     lineShownMs = 0;     // когда на экране появилась строка разговора
  // Короткая защита от нажатия, которым игрок начал разговор или отправил
  // реплику: она не должна тут же сработать как игровая команда. Это десятки
  // миллисекунд, а не блокировка на время диалога.
  int64_t     inputGuardUntilMs = 0;
  // Постановка NPC, пока игрок печатает. Живой случай 2026-12-11: «не успеваю
  // отвечать — одна реплика за другой». Причина в цепочке: `npc_say` ставит
  // поле ввода через talkDueMs, режиссёр присылает ещё реплику, а поле
  // переоткрывается. Теперь реплика, пришедшая в открытое поле, не теряется и
  // не наезжает: она показывается, когда игрок ответит или закроет поле.
  std::string pendingLineSpeaker;
  std::string pendingLineText;
  int         pendingLineSec = 0;
  bool        pendingLinePlayer = false;
  // Последняя реплика игрока: её видно в панели, чтобы разговор читался
  // историей, а не одной строчкой NPC.
  std::string lastPlayerLine;
  bool        testLine = false;    // -bridge-testline: показать строку-образец

  // Подсказка человеку после загрузки мира. Стоит один флаг и время загрузки:
  // без подсказки игрок стоит перед NPC и не знает, что «использовать» — это
  // Ctrl, а поле ответа — это панель сверху, а не чат.
  // Крайний срок отказа по Esc. Убирает паузу «поле закрылось, но разговор
  // ещё может вернуться»: пока он не истёк, хуки поля не взводятся.
  int64_t     noTalkUntilMs = 0;
  // С кем игрок закрыл разговор по Esc. До нового Ctrl по этому NPC режиссёр
  // не получает `dialog_open`, и поле не открывается: иначе режиссёр сам
  // возвращает разговор через полминуты, и Esc снова выглядит сломанным.
  std::string talkMutedNpc;

  int64_t     worldLoadedMs = -1;
  bool        hintShown     = false;
  };

State& st() {
  static State s;
  return s;
  }

int64_t nowMs() {
  using namespace std::chrono;
  return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
  }

std::vector<std::string> argvUtf8() {
  std::vector<std::string> out;
#ifdef _WIN32
  int     argc = 0;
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

// Строки мира приходят из DAT в кодировке мода (для русской версии — cp1251),
// а протокол моста — UTF-8. Без перекодировки сервер рвёт соединение на
// UnicodeDecodeError, что выглядит как «мост не работает».
auto toLower(std::string s) -> std::string {
  for(auto& c : s)
    if(c >= 'A' && c <= 'Z')
      c = char(c - 'A' + 'a');
  return s;
  }

auto toUtf8(std::string_view s) -> std::string {
#ifdef _WIN32
  if(s.empty())
    return {};
  const int wn = MultiByteToWideChar(1251, 0, s.data(), int(s.size()), nullptr, 0);
  if(wn <= 0)
    return std::string(s);
  std::wstring w(size_t(wn), L'\0');
  MultiByteToWideChar(1251, 0, s.data(), int(s.size()), w.data(), wn);
  const int un = WideCharToMultiByte(CP_UTF8, 0, w.data(), wn, nullptr, 0, nullptr, nullptr);
  if(un <= 0)
    return std::string(s);
  std::string out(size_t(un), '\0');
  WideCharToMultiByte(CP_UTF8, 0, w.data(), wn, out.data(), un, nullptr, nullptr);
  return out;
#else
  return std::string(s);
#endif
  }

// Обратное направление: мост говорит в UTF-8, а шрифты игры ждут байты
// кодировки мода (cp1251). Без перекодировки субтитр превращается в мусор.
auto fromUtf8(std::string_view s) -> std::string {
#ifdef _WIN32
  if(s.empty())
    return {};
  const int wn = MultiByteToWideChar(CP_UTF8, 0, s.data(), int(s.size()), nullptr, 0);
  if(wn <= 0)
    return std::string(s);
  std::wstring w(size_t(wn), L'\0');
  MultiByteToWideChar(CP_UTF8, 0, s.data(), int(s.size()), w.data(), wn);
  const int an = WideCharToMultiByte(1251, 0, w.data(), wn, nullptr, 0, nullptr, nullptr);
  if(an <= 0)
    return std::string(s);
  std::string out(size_t(an), '\0');
  WideCharToMultiByte(1251, 0, w.data(), wn, out.data(), an, nullptr, nullptr);
  return out;
#else
  return std::string(s);
#endif
  }

// Есть ли файл: путь к озвучке приходит извне (это кэш TTS на стороне
// режиссёра), поэтому существование проверяем, а не доверяем.
auto fileExists(const std::string& path) -> bool {
  std::ifstream f(path.c_str(), std::ios::binary);
  return bool(f);
  }

// Отношение NPC к игроку в терминах протокола.
//
// До 2026-12-13 в каждом снимке стояло `NEUTRAL`: строка была константой в
// `engine_json.cpp`, и режиссёр не видел, что стражник уже настроен враждебно.
// Берём настоящее значение из движка: `Npc::attitude()` — это
// `permAttitude`, ровно то, что проверяет `GameScript::personAttitude`, когда
// цель — игрок. `ATT_NULL` (-1) означает «личного отношения нет, работает
// таблица гильдий» — в протокол уходит `NEUTRAL`, потому что вычислить
// гильдейное отношение для нашего слоя нельзя без правки чужого кода.
//
// `FEAR` в порте G1 нет: в движке четыре состояния (HOSTILE/ANGRY/NEUTRAL/
// FRIENDLY). Поэтому `set_attitude` с `FEAR` честно отклоняется, а не
// превращается в «нейтрально» — врать модели про исполненное нельзя.
auto attitudeName(Attitude att) -> const char* {
  switch(att) {
    case ATT_HOSTILE:  return "HOSTILE";
    case ATT_ANGRY:    return "ANGRY";
    case ATT_NEUTRAL:  return "NEUTRAL";
    case ATT_FRIENDLY: return "FRIEND";
    default:           return "NEUTRAL";
    }
  }

// Имя говорящего по id из последнего снимка (пусто, если не нашли).
auto speakerName(std::string_view id) -> std::string {
  for(const auto& it : st().nearby) {
    if(it.first == id && it.second != nullptr)
      return toUtf8(it.second->displayName());
    }
  return {};
  }

// ------------------------------------------------------------------ снимок

auto npcIdOf(World& w, const Npc& n) -> std::string {
  return "NPC:" + std::to_string(w.npcId(&n));
  }

bool isAmbientGreeting(std::string_view npcId, int64_t now) {
  const auto& s = st();
  return !npcId.empty() && s.ambientGreetingNpc == npcId &&
         now < s.ambientGreetingUntilMs;
  }

auto npcRow(World& w, const Npc& n) -> NpcRow {
  NpcRow row;
  row.npcId       = npcIdOf(w, n);
  row.scriptName  = row.npcId;
  row.displayName = toUtf8(n.displayName());
  row.guild       = std::to_string(int(n.guild()));
  // Отношение — к игроку: режиссёр ведёт разговор с героем, а не с миром.
  row.attitude    = attitudeName(n.attitude());
  row.hp          = n.attribute(ATR_HITPOINTS);
  row.dead        = n.isDead();
  // Бой — состояние, а не намерение: `isAttack()` — это `ZS_Attack`.
  // В снимке поле было константой `false`, и модель никогда не видела драку.
  row.inCombat    = n.isAttack();
  const auto p    = n.position();
  row.pos         = Vec3d{double(p.x) * kUnitsToMeters,
                          double(p.y) * kUnitsToMeters,
                          double(p.z) * kUnitsToMeters};
  if(const WayPoint* wp = n.currentWayPoint())
    row.waypoint = toUtf8(wp->name);
  return row;
  }

auto buildWorldSnapshot() -> std::string {
  auto* w = Gothic::inst().world();
  if(w == nullptr)
    return {};

  std::vector<NpcRow> rows;
  NpcRow hero;
  bool   hasHero = false;
  auto&  s       = st();
  auto&  known   = s.nearby;
  known.clear();
  if(Npc* pl = w->player()) {
    hero    = npcRow(*w, *pl);
    hasHero = true;
    rows.reserve(kNearbyLimit);
    const auto center = pl->position();
    // Один и тот же NPC не должен попасть в снимок дважды: режиссёр считает
    // адресатов, а не строки.
    auto addNpc = [&](Npc& n) {
      if(&n == pl || rows.size() >= kNearbyLimit)
        return;
      const auto id = npcIdOf(*w, n);
      for(const auto& it : known) {
        if(it.first == id)
          return;
        }
      rows.push_back(npcRow(*w, n));
      known.emplace_back(id, &n);
      };
    // 1. Собственный «рядом» движка (`npcNear`): по нему же работает подсветка
    // цели, значит он заведомо живой. В порту G1 радиусный обход ниже отдавал
    // пусто — режиссёр получал снимок, где кроме игрока нет ни одного NPC, и
    // отклонял любую реплику как `unknown_npc` (живой прогон 2026-12-09).
    w->detectNpcNear(addNpc);
    // 2. Радиусный обход — расширение: в G2 `npcNear` узкий.
    auto collect = [&](float radius) {
      w->detectNpc(center, radius, addNpc);
      };
    collect(kNearbyRadius);
    if(rows.empty())
      collect(kNearbyRadius * 4.f);
    // 3. Собеседник открытого диалога обязан быть в снимке, даже если формально
    // далеко (скриптовая сцена, разговор через триггер): иначе модель не может
    // ему ответить — `npc_say` отклонится валидатором.
    if(s.dialogNpc.rfind("NPC:", 0) == 0) {
      const auto id = uint32_t(std::strtoul(s.dialogNpc.c_str() + 4, nullptr, 10));
      if(Npc* n = w->npcById(id))
        addNpc(*n);
      }
    }

  const auto t = w->time();
  const int32_t minutes = int32_t(t.hour() * 60 + t.minute());
  return buildSnapshot(toUtf8(w->name()), minutes, int32_t(t.day()),
                       "SUNNY", rows, hasHero ? &hero : nullptr);
  }

// ------------------------------------------------------------------ команды

auto commandResult(std::string_view cmdId, std::string_view status,
                   std::string_view reason = {}, std::string_view detail = {}) -> std::string {
  std::string out = "{\"type\":\"command_result\",\"cmd_id\":\"";
  out += cmdId;
  out += "\",\"status\":\"";
  out += status;
  out += "\"";
  if(!reason.empty()) { out += ",\"reason\":\"";  out += reason;  out += "\""; }
  if(!detail.empty()) { out += ",\"detail\":\"";  out += detail;  out += "\""; }
  out += "}";
  return out;
  }

// Достаёт строковое поле из args-объекта (уже сериализованного rapidjson'ом).
auto argString(std::string_view argsJson, std::string_view key) -> std::string {
  rapidjson::Document d;
  d.Parse(argsJson.data(), static_cast<size_t>(argsJson.size()));
  if(d.HasParseError() || !d.IsObject())
    return {};
  auto it = d.FindMember(rapidjson::StringRef(key.data(), static_cast<rapidjson::SizeType>(key.size())));
  if(it == d.MemberEnd() || !it->value.IsString())
    return {};
  return std::string(it->value.GetString(), it->value.GetStringLength());
  }

// Вид реплики в разговоре: имя говорящего над жёлтой строкой, как в
// диалоговом окне игры. В движке для этого есть три места, и ни одно не
// годится без оговорок:
//
//   * `Gothic::onPrint` — системный лог («взял предмет», «взломал замок»).
//     Именно его мы использовали раньше, и именно он дал «журнал вместо
//     диалога»;
//   * `DialogMenu::aiOutput` — настоящее диалоговое окно, но принимает не
//     строку, а идентификатор из базы реплик (`messageByName`/`messageTime`);
//     референсный GothicAI поэтому регистрирует свои строки как сообщения. У
//     нас база чужая (порт G1), своих id в ней нет;
//   * `Gothic::onPrintScreen` → `DialogMenu::printScreen` — записи складываются,
//     но рисуются только в `DialogMenu::paintEvent`, а этот виджет в простое не
//     перерисовывается: вызов проходит без ошибок, текста на экране нет.
//
// Остаётся свой оверлей (`line_board.*`): рисуем сами — получаем ровно нужный
// вид и полный контроль над временем показа. Цена — свой код отрисовки вместо
// движкового, и это осознанный размен: он полностью в нашей части и не трогает
// чужой UI.
// Модель иногда присылает текстом сам вызов инструмента вместо реплики.
// Показывать такое игроку нельзя (живой кадр 2026-12-11: в диалоге строчка
// `npc_say(npc_id=..., text=...) ask_player()`). Режиссёр такое вылавливает и
// разбирает у себя, здесь — последняя сетка на случай нового источника.
bool looksLikeToolCall(std::string_view t) {
  return t.find("npc_say(") != std::string_view::npos ||
         t.find("ask_player(") != std::string_view::npos ||
         t.find("npc_emote(") != std::string_view::npos ||
         t.find("dialog_choice(") != std::string_view::npos;
  }

void showLine(std::string_view speaker, std::string_view text, int seconds,
              bool playerLine = false) {
  if(text.empty())
    return;
  if(looksLikeToolCall(text)) {
    Tempest::Log::i("[bridge] реплика похожа на вызов инструмента, не показываю: ", text);
    return;
    }
  const int sec = std::clamp(seconds, 4, 30);
  // Пока человек печатает, реплики NPC не показываем поверх поля: они встают
  // в очередь (одна, последняя) и появятся после Enter/Esc. Реплика самого
  // игрока показывается сразу — это ответ на то, что он только что набрал.
  if(!playerLine && st().playerInput.isOpen()) {
    auto& s2 = st();
    s2.pendingLineSpeaker = std::string(speaker);
    s2.pendingLineText    = std::string(text);
    s2.pendingLineSec     = sec;
    s2.pendingLinePlayer  = false;
    Tempest::Log::i("[bridge] реплика отложена: игрок печатает (", speaker, ")");
    return;
    }
  // Свой оверлей, а не средства движка: `onPrint` — системный лог, а
  // `onPrintScreen` рисуется только внутри `DialogMenu::paintEvent`, и в
  // простое на экране ничего не появляется (проверено кадром из игры).
  if(playerLine)
    st().lastPlayerLine = std::string(text);
  st().lineBoard.show(speaker, text, sec, playerLine);
  st().lineShownMs = nowMs();
  Tempest::Log::i("[bridge] субтитр [", playerLine ? "герой" : std::string(speaker),
                  "] ", text, " (", sec, " с)");
  }

// Сколько держать строку, если озвучки ещё нет: примерно как её читают вслух.
int lineSeconds(std::string_view text) {
  return int(std::clamp<size_t>(text.size() / 16, 2, 20));
  }

void executeSay(const Command& cmd) {
  const auto text = argString(cmd.argsJson, "text");
  const auto id   = argString(cmd.argsJson, "npc_id");
  auto* w = Gothic::inst().world();
  if(text.empty() || w == nullptr) {
    st().ws.sendText(commandResult(cmd.cmdId, "rejected", "empty_text"));
    return;
    }

  const auto speaker = speakerName(id);

  if(const char* diag = std::getenv("GOTHIC_AI_TRACE"); diag != nullptr) {
    FILE* f = std::fopen("bridge_trace.txt", "a");
    if(f != nullptr) {
      std::fprintf(f, "say len=%d hex=", int(text.size()));
      for(size_t i = 0; i < text.size() && i < 24; ++i)
        std::fprintf(f, "%02X ", (unsigned char)text[i]);
      std::fprintf(f, "\n");
      std::fclose(f);
      }
    }

  const std::string line = speaker.empty() ? text : (speaker + ": " + text);
  Tempest::Log::i("[bridge] npc_say ", id, " -> ", line);
  const int sec = lineSeconds(text);
  showLine(speaker, text, sec);
  st().lastSayId    = id;
  st().lastLineText = text;
  st().lastLineSpeaker = speaker;

  // Панель «Сказать:» обязана появиться САМА после реплики NPC, не надеясь на
  // `ask_player`: иначе разговор умирает после первой же фразы игрока (на живой
  // игре ушло ровно одно сообщение, дальше поле не открывалось).
  const int64_t now = nowMs();
  if(!st().playerInput.isOpen() && st().pendingAsk.empty() &&
     now >= st().noTalkUntilMs && st().talkMutedNpc != id &&
     !isAmbientGreeting(id, now)) {
    st().talkDueMs = nowMs() + int64_t(sec) * 1000 + 400;
    st().talkNpc   = id;
    }

  st().ws.sendText(commandResult(cmd.cmdId, "ok"));
  }

void beginAskPlayer(const Command& cmd);

// Номер NPC из "NPC:13". `false` — это не адрес из снимка (игрок, опечатка),
// и такой запрос должен стать явным отказом, а не «поменяли не тому».
auto npcIdNumber(std::string_view id, uint32_t& out) -> bool {
  if(id.rfind("NPC:", 0) != 0)
    return false;
  const auto digits = id.substr(4);
  if(digits.empty())
    return false;
  for(const char c : digits)
    if(c < '0' || c > '9')
      return false;
  out = uint32_t(std::strtoul(std::string(digits).c_str(), nullptr, 10));
  return true;
  }

// `set_attitude` — второй инструмент, который исполняет движок (этап ④).
//
// Что реально меняется: `Npc::setAttitude` пишет `permAttitude`, а его читает
// `GameScript::personAttitude`, когда одной из сторон разговора является
// игрок (`npc.isEnemy(player)` → `personAttitude(...)==ATT_HOSTILE`). То есть
// после `HOSTILE` NPC считает героя врагом и вступает в бой по обычным
// правилам мира. Это и есть проверяемый на экране эффект.
//
// Чего инструмент НЕ делает и почему честно отказывает:
//   * `FEAR` — такого состояния в движке нет (есть HOSTILE/ANGRY/NEUTRAL/
//     FRIENDLY) — `unknown_attitude`;
//   * цель, отличная от игрока, — личное отношение в порте G1 работает только
//     через пару с игроком, отношение NPC↔NPC считается по таблице гильдий;
//     менять её на ходу значит править чужой код — `unsupported_target`;
//   * NPC нет в мире/снимке — `unknown_npc`;
//   * NPC уже мёртв — `npc_dead`.
void executeSetAttitude(const Command& cmd) {
  const auto who    = argString(cmd.argsJson, "npc_id");
  const auto target = argString(cmd.argsJson, "target_id");
  const auto value  = argString(cmd.argsJson, "value");

  if(target != "PLAYER") {
    // Пустой `target_id` тоже сюда: валидатор такое пропускает редко, но
    // движок обязан объяснить отказ, а не молча ничего не сделать.
    Tempest::Log::i("[bridge] set_attitude: цель не игрок, отклоняю: ", target);
    st().ws.sendText(commandResult(cmd.cmdId, "rejected", "unsupported_target",
                                   target.empty() ? "target_id пуст" : target));
    return;
    }

  Attitude att = ATT_NULL;
  if(value == "HOSTILE")
    att = ATT_HOSTILE;
  else if(value == "ANGRY")
    att = ATT_ANGRY;
  else if(value == "NEUTRAL")
    att = ATT_NEUTRAL;
  else if(value == "FRIEND")
    att = ATT_FRIENDLY;
  else {
    // `FEAR` — самый частый случай: он есть в схеме инструмента, но не в
    // движке. Отказ с причиной лучше, чем «приняли и ничего не изменили».
    Tempest::Log::i("[bridge] set_attitude: такого отношения нет в движке: ", value);
    st().ws.sendText(commandResult(cmd.cmdId, "rejected", "unknown_attitude", value));
    return;
    }

  auto* w = Gothic::inst().world();
  uint32_t id = 0;
  if(w == nullptr || !npcIdNumber(who, id)) {
    st().ws.sendText(commandResult(cmd.cmdId, "rejected", "unknown_npc",
                                   who.empty() ? "npc_id пуст" : who));
    return;
    }
  Npc* npc = w->npcById(id);
  if(npc == nullptr) {
    st().ws.sendText(commandResult(cmd.cmdId, "rejected", "unknown_npc", who));
    return;
    }
  if(npc->isDead()) {
    st().ws.sendText(commandResult(cmd.cmdId, "rejected", "npc_dead", who));
    return;
    }

  const auto before = std::string(attitudeName(npc->attitude()));
  npc->setAttitude(att);
  Tempest::Log::i("[bridge] set_attitude ", who, " (", toUtf8(npc->displayName()),
                  "): ", before, " -> ", value);
  st().ws.sendText(commandResult(cmd.cmdId, "ok"));
  }

void executeCommand(const Command& cmd) {
  if(cmd.tool == "npc_say") {
    executeSay(cmd);
    return;
    }
  if(cmd.tool == "ask_player") {
    beginAskPlayer(cmd);
    return;
    }
  if(cmd.tool == "set_attitude") {
    executeSetAttitude(cmd);
    return;
    }
  Tempest::Log::i("[bridge] rejected tool ", cmd.tool);
  st().ws.sendText(commandResult(cmd.cmdId, "rejected", "unknown_tool"));
  }

// ------------------------------------------------------------------ кадры

void handleFrame(const std::string& frame) {
  rapidjson::Document d;
  d.Parse(frame.data(), frame.size());
  if(d.HasParseError() || !d.IsObject()) {
    Tempest::Log::i("[bridge] bad frame");
    return;
    }

  const auto typeIt = d.FindMember("type");
  const std::string type = (typeIt != d.MemberEnd() && typeIt->value.IsString())
                             ? std::string(typeIt->value.GetString(), typeIt->value.GetStringLength())
                             : std::string();

  if(type == "dialog_line") {
    // Озвучка. Файл выбираем здесь, а грузим и играем в тике: `handleFrame`
    // зовётся из `bridgeOnTick`, но порядок внутри тика не гарантирует, что
    // мир уже готов, а `SoundDevice` не любит загрузку посреди кадра.
    auto* w = Gothic::inst().world();
    if(w == nullptr)
      return;
    const std::string npcId = argString(frame, "npc_id");
    const std::string file  = argString(frame, "voice_file");
    if(file.empty() || !fileExists(file)) {
      // Кэша нет — субтитр уже на экране, звука не будет. Нечего и грузить.
      return;
      }
    st().voicePath = file;
    st().voiceNpc  = npcId;
    Tempest::Log::i("[bridge] voice queued: ", file);
    return;
    }

  if(type == "hello_ack") {
    std::string tools = "?";
    if(auto t = d.FindMember("tools"); t != d.MemberEnd() && t->value.IsArray()) {
      tools.clear();
      for(const auto& v : t->value.GetArray()) {
        if(!v.IsString())
          continue;
        if(!tools.empty())
          tools += ",";
        tools += std::string(v.GetString(), v.GetStringLength());
        }
      }
    Tempest::Log::i("[bridge] hello_ack, tools=", tools);
    // Прошлая сессия не успела подтвердить команды — мост помнит их как
    // висящие и отклоняет ЛЮБОЕ событие (`reason: pending_commands`). Движок
    // этих команд уже не исполнит (он перезапустился), поэтому обязан честно
    // закрыть их сам: иначе режиссёр молчит до конца запуска — ровно то, что
    // человек видел как «заговорил с Ксарадасом, а в ответ тишина».
    if(auto p = d.FindMember("pending_cmd_ids"); p != d.MemberEnd() && p->value.IsArray()) {
      for(const auto& v : p->value.GetArray()) {
        if(!v.IsString())
          continue;
        const std::string id(v.GetString(), v.GetStringLength());
        Tempest::Log::i("[bridge] закрываю висящую команду прошлой сессии: ", id);
        st().ws.sendText(commandResult(id, "failed", "engine_restarted"));
        }
      }
    return;
    }

  if(type == "commands") {
    // `ask_player` тоже наш: `executeCommand` его умеет, а в списке известных
    // его не было — каждая команда панели уходила в отказ `unknown_tool`, и
    // поле ввода открывал только хук диалога.
    //
    // `set_attitude` — этап ④, первый инструмент сверх реплики: режиссёр уже
    // умеет его слать, валидатор проверяет, а движок до 2026-12-13 отклонял
    // как `unknown_tool`. Список обязан совпадать с `sendHello()`; расхождение
    // видно как «модель вызвала инструмент, движок его отверг».
    const auto parsed = parseCommands(frame, {"npc_say", "ask_player", "set_attitude"});
    for(const auto& rej : parsed.rejected) {
      const auto pos = rej.find(':');
      st().ws.sendText(commandResult(std::string_view(rej).substr(0, pos), "rejected",
                                     std::string_view(rej).substr(pos + 1)));
      }
    if(!parsed.commands.empty())
      Tempest::Log::i("[bridge] commands: ", int(parsed.commands.size()));
    for(const auto& cmd : parsed.commands)
      executeCommand(cmd);
    return;
    }

  if(type == "error") {
    Tempest::Log::i("[bridge] server error: ", frame);
    return;
    }
  // ack и прочее молча игнорируем: это не событие мира.
  }

void tryConnect(int64_t now) {
  auto& s = st();
  if(now < s.nextConnectMs)
    return;
  s.nextConnectMs = now + kReconnectMs;
  if(!s.ws.connect(s.host, s.port, "/ws", 400)) {
    if(!s.connectFailureLogged) {
      s.connectFailureLogged = true;
      Tempest::Log::e("[bridge] WebSocket connect failed: ", s.addr);
      }
    return;
    }
  s.helloDone = false;
  Tempest::Log::i("[bridge] connected to ", s.addr);
  }

void sendHello() {
  auto& s = st();
  const auto world = s.worldName.empty() ? std::string("WORLD.ZEN") : s.worldName;
  // Список — это `capabilities` в `hello`: режиссёр фильтрует по нему и
  // инструменты для модели, и то, что вообще разрешено слать. Добавили
  // инструмент в `executeCommand` — добавьте его и здесь, и в `parseCommands`.
  const auto hello = buildHello("gothic-ai-dev", "g1on2-engine", {world},
                               {"npc_say", "ask_player", "set_attitude"});
  s.ws.sendText(hello);
  s.helloDone = true;
  }

// ------------------------------------------------------------- события мира
//
// Режиссёр просыпается только на событие. До сих пор таким событием было
// `session_started`, то есть «мир загрузился»: одна реплика на весь сеанс.
// Ниже — два события, которые делают игру игрой:
//
//   npc_focus   — игрок навёл фокус на NPC (в игре это подсветка цели);
//   dialog_open — с NPC заговорили действием (use), движок открыл диалог.
//
// Оба берутся из движка, без правки его тика:
//   `Gothic::onDialogPipe` — единственный вход в диалог (`Npc::nextAiAction` →
//   `Ai_Dialog` → `openDlgOuput`). Сигнал испускается ровно один раз на диалог,
//   поэтому это идеальный триггер, в отличие от «кто на кого смотрит».
//   `Npc::target()` у игрока — то, что `PlayerControl::tickFocus` выставляет
//   каждый кадр из `currentFocus.npc`; совпадает с подсветкой на экране.
//
// Почему не `lookAtTarget()`: это поворот головы NPC, он срабатывает и на
// трупы, и на бой. Почему не `PlayerControl::focus()` напрямую: он приватный
// в MainWindow, а сигнал `onDialogPipe` уже торчит наружу.

// id события обязан быть уникальным: режиссёр пишет события в базу по
// `event_id` с REPLACE, а `seq` растёт только по снимкам (раз в 500 мс). Два
// события в одном окне получили бы один id и затёрли друг друга — поэтому
// отдельный счётчик.
auto eventFrame(std::string_view kind, std::string_view npcId, std::string_view worldName,
                std::string_view extra) -> std::string {
  auto& s = st();
  const auto id = ++s.eventSeq;
  std::string out = "{\"type\":\"event\",\"event_id\":\"e-";
  out += std::to_string(id);
  out += "\",\"seq\":";
  out += std::to_string(s.seq);
  out += ",\"kind\":\"";
  out += kind;
  out += "\",\"world_name\":\"";
  out += worldName;
  out += "\",\"npc_id\":\"";
  out += npcId;
  out += "\"";
  if(!extra.empty()) {
    out += ",";
    out += extra;
    }
  out += "}";
  return out;
  }

// Открыть поле ввода реплики игрока (шаг ③).
//
// Игрок говорит сам, а не выбирает из скриптовых вариантов. Пока окно открыто,
// мир стоит — это пауза по замыслу, а не зависание.
// Реплику игрока пишет человек, а не модель: он может ввести кавычку или
// обратную косую. Без экранирования такой текст порвал бы кадр, и мост замолчал
// бы на середине диалога.
std::string jsonEscape(std::string_view in) {
  std::string out;
  out.reserve(in.size()+8);
  for(unsigned char ch : in) {
    switch(ch) {
      case '"':  out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n";  break;
      case '\r': out += "\\r";  break;
      case '\t': out += "\\t";  break;
      default:
        if(ch < 0x20) {
          char buf[8] = {};
          std::snprintf(buf, sizeof(buf), "\\u%04x", ch);
          out += buf;
          } else {
          out += char(ch);
          }
      }
    }
  return out;
  }

// Поле ввода реплики игрока (шаг ③).
//
// Открывается по команде режиссёра `ask_player`, а не по горячей клавише:
// реплика должна встать в тот же ход, что и `npc_say`, иначе диалог рассыпается
// на «сначала NPC сказал, потом игрок вспомнил, что хотел ответить».
//
// Пока поле открыто, мир стоит: крутится только цикл событий Tempest. Это пауза
// по замыслу — человек набирает текст, а не бежит по колонии.
void beginAskPlayer(const Command& cmd) {
  auto& s = st();
  if(s.playerInput.isOpen()) {
    s.ws.sendText(commandResult(cmd.cmdId, "rejected", "input_already_open"));
    return;
    }

  // Кому адресована реплика: открытый диалог, иначе тот, на кого смотрят.
  const std::string npc = s.dialogNpc.empty() ? s.focusNpc : s.dialogNpc;
  std::string prompt = "Сказать";
  if(!npc.empty()) {
    const auto name = speakerName(npc);
    if(!name.empty())
      prompt += " (" + name + ")";
    }
  prompt += ":";

  // Игрок только что отказался (Esc). Поле не открываем и команду закрываем
  // сразу: иначе режиссёр своим `ask_player` возвращает поле через секунду, и
  // отказ снова выглядит как «Esc не работает». Проверено живым прогоном
  // 2026-12-12 с `-bridge-autocancel`.
  const bool muted = !s.talkMutedNpc.empty() && s.talkMutedNpc == npc;
  const bool ambient = isAmbientGreeting(npc, nowMs());
  if(muted || ambient || nowMs() < s.noTalkUntilMs) {
    const char* reason = muted ? "разговор закрыт игроком" :
                         ambient ? "приветствие не блокирует управление" :
                                   "игрок только что нажал Esc";
    Tempest::Log::i("[bridge] ask_player отклонён: ", reason);
    s.ws.sendText(commandResult(cmd.cmdId, "cancelled", "player_cancelled"));
    return;
    }

  // Ввод не блокирует тик: поле живёт самостоятельной жизнью, а результат
  // разбирается в `bridgeOnTick` на следующем же кадре.
  s.pendingAsk     = cmd.cmdId;
  s.pendingAskNpc  = npc;
  s.pendingAskAuto = !s.autoSay.empty();
  // `-bridge-autosay "<текст>"` — проверка круга без человека (см. player_input.h).
  // Ставить надо ДО open: open вычисляет срок подстановки от момента открытия.
  if(!s.autoSay.empty())
    s.playerInput.setAutoSubmit(s.autoSay, 1500);
  s.inputGuardUntilMs = nowMs() + 60000;  // поле откроется на этом же кадре
  s.playerInput.open(prompt);
  Tempest::Log::i("[bridge] ask_player: поле открыто, жду Enter");
  }

// Труба-заглушка для скриптовых диалогов в режиме «рельсы вырезаны».
//
// Скрипт Готики в диалоге говорит через `AiOuputPipe` и ждёт `isFinished()`.
// Мы забираем трубу себе: реплики скрипта не печатаем (иначе на экране две
// говорящие системы), но пишем в лог — по нему видно, что сценарий хотел
// сказать, и это же станет контекстом для режиссёра.
class ScriptPipe final : public AiOuputPipe {
  public:
    bool output(Npc& npc, std::string_view text) override {
      return line(npc, text);
      }
    bool outputSvm(Npc& npc, std::string_view text) override {
      return line(npc, text);
      }
    bool outputOv(Npc& npc, std::string_view text) override {
      return line(npc, text);
      }
    bool printScr(Npc&, int, std::string_view msg, int, int, std::string_view) override {
      auto& s = st();
      s.scriptLines++;
      Tempest::Log::i("[bridge] скрипт печатает: ", toUtf8(msg));
      return true;
      }
    // Не «готово сразу»: скрипт ждёт окончания реплики (`AI_WaitForOutput`).
    // Если отвечать мгновенно, вступительная сцена проскакивает за один кадр,
    // не успевает ничего сказать и заводится заново — в логе это выглядело как
    // 740 перехватов за минуту.
    bool isFinished() override {
      return nowMs() >= untilMs;
      }
    bool close() override {
      return true;
      }
  private:
    bool line(Npc& npc, std::string_view text) {
      auto& s = st();
      s.scriptLines++;
      const auto t = toUtf8(text);
      // Держим реплику столько, сколько её читал бы человек: скрипт синхронный
      // и опирается на это время, чтобы вести сцену.
      const int64_t ms = std::clamp<int64_t>(int64_t(t.size()) * 60, 900, 4000);
      untilMs = nowMs() + ms;
      Tempest::Log::i("[bridge] скрипт говорит ", toUtf8(npc.displayName()), ": ", t,
                      " (", ms, " мс)");
      return true;
      }

    int64_t untilMs = 0;
  };

ScriptPipe& scriptPipe() {
  static ScriptPipe p;
  return p;
  }

// Висит на `Gothic::onDialogPipe`. Сигнал даёт и игрока, и собеседника, то есть
// ровно ту пару, которую режиссёр ждёт в `dialog_open`. Заодно держим пару в
// состоянии: по ней потом можно понять, чей это диалог, когда приходит
// `dialog_choice` (③) — там движок присылает только текст вариантов.
class DialogHook {
  public:
    void open(Npc&, Npc& npc, AiOuputPipe*&) {
      auto& s = st();
      std::string id, worldName;
      if(auto* w = Gothic::inst().world()) {
        id        = npcIdOf(*w, npc);
        worldName = toUtf8(w->name());
        }
      s.dialogNpc = id;
      if(!s.talkMutedNpc.empty() && s.talkMutedNpc == id) {
        // Игрок сам снова нажал Ctrl по этому NPC — разговор разрешён.
        Tempest::Log::i("[bridge] разговор с ", id, " снова разрешён (новый Ctrl)");
        s.talkMutedNpc.clear();
        s.noTalkUntilMs = 0;
        }

      // Портовый скрипт умеет перезапускать вступление десятки раз в минуту
      // (на живом прогоне — 720 раз). Режиссёру один и тот же разговор нужен
      // один раз: второй и последующие за минуту глотаем здесь, иначе панель
      // переоткрывается и мост захлёбывается событиями.
      const int64_t now = nowMs();
      auto it = s.greetedMs.find(id);
      const bool first = (it == s.greetedMs.end()) || (now - it->second > 60000);
      if(!first)
        return;
      s.greetedMs[id] = now;

      if(!s.talkMutedNpc.empty() && s.talkMutedNpc == id) {
        Tempest::Log::i("[bridge] dialog_open не отправляю: игрок закрыл разговор по Esc");
        return;
        }
      Tempest::Log::i("[bridge] event dialog_open ", id);
      s.ws.sendText(eventFrame("dialog_open", id, worldName, "\"topic_hint\":\"\""));
      // Даём режиссёру 2.5 с на первую реплику NPC, потом открываем поле сами:
      // разговор обязан продолжаться, даже если модель промолчала или упала.
      if(s.enabled) {
        s.talkDueMs = nowMs() + 2500;
        s.talkNpc   = id;
        }
      }
  };

DialogHook& dialogHook() {
  static DialogHook h;
  return h;
  }

void emitWorldEvents(int64_t now) {
  auto& s = st();
  auto* w = Gothic::inst().world();
  if(w == nullptr || w->player() == nullptr)
    return;
  auto& pl = *w->player();

  // --- фокус игрока
  // `target()` — ровно то, что подсвечено на экране, и то же, что уйдёт в
  // `startDialog`. Мир не должен получать событие на каждую смену мишени:
  // идти по колонии — это десятки «посмотрел на стражника» в минуту.
  std::string focus;
  Npc* target = pl.target();
  if(target != nullptr && target != &pl)
    focus = npcIdOf(*w, *target);

  if(focus != s.focusNpc) {
    s.focusNpc = focus;
    if(!focus.empty() && now - s.lastFocusEventMs >= kFocusEventMs) {
      s.lastFocusEventMs = now;
      std::string extra = "\"distance\":";
      const auto d = pl.position() - target->position();
      extra += std::to_string(double(d.quadLength()) * kUnitsToMeters).substr(0, 6);
      Tempest::Log::i("[bridge] event npc_focus ", focus);
      s.ws.sendText(eventFrame("npc_focus", focus, s.worldName, extra));
      }
    }

  }

} // namespace

bool allowAmbientNpcTurn(Npc& npc, Npc& target) {
  if(!target.isPlayer())
    return true;
  // Scripted turns are meaningful while the NPC is conversing or fighting.
  // Outside those states, mere proximity/crossing the sight line is not a
  // reason to pivot the whole body toward the player.
  if(npc.isTalk() || npc.isAttack() || npc.isEnemy(target) ||
     Gothic::inst().isNpcInDialog(npc))
    return true;
  auto* w = Gothic::inst().world();
  return w != nullptr && isAmbientGreeting(npcIdOf(*w, npc), nowMs());
  }

bool takeDialog(Npc& player, Npc& npc, AiOuputPipe*& out) {
  auto& s = st();
  // Проверено на живой игре 2026-12-09: перехват трубы диалога работает (меню
  // не открывается), но скрипт входит в цикл — 782 перехвата за минуту, событие
  // `dialog_open` уходит в мост сотнями. Поэтому по умолчанию рельсы режем на
  // входе в разговор (`playerTalk`), а трубу оставляем как инструмент для
  // будущего своего info-движка.
  if(!s.aiDialogs || !s.enabled)
    return false;
  auto* w = Gothic::inst().world();
  if(w == nullptr)
    return false;

  s.scriptDialogNpc = w->npcId(&npc);
  s.aiDialogPlayer  = w->npcId(&player);
  s.dialogNpc       = npcIdOf(*w, npc);
  // Скрипт узнаёт «мы в диалоге» только через `Gothic::isNpcInDialog`, а его
  // в нашем режиме никто не подтверждает: DialogMenu не открывался. Без этого
  // NPC считал разговор незавершённым и каждые 4 секунды начинал его заново —
  // в логе было 15 подряд `dialog_open` на одного и того же Диего.
  s.aiDialogUntilMs = nowMs() + 30000;
  s.dlgTaken   = true;
  s.dlgAnswers = 0;
  s.dlgNextMs  = nowMs() + 700;   // сначала пусть NPC поздоровается
  out               = &scriptPipe();

  Tempest::Log::i("[bridge] диалог забран у движка: ", s.dialogNpc,
                  " (игрок ", npcIdOf(*w, player), "), меню не открываю");
  return true;
  }

// Скриптовый info-диалог нельзя просто «забрать»: он ждёт выбора варианта, и
// без ответа NPC заново начинает разговор (проверено: 782 перехвата в минуту).
// Поэтому отвечаем сами: берём список вариантов у скрипта и выбираем выход
// («конец»/«нет»), а если такого нет — последний. Так диалог честно
// завершается, а реплики скрипта мы уже записали в лог как контекст.
GameScript::DlgChoice pickEnd(const std::vector<GameScript::DlgChoice>& list) {
  static const char* kEnd[] = {"конец", "ende", "end", "нет", "nein", "nichts",
                               "ничего", "пока", "tsch"};
  for(auto& c : list) {
    auto t = toLower(toUtf8(c.title));
    for(auto* k : kEnd)
      if(t.find(k) != std::string::npos)
        return c;
    }
  return list.back();
  }

// `MainWindow` выставляет `isNpcInDialogFn` в своём конструкторе, то есть уже
// после `initFromCommandLine`. Поэтому вешать обёртку на старте бесполезно —
// её молча перезаписывают (на живом прогоне так и вышло: 633 перехвата и
// просевший до 117 кадров тик). Вешаем с первого тика, когда мир уже есть.
void installDialogState() {
  auto& s = st();
  // В режиме «рельсы вырезаны» меню диалога не открывается, поэтому движок
  // считает, что разговора нет: скрипт не получает ответа, а NPC заново
  // начинает разговор по восприятию каждые пару секунд. Своей обёрткой
  // подтверждаем состояние на время нашего диалога и отпускаем его сами:
  // иначе игрок навсегда останется «в разговоре» без управления.
  if(!s.aiDialogs || s.dialogStateHooked)
    return;
  {
    s.dialogStateHooked = true;
    const auto prev = Gothic::inst().isNpcInDialogFn;
    Gothic::inst().isNpcInDialogFn = [prev](const Npc* npc) -> bool {
      auto& st0 = st();
      if(st0.aiDialogs && st0.aiDialogUntilMs > nowMs()) {
        if(npc == nullptr)
          return true;
        auto* w = Gothic::inst().world();
        if(w == nullptr)
          return true;
        const auto id = w->npcId(npc);
        if(id == st0.scriptDialogNpc || id == st0.aiDialogPlayer)
          return true;
        }
      return prev ? prev(npc) : false;
      };
    Tempest::Log::i("[bridge] ai-dialog: состояние диалога ведём сами");
    }
  }
void answerScriptDialog(int64_t now) {
  auto& s = st();
  if(!s.dlgTaken)
    return;
  if(now < s.dlgNextMs)
    return;
  // Разговор ведём мы, поэтому скрипту отвечаем РОВНО ОДИН раз: выбираем
  // выход («конец»), и info-диалог честно завершается. Раньше здесь было до
  // трёх ответов с паузами — NPC шесть секунд стоял в «разговоре» с движком,
  // а игрок видел меню и не понимал, кто с кем говорит (кадр 2026-12-11).
  if(s.dlgAnswers >= 1) {
    s.dlgNextMs = now + 2000;
    return;
    }
  s.dlgNextMs = now + 900;

  auto* w = Gothic::inst().world();
  if(w == nullptr) {
    s.dlgTaken = false;
    return;
    }
  auto* npc = w->npcById(s.scriptDialogNpc);
  auto* pl  = w->npcById(s.aiDialogPlayer);
  if(npc == nullptr || pl == nullptr) {
    s.dlgTaken = false;
    return;
    }

  auto list = npc->dialogChoices(*pl, {}, false);
  if(list.empty()) {
    // Скрипт молчит и вариантов не даёт: закрываем принудительно, но и наше
    // состояние «в разговоре» отпускаем, иначе управление не вернётся.
    npc->aiPush(AiQueue::aiStopProcessInfo(0));
    s.dlgTaken = false;
    s.aiDialogUntilMs = 0;
    Tempest::Log::i("[bridge] ai-dialog: вариантов нет, скриптовый диалог закрыт");
    return;
    }

  auto ch = pickEnd(list);
  ++s.dlgAnswers;
  Tempest::Log::i("[bridge] ai-dialog: закрываю скриптовый диалог выходом \"",
                  toUtf8(ch.title), "\" (вариантов ", list.size(), ")");
  Gothic::inst().dialogExec(ch, *pl, *npc);
  // Скриптовый диалог закончился — состояние «мы в разговоре» тоже отпускаем:
  // иначе `isNpcInDialog` отвечает «да» ещё 30 с, и с этим NPC нельзя
  // заговорить снова (`playerTalk` не начнёт). Свой разговор ведёт только
  // режиссёр и поле ввода; движку мы больше не должны.
  s.dlgTaken        = false;
  s.aiDialogUntilMs = 0;
  Tempest::Log::i("[bridge] скриптовый диалог закрыт, слово у режиссёра");
  }

bool railsOff();   // определён ниже

bool inputCaptured() {
  auto& s = st();
  if(!s.playerInput.isOpen() && nowMs() >= s.inputGuardUntilMs)
    return false;
  // Поле открыто — клавиши наши всегда, независимо от режима: иначе «Esc»
  // закроет паузу вместо отмены реплики, а буквы откроют инвентарь.
  return s.playerInput.isOpen() || railsOff();
  }

// Разговор с игроком жив, хотя поле ввода закрыто: реплика NPC на экране,
// очередь на открытие поля, пауза между ответами. В этом окне Esc — выход
// из диалога, а не главное меню игры (жалоба живого прогона: между
// репликами поле закрыто, и Esc уходил в игру).
bool dialogueActive() {
  auto& s = st();
  if(s.playerInput.isOpen())
    return true;
  if(s.talkDueMs > 0)
    return true;
  return nowMs() < s.aiDialogUntilMs;
  }

// Общий шаг «игрок сказал, что разговор окончен»: его делают и cancel()
// поля (Enter/Esc при открытом поле), и Esc в паузе между репликами.
// Раньше тело жило только в ветке cancelled — вторая копия дрейфовала бы.
static void endDialogueByPlayer(std::string_view npc, bool haveNet) {
  auto& s = st();
  if(!s.pendingAsk.empty()) {
    if(haveNet)
      s.ws.sendText(commandResult(s.pendingAsk, "cancelled", "player_cancelled"));
    s.pendingAsk.clear();
    }
  s.pendingLineText.clear();
  s.talkDueMs  = 0;
  s.talkFree   = false;
  // Закрываем и видимый журнал: иначе после Esc NPC-реплика остаётся поверх
  // меню/мира, хотя разговор уже помечен закрытым.
  s.lineBoard.hide();
  s.aiDialogUntilMs = nowMs() + 200;
  // Второй Esc вскоре после выхода из разговора меню не открывает. Окно
  // такое же, как пауза «не заговаривать снова»: человек, который жмёт Esc
  // несколько раз подряд, не должен попадать в меню раньше, чем кончится
  // разговор в его голове.
  s.quietAfterEscMs = nowMs() + 8000;
  s.noTalkUntilMs   = nowMs() + 8000;
  s.talkMutedNpc    = npc.empty() ? s.dialogNpc : std::string(npc);
  s.inputGuardUntilMs = nowMs() + 200;
  s.dialogNpc.clear();
  s.talkNpc.clear();
  s.ambientGreetingNpc.clear();
  s.ambientGreetingUntilMs = 0;
  Tempest::Log::i("[bridge] разговор закрыт по Esc");
  }

// Клавиша дошла до окна игры — хук в `MainWindow::keyDownEvent` (см.
// tools/dev/update-upstream.ps1, хук `keys`). true — событие разобрано
// здесь и дальше движку идти не должно.
static KeyCapture capturedKeys;

void onInputKeyDown(int key) { capturedKeys.press(key); }

bool onWindowKey(Tempest::KeyEvent& e) {
  auto& s = st();
  // Esc проверяем ДО короткой защиты клавиатуры: иначе он проглатывался как
  // обычный захваченный ввод сразу после действия «использовать» и нельзя
  // было немедленно выйти из активного разговора.
  if(e.key==Tempest::Event::K_ESCAPE && !s.playerInput.isOpen() && dialogueActive()) {
    const std::string who = s.pendingAskNpc.empty() ? s.dialogNpc : s.pendingAskNpc;
    endDialogueByPlayer(who, s.ws.connected());
    capturedKeys.press(static_cast<int>(e.key));
    e.accept();
    return true;
    }
  // Поле открыто либо действует короткая защита после действия: все клавиши
  // наши. Само поле обрабатывает их раньше; этот хук — страховка для остальных.
  if(inputCaptured()) {
    if(e.key==Tempest::Event::K_ESCAPE)
      Tempest::Log::i("[bridge] Esc: клавиатура захвачена; поле=",
                      s.playerInput.isOpen() ? "открыто" : "закрыто",
                      ", журнал=", s.lineBoard.visible() ? "виден" : "скрыт");
    capturedKeys.press(static_cast<int>(e.key));
    e.accept();
    return true;
    }
  // Журнал ещё висит на экране, но окно «в диалоге» уже истекло: игрок видит
  // реплики и потому ждёт, что Esc закроет разговор, а не откроет меню.
  // Гасим журнал и съедаем клавишу — видимое и поведение совпадают.
  //
  // Здесь же ставим паузу на повторный Esc. Раньше она ставилась только в
  // `endDialogueByPlayer`, то есть при живом разговоре. А самый частый случай
  // другой: игрок ответил (Enter), реплики ещё на экране, он жмёт Esc — этот
  // Esc гасил журнал и НЕ ставил окно, поэтому второй Esc через полсекунды
  // открывал главное меню. Со стороны это выглядит так: «нажал Esc один раз,
  // а меню открылось» — то самое «нет выхода из диалога».
  if(e.key==Tempest::Event::K_ESCAPE && st().lineBoard.visible()) {
    st().lineBoard.hide();
    st().quietAfterEscMs = nowMs() + 8000;
    Tempest::Log::i("[bridge] Esc: закрыл журнал и жду, второй Esc меню не откроет");
    capturedKeys.press(static_cast<int>(e.key));
    e.accept();
    return true;
    }
  if(e.key==Tempest::Event::K_ESCAPE && nowMs() < s.quietAfterEscMs) {
    Tempest::Log::i("[bridge] Esc после выхода из разговора: меню не открываю",
                    " (ещё ", s.quietAfterEscMs - nowMs(), " мс)");
    capturedKeys.press(static_cast<int>(e.key));
    e.accept();
    return true;
    }
  // Новый не перехваченный down снимает возможную устаревшую запись, если
  // отпускание предыдущего нажатия обработал виджет или окно потеряло фокус.
  capturedKeys.forget(static_cast<int>(e.key));
  // Что видит игрок на каждом Esc — по логу понятно без гаданий.
  if(e.key==Tempest::Event::K_ESCAPE) {
    const bool dlg = dialogueActive();
    const bool vis = st().lineBoard.visible();
    Tempest::Log::i("[bridge] Esc: диалог=", dlg ? "да" : "нет",
                    ", журнал=", vis ? "да" : "нет",
                    ", окно после Esc=", st().quietAfterEscMs - nowMs(), " мс",
                    " — отдаю движку (откроется меню)");
    }
  return false;
  }

// Отпускание клавиши — второй, отдельный путь движка.
//
// Разбор живого кода upstream (`MainWindow::keyUpEvent`): меню, инвентарь и
// журнал открываются ИМЕННО ЗДЕСЬ, при отпускании клавиши, а не при нажатии.
// Наш прежний хук стоял только в `keyDownEvent`, поэтому:
//   * Esc «не закрывал диалог»: нажатие мы съедали, а отпускание доходило до
//     движка и открывало главное меню (в логе после этого не было ни одного
//     снимка мира — игра стояла в меню);
//   * во время набора буквы `i`/`j`/`l` открывали инвентарь и журнал, потому
//     что `player.onKeyPressed` живёт в keyDown, а меню/инвентарь — в keyUp.
// Теперь оба события проходят через нас.
bool onWindowKeyUp(Tempest::KeyEvent& e) {
  auto& s = st();
  const bool captured = inputCaptured();
  if(!capturedKeys.release(static_cast<int>(e.key), captured))
    return false;
  // Меню и инвентарь реагируют на отпускание: пропустить его значит открыть
  // окно поверх диалога прямо во время набора реплики.
  if(e.key==Tempest::Event::K_ESCAPE)
    Tempest::Log::i("[bridge] Esc: отпускание съедено (",
                    s.playerInput.isOpen() ? "идёт набор" : "пауза после реплики", ")");
  e.accept();
  return true;
  }

bool railsOff() {
  auto& s = st();
  return s.aiDialogs && !s.scriptedDialogs;
  }

// Скрипт хочет начать разговор (`AI_ProcessInfos`). Не открываем модальный
// диалог движка: превращаем первое обращение NPC в короткое приветствие от
// режиссёра. Это не захватывает клавиатуру и не ставит NPC в состояние
// диалога; игрок может сразу продолжить движение. Чтобы ответить, он сам
// нажимает Ctrl на NPC. Повторные запросы сценария (портовый пролог делает их
// непрерывно) дедуплицируются и ограничиваются одним приветствием за 15 с.
bool npcWantsTalk(Npc& npc) {
  auto& s = st();
  if(!railsOff() || !s.enabled || !s.ws.connected())
    return false; // без живого режиссёра не ломаем штатные диалоги
  auto* w = Gothic::inst().world();
  if(w == nullptr || w->player() == nullptr)
    return false;

  const auto id = npcIdOf(*w, npc);
  const int64_t now = nowMs();
  if((!s.talkMutedNpc.empty() && s.talkMutedNpc == id) ||
     now < s.noTalkUntilMs)
    return true;
  const auto greeted = s.greetedMs.find(id);
  if(greeted != s.greetedMs.end() && now - greeted->second < 60000)
    return true;
  if(s.lastAmbientGreetingMs != 0 && now - s.lastAmbientGreetingMs < 15000)
    return true;

  s.greetedMs[id] = now;
  s.lastAmbientGreetingMs = now;
  s.ambientGreetingNpc = id;
  s.ambientGreetingUntilMs = now + 30000;
  s.dialogNpc = id;
  Tempest::Log::i("[bridge] автоматическое приветствие ", id,
                  ": без блокировки управления; Ctrl — ответить");
  s.ws.sendText(eventFrame("dialog_open", id, s.worldName, "\"topic_hint\":\"\""));
  return true;
  }

bool playerTalk(Npc& npc) {
  auto& s = st();
  if(!railsOff())
    return false;
  auto* w = Gothic::inst().world();
  if(w == nullptr || w->player() == nullptr)
    return false;

  const auto id = npcIdOf(*w, npc);
  // Явное действие игрока переводит ambient-приветствие в полноценный
  // разговор и разрешает новое событие, даже если NPC уже поздоровался.
  s.ambientGreetingNpc.clear();
  s.ambientGreetingUntilMs = 0;
  s.greetedMs.erase(id);
  s.dialogNpc       = id;
  s.talkNpc         = id;
  s.talkDueMs       = nowMs() + 1200;   // сначала дать режиссёру слово
  s.inputGuardUntilMs = nowMs() + 350;  // короткая защита от Ctrl, не блокировка движения
  s.talkFree        = false;

  // `takeDialog` (выше) забирает трубу диалога и не пускает скриптовое меню.
  // Движок при этом сам ставит камеру и `isNpcInDialog`, поэтому НЕ
  // перехватываем нажатие: иначе NPC продолжает свою рутину, уходит, а поверх
  // остаётся меню-призрак с пустыми вариантами (живой кадр 2026-12-11).
  (void)id;
  return false;
  }

void bridgeInitFromCommandLine() {
  auto& s = st();
  const auto argv = argvUtf8();
  for(size_t i = 1; i < argv.size(); ++i) {
    if(argv[i] != "-bridge" || i + 1 >= argv.size())
      continue;
    const std::string& v = argv[i + 1];
    const auto colon = v.rfind(':');
    if(colon == std::string::npos) {
      s.host = v;
      } else {
      s.host = v.substr(0, colon);
      s.port = uint16_t(std::atoi(v.substr(colon + 1).c_str()));
      }
    s.addr   = s.host + ":" + std::to_string(s.port);
    s.enabled = true;
    Tempest::Log::i("[bridge] enabled, target=", s.addr);
    }

  // Автотест: за игрока вводит текстовый ключ, а не человек. Нужен, чтобы
  // прогонять круг «ask_player → player_say → ответ NPC» на живой игре без
  // клавиатуры; в обычном запуске ключа нет.
  for(size_t i = 1; i + 1 < argv.size(); ++i) {
    if(argv[i] != "-bridge-autosay")
      continue;
    s.autoSay = argv[i + 1];
    Tempest::Log::i("[bridge] autosay=", s.autoSay);
    }
  // Режим «рельсы вырезаны»: диалоги ведёт режиссёр, скриптовые меню молчат.
  for(size_t i = 1; i < argv.size(); ++i) {
    if(argv[i] != "-bridge-scripted")
      continue;
    s.aiDialogs       = false;
    s.scriptedDialogs = true;
    Tempest::Log::i("[bridge] scripted: ванильные диалоги вернулись (как в оригинале)");
    }
  for(size_t i = 1; i < argv.size(); ++i) {
    if(argv[i] != "-bridge-ai-dialog")
      continue;
    // Только режим реплик. Трубу диалога (hardRails) включаем отдельным
    // ключом: она роняла тик до 2 кадров в секунду, и по умолчанию ей не место.
    s.aiDialogs = true;
    Tempest::Log::i("[bridge] ai-dialog: скриптовые диалоги выключены");
    }
  for(size_t i = 1; i < argv.size(); ++i) {
    if(argv[i] != "-bridge-hard-rails")
      continue;
    s.hardRails = true;
    Tempest::Log::i("[bridge] hard-rails: труба диалога забирается у движка");
    }
  // Тестовая строка для снимка вида: печатается один раз, без режиссёра.
  // Нужна, потому что настоящая реплика зависит от языковой модели и сети —
  // проверять вид на ней значит ждать удачного прогона.
  for(size_t i = 1; i < argv.size(); ++i) {
    if(argv[i] != "-bridge-testline")
      continue;
    s.testLine = true;
    Tempest::Log::i("[bridge] testline: тестовая строка на снимке");
    }
  for(size_t i = 1; i < argv.size(); ++i) {
    if(argv[i] != "-bridge-holdinput")
      continue;
    s.autoHold = true;
    Tempest::Log::i("[bridge] holdinput: поле останется открытым");
    }
  // Кадр «поле с репликой»: при `-bridge-holdinput` поле получает текст сразу
  // на разборе аргументов. Позже ставить нельзя — поле открывает ещё и
  // режиссёр (`ask_player`), и первый открывается пустым.
  if(s.autoHold) {
    s.playerInput.setPrefill(s.autoSay.empty() ? "Так я и поверил. Говори толком."
                                               : s.autoSay);
    Tempest::Log::i("[bridge] holdinput: предзаполнение поля\"",
                    s.autoSay.c_str() ? s.autoSay : std::string(), "\"");
    }

  // Автотест отказа: поле открывается и через N мс «само» жмёт Esc. Нужен
  // потому, что SendKeys до окна игры не доходит, пока у него нет фокуса, —
  // а ветку отказа надо проверять целиком, вместе с «поле не вернулось».
  for(size_t i = 1; i + 1 < argv.size(); ++i) {
    if(argv[i] != "-bridge-autocancel")
      continue;
    s.autoCancelMs = std::max(std::atoi(argv[i + 1].c_str()), 0);
    Tempest::Log::i("[bridge] autocancel=", s.autoCancelMs);
    }
  // Съёмка кадра — инструмент проверки «что видит игрок», а не часть протокола.
  // Работает и без моста: файл пишется через 9 с после старта.
  for(size_t i = 1; i + 1 < argv.size(); ++i) {
    if(argv[i] != "-bridge-shot")
      continue;
    s.shotPath  = argv[i + 1];
    s.shotDueMs = 0;
    Tempest::Log::i("[bridge] shot=", s.shotPath);
    }

  // `dialog_open` — из сигнала: он испускается ровно в момент открытия диалога
  // и уже имеет в аргументах обоих собеседников. Опрос состояния диалога дал
  // бы только «кто-то говорит», без надёжного момента начала.
  if(s.enabled && !s.dialogBound) {
    s.dialogBound = true;
    Gothic::inst().onDialogPipe.bind(&dialogHook(), &DialogHook::open);
    }


  }

bool bridgeConnected() {
  return st().ws.connected();
  }

std::string_view bridgeAddress() {
  return st().addr;
  }

void bridgeOnWorldLoaded() {
  auto& s = st();
  // Имя мира нужно не только протоколу: по нему автотест понимает, что мир
  // загружен. Раньше он заполнялся только при включённом мосте, и в обычном
  // запуске поле ввода не открывалось вовсе.
  if(auto* w = Gothic::inst().world())
    s.worldName = toUtf8(w->name());
  // Новая загрузка мира — новая подсказка: человек мог загрузить сейв из меню.
  s.worldLoadedMs = nowMs();
  s.hintShown     = false;
  if(!s.enabled)
    return;
  // Соединение установится в ближайшем тике: здесь нельзя блокировать
  // загрузку мира сетевым таймаутом.
  s.nextConnectMs = 0;
  if(s.ws.connected())
    sendHello();
  }

void bridgeOnTick() {
  auto& s = st();
  if(!s.tickLogged) {
    s.tickLogged = true;
    Tempest::Log::i("[bridge] tick hook active, enabled=", s.enabled ? 1 : 0);
    }

  // Съёмка кадра живёт отдельно от моста: она нужна и без сети. Срок считаем
  // от загрузки мира, а не от старта: до мира на экране меню, и кадр был бы
  // бесполезен (9 с от старта — это ещё логотип).
  if(!s.shotPath.empty() && !s.shotDone) {
    if(s.shotDueMs == 0 && s.worldLoadedMs >= 0)
      s.shotDueMs = s.worldLoadedMs + 25000;
    }
  // Кадр нужен не «через N секунд», а «когда в кадре есть что смотреть»: если
  // на экране строка разговора — снимаем сразу. Срок остаётся страховкой, чтобы
  // `--shot` не висел вечно, если разговора так и не было.
  const bool shotByLine = s.lineShownMs > 0 && nowMs() - s.lineShownMs > 1200 &&
                          s.lineBoard.visible();
  // Второй кадр, когда поле уже открыто: именно его смотрим глазами, когда
  // правим вид поля (каретка, шрифт, подсказка).
  if(s.playerInput.isOpen() && !s.shot2Done) {
    // 600 мс: поле живёт недолго — авто-фраза отправляется через 1200 мс, и
    // поздний снимок ловил уже пустую панель.
    if(s.shot2DueMs == 0)
      s.shot2DueMs = nowMs() + 600;
    else if(nowMs() >= s.shot2DueMs && !s.shotPath.empty()) {
      s.shot2Done = true;
      std::string p2 = s.shotPath;
      const auto dot = p2.rfind('.');
      if(dot != std::string::npos)
        p2.insert(dot, "-field");
      Tempest::Log::i("[bridge] shot: снимаю поле ввода, ", p2);
      grabWindowShot(p2);
      }
    }

  if(!s.shotPath.empty() && !s.shotDone && s.shotDueMs > 0 &&
     (shotByLine || nowMs() >= s.shotDueMs)) {
    s.shotDone = true;
    // Диагностика кадра: если строки на снимке нет, по логу сразу видно, была
    // ли она вообще на экране в этот момент.
    Tempest::Log::i("[bridge] shot: строка видна=", s.lineBoard.visible() ? 1 : 0);
    grabWindowShot(s.shotPath);
    Tempest::Log::i("[bridge] shot: готово, ", s.shotPath);
    }

  const int64_t now = nowMs();
  const bool    haveNet = s.enabled && s.ws.connected();
  if(!s.ambientGreetingNpc.empty() && now >= s.ambientGreetingUntilMs) {
    if(s.dialogNpc == s.ambientGreetingNpc)
      s.dialogNpc.clear();
    s.ambientGreetingNpc.clear();
    s.ambientGreetingUntilMs = 0;
    }

  // Строка-образец: только для снимка вида, один раз и только по флагу.
  if(s.testLine && s.worldLoadedMs >= 0 && s.lineShownMs == 0 &&
     now - s.worldLoadedMs > 6000) {
    // Держим до конца прогона: снимок может случиться и через полминуты, а
    // погасшая строка означает пустой кадр и ещё один прогон.
    showLine("Диего", "Так выглядит реплика в разговоре: имя сверху, жёлтая строка под ним. "
                      "Длинная реплика переносится на вторую строку — проверяем, что влезает.",
             600);
    }

  // Подсказка «как заговорить» — один раз на загруженный мир, через несколько
  // секунд после загрузки: субтитры, напечатанные во время заставки, гаснут
  // раньше, чем игрок успевает посмотреть. Работает и без моста: управление
  // нужно человеку, даже если режиссёр не поднят.
  if(!s.hintShown && !s.worldName.empty() && s.worldLoadedMs >= 0 &&
     now - s.worldLoadedMs > 4000) {
    s.hintShown = true;
    // Строка в log.txt — доказательство, что подсказка была показана, а не
    // «мы её написали и забыли»: субтитр на снимке уже может погаснуть.
    Tempest::Log::i("[bridge] hint: подсказка про Ctrl и панель «Сказать:» напечатана");
    // Печатаем ОДНУ строку и без кавычек-ёлочек. Прежняя пара строк ложилась
    // поверх кадра в шрифт экранного лога, который не знает всех знаков:
    // «панели «Сказать□»» — вместо текста мусор (кадр 2026-12-12). Подробности
    // про Enter/Esc уже стоят в шапке журнала, второй раз их не дублируем.
    Gothic::inst().onPrint(fromUtf8("Подсказка: подойди к NPC вплотную и нажми Ctrl — он заговорит."));
    }

  // Строка разговора гаснет по времени даже без сети.
  s.lineBoard.tick();


  // Ввод и автотест живут и без сети: человек должен увидеть поле, даже если
  // режиссёр не запущен. Раньше тик выходил здесь, и поле не открывалось.
  auto pollInput = [&]() {
    if((!s.autoSay.empty() || s.autoHold || s.autoCancelMs > 0) &&
       !s.autoDone && s.worldName != "") {
      if(s.autoStartMs == 0)
        s.autoStartMs = now;
      if(now - s.autoStartMs > 6000) {
        s.autoDone = true;
        Tempest::Log::i("[bridge] autosay: открываю поле ввода");
        s.pendingAskAuto = true;
        s.pendingAskNpc  = s.dialogNpc.empty() ? s.focusNpc : s.dialogNpc;
        if(!s.autoHold && !s.autoSay.empty())
          s.playerInput.setAutoSubmit(s.autoSay, 1200);

        if(s.autoCancelMs > 0)
          s.playerInput.setAutoCancel(s.autoCancelMs);
        s.playerInput.open("Сказать:");
        }
      }
    // Поле по хуку диалога: если режиссёр уже прислал ask_player, ничего не
    // делаем — иначе человек увидит два поля подряд.
    if(s.talkDueMs > 0 && now >= s.talkDueMs) {
      s.talkDueMs = 0;
      const std::string who = s.talkNpc.empty() ? s.dialogNpc : s.talkNpc;
      if(now < s.noTalkUntilMs || (!s.talkMutedNpc.empty() && s.talkMutedNpc == who)) {
        Tempest::Log::i("[bridge] поле не открываю: разговор закрыт игроком (Esc)");
        }
      else if(!s.playerInput.isOpen() && s.pendingAsk.empty()) {
        s.talkFree    = true;
        s.talkFreeNpc = s.talkNpc.empty() ? s.dialogNpc : s.talkNpc;
        s.playerInput.open("Сказать:");
        Tempest::Log::i("[bridge] поле открыто хуком диалога: ", s.talkFreeNpc);
        }
      }
    // Реплика, отложенная на время ввода, выходит ровно в момент ответа.
    auto flushPending = [&]() {
      if(s.pendingLineText.empty())
        return;
      const std::string who = s.pendingLineSpeaker;
      const std::string txt = s.pendingLineText;
      const int         sec = s.pendingLineSec;
      s.pendingLineText.clear();
      Tempest::Log::i("[bridge] отложенная реплика выходит");
      showLine(who, txt, sec);
      };
    if(!s.playerInput.isOpen() || !s.playerInput.step()) {
      // Поле закрылось без ввода (игрок нажал Esc) — очередь тоже выходит,
      // иначе разговор замирает на невидимой реплике.
      if(!s.playerInput.isOpen())
        flushPending();
      return;
      }
    const std::string txt = s.playerInput.text();
    const std::string npc = s.pendingAskNpc;
    const bool cancelled = s.playerInput.cancelled();
    Tempest::Log::i("[bridge] ввод завершён: text=", txt,
                    cancelled ? " (Esc — отказ)" : "");

    // Esc = «я не хочу говорить». Раньше после него код всё равно взводил
    // `talkDueMs`, и через секунду поле открывалось снова — со стороны это
    // выглядело как «Esc не закрывает диалог». Отмену обрабатываем отдельно:
    // снимаем и висящий ask_player, и отложенную реплику, и очередь на ввод.
    if(cancelled) {
      endDialogueByPlayer(npc, haveNet);
      return;
      }
    // Разговор закончился (Enter или Esc): отпускаем состояние «в диалоге».
    // Раньше здесь стояло «+4000» — и всё это время Esc уходил мимо нас в
    // главное меню: игрок отвечал, через секунду жал Esc и получал меню
    // вместо выхода из разговора (живой прогон 2026-12-13, скриншот игрока).
    // Держим окно ровно под паузу после реплики: она нужна, чтобы нажатый
    // Enter не сработал ещё и как игровая команда.
    s.aiDialogUntilMs = nowMs() + 1500;
    // И сразу отпускаем клавиатуру: короткая пауза, чтобы нажатый Enter не
    // успел сработать ещё и как игровая команда.
    s.inputGuardUntilMs = nowMs() + 1200;
    if(s.talkFree) {
      // Поле открыл хук диалога: реплика уходит событием, команды нет.
      s.talkFree = false;
      const std::string who = s.talkFreeNpc.empty() ? npc : s.talkFreeNpc;
      std::string ex = "\"text\":\"" + jsonEscape(txt) + "\"";
      if(!who.empty())
        ex += ",\"npc_id\":\"" + jsonEscape(who) + "\"";
      if(!txt.empty() && haveNet) {
        Tempest::Log::i("[bridge] event player_say(хук) ", who, " <- ", txt);
        showLine({}, txt, lineSeconds(txt), true);
        s.ws.sendText(eventFrame("player_say", who, s.worldName, ex));
        }
      return;
      }
    if(!s.pendingAskAuto && s.pendingAsk.empty()) {
      // Поле открылось само (после реплики NPC) и режиссёр не просил ответа:
      // текст всё равно уходит событием, а не пропадает. Иначе игрок говорит в
      // пустоту — именно это и случилось на живой игре.
      if(!txt.empty() && haveNet) {
        const std::string who = npc.empty() ? s.dialogNpc : npc;
        std::string ex = "\"text\":\"" + jsonEscape(txt) + "\"";
        if(!who.empty())
          ex += ",\"npc_id\":\"" + jsonEscape(who) + "\"";
        Tempest::Log::i("[bridge] event player_say(сам) ", who, " <- ", txt);
        showLine({}, txt, lineSeconds(txt), true);
        s.ws.sendText(eventFrame("player_say", who, s.worldName, ex));
        }
      return;
      }
    std::string extra = "\"text\":\"" + jsonEscape(txt) + "\"";
    if(!npc.empty())
      extra += ",\"npc_id\":\"" + jsonEscape(npc) + "\"";
    if(s.pendingAskAuto) {
      // Автотест: ответ уходит как обычная реплика игрока, без команды.
      s.pendingAskAuto = false;
      if(!txt.empty() && haveNet)
        s.ws.sendText(eventFrame("player_say", npc, s.worldName, extra));
      } else if(!s.pendingAsk.empty()) {
      // Порядок строгий: сначала результат `ask_player`, потом событие. Мост
      // отклоняет события при висящих командах, так что «событие, потом
      // результат» потеряло бы первую же реплику игрока.
      if(txt.empty()) {
        s.ws.sendText(commandResult(s.pendingAsk, "cancelled", "player_cancelled"));
        } else {
        s.ws.sendText(commandResult(s.pendingAsk, "ok"));
        Tempest::Log::i("[bridge] event player_say ", npc, " <- ", txt);
        showLine({}, txt, lineSeconds(txt), true);
        s.ws.sendText(eventFrame("player_say", npc, s.worldName, extra));
        }
      }
    s.pendingAsk.clear();
    // Разговор не кончился: слово снова у NPC, но панель «Сказать:» должна
    // остаться под рукой. Иначе после одного ответа писать некуда и разговор
    // обрывается — именно так и выглядело «отвечаю, а дальше тишина».
    s.talkDueMs = nowMs() >= s.noTalkUntilMs ? nowMs() + 1000 : 0;
    s.talkNpc   = npc.empty() ? s.dialogNpc : npc;
    flushPending();
    };

  if(!s.enabled) {
    pollInput();
    return;
    }

  // Ввод обслуживается ПЕРВЫМ и до всех `return` ниже: иначе он запускается
  // только в кадрах, где случается снимок (раз в 500 мс), и Enter игрока
  // ждёт полсекунды, а автотест и вовсе не успевает.
  pollInput();

  if(!s.ws.connected()) {
    tryConnect(now);
    if(!s.ws.connected())
      return;
    }

  if(!s.helloDone)
    sendHello();

  for(int i = 0; i < 8; ++i) {
    std::string frame;
    const auto r = s.ws.poll(frame, 0);
    if(r != WebSocketClient::Result::Text)
      break;
    handleFrame(frame);
    }

  if(now - s.lastSnapshotMs < kSnapshotMs)
    return;
  s.lastSnapshotMs = now;

  auto snap = buildWorldSnapshot();
  if(snap.empty())
    return;
  if(s.seq % 10 == 1)
    Tempest::Log::i("[bridge] snapshot #", s.seq, ", npcs=", int(s.nearby.size()),
                    ", len=", int(snap.size()));
  // seq монотонный: режиссёр отбрасывает устаревшие снимки.
  s.seq++;
  // seq вставляем сразу после поля type. Искать первый попавшийся запятую
  // нельзя: кадр может начинаться с объекта player, и вставка ломает JSON.
  const std::string typeField = "\"type\":\"world_snapshot\"";
  const auto insertAt = snap.find(typeField);
  if(insertAt != std::string::npos)
    snap.insert(insertAt + typeField.size(), ",\"seq\":" + std::to_string(s.seq));
  if(s.seq <= 1)
    Tempest::Log::i("[bridge] snapshot-json ", snap);
  if(s.seq == 1) {
    // Первый снимок сохраняем на диск: по нему воспроизводим разбор без игры.
    std::ofstream f("bridge-snapshot1.json", std::ios::trunc);
    f << snap;
    }

  if(!s.ws.sendText(snap)) {
    Tempest::Log::i("[bridge] send failed, reconnecting later");
    s.ws.close();
    s.nextConnectMs = now + kReconnectMs;
    }

  if(!s.eventSent) {
    // Первое событие после снимка: без снимка режиссёр не знает NPC и
    // отклоняет адресацию. Отсюда начинается «ход» — режиссёр отвечает
    // пакетом команд.
    s.eventSent = true;
    std::string ev = "{\"type\":\"event\",\"kind\":\"session_started\",\"world_name\":\"";
    ev += s.worldName;
    ev += "\",\"text\":\"player entered the colony\"}";
    s.ws.sendText(ev);
    }

  // Дальше мир говорит сам: фокус на NPC и начало диалога. Без этого игра
  // оставалась «одной репликой при загрузке».
  emitWorldEvents(now);
  installDialogState();
  answerScriptDialog(now);

  // Озвучка, отложенная из потока сокета.
  if(!s.voicePath.empty()) {
    s.voice = Tempest::SoundEffect();
    Tempest::Sound snd(s.voicePath);
    if(auto* game = Gothic::inst().gameSession()) {
      s.voice = game->loadSound(snd);
      s.voice.play();
      // Строку показали до озвучки с оценкой по длине текста. Теперь знаем
      // настоящую длину — перерисовываем по тем же координатам (движок
      // заменяет запись с теми же x/y), иначе текст гаснет раньше голоса.
      const int sec = int(s.voice.timeLength()/1000) + 1;
      showLine(s.lastLineSpeaker, s.lastLineText, sec);
      }
    s.voicePath.clear();
    }

  }

} // namespace GothicAi
