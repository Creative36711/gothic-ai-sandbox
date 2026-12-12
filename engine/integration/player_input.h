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
//   * зато `UiOverlay::~UiOverlay` сам зовёт `takeOverlay`, а `Widget::~Widget`
//     сам снимает детей, поэтому освобождение сводится к `delete overlay`;
//   * раскладку НЕ отдаём `LinearLayout`: он раздаёт место по `sizeHint`, и
//     панель с полем либо схлопывается в ноль, либо уезжает вверх. Панель
//     ставим руками в `resizeEvent` оверлея — тогда она всегда внизу кадра;
//   * пока оверлей открыт, мы крутим `processEvents` — мир при этом стоит, и
//     это правильно: игрок думает над репликой, а не бежит;
//   * Enter отдаёт строку наружу через `LineEdit::onEnter`, Esc — через
//     `keyDownEvent` самого оверлея (фокус у поля, но Esc до него не доходит,
//     потому что `LineEdit` его игнорирует, а оверлей ловит на своём уровне).
//
// Про оформление: `LineEdit` рисует только текст, без подложки и рамки, и
// берёт шрифт из `Application::font()`, который в OpenGothic НИКТО не задаёт —
// то есть он пустой, и текст не рисуется вообще. Поэтому у поля есть
// PaintPanel: своя подложка, рамка, подсказка и явный шрифт (встроенный Roboto,
// в нём есть кириллица).

#pragma once

#include <cstdint>
#include <string>

#include <Tempest/UiOverlay>

namespace Tempest {
class LineEdit;
class Painter;
class TextModel;
}

namespace GothicAi {

class PlayerInput;

// Подложка под полем: тёмная плашка, рамка и подсказка сверху.
class PaintPanel : public Tempest::Widget {
  public:
    explicit PaintPanel(std::string hint);
    ~PaintPanel() override;

    // Поле ввода кладём внутрь с отступом: иначе текст липнет к рамке.
    void setInner(Tempest::Widget* w);
    void setHint(std::string_view h);
    // Модель текста поля: панель рисует и текст, и каретку сама.
    void setTextModel(const Tempest::TextModel* m);
    bool focused() const;

  protected:
    void paintEvent (Tempest::PaintEvent& e) override;
    void resizeEvent(Tempest::SizeEvent& e) override;

  private:
    std::string hint;
    Tempest::Widget* inner = nullptr;
    const Tempest::TextModel* textModel = nullptr;
  };

// Каретка поля. Tempest рисует её сам и жёстко: `Color(0,0,1,1)` и 3 px
// (ui/textmodel.cpp, `TextModel::drawCursor`), без настройки стилем. На живом
// кадре из-за этого в пустом поле стояла толстая синяя палка — не в стиле
// панели. Рисуем свою: охристая, тоньше, мигает.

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
    void resizeEvent     (Tempest::SizeEvent&  e) override;

  private:
    PlayerInput& owner;
  };

// Сам ввод: открыть, дождаться строки, закрыть. Живёт в главном потоке —
// создавать и звать только из `GothicAi::onTick`.
class PlayerInput {
  public:
    ~PlayerInput();

    // false — открыть не удалось (уже открыт).
    bool open(std::string_view prompt);
    bool isOpen() const { return opened; }
    void close();
    // Освободить оверлей. Звать при выключении моста и в конце жизни — иначе
    // виджет останется в списке движка после выхода из игры.
    void release();

    // Один кадр. Звать каждый тик, пока поле открыто.
    // Возвращает true ровно один раз — когда ввод завершён (Enter, Esc или
    // аварийный таймаут); результат в `text()`. Пустая строка = отказ.
    //
    // Почему не блокирующий цикл событий (как в ConsoleWidget): тик движка —
    // это часть кадра. Пока он крутится, `MainWindow` не рисует, и поле ввода
    // не появляется на экране вообще. Игрок должен видеть, что ему дали слово.
    bool step();

    const std::string& text() const { return lastText; }

    // Игрок отказался (Esc). Отдельный признак нужен потому, что после Esc в
    // `text()` лежит пустая строка — ровно как при Enter по пустому полю, а
    // реакции разные: после Esc разговор закрыт, после пустого Enter он живёт.
    bool cancelled() const { return wasCancelled; }

    // Для автотеста: через `ms` миллисекунд после открытия подставить `text` и
    // нажать Enter, как будто игрок набрал и подтвердил. Это единственный
    // способ проверить полный круг «режиссёр → поле → player_say → ответ NPC»
    // без человека за клавиатурой. Живому игроку не мешает: по умолчанию выкл.
    void setAutoSubmit(std::string_view text, int ms);
    // Для автотеста: через `ms` миллисекунд нажать Esc, как будто игрок передумал.
    // Нужно, чтобы проверить отказ без человека за клавиатурой: SendKeys до
    // окна игры не доходит, когда у него нет фокуса.
    void setAutoCancel(int ms);

    // Готовый текст из поля ввода: у TextModel нет неявного string_view.
    void submitModel(const Tempest::TextModel& m);

    // Каретку рисует панель, а не сам LineEdit: у Tempest она синяя и толстая.
    void drawCaret(Tempest::Painter& p, const Tempest::TextModel& m) const;

  private:
    friend class PlayerInputOverlay;
    friend class PaintPanel;

    void submit(std::string_view text);
    void cancel();
    // Клавиша уходит полю ввода напрямую и считается обработанной. Иначе
    // `LineEdit` не вызывает `accept()` (он никогда этого не делает), событие
    // проваливается в окно игры, и набранная буква заодно дёргает управление.
    void forwardKey(Tempest::KeyEvent& e);
    void ensureBuilt();
    void layoutPanel();
    void destroy();

    PlayerInputOverlay* overlay = nullptr;
    PaintPanel*         panel   = nullptr;  // подложка, ребёнок оверлея
    Tempest::LineEdit*  line    = nullptr;  // поле ввода, ребёнок панели
    bool                opened   = false;
    bool                finished = false;
    bool                wasCancelled = false;  // Esc: разговор закрываем, а не продолжаем
    std::string lastText;
    std::string promptText;
    std::string autoText;          // что подставить в поле в режиме автотеста
    int64_t     autoAtMs   = 0;    // когда подставить (0 — не надо)
    int         autoDelayMs = 1500;
    int64_t     autoCancelAtMs = 0;   // когда изобразить Esc (0 — не надо)
    int         autoCancelDelayMs = 0;
    int64_t     openedAtMs = 0;    // когда открыли: от этого считается таймаут
};

} // namespace GothicAi
