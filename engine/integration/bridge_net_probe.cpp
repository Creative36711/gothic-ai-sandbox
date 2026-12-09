// Отдельный бинарник проверки транспорта: подключиться к ai_director и
// напечатать всё, что он пришлёт. Движок не нужен — только сокет и JSON.
//
//   g++ -std=c++17 engine/integration/bridge_net.cpp engine/integration/bridge_net_probe.cpp -o /tmp/wsprobe
//   python -m ai_director serve --fake &        # порт 8770 по умолчанию
//   /tmp/wsprobe 127.0.0.1 8770 /ws 5
//
// Код возврата: 0 — соединение установлено и пришёл хотя бы один кадр,
// 1 — не удалось подключиться, 2 — подключились, но кадров не было.

#include "bridge_net.h"

#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <string>

int main(int argc, char** argv) {
  const std::string host = argc > 1 ? argv[1] : "127.0.0.1";
  const int         port = argc > 2 ? std::atoi(argv[2]) : 8770;
  const std::string path = argc > 3 ? argv[3] : "/ws";
  const int         secs = argc > 4 ? std::atoi(argv[4]) : 5;

  GothicAi::WebSocketClient ws;
  if(!ws.connect(host, uint16_t(port), path)) {
    std::fprintf(stderr, "connect failed: %s:%d%s\n", host.c_str(), port, path.c_str());
    return 1;
    }
  std::printf("connected %s:%d%s\n", host.c_str(), port, path.c_str());

  const std::string hello =
      R"({"type":"hello","protocol":"0.1",)"
      R"("engine":{"name":"OpenGothic","build":"g1on2-cpp-probe","script_version":"0.8"},)"
      R"("profile_id":"cpp-probe",)"
      R"("worlds":[{"world_name":"WORLD.ZEN","display":"Долина Рудников","active":true}],)"
      R"("capabilities":["npc_say"]})";
  if(!ws.sendText(hello)) {
    std::fprintf(stderr, "send hello failed\n");
    return 1;
    }

  int frames = 0;
  const auto deadline = std::time(nullptr) + secs;
  while(std::time(nullptr) < deadline) {
    std::string out;
    const auto  r = ws.poll(out, 500);
    switch(r) {
      case GothicAi::WebSocketClient::Result::Text:
        std::printf("frame %d: %s\n", ++frames, out.c_str());
        break;
      case GothicAi::WebSocketClient::Result::Closed:
        std::printf("closed by server, frames=%d\n", frames);
        return frames > 0 ? 0 : 2;
      case GothicAi::WebSocketClient::Result::Error:
        std::printf("transport error, frames=%d\n", frames);
        return frames > 0 ? 0 : 2;
      case GothicAi::WebSocketClient::Result::Ping:
      case GothicAi::WebSocketClient::Result::Timeout:
        break;
      }
    }
  std::printf("done, frames=%d\n", frames);
  return frames > 0 ? 0 : 2;
  }
