#include "player_input.h"

#include <chrono>
#include <string_view>

#include <Tempest/Application>
#include <Tempest/LineEdit>
#include <Tempest/Log>
#include <Tempest/SystemApi>
#include <Tempest/TextModel>

namespace GothicAi {
namespace {

int64_t wallMs() {
  using namespace std::chrono;
  return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

// Сколько поле может висеть открытым. Игра на это время встаёт, поэтому
// «забыл закрыть» не должно означать «процесс повис навсегда»: через три
// минуты реплика отменяется сама, и мир продолжается без неё.
constexpr int64_t kAutoCancelMs = 180000;

// Строка ввода. Клавиатуру забирает оверлей, а поле только принимает текст —
// так же устроен ConsoleWidget, и это единственный путь, проверенный в бою.
class InputLine : public Tempest::LineEdit {
  public:
    InputLine(PlayerInput& owner) : owner(owner) {
      onEnter.bind(this, &InputLine::onSubmitted);
      }

    void onSubmitted() { owner.submitModel(this->text()); }

  private:
    PlayerInput& owner;
  };

} // namespace

PlayerInputOverlay::PlayerInputOverlay(PlayerInput& owner) : owner(owner) {
  }

PlayerInputOverlay::~PlayerInputOverlay() = default;

void PlayerInputOverlay::mouseDownEvent(Tempest::MouseEvent& e)  { e.accept(); }
void PlayerInputOverlay::mouseMoveEvent(Tempest::MouseEvent& e)  { e.accept(); }
void PlayerInputOverlay::mouseWheelEvent(Tempest::MouseEvent& e) { e.accept(); }

void PlayerInputOverlay::keyDownEvent(Tempest::KeyEvent& e) {
  // Esc — отказ от реплики. Всё остальное обязано дойти до поля ввода: если
  // оверлей съест клавиши сам, игрок не наберёт ни буквы.
  if(e.key==Tempest::Event::K_ESCAPE) {
    owner.cancel();
    e.accept();
    return;
    }
  e.ignore();
  }

void PlayerInputOverlay::keyRepeatEvent(Tempest::KeyEvent& e) { e.ignore(); }
void PlayerInputOverlay::keyUpEvent(Tempest::KeyEvent& e)     { e.ignore(); }

void PlayerInputOverlay::closeEvent(Tempest::CloseEvent& e) {
  // Закрыть окно изнутри оверлея нельзя — игра останется без окна.
  e.ignore();
  }

void PlayerInput::ensureBuilt() {
  if(overlay!=nullptr)
    return;
  overlay = new PlayerInputOverlay(*this);
  overlay->setLayout(Tempest::Orientation::Vertical);
  line = new InputLine(*this);
  overlay->addWidget(line);
  Tempest::SystemApi::addOverlay(overlay);
  }

bool PlayerInput::open(std::string_view prompt) {
  if(opened)
    return false;
  ensureBuilt();
  opened   = true;
  finished = false;
  lastText.clear();
  promptText.assign(prompt);
  overlay->setVisible(true);
  openedAtMs = wallMs();
  if(!autoText.empty())
    autoAtMs = openedAtMs + autoDelayMs;
  finished = false;
  return true;
  }

void PlayerInput::submitModel(const Tempest::TextModel& m) {
  submit(m.c_str()!=nullptr ? std::string_view(m.c_str()) : std::string_view());
  }

void PlayerInput::submit(std::string_view text) {
  lastText.assign(text);
  finished = true;
  }

void PlayerInput::cancel() {
  lastText.clear();
  finished = true;
  }

void PlayerInput::setAutoSubmit(std::string_view text, int ms) {
  autoText   = text;
  autoDelayMs = ms;
  // Срок считается от открытия поля. Если поле ещё не открыто — от момента,
  // когда его откроют: `open` выставит `autoAtMs` сам.
  autoAtMs = opened ? openedAtMs + autoDelayMs : 0;
  }

bool PlayerInput::pump() {
  if(!opened)
    return true;
  // Мир стоит, пока игрок печатает: это не блокировка, а пауза по замыслу.
  // `Application::isRunning()` здесь не годится: в этом билде он возвращает
  // false во время загрузки, и цикл выходил бы сразу — поле закрывалось, не
  // дождавшись ни игрока, ни автотеста. Крутим ровно до результата или до
  // аварийного таймаута.
  while(!finished) {
    Tempest::Application::processEvents();
    const auto now = wallMs();
    if(autoAtMs!=0 && now>=autoAtMs) {
      autoAtMs = 0;
      submit(autoText);
      }
    if(!finished && now-openedAtMs>kAutoCancelMs) {
      Tempest::Log::i("[bridge] поле ввода открыто слишком долго — отменяю");
      cancel();
      }
    }
  close();
  return true;
  }

void PlayerInput::close() {
  if(!opened)
    return;
  opened = false;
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
  if(line!=nullptr) {
    overlay->takeWidget(line);
    delete line;
    line = nullptr;
    }
  Tempest::SystemApi::takeOverlay(overlay);
  delete overlay;
  overlay = nullptr;
  }

} // namespace GothicAi
