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
//
// 2026-12-11: одна строка заменена **журналом разговора**. Живые кадры
// показали, почему: игрок отвечает коротко, NPC — длинно, предыдущая реплика
// уже погасла, и разговор читается как набор случайных фраз. Журнал держит
// последние реплики обеих сторон на экране, помечает говорящего и подсвечивает
// ту реплику, что звучит сейчас. Оформление — под стиль диалогового окна:
// тёмная плита с охристой рамкой, имя отдельной строкой, текст жёлтый (NPC) и
// белый (игрок).

#pragma once

#include <cstdint>
#include <deque>
#include <string>
#include <string_view>

#include <Tempest/UiOverlay>

namespace GothicAi {

class LineBoard;

// Перекодировка UTF-8 → кодировка мода (cp1251), как в `fromUtf8` из
// `bridge_game.cpp`. Без неё журнал рисует ромбики с вопросами: шрифт игры
// ждёт байты моды, а мост присылает UTF-8. Проверено кадром 2026-12-11.
std::string toGameEncoding(std::string_view utf8);

// Одна запись журнала.
struct LineEntry {
  std::string speaker;     // пусто — реплика героя
  std::string text;
  bool        playerLine = false;
  int64_t     shownMs    = 0;   // когда появилась: для подсветки активной
  };

// Плашка журнала. Раскладку задаём руками: `LinearLayout` тянет размеры по
// содержимому и «прыгает» между репликами.
class LinePanel : public Tempest::Widget {
  public:
    LinePanel() = default;

    // Размеры шрифтов считает доска: от них зависит высота плашки, а её
    // задаёт раскладка, а не содержимое.
    void setContent(std::deque<LineEntry> lines, int namePx, int textPx,
                    int activeIndex, std::string hint);

  protected:
    void paintEvent(Tempest::PaintEvent& e) override;

  private:
    std::deque<LineEntry> lines;
    int         namePx     = 18;
    int         textPx     = 24;
    int         active     = -1;
    std::string hint;
  };

// Верхний слой, который ничего не перехватывает.
class LineBoardOverlay : public Tempest::UiOverlay {
  public:
    explicit LineBoardOverlay(LineBoard& owner) : owner(owner) {}

    void mouseDownEvent  (Tempest::MouseEvent& e) override;
    void mouseMoveEvent  (Tempest::MouseEvent& e) override;
    void mouseWheelEvent (Tempest::MouseEvent& e) override;
    void keyDownEvent    (Tempest::KeyEvent& e) override;
    void keyRepeatEvent  (Tempest::KeyEvent& e) override;
    void keyUpEvent      (Tempest::KeyEvent& e) override;
    void closeEvent      (Tempest::CloseEvent& e) override;

    void resizeEvent(Tempest::SizeEvent& e) override;

  private:
    LineBoard& owner;
  };

// Журнал разговора: последние N реплик, самая свежая — внизу.
// Живёт в главном потоке — звать только из `GothicAi::onTick`.
class LineBoard {
  public:
    ~LineBoard() { release(); }

    // seconds — сколько держать журнал на экране после последней реплики
    // (0 = скрыть). playerLine — реплика героя: белым и без имени.
    void show(std::string_view speaker, std::string_view text, int seconds,
              bool playerLine = false);
    void hide();
    // Один кадр: гасит журнал по времени. Звать каждый тик.
    void tick();
    bool visible() const { return untilMs != 0; }
    // Сколько реплик в журнале (для тестов и лога).
    size_t count() const { return lines.size(); }

    // Освободить оверлей: звать при выключении моста и в конце жизни.
    void release();

    // Раскладка плашки. Публично, потому что оверлей зовёт её из своего
    // `resizeEvent`: до первого изменения размера окна у плашки нет геометрии.
    void layout();

    LinePanel* panel = nullptr;

  private:
    void ensureBuilt();
    void relayoutIfNeeded();

    LineBoardOverlay*      overlay = nullptr;
    std::deque<LineEntry>  lines;
    int64_t                untilMs = 0;
    int                    lastW   = 0;
    int                    lastH   = 0;
  };

} // namespace GothicAi
