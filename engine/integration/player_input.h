// Поле ввода реплики игрока — шаг ③: игрок говорит сам, а не выбирает
// готовый вариант из скриптового диалога.
//
// Почему свой виджет, а не DialogMenu: патчить скриптовые диалоги запрещено
// (docs/DECISIONS.md), а `Tempest::LineEdit` даёт ровно нужное — набор текста,
// Enter и `onEnter`. Оверлей — копия приёма из `common/ui/consolewidget.cpp`:
// `SystemApi::addOverlay` + `Application::processEvents` внутри `exec()`.
//
// Что важно знать про встраивание (проверено по коду Tempest, не на глаз):
//   * `SystemApi::addOverlay` НЕ забирает владение — он кладёт сырой указатель
//     в `EventDispatcher::overlays`, и движок эти оверлеи не удаляет. Значит
//     освобождать обязан тот, кто создал; иначе утечка на каждую реплику;
//   * убирать надо парой `takeOverlay` + `delete`, а перед удалением снять
//     дочерние виджеты через `takeWidget`, иначе они умрут дважды;
//   * пока оверлей открыт, мы крутим `processEvents` — мир при этом стоит, и
//     это правильно: игрок думает над репликой, а не бежит;
//   * Enter отдаёт строку наружу через `onSubmit`, Esc — через `onCancel`.
//
// Текст набирается только латиницей и цифрами, если у поля нет поддержки
// ввода: проверить это надо на живой игре (см. docs/HANDOFF.md, ловушка про
// `textInputEvent` в `Widget` этой версии).

#pragma once

#include <string>

#include <Tempest/UiOverlay>

namespace GothicAi {

class PlayerInput;

// Верхний слой Tempest, который забирает клавиатуру, пока открыт.
class PlayerInputOverlay : public Tempest::UiOverlay {
  public:
    explicit PlayerInputOverlay(PlayerInput& owner);
    ~PlayerInputOverlay() override;

    void mouseDownEvent  (Tempest::MouseEvent& e) override;
    void mouseMoveEvent  (Tempest::MouseEvent& e) override;
    void mouseWheelEvent (Tempest::MouseEvent& e) override;
    void keyDownEvent    (Tempest::KeyEvent&   e) override;
    void keyRepeatEvent  (Tempest::KeyEvent&   e) override;
    void keyUpEvent      (Tempest::KeyEvent&   e) override;
    void closeEvent      (Tempest::CloseEvent& e) override;

  private:
    PlayerInput& owner;
  };

// Сам ввод: открыть, дождаться строки, закрыть. Живёт в главном потоке —
// создавать и звать только из `GothicAi::onTick`.
class PlayerInput {
  public:
    // false — открыть не удалось (уже открыт или движок не готов).
    bool open(std::string_view prompt);
    bool isOpen() const { return opened; }
    void close();
    // Освободить оверлей. Звать при выключении моста и в конце жизни —
    // иначе виджет останется в списке движка после выхода из игры.
    void release();

    // Крутит цикл событий, пока оверлей открыт. Возвращает true, когда игрок
    // нажал Enter (текст в `lastText`) или Esc (текст пуст).
    bool pump();

    const std::string& text() const { return lastText; }

    // Для автотеста: через `ms` миллисекунд после открытия подставить `text` и
    // нажать Enter, как будто игрок набрал и подтвердил. Это единственный
    // способ проверить полный круг «режиссёр → поле → player_say → ответ NPC»
    // без человека за клавиатурой. Живому игроку не мешает: по умолчанию выкл.
    void setAutoSubmit(std::string_view text, int ms);
    // Готовый текст из поля ввода: у TextModel нет неявного string_view.
    void submitModel(const Tempest::TextModel& m);

  private:
    friend class PlayerInputOverlay;

    void submit(std::string_view text);
    void cancel();
    void ensureBuilt();
    void destroy();

    PlayerInputOverlay* overlay = nullptr;
    Tempest::Widget*    line    = nullptr;  // поле ввода, ребёнок оверлея
    bool     opened   = false;
    bool     finished = false;
    std::string lastText;
    std::string promptText;
    std::string autoText;          // что подставить в поле в режиме автотеста
    int64_t     autoAtMs   = 0;    // когда подставить (0 — не надо)
    int         autoDelayMs = 1500;
    int64_t     openedAtMs = 0;    // когда открыли: от этого считается таймаут
};

} // namespace GothicAi
