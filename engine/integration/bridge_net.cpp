#include "bridge_net.h"

#include <algorithm>
#include <cstring>
#include <random>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
// Ссылка на ws2_32 нужна только MSVC: CMake движка уже линкует её сам.
// `#pragma comment` MinGW (а это основной компилятор в CI) не понимает и
// падает на нём с -Werror — поэтому прагма строго под MSVC.
#if defined(_MSC_VER)
#pragma comment(lib, "ws2_32.lib")
#endif
using socklen_type = int;
#else
#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>
using socklen_type = socklen_t;
#endif

namespace GothicAi {
namespace {

#ifdef _WIN32
using native_socket = SOCKET;
constexpr native_socket kBadSocket = INVALID_SOCKET;

void ensureWinsock() {
  static bool once = [] {
    WSADATA d{};
    WSAStartup(MAKEWORD(2, 2), &d);
    return true;
    }();
  (void)once;
  }

void closeSocket(native_socket s) { closesocket(s); }
#else
using native_socket = int;
constexpr native_socket kBadSocket = -1;

void ensureWinsock() {}
void closeSocket(native_socket s) { ::close(s); }
#endif

constexpr const char* kGuid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

uint32_t rotl(uint32_t v, int s) { return (v << s) | (v >> (32 - s)); }

} // namespace

// ---------------------------------------------------------------- примитивы

std::string wsBase64(const uint8_t* data, size_t n) {
  static const char* tbl = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string out;
  out.reserve((n + 2) / 3 * 4);
  size_t i = 0;
  for(; i + 2 < n; i += 3) {
    const uint32_t v = (uint32_t(data[i]) << 16) | (uint32_t(data[i + 1]) << 8) | data[i + 2];
    out += tbl[(v >> 18) & 63];
    out += tbl[(v >> 12) & 63];
    out += tbl[(v >> 6) & 63];
    out += tbl[v & 63];
    }
  const size_t rest = n - i;
  if(rest == 1) {
    const uint32_t v = uint32_t(data[i]) << 16;
    out += tbl[(v >> 18) & 63];
    out += tbl[(v >> 12) & 63];
    out += "==";
    } else if(rest == 2) {
    const uint32_t v = (uint32_t(data[i]) << 16) | (uint32_t(data[i + 1]) << 8);
    out += tbl[(v >> 18) & 63];
    out += tbl[(v >> 12) & 63];
    out += tbl[(v >> 6) & 63];
    out += '=';
    }
  return out;
  }

std::string wsSha1(const std::string& data) {
  uint32_t h[5] = {0x67452301u, 0xEFCDAB89u, 0x98BADCFEu, 0x10325476u, 0xC3D2E1F0u};
  std::string msg = data;
  const uint64_t bits = uint64_t(data.size()) * 8u;
  msg += char(0x80);
  while(msg.size() % 64 != 56)
    msg += char(0);
  for(int i = 7; i >= 0; --i)
    msg += char((bits >> (i * 8)) & 0xFF);

  for(size_t off = 0; off < msg.size(); off += 64) {
    uint32_t w[80] = {};
    for(int i = 0; i < 16; ++i) {
      const auto* p = reinterpret_cast<const uint8_t*>(msg.data() + off + i * 4);
      w[i] = (uint32_t(p[0]) << 24) | (uint32_t(p[1]) << 16) | (uint32_t(p[2]) << 8) | p[3];
      }
    for(int i = 16; i < 80; ++i)
      w[i] = rotl(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);

    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for(int i = 0; i < 80; ++i) {
      uint32_t f = 0, k = 0;
      if(i < 20) {
        f = (b & c) | (~b & d);
        k = 0x5A827999u;
        } else if(i < 40) {
        f = b ^ c ^ d;
        k = 0x6ED9EBA1u;
        } else if(i < 60) {
        f = (b & c) | (b & d) | (c & d);
        k = 0x8F1BBCDCu;
        } else {
        f = b ^ c ^ d;
        k = 0xCA62C1D6u;
        }
      const uint32_t tmp = rotl(a, 5) + f + e + k + w[i];
      e = d;
      d = c;
      c = rotl(b, 30);
      b = a;
      a = tmp;
      }
    h[0] += a;
    h[1] += b;
    h[2] += c;
    h[3] += d;
    h[4] += e;
    }

  std::string out(20, '\0');
  for(int i = 0; i < 5; ++i) {
    out[i * 4 + 0] = char((h[i] >> 24) & 0xFF);
    out[i * 4 + 1] = char((h[i] >> 16) & 0xFF);
    out[i * 4 + 2] = char((h[i] >> 8) & 0xFF);
    out[i * 4 + 3] = char(h[i] & 0xFF);
    }
  return out;
  }

std::string wsMakeKey() {
  std::random_device rd;
  uint8_t            raw[16];
  for(auto& b : raw)
    b = uint8_t(rd() & 0xFF);
  return wsBase64(raw, sizeof(raw));
  }

// ---------------------------------------------------------------- WebSocket

WebSocketClient::~WebSocketClient() { close(); }

void WebSocketClient::close() {
  if(fd_ < 0)
    return;
  // Вежливое закрытие: пустой close-кадр (0x88 0x80 + маска), затем сокет.
  const uint8_t mask[4] = {0, 0, 0, 0};
  uint8_t       frame[6] = {0x88, 0x80, mask[0], mask[1], mask[2], mask[3]};
  writeAll(frame, sizeof(frame));
  closeSocket(native_socket(fd_));
  fd_ = -1;
  rx_.clear();
  txbuf_.clear();
  }

bool WebSocketClient::connect(const std::string& host, uint16_t port, const std::string& path, int timeoutMs) {
  close();
  ensureWinsock();

  addrinfo hints{};
  hints.ai_family   = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  addrinfo* res     = nullptr;
  if(getaddrinfo(host.c_str(), std::to_string(port).c_str(), &hints, &res) != 0 || res == nullptr)
    return false;

  native_socket s = kBadSocket;
  for(addrinfo* it = res; it != nullptr; it = it->ai_next) {
    s = ::socket(it->ai_family, it->ai_socktype, it->ai_protocol);
    if(s == kBadSocket)
      continue;
    if(::connect(s, it->ai_addr, socklen_type(it->ai_addrlen)) == 0)
      break;
    closeSocket(s);
    s = kBadSocket;
    }
  freeaddrinfo(res);
  if(s == kBadSocket)
    return false;

  int one = 1;
  setsockopt(s, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&one), sizeof(one));

  fd_ = intptr_t(s);
  if(!handshake(host, port, path)) {
    close();
    return false;
    }

  // Рукопожатие читает ответ посимвольно; остаток уже мог попасть в rx_.
  (void)timeoutMs;
  return true;
  }

bool WebSocketClient::handshake(const std::string& host, uint16_t port, const std::string& path) {
  const std::string key    = wsMakeKey();
  const std::string accept = wsBase64(
      reinterpret_cast<const uint8_t*>(wsSha1(key + kGuid).data()), 20);

  std::string req;
  req += "GET " + path + " HTTP/1.1\r\n";
  req += "Host: " + host + ":" + std::to_string(port) + "\r\n";
  req += "Upgrade: websocket\r\n";
  req += "Connection: Upgrade\r\n";
  req += "Sec-WebSocket-Key: " + key + "\r\n";
  req += "Sec-WebSocket-Version: 13\r\n";
  req += "\r\n";
  if(!writeAll(req.data(), req.size()))
    return false;

  std::string head;
  char        c = 0;
  while(head.find("\r\n\r\n") == std::string::npos) {
    const int n = int(::recv(native_socket(fd_), &c, 1, 0));
    if(n <= 0)
      return false;
    head += c;
    if(head.size() > 8192)
      return false;
    }
  if(head.find("101") == std::string::npos)
    return false;
  // Сервер обязан вернуть тот же accept; сравнение без регистра не нужно —
  // base64 регистрозависим, поэтому ищем точное вхождение.
  if(head.find(accept) == std::string::npos)
    return false;
  return true;
  }

bool WebSocketClient::writeAll(const void* data, size_t n) {
  if(fd_ < 0)
    return false;
  const char* p   = static_cast<const char*>(data);
  size_t      off = 0;
  while(off < n) {
    const int r = int(::send(native_socket(fd_), p + off, int(n - off), 0));
    if(r <= 0)
      return false;
    off += size_t(r);
    }
  return true;
  }

bool WebSocketClient::sendText(std::string_view payload) {
  if(fd_ < 0)
    return false;
  const size_t len = payload.size();
  uint8_t      hdr[14];
  size_t       hlen = 0;
  hdr[hlen++] = 0x81; // FIN + text
  if(len < 126) {
    hdr[hlen++] = uint8_t(0x80 | len);
    } else if(len <= 0xFFFF) {
    hdr[hlen++] = 0x80 | 126;
    hdr[hlen++] = uint8_t((len >> 8) & 0xFF);
    hdr[hlen++] = uint8_t(len & 0xFF);
    } else {
    hdr[hlen++] = 0x80 | 127;
    for(int i = 7; i >= 0; --i)
      hdr[hlen++] = uint8_t((uint64_t(len) >> (i * 8)) & 0xFF);
    }

  std::random_device rd;
  uint8_t            mask[4] = {uint8_t(rd()), uint8_t(rd()), uint8_t(rd()), uint8_t(rd())};
  std::memcpy(hdr + hlen, mask, 4);
  hlen += 4;

  txbuf_.assign(reinterpret_cast<char*>(hdr), hlen);
  txbuf_.reserve(hlen + len);
  for(size_t i = 0; i < len; ++i)
    txbuf_.push_back(char(uint8_t(payload[i]) ^ mask[i % 4]));

  const bool ok = writeAll(txbuf_.data(), txbuf_.size());
  txbuf_.clear();
  return ok;
  }

bool WebSocketClient::takeFrame(Result& kind, std::string& out, bool& needMore) {
  needMore = false;
  if(rx_.size() < 2)
    return false;

  const auto* b        = reinterpret_cast<const uint8_t*>(rx_.data());
  const bool  fin      = (b[0] & 0x80) != 0;
  const int   opcode   = b[0] & 0x0F;
  const bool  masked   = (b[1] & 0x80) != 0;
  uint64_t    len      = b[1] & 0x7F;
  size_t      pos      = 2;

  if(len == 126) {
    if(rx_.size() < pos + 2)
      return false;
    len = (uint64_t(b[pos]) << 8) | b[pos + 1];
    pos += 2;
    } else if(len == 127) {
    if(rx_.size() < pos + 8)
      return false;
    len = 0;
    for(int i = 0; i < 8; ++i)
      len = (len << 8) | b[pos + i];
    pos += 8;
    }

  uint8_t mask[4] = {0, 0, 0, 0};
  if(masked) {
    if(rx_.size() < pos + 4)
      return false;
    std::memcpy(mask, b + pos, 4);
    pos += 4;
    }

  if(rx_.size() < pos + size_t(len))
    return false;

  std::string payload(rx_.substr(pos, size_t(len)));
  if(masked) {
    for(size_t i = 0; i < payload.size(); ++i)
      payload[i] = char(uint8_t(payload[i]) ^ mask[i % 4]);
    }
  rx_.erase(0, pos + size_t(len));

  if(!fin) {
    // Фрагментация: сервер моста её не использует, но терять кадр нельзя.
    frag_ += payload;
    needMore = true;
    return false;
    }

  std::string data = frag_ + payload;
  frag_.clear();

  switch(opcode) {
    case 0x1:
    case 0x2:
      out  = std::move(data);
      kind = Result::Text;
      return true;
    case 0x8:
      kind = Result::Closed;
      return true;
    case 0x9: {
      // pong с тем же телом
      uint8_t     hdr[10];
      size_t      hlen = 0;
      const size_t n   = data.size();
      hdr[hlen++]      = 0x8A;
      hdr[hlen++]      = uint8_t(0x80 | (n < 126 ? n : 126));
      if(n >= 126) {
        hdr[hlen++] = uint8_t((n >> 8) & 0xFF);
        hdr[hlen++] = uint8_t(n & 0xFF);
        }
      std::memcpy(hdr + hlen, mask, 4);
      hlen += 4;
      std::string body(hdr, hdr + hlen);
      for(size_t i = 0; i < n; ++i)
        body.push_back(char(uint8_t(data[i]) ^ mask[i % 4]));
      writeAll(body.data(), body.size());
      kind = Result::Ping;
      return true;
      }
    case 0xA:
      kind = Result::Ping;
      return true;
    default:
      needMore = true;
      return false;
    }
  }

WebSocketClient::Result WebSocketClient::poll(std::string& out, int timeoutMs) {
  if(fd_ < 0)
    return Result::Closed;

  const int sockfd = int(fd_);

  for(;;) {
    bool        needMore = false;
    Result      kind     = Result::Timeout;
    std::string frame;
    if(takeFrame(kind, frame, needMore)) {
      out = std::move(frame);
      return kind;
      }
    if(rx_.size() > (1u << 20)) { // защита от мусора
      close();
      return Result::Error;
      }

    fd_set rfds;
    FD_ZERO(&rfds);
    FD_SET(sockfd, &rfds);
    timeval tv{};
    tv.tv_sec  = timeoutMs / 1000;
    tv.tv_usec = (timeoutMs % 1000) * 1000;
    const int sr = ::select(sockfd + 1, &rfds, nullptr, nullptr, &tv);
    if(sr == 0)
      return Result::Timeout;
    if(sr < 0) {
      close();
      return Result::Error;
      }

    char   buf[4096];
    const int n = int(::recv(native_socket(fd_), buf, sizeof(buf), 0));
    if(n == 0) {
      close();
      return Result::Closed;
      }
    if(n < 0) {
      close();
      return Result::Error;
      }
    rx_.append(buf, size_t(n));
    }
  }

} // namespace GothicAi
