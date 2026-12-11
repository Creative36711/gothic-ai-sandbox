#include "line_board.h"

#include <algorithm>
#include <chrono>
#include <string_view>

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

int64_t wallMs() {
  using namespace std::chrono;
  return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

// Шрифт: `Application::font()` в OpenGothic пустой, поэтому берём встроенный
// Roboto (в нём есть кириллица) — так же, как панель ввода.
Tempest::Font makeFont(float px) {
  Tempest::Font f = Tempest::Application::defaultFont();
  f.setPixelSize(std::max(px, 10.f));
  return f;
  }

constexpr float kNameK   = 0.20f;   // имя — пятой части высоты плашки
constexpr float kTextK   = 0.34f;   // реплика — трети

} // namespace

// ------------------------------------------------------------------ LinePanel

void LinePanel::setLine(std::string s, std::string t, bool pl) {
  speaker    = std::move(s);
  text       = std::move(t);
  playerLine = pl;
  update();
  }

void LinePanel::paintEvent(Tempest::PaintEvent& e) {
  Tempest::Painter p(e);

  // Подложка: тёмная, но не глухая — сквозь неё видно сцену, как в игре.
  p.setBrush(Tempest::Brush(Tempest::Color(0.f, 0.f, 0.f, 0.55f)));
  p.drawRect(0, 0, w(), h());

  int y = int(h() * 0.10f);
  if(!speaker.empty()) {
    const int fh = int(float(h()) * kNameK);
    const auto f = makeFont(float(fh));
    p.setFont(f);
    p.setBrush(Tempest::Brush(Tempest::Color(0.86f, 0.80f, 0.68f, 1.f)));
    // Имя — по центру, как в диалоговом окне игры.
    p.drawText(0, y, w(), fh, std::string_view(speaker), Tempest::AlignHCenter);
    y += int(f.pixelSize()) + int(h() * 0.04f);
    }

  if(!text.empty()) {
    const int fh = int(float(h()) * kTextK);
    const auto f = makeFont(float(fh));
    p.setFont(f);
    // Реплика NPC — жёлтая, как в Gothic; сюда же приходит и речь героя, но
    // героя рисуем отдельно (без имени и белым) — решает тот, кто зовёт.
    if(playerLine)
      p.setBrush(Tempest::Brush(Tempest::Color(0.95f, 0.94f, 0.90f, 1.f)));
    else
      p.setBrush(Tempest::Brush(Tempest::Color(0.96f, 0.86f, 0.52f, 1.f)));
    p.drawText(int(w() * 0.03f), y, int(w() * 0.94f), h() - y - int(h() * 0.06f),
               std::string_view(text), Tempest::AlignHCenter);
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
  Tempest::UiOverlay::resizeEvent(e);
  owner.layout();
  }

// ------------------------------------------------------------------ LineBoard

void LineBoard::layout() {
  if(overlay == nullptr || panel == nullptr)
    return;
  const int W = overlay->w();
  const int H = overlay->h();
  if(W <= 0 || H <= 0)
    return;
  lastW = W;
  lastH = H;

  // Плашка над панелью ввода: ввод занимает нижнюю треть, строка садится
  // ровно над ним. Вверх её ставить нельзя — там полоса здоровья и системные
  // подсказки, первая версия легла прямо на них.
  const int m  = std::max(H / 40, 8);
  const int ph = std::max(H / 7, 80);
  const int pw = std::max(std::min(W * 3 / 5, W - 2 * m), 360);
  const int px = (W - pw) / 2;
  const int py = std::max(H - ph - H * 3 / 10, m);
  panel->setGeometry(px, py, pw, ph);
  }

void LineBoard::ensureBuilt() {
  if(overlay != nullptr)
    return;
  overlay = new LineBoardOverlay(*this);
  panel   = new LinePanel();
  overlay->addWidget(panel);
  Tempest::SystemApi::addOverlay(overlay);
  overlay->setVisible(false);
  }

void LineBoard::show(std::string_view speaker, std::string_view text, int seconds,
                     bool playerLine) {
  if(text.empty()) {
    hide();
    return;
    }
  ensureBuilt();
  panel->setLine(std::string(speaker), std::string(text), playerLine);
  untilMs = wallMs() + int64_t(std::max(seconds, 1)) * 1000;
  overlay->setVisible(true);
  layout();
  overlay->update();
  Tempest::Log::i("[bridge] строка: overlay=", overlay->w(), "x", overlay->h(),
                  " panel=", panel->x(), ",", panel->y(), ",", panel->w(), "x", panel->h());
  }

void LineBoard::hide() {
  untilMs = 0;
  if(overlay != nullptr)
    overlay->setVisible(false);
  }

void LineBoard::tick() {
  if(overlay == nullptr)
    return;
  // Оверлей появляется в дереве окна не сразу: первый показ может попасть в
  // кадр, когда у него ещё нет размера. Как только размер появился или
  // сменился — пересчитываем плашку.
  if(overlay->w() > 0 && (overlay->w() != lastW || overlay->h() != lastH))
    layout();

  if(untilMs == 0)
    return;
  if(wallMs() >= untilMs)
    hide();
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
