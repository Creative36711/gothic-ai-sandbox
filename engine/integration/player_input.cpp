#include "player_input.h"
#include "gothic_ai_dev.h"

#include <algorithm>
#include <chrono>
#include <string_view>

#include <Tempest/Application>
#include <Tempest/Brush>
#include <Tempest/Color>
#include <Tempest/Font>
#include <Tempest/LineEdit>
#include <Tempest/Log>
#include <Tempest/Painter>
#include <Tempest/Style>
#include <Tempest/Pen>
#include <Tempest/SystemApi>
#include <Tempest/TextModel>
#include <Tempest/Widget>

namespace GothicAi {
namespace {

int64_t wallMs() {
  using namespace std::chrono;
  return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

// Сколько поле может висеть открытым. Живой случай 2026-12-11: человек
// набирает ответ, а через 25 с ввод отменяется сам — выглядит как «Esc не
// работает» и «меня перебивают». Мир на время ввода не стоит: тик крутится,
// поле живёт пошагово. Поэтому отменять его по времени незачем вообще — это
// страховка от брошенного окна, а не таймер для игрока.
// 0 = не отменять по времени (закрыть можно только Enter/Esc).
constexpr int64_t kAutoCancelMs = 0;

// Шрифт поля. `Application::font()` в OpenGothic пустой (его никто не задаёт),
// поэтому `LineEdit` рисовал бы текст размером ноль, то есть не рисовал бы
// вообще. Берём встроенный Roboto — в нём есть кириллица — и укрупняем.
Tempest::Font makeFont(float px) {
  Tempest::Font f = Tempest::Application::defaultFont();
  f.setPixelSize(std::max(px, 12.f));
  return f;
}

// Строка ввода. Клавиатуру забирает оверлей, а поле только принимает текст —
// так же устроен ConsoleWidget, и это единственный путь, проверенный в бою.
class InputLine : public Tempest::LineEdit {
  public:
    InputLine(PlayerInput& owner) : owner(owner) {
      onEnter.bind(this, &InputLine::onSubmitted);
      }

    void onSubmitted() { owner.submitModel(this->text()); }

    // Публичная обёртка над protected `keyDownEvent` базы: оверлей получает
    // клавишу первым и передаёт её сюда, минуя фокус.
    void forward(Tempest::KeyEvent& e) {
      Tempest::LineEdit::keyDownEvent(e);
      e.accept();
      }

  protected:
    // ГЛАВНЫЙ ПЕРЕХВАТ КЛАВИАТУРЫ. Диспетчер Tempest (eventdispatcher.cpp,
    // implDispatch) при фокусе на поле отдаёт клавишу СРАЗУ сюда, минуя
    // оверлей: цепочка фокуса ведёт к этому виджету, и его keyDownEvent
    // вызывается напрямую. При этом LineEdit/AbstractTextInput НИКОГДА не
    // зовут e.accept() — без accept() событие проваливается мимо оверлея
    // в окно игры, и там срабатывают горячие клавиши: буква открывает
    // инвентарь или журнал, Enter уходит в игру, а Esc (база его игнорирует)
    // открывает главное меню вместо выхода из диалога. Раньше весь перехват
    // стоял в keyDownEvent оверлея — при фокусе на поле он просто не
    // выполнялся, поэтому «правило 6» из PLAYER_INPUT.md не работало.
    void keyDownEvent(Tempest::KeyEvent& e) override {
      route(e, false);
      }

    void keyRepeatEvent(Tempest::KeyEvent& e) override {
      route(e, true);
      }

  private:
    void route(Tempest::KeyEvent& e, bool repeat) {
      // Поле закрыто (строка скрыта, но фокус остался): игра работает как
      // обычно — ничего не перехватываем.
      if(!owner.isOpen()) {
        e.ignore();
        return;
        }
      if(!repeat)
        onInputKeyDown(static_cast<int>(e.key));
      // Esc = отказ от реплики и выход из диалога. Базовый LineEdit эту
      // клавишу не обрабатывает, поэтому ловим её сами.
      if(e.key==Tempest::Event::K_ESCAPE) {
        owner.cancel();
        e.accept();
        return;
        }
      // Текст, Backspace, стрелки, Enter (onEnter -> submitModel). После
      // обработки событие ВСЕГДА принимается: пока поле открыто, игра не
      // должна увидеть ни одной клавиши.
      if(repeat)
        Tempest::LineEdit::keyRepeatEvent(e);
      else
        Tempest::LineEdit::keyDownEvent(e);
      e.accept();
      }

  protected:
    // Текст рисует `Style::draw` — у него проверенная раскладка. Но он же
    // рисует и каретку: жёстко `Color(0,0,1,1)` и 3 px (ui/style.cpp ->
    // TextModel::drawCursor), без настройки стилем. На живом кадре это читалось
    // как толстая синяя палка в пустом поле. Поэтому в стиль отдаём состояние
    // без фокуса — так каретку он не тронет, — а свою рисуем сами.
    void paintEvent(Tempest::PaintEvent& e) override {
      Tempest::Painter p(e);
      Tempest::WidgetState st = state();
      st.focus = false;
      // Диагностика вида поля: на кадре видно только каретку, и по логу сразу
      // ясно, пуст ли текст, какой шрифт и какого размера поле.
      {
      static int logged = 0;
      if(logged<20) {
        ++logged;
        Tempest::Log::i("[bridge] linePaint: w=", w(), " h=", h(),
                        " fnt=", font().pixelSize(), " x=", x(), " y=", y(),
                        " text=\"", text().c_str() ? text().c_str() : std::string(),
                        "\" len=", text().size());
        }
      }
      // Без scissor: у поля может быть нулевая ширина (его ведёт панель), и
      // отсечение по `w()` съедало текст целиком — на кадре поле было пустым.
      style().draw(p, text(), Tempest::Style::TE_TextEditContent, st,
                   Tempest::Rect(0, 0, w(), h()), Tempest::Style::Extra(*this));

      if(!hasFocus())
        return;
      const int fh = int(font().pixelSize());
      if(fh<=0)
        return;
      if((Tempest::Application::tickCount()/Tempest::Style::cursorFlashTime)%2)
        return;
      const auto& m   = margins();
      const auto  pos = text().mapToCoords(selectionStart());
      p.setBrush(Tempest::Brush(Tempest::Color(0.95f, 0.80f, 0.45f, 0.95f)));
      p.drawRect(m.left + pos.x, m.top + pos.y, 2, fh);
      }

  private:
    PlayerInput& owner;
  };

} // namespace

// --------------------------------------------------------------- PaintPanel

PaintPanel::PaintPanel(std::string hint) : hint(std::move(hint)) {
  }

PaintPanel::~PaintPanel() = default;

void PaintPanel::setInner(Tempest::Widget* w) {
  inner = w;
  if(inner!=nullptr)
    addWidget(inner);
  }

void PaintPanel::setHint(std::string_view h) {
  hint.assign(h);
  update();
  }

void PaintPanel::resizeEvent(Tempest::SizeEvent& e) {
  Tempest::Widget::resizeEvent(e);
  // Поле растягиваем на всю панель минус отступы. Ручная раскладка вместо
  // LinearLayout: линейный слой раздаёт место по sizeHint, а нам нужно ровно
  // «вся ширина минус поля».
  if(inner==nullptr)
    return;
  // Подсказка занимает свою строку, поле — остальное. Раньше отступ считался
  // от мелкого шрифта подсказки, и каретка крупного поля налезала на надпись
  // (видно на кадре из игры).
  const int m     = std::max(h()/12, 4);
  const int hintH = int(makeFont(float(h())/13.f).pixelSize());
  const int top   = m + hintH + m/2;
  inner->setGeometry(m, top, std::max(w()-2*m, 10), std::max(h()-top-m, 16));
  }

void PaintPanel::paintEvent(Tempest::PaintEvent& e) {
  static bool logged = false;
  if(!logged) {
    logged = true;
    Tempest::Log::i("[bridge] paintPanel: ", w(), "x", h(), " hint=", hint);
    }
  Tempest::Painter p(e);

  // Подложка: почти чёрная, чтобы текст читался на любом кадре игры.
  p.setBrush(Tempest::Brush(Tempest::Color(0.f, 0.f, 0.f, 0.72f)));
  p.drawRect(0, 0, w(), h());

  // Рамка. Именно линии, а не `drawRect` с прозрачной кистью: заливка
  // прозрачным не рисует ничего, и рамки не было видно вообще.
  p.setPen(Tempest::Pen(Tempest::Color(0.85f, 0.72f, 0.40f, 0.95f), Tempest::Painter::Alpha, 2.f));
  p.setBrush(Tempest::Brush(Tempest::Color(0.85f, 0.72f, 0.40f, 0.95f)));
  const int b = 2;
  p.drawRect(0, 0, w(), b);
  p.drawRect(0, h()-b, w(), b);
  p.drawRect(0, 0, b, h());
  p.drawRect(w()-b, 0, b, h());

  // Строка для печати: светлая линия-подложка внизу панели. Без неё пустое
  // поле не отличить от дыры в кадре — игрок не понимает, что тут печатают.
  const int m = std::max(h()/8, 6);
  p.setBrush(Tempest::Brush(Tempest::Color(0.55f, 0.47f, 0.30f, 0.9f)));
  p.drawRect(m, h()-m, std::max(w()-2*m, 8), 1);

  // Подсказка сверху — крупнее поля, чтобы её было видно сразу.
  const Tempest::Font f = makeFont(float(h())/13.f);
  p.setFont(f);
  p.setBrush(Tempest::Brush(Tempest::Color(1.f, 0.92f, 0.72f, 1.f)));
  p.drawText(m, int(f.pixelSize()) + m/2, std::string_view(hint));
  // Справки по клавишам здесь больше нет: она уже стоит в шапке журнала
  // («Разговор — Enter отправить, Esc отмена»), а дубль в узкой панели
  // обрезался по правому краю и читался как мусор (кадр 2026-12-12).
  }

// --------------------------------------------------------- PlayerInputOverlay

PlayerInputOverlay::PlayerInputOverlay(PlayerInput& owner) : owner(owner) {
  }

PlayerInputOverlay::~PlayerInputOverlay() = default;

void PlayerInputOverlay::mouseDownEvent(Tempest::MouseEvent& e)  { e.accept(); }
void PlayerInputOverlay::mouseMoveEvent(Tempest::MouseEvent& e)  { e.accept(); }
void PlayerInputOverlay::mouseWheelEvent(Tempest::MouseEvent& e) { e.accept(); }

void PlayerInputOverlay::keyDownEvent(Tempest::KeyEvent& e) {
  // Клавиатурный диспетчер Tempest НЕ пропускает невидимые оверлеи (в отличие
  // от мышиного). Пока поле закрыто, оверлей обязан молчать — иначе он
  // навсегда съест управление игры.
  if(!owner.isOpen()) {
    e.ignore();
    return;
    }
  onInputKeyDown(static_cast<int>(e.key));
  // Esc — отказ от реплики. Всё остальное уходит в поле ввода и считается
  // обработанным: иначе событие провалится в окно игры.
  if(e.key==Tempest::Event::K_ESCAPE) {
    owner.cancel();
    e.accept();
    return;
    }
  owner.forwardKey(e);
  e.accept();
  }

void PlayerInputOverlay::keyRepeatEvent(Tempest::KeyEvent& e) {
  if(!owner.isOpen()) {
    e.ignore();
    return;
    }
  owner.forwardKey(e);
  }
void PlayerInputOverlay::keyUpEvent(Tempest::KeyEvent& e)     { e.ignore(); }

void PlayerInputOverlay::closeEvent(Tempest::CloseEvent& e) {
  // Закрыть окно изнутри оверлея нельзя — игра останется без окна.
  e.ignore();
  }

void PlayerInputOverlay::resizeEvent(Tempest::SizeEvent& e) {
  Tempest::UiOverlay::resizeEvent(e);
  owner.layoutPanel();
  }

// -------------------------------------------------------------- PlayerInput

PlayerInput::~PlayerInput() {
  release();
  }

void PlayerInput::ensureBuilt() {
  if(overlay!=nullptr)
    return;
  overlay = new PlayerInputOverlay(*this);
  panel   = new PaintPanel(promptText);
  overlay->addWidget(panel);

  line = new InputLine(*this);
  panel->setInner(line);

  Tempest::SystemApi::addOverlay(overlay);
  layoutPanel();
  }

void PlayerInput::layoutPanel() {
  if(overlay==nullptr || panel==nullptr)
    return;
  const int W = overlay->w();
  const int H = overlay->h();
  if(W<=0 || H<=0)
    return;
  // Панель внизу кадра, во всю ширину минус поля. Высота от высоты кадра,
  // чтобы поле было одинаково заметным и на 720p, и на 4K.
  Tempest::Log::i("[bridge] layoutPanel: overlay=", W, "x", H);
  // Окно игры в оконном режиме бывает выше рабочего стола и уходит нижним
  // краем за экран. Панель поэтому держим в верхней половине кадра: там её
  // видно всегда, как бы окно ни было растянуто.
  // Панель по центру в нижней трети: во всю ширину она читалась как «полоса
  // через экран», а вверху закрывала диалоговое окно игры (первый кадр это
  // показал). Ширина — 3/5 кадра, но не меньше 420 px, чтобы строка влезала.
  const int m  = std::max(H/40, 8);
  const int ph = std::max(H/9, 76);
  const int pw = std::max(std::min(W*3/5, W-2*m), 420);
  const int px = (W-pw)/2;
  const int py = std::max(H - ph - H/6, m);
  panel->setGeometry(px, py, std::min(pw, W-2*m), ph);

  // Шрифт считаем здесь, а не в `open`: до первого кадра у панели нет высоты,
  // и размер получился бы минимальным.
  if(line!=nullptr && panel->h()>0) {
    line->setFont(makeFont(float(panel->h())/6.0f));
    line->setTextColor(Tempest::Color(1.f, 0.97f, 0.88f, 1.f));
    }
  }

bool PlayerInput::open(std::string_view prompt) {
  if(opened)
    return false;
  promptText.assign(prompt);
  ensureBuilt();

  opened   = true;
  finished = false;
  wasCancelled = false;
  lastText.clear();

  panel->setHint(promptText);
  panel->setVisible(true);

  // Шрифт считаем от высоты панели: у неё уже есть геометрия к этому моменту.
  if(line!=nullptr) {
    // Авто-фраза сразу стоит в поле: так на кадре видно и текст, и каретку за
    // ним. Иначе автотест отправляет строку, которую никто не увидел.
    // prefill одноразовый (holdinput): копируем и сбрасываем, чтобы старое
    // предзаполнение не всплыло в следующем, обычном открытии.
    const std::string seed = prefill.empty() ? autoText : prefill;
    prefill.clear();
    line->setText(std::string_view(seed));
    // Каретка — в конец: после setText выбор остаётся в начале, и она стояла
    // бы перед текстом.
    line->setSelection(seed.size(), seed.size());
    line->setFocus(true);
    Tempest::Log::i("[bridge] open: text=\"", line->text().c_str() ? line->text().c_str() : std::string(),
                    "\" len=", line->text().size());
    }

  overlay->setVisible(true);
  layoutPanel();
  overlay->update();

  openedAtMs = wallMs();
  autoAtMs   = autoText.empty() ? 0 : openedAtMs + autoDelayMs;
  if(autoCancelDelayMs > 0)
    autoCancelAtMs = openedAtMs + autoCancelDelayMs;
  return true;
  }

void PlayerInput::setAutoSubmit(std::string_view text, int ms) {
  autoText    = text;
  autoDelayMs = ms;
  // Срок считается от открытия поля. Если поле ещё не открыто — от момента,
  // когда его откроют: `open` выставит `autoAtMs` сам.
  autoAtMs = opened ? openedAtMs + autoDelayMs : 0;
  }

void PlayerInput::setAutoCancel(int ms) {
  autoCancelAtMs = opened ? openedAtMs + ms : 0;
  autoCancelDelayMs = ms;
  }

void PlayerInput::forwardKey(Tempest::KeyEvent& e) {
  auto* inp = dynamic_cast<InputLine*>(line);
  if(inp!=nullptr)
    inp->forward(e); else
    e.accept();
  }

void PlayerInput::submitModel(const Tempest::TextModel& m) {
  submit(m.c_str()!=nullptr ? std::string_view(m.c_str()) : std::string_view());
  }

void PlayerInput::submit(std::string_view text) {
  lastText.assign(text);
  wasCancelled = false;
  finished = true;
  // Сообщение уходит из поля сразу в момент Enter, а не через кадр, когда
  // step() вызовет close(). text() читает lastText, который уже скопирован,
  // — очистка модели ввода результат не теряет. Без этого поле оставалось
  // с текстом, пока не сработает отложенное переоткрытие.
  if(line!=nullptr)
    line->setText(std::string_view());
  }

void PlayerInput::cancel() {
  lastText.clear();
  wasCancelled = true;
  finished = true;
  }

bool PlayerInput::step() {
  if(!opened)
    return false;
  const auto now = wallMs();
  if(autoCancelAtMs!=0 && now>=autoCancelAtMs) {
    autoCancelAtMs = 0;
    Tempest::Log::i("[bridge] автотест: нажимаю Esc за игрока");
    cancel();
    }
  else if(autoAtMs!=0 && now>=autoAtMs) {
    // Одна реплика за прогон: иначе поле открывается хуком диалога после
    // каждого ответа NPC, автотест снова «печатает» то же самое, и в мост
    // уходит бесконечный поток player_say (видно в логе живого прогона).
    autoAtMs = 0;
    submit(autoText);
    autoText.clear();
    }
  if(!finished && kAutoCancelMs>0 && now-openedAtMs>kAutoCancelMs) {
    Tempest::Log::i("[bridge] поле ввода открыто слишком долго — отменяю");
    cancel();
    }
  if(!finished)
    return false;
  close();
  return true;
  }

void PlayerInput::close() {
  if(!opened)
    return;
  opened = false;
  // Скрытое поле не хранит прошлую реплику: следующий open() начнёт с пустой
  // строки даже если по какой-то причине не доедет до setText.
  if(line!=nullptr) {
    line->setFocus(false);
    line->setText(std::string_view());
    }
  // Tempest dispatches paint to overlay roots even when they are hidden;
  // its child traversal checks each child's visibility instead.
  if(panel!=nullptr)
    panel->setVisible(false);
  if(overlay!=nullptr)
    overlay->setVisible(false);
  }

void PlayerInput::release() {
  opened = false;
  destroy();
  }

void PlayerInput::destroy() {
  if(overlay==nullptr)
    return;
  // Порядок важен. Сначала снять с экрана и отцепить детей, потом убрать из
  // списка движка, и только затем delete. Если удалить раньше, диспетчер
  // продолжит рисовать по висячему указателю — падение в следующем кадре.
  overlay->setVisible(false);
  if(panel!=nullptr) {
    if(line!=nullptr) {
      panel->takeWidget(line);
      delete line;
      line = nullptr;
      }
    overlay->takeWidget(panel);
    delete panel;
    panel = nullptr;
    }
  // `UiOverlay::~UiOverlay` сам зовёт `takeOverlay`, поэтому двойного снятия
  // с диспетчера нет; `Widget::~Widget` сам снимет оставшихся детей.
  delete overlay;
  overlay = nullptr;
  }

} // namespace GothicAi
