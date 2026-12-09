#include "player_input.h"

#include <string_view>

#include <Tempest/Application>
#include <Tempest/LineEdit>
#include <Tempest/SystemApi>
#include <Tempest/TextModel>

namespace GothicAi {
namespace {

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

bool PlayerInput::pump() {
  if(!opened)
    return true;
  // Мир стоит, пока игрок печатает: это не блокировка, а пауза по замыслу.
  while(!finished && Tempest::Application::isRunning())
    Tempest::Application::processEvents();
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
