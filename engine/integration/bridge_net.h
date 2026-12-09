// Транспорт моста: WebSocket-клиент без внешних зависимостей.
//
// Зачем свой: движок не тащит TLS-библиотек, а нам нужен только ws:// на
// 127.0.0.1. Всё, что здесь есть, — рукопожатие по RFC 6455 и кадры текста.
//
// Файл намеренно не знает ничего про OpenGothic: его можно собрать отдельным
// бинарником и прогнать против настоящего `ai_director serve --fake`
// (см. tools/ws_cpp_smoke.py). Движковые хуки живут отдельно, в bridge_hooks.
//
// Модель потоков: объект не потокобезопасен. Кадры читает тот, кто владеет
// тиком движка; отправка идёт из того же потока через очередь в bridge_hooks.

#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>

namespace GothicAi {

class WebSocketClient {
  public:
  WebSocketClient() = default;
  ~WebSocketClient();

  WebSocketClient(const WebSocketClient&)            = delete;
  WebSocketClient& operator=(const WebSocketClient&) = delete;

  // host — "127.0.0.1", path — "/ws" (без схемы и порта).
  bool connect(const std::string& host,
               uint16_t           port,
               const std::string& path,
               int                timeoutMs = 3000);

  bool connected() const { return fd_ >= 0; }
  void close();

  // Кадр текста (opcode 0x1), маска клиента ставится автоматически.
  bool sendText(std::string_view payload);

  enum class Result {
    Text,     // out заполнен
    Ping,     // ответ pong отправлен автоматически, out пуст
    Closed,   // сервер закрыл соединение
    Timeout,  // за timeoutMs ничего не пришло
    Error,    // сокет сломался, соединение закрыто
    };

  // Ждёт один кадр не дольше timeoutMs. Частично пришедшие кадры
  // накапливаются внутри, поэтому повторный вызов продолжит чтение.
  Result poll(std::string& out, int timeoutMs);

  private:
  bool handshake(const std::string& host, uint16_t port, const std::string& path);
  bool writeAll(const void* data, size_t n);
  // Пытается собрать один кадр из rx_. true — кадр собран (или служебный).
  bool takeFrame(Result& kind, std::string& out, bool& needMore);

  intptr_t    fd_ = -1;
  std::string rx_;
  std::string frag_;
  std::string txbuf_;
  };

// Служебные куски, вынесенные наружу ради тестов без сети.
std::string wsBase64(const uint8_t* data, size_t n);
std::string wsSha1(const std::string& data);
// Ключ Sec-WebSocket-Key: 16 случайных байт в base64.
std::string wsMakeKey();

} // namespace GothicAi
