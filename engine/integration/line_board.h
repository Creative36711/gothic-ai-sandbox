// Строка разговора — то, что в Gothic называется диалоговым окном: имя
// говорящего над жёлтой строкой.
//
// Почему свой виджет, а не средства движка (проверено на живой игре):
//
//   * `Gothic::onPrint` печатает в системный лог — «взял предмет», «взломал
//     замок». Для реплик это неверный вид, с этого и началась задача;
//   * `DialogMenu::aiOutput` — настоящее диалоговое окно, но оно принимает не
//     строку, а идентификатор из базы реплик (`messageByName`/`messageTime`);
//     наших реплик в базе порта нет;
//   * `Gothic::onPrintScreen` доходит до `DialogMenu::printScreen`, но тот
//     рисует свои записи только в `DialogMenu::paintEvent`, а сам виджет в
//     простое не перерисовывается: вызов проходит, текста на экране нет. В
//     кадре из игры это видно — субтитра не было.
//
// Остаётся свой оверлей: рисуем сами, как панель ввода, и получаем ровно тот
// вид, который нужен. Оверлей прозрачен для мыши и клавиатуры: он ничего не
// ловит (`e.ignore()`), иначе съел бы управление игрой.

#pragma once

#include <cstdint>
#include <string>

#include <Tempest/UiOverlay>

namespace GothicAi {

class LineBoard;

// Плашка с именем и репликой. Раскладку задаём руками: `LinearLayout` тянет
// размеры по содержимому и «прыгает» между репликами.
class LinePanel : public Tempest::Widget {
  public:
    LinePanel() = default;

    void setLine(std::string speaker, std::string text, bool playerLine);

  protected:
    void paintEvent(Tempest::PaintEvent& e) override;

  private:
    std::string speaker;
    std::string text;
    bool        playerLine = false;
  };

// Верхний слой, который ничего не перехватывает.
class LineBoardOverlay : public Tempest::UiOverlay {
  public:
    void mouseDownEvent  (Tempest::MouseEvent& e) override;
    void mouseMoveEvent  (Tempest::MouseEvent& e) override;
    void mouseWheelEvent (Tempest::MouseEvent& e) override;
    void keyDownEvent    (Tempest::KeyEvent& e) override;
    void keyRepeatEvent  (Tempest::KeyEvent& e) override;
    void keyUpEvent      (Tempest::KeyEvent& e) override;
    void closeEvent      (Tempest::CloseEvent& e) override;

    void resizeEvent(Tempest::SizeEvent& e) override;

    void setPanel(LinePanel* p) { panel = p; }

  private:
    LinePanel* panel = nullptr;
  };

// Одна строка за раз: новая реплика заменяет предыдущую.
// Живёт в главном потоке — звать только из `GothicAi::onTick`.
class LineBoard {
  public:
    // seconds — сколько держать строку; 0 = скрыть.
    // playerLine — реплика героя: белым и без имени, как в самой игре.
    void show(std::string_view speaker, std::string_view text, int seconds,
              bool playerLine = false);
    void hide();
    // Один кадр: гасит строку по времени. Звать каждый тик.
    void tick();
    bool visible() const { return untilMs != 0; }
    // Освободить оверлей: звать при выключении моста и в конце жизни.
    void release();

  private:
    void ensureBuilt();
    void layout();

    LineBoardOverlay* overlay = nullptr;
    LinePanel*        panel   = nullptr;
    int64_t           untilMs = 0;
  };

} // namespace GothicAi
