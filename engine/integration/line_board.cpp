#include "line_board.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string_view>
#include <vector>

#include <Tempest/Application>
#include <Tempest/Brush>
#include <Tempest/Color>
#include <Tempest/Font>
#include <Tempest/Log>
#include <Tempest/Painter>
#include <Tempest/SystemApi>
#include <Tempest/Widget>

namespace GothicAi {

namespace {

// Аварийная трассировка с немедленным сбросом на диск. `Tempest::Log`
// буферизует строки, и при падении последние шаги теряются — именно так
// «падение в отрисовке» выглядело как «игра просто закрылась». Включается
// только переменной окружения: в обычной игре файл не пишется.
bool traceOn() {
  static const bool on = std::getenv("GOTHIC_AI_TRACE") != nullptr;
  return on;
  }

void trace(const char* what, int line = 0) {
  if(!traceOn())
    return;
  FILE* f = std::fopen("bridge_trace.txt", "a");
  if(f == nullptr)
    return;
  std::fprintf(f, "%d %s\n", line, what);
  std::fclose(f);
  }

// Байты строки в hex: единственный способ отличить «мост прислал cp1251» от
// «шрифт не знает UTF-8» — по виду кадра они неотличимы.
void traceBytes(const char* what, const std::string& s) {
  if(!traceOn())
    return;
  FILE* f = std::fopen("bridge_trace.txt", "a");
  if(f == nullptr)
    return;
  std::fprintf(f, "%s len=%d hex=", what, int(s.size()));
  for(size_t i = 0; i < s.size() && i < 24; ++i)
    std::fprintf(f, "%02X ", (unsigned char)s[i]);
  std::fprintf(f, "\n");
  std::fclose(f);
  }

#define TRACE(x) trace(x, __LINE__)

int64_t wallMs() {
  using namespace std::chrono;
  return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
  }

// Сколько реплик держим. Пять — это примерно экран разговора: достаточно,
// чтобы понять, о чём речь, и не закрыть пол-экрана.
constexpr size_t kMaxLines = 5;

// Шрифт: `Application::font()` в OpenGothic пустой, поэтому берём встроенный
// Roboto (в нём есть кириллица) — так же, как панель ввода.
Tempest::Font makeFont(float px) {
  Tempest::Font f = Tempest::Application::defaultFont();
  f.setPixelSize(std::max(px, 10.f));
  return f;
  }

// Отступы и высоты строк — в одном месте: раскладка и отрисовка обязаны
// считать одинаково, иначе имя обрезается сверху (первый живой кадр).
int padFor(int textPx)     { return std::max(textPx / 2, 8); }
int nameLineH(int namePx)  { return int(float(namePx) * 1.35f); }
int nameGap(int namePx)    { return std::max(namePx / 3, 4); }
int lineHFor(int textPx)   { return int(float(textPx) * 1.32f); }

// Перенос по словам. `Painter::drawText` с шириной сам переносит, но выравнивает
// по центру только весь блок: вторая строка прилипает к левому краю. В
// диалоговом окне игры каждая строка по центру, поэтому режем сами.
std::vector<std::string> wrapLines(const Tempest::Font& f, int maxW, std::string_view text) {
  std::vector<std::string> out;
  std::string cur;
  auto flush = [&]() {
    if(!cur.empty()) {
      out.push_back(cur);
      cur.clear();
      }
    };
  for(size_t i = 0; i < text.size();) {
    if(text[i] == '\n') {
      flush();
      ++i;
      continue;
      }
    size_t j = i;
    while(j < text.size() && text[j] != ' ' && text[j] != '\n')
      ++j;
    const std::string word(text.substr(i, j - i));
    const std::string probe = cur.empty() ? word : (cur + " " + word);
    if(!cur.empty() && int(f.textSize(probe).w) > maxW) {
      flush();
      cur = word;
      } else {
      cur = probe;
      }
    i = j;
    while(i < text.size() && text[i] == ' ')
      ++i;
    }
  flush();
  return out;
  }

} // namespace

// ------------------------------------------------------------------ LinePanel

void LinePanel::setContent(std::deque<LineEntry> l, int np, int tp,
                           int act, std::string h) {
  lines  = std::move(l);
  namePx = std::max(np, 10);
  textPx = std::max(tp, 12);
  active = act;
  hint   = std::move(h);
  update();
  }

void LinePanel::paintEvent(Tempest::PaintEvent& e) {
  static int paints = 0;
  if(paints < 3)
    Tempest::Log::i("[bridge] paint журнала #", paints, " ", w(), "x", h(),
                    " строк=", int(lines.size()));
  ++paints;
  Tempest::Painter p(e);
  const int W = w();
  const int H = h();
  if(W <= 0 || H <= 0)
    return;

  // Стиль диалогового окна Готики, но собранный из простых прямоугольников:
  //  * тёмная плита с лёгким градиентом «сверху темнее»;
  //  * рамка в два слоя: внешняя охристая (как поле ввода) и внутренняя
  //    тонкая тёмная — тот самый вид «кованого» окна;
  //  * золотая линия-разделитель под заголовком.
  p.setBrush(Tempest::Brush(Tempest::Color(0.03f, 0.03f, 0.04f, 0.78f)));
  p.drawRect(0, 0, W, H);
  p.setBrush(Tempest::Brush(Tempest::Color(0.f, 0.f, 0.f, 0.25f)));
  p.drawRect(0, 0, W, H / 3);

  const int b = std::max(H / 90, 2);
  const Tempest::Color gold(0.62f, 0.52f, 0.30f, 0.95f);
  p.setBrush(Tempest::Brush(gold));
  p.drawRect(0, 0, W, b);           // верх
  p.drawRect(0, H - b, W, b);       // низ
  p.drawRect(0, 0, b, H);           // лево
  p.drawRect(W - b, 0, b, H);       // право
  // Внутренняя тонкая рамка: даёт «углубление» плиты.
  p.setBrush(Tempest::Brush(Tempest::Color(0.f, 0.f, 0.f, 0.5f)));
  const int in = b + std::max(b / 2, 1);
  p.drawRect(in, in, W - 2 * in, 1);
  p.drawRect(in, H - in - 1, W - 2 * in, 1);

  const int pad = padFor(textPx);
  int y = pad;

  // Заголовок: «Разговор» слева, подсказка про клавиши справа. Шапка отделяет
  // журнал от сцены и объясняет, что тут можно писать.
  if(!hint.empty()) {
    const Tempest::Font hf = makeFont(float(textPx) * 0.72f);
    p.setFont(hf);
    p.setBrush(Tempest::Brush(Tempest::Color(0.72f, 0.66f, 0.52f, 1.f)));
    p.drawText(pad, y, W - 2 * pad, int(hf.pixelSize()) + 2,
               std::string_view(hint), Tempest::AlignHCenter);
    y += int(hf.pixelSize()) + pad;
    p.setBrush(Tempest::Brush(Tempest::Color(0.45f, 0.38f, 0.24f, 0.9f)));
    p.drawRect(pad, y, std::max(W - 2 * pad, 8), 1);
    y += std::max(pad / 2, 3);
    }

  const Tempest::Font nf = makeFont(float(namePx));
  const Tempest::Font tf = makeFont(float(textPx));
  const int x0   = pad + std::max(W / 40, 4);
  const int maxW = std::max(W - 2 * x0, 32);
  const int lh   = lineHFor(textPx);

  for(size_t i = 0; i < lines.size(); ++i) {
    const auto& ln = lines[i];
    const bool  isActive = (int(i) == active);

    // Имя говорящего. У героя имени нет — как в игре, его реплика белая.
    if(!ln.playerLine && !ln.speaker.empty()) {
      p.setFont(nf);
      p.setBrush(Tempest::Brush(isActive ? Tempest::Color(0.98f, 0.90f, 0.62f, 1.f)
                                         : Tempest::Color(0.70f, 0.64f, 0.50f, 1.f)));
      p.drawText(x0, y, maxW, nameLineH(namePx), std::string_view(ln.speaker),
                 Tempest::AlignHCenter);
      y += nameLineH(namePx) + nameGap(namePx);

      // Тонкая линия под именем активного говорящего: глаз сразу находит,
      // чья сейчас реплика.
      if(isActive) {
        p.setBrush(Tempest::Brush(Tempest::Color(0.62f, 0.52f, 0.30f, 0.55f)));
        p.drawRect(W / 4, y - nameGap(namePx) / 2, W / 2, 1);
        }
      }

    // Сам текст. Активная реплика — яркая, старые притушены: журнал читается
    // сверху вниз как история, а не как список равнозначных строк.
    p.setFont(tf);
    if(ln.playerLine)
      p.setBrush(Tempest::Brush(isActive ? Tempest::Color(1.f, 1.f, 1.f, 1.f)
                                         : Tempest::Color(0.72f, 0.72f, 0.70f, 1.f)));
    else
      p.setBrush(Tempest::Brush(isActive ? Tempest::Color(0.97f, 0.86f, 0.50f, 1.f)
                                         : Tempest::Color(0.66f, 0.60f, 0.42f, 1.f)));
    for(const auto& row : wrapLines(tf, maxW, ln.text)) {
      p.drawText(x0, y, maxW, lh, std::string_view(row), Tempest::AlignHCenter);
      y += lh;
      }
    y += std::max(pad / 2, 3);
    }
  }

// ---------------------------------------------------------- LineBoardOverlay

// Оверлей не должен съедать управление: пока он на экране, игрок продолжает
// ходить и разговаривать. Поэтому все события уходят дальше (`ignore`).
void LineBoardOverlay::mouseDownEvent (Tempest::MouseEvent& e) { e.ignore(); }
void LineBoardOverlay::mouseMoveEvent (Tempest::MouseEvent& e) { e.ignore(); }
void LineBoardOverlay::mouseWheelEvent(Tempest::MouseEvent& e) { e.ignore(); }
void LineBoardOverlay::keyDownEvent   (Tempest::KeyEvent&   e) { e.ignore(); }
void LineBoardOverlay::keyRepeatEvent (Tempest::KeyEvent&   e) { e.ignore(); }
void LineBoardOverlay::keyUpEvent     (Tempest::KeyEvent&   e) { e.ignore(); }
void LineBoardOverlay::closeEvent     (Tempest::CloseEvent& e) { e.ignore(); }

void LineBoardOverlay::resizeEvent(Tempest::SizeEvent& e) {
  trace("overlay:resize");
  Tempest::UiOverlay::resizeEvent(e);
  owner.layout();
  }

// ------------------------------------------------------------------ LineBoard

namespace {

// Высота журнала: считаем всё, что нужно панели, в одном месте — иначе текст
// вылезает за плиту (первая версия строки обрезала третью строку).
int contentHeight(const LineBoard&, int textPx, int namePx, int panelW,
                  const std::deque<LineEntry>& lines) {
  const Tempest::Font nf = makeFont(float(namePx));
  const Tempest::Font tf = makeFont(float(textPx));
  const int pad    = padFor(textPx);
  const int x0     = pad + std::max(panelW / 40, 4);
  const int maxW   = std::max(panelW - 2 * x0, 32);
  const int lh     = lineHFor(textPx);
  const int hintH  = int(float(textPx) * 0.72f) + pad + std::max(pad / 2, 3);
  int h = pad + hintH;
  for(const auto& ln : lines) {
    if(!ln.playerLine && !ln.speaker.empty())
      h += nameLineH(namePx) + nameGap(namePx);
    h += int(wrapLines(tf, maxW, ln.text).size()) * lh;
    h += std::max(pad / 2, 3);
    }
  (void)nf;
  return h + pad / 2;
  }

} // namespace

void LineBoard::layout() {
  if(overlay == nullptr || panel == nullptr)
    return;
  trace("layout:enter");
  const int W = overlay->w();
  const int H = overlay->h();
  Tempest::Log::i("[bridge] layout(): overlay=", W, "x", H, ", реплик=", int(lines.size()));
  if(W <= 0 || H <= 0)
    return;
  lastW = W;
  lastH = H;

  const int m      = std::max(H / 40, 8);
  // Шире, чем прежняя одна строка: журнал с именами читается как окно
  // разговора. Семь десятых ширины, но не больше половины высоты — сцену не закрываем целиком.
  const int pw     = std::clamp(W * 7 / 10, 420, W - 2 * m);
  const int namePx = std::max(H / 42, 13);
  const int textPx = std::max(H / 32, 17);

  // Показываем не больше kMaxLines, но и не больше, чем влезает по высоте:
  // лучше обрезать старые реплики, чем накрыть пол-экрана.
  std::deque<LineEntry> tail = lines;
  if(tail.size() > kMaxLines) {
    tail.erase(tail.begin(), tail.begin() + long(tail.size() - kMaxLines));
    }
  const int maxH = H / 2;
  while(tail.size() > 1 && contentHeight(*this, textPx, namePx, pw, tail) > maxH)
    tail.pop_front();

  const int ph = std::clamp(contentHeight(*this, textPx, namePx, pw, tail),
                            std::max(H / 10, 70), maxH);
  // Низ журнала — над панелью ввода: она занимает нижнюю треть кадра.
  const int bottom = H - H * 3 / 10;
  const int px     = (W - pw) / 2;
  const int py     = std::max(bottom - ph, m);

  trace("layout:measured");
  const int active = tail.empty() ? -1 : int(tail.size()) - 1;
  trace("layout:setContent");
  panel->setContent(tail, namePx, textPx, active,
                    "Разговор — Enter отправить, Esc отмена");
  trace("layout:setGeometry");
  panel->setGeometry(px, py, pw, ph);
  trace("layout:geometry");
  }

void LineBoard::ensureBuilt() {
  if(overlay != nullptr)
    return;
  overlay = new LineBoardOverlay(*this);
  panel   = new LinePanel();
  overlay->addWidget(panel);
  Tempest::SystemApi::addOverlay(overlay);
  // Tempest paints overlay roots regardless of root visibility.
  panel->setVisible(false);
  overlay->setVisible(false);
  }

void LineBoard::show(std::string_view speaker, std::string_view text, int seconds,
                     bool playerLine) {
  if(text.empty()) {
    hide();
    return;
    }
  trace("show:begin");
  try {
  ensureBuilt();
  trace("show:built");
  LineEntry en;
  // Шрифт журнала (Roboto из движка) читает UTF-8 — проверено кадром: имя
  // «Ксардас» рисуется верно. Значит перекодировать НЕ надо, иначе получаем
  // ромбики с вопросами вместо букв.
  en.speaker    = std::string(speaker);
  en.text       = std::string(text);
  Tempest::Log::i("[bridge] журнал: текст ", int(en.text.size()), " байт");
  en.playerLine = playerLine;
  en.shownMs    = wallMs();
  // Одна и та же реплика дважды подряд — это не диалог, а эхо моста.
  if(!lines.empty() && lines.back().text == en.text && lines.back().playerLine == en.playerLine)
    return;
  traceBytes("text", en.text);
  trace("show:before-push");
  lines.push_back(en);
  trace("show:pushed");
  while(lines.size() > kMaxLines * 2)
    lines.pop_front();
  untilMs = wallMs() + int64_t(std::max(seconds, 1)) * 1000;
  trace("show:until");
  panel->setVisible(true);
  overlay->setVisible(true);
  trace("show:visible");
  layout();
  trace("show:laid-out");
  overlay->update();
  trace("show:updated");
  } catch(const std::exception& e) {
  trace(e.what(), -1);
  } catch(...) {
  trace("unknown exception", -2);
  }
  Tempest::Log::i("[bridge] журнал: ", int(lines.size()), " реплик, panel=",
                  panel->x(), ",", panel->y(), ",", panel->w(), "x", panel->h());
  }

void LineBoard::hide() {
  untilMs = 0;
  lines.clear();
  if(panel != nullptr)
    panel->setVisible(false);
  if(overlay != nullptr)
    overlay->setVisible(false);
  }

void LineBoard::relayoutIfNeeded() {
  if(overlay != nullptr && overlay->w() > 0 &&
     (overlay->w() != lastW || overlay->h() != lastH))
    layout();
  }

void LineBoard::tick() {
  if(overlay == nullptr)
    return;
  // Оверлей появляется в дереве окна не сразу: первый показ может попасть в
  // кадр, когда у него ещё нет размера. Как только размер появился или
  // сменился — пересчитываем плашку.
  relayoutIfNeeded();

  if(untilMs == 0)
    return;
  if(wallMs() >= untilMs) {
    // Журнал гаснет целиком; при следующей реплике начинается новый разговор,
    // но без мусора прошлого (и не тянет за собой старую сцену).
    hide();
    }
  }

void LineBoard::release() {
  if(overlay == nullptr)
    return;
  untilMs = 0;
  overlay->setVisible(false);
  if(panel != nullptr) {
    overlay->takeWidget(panel);
    delete panel;
    panel = nullptr;
    }
  delete overlay;
  overlay = nullptr;
  }

} // namespace GothicAi
