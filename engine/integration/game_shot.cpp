#include "game_shot.h"

#include <algorithm>
#include <cstdint>
#include <fstream>
#include <string>
#include <vector>

#include <Tempest/Log>

#ifdef _WIN32
#include <windows.h>
#endif

namespace GothicAi {
namespace {

#ifdef _WIN32

// Снимок области экрана в буфер BGRA сверху вниз.
bool blitToBuffer(HDC src, int x, int y, int w, int h, int bx, int by,
                  std::vector<uint8_t>& buf) {
  HDC     mem = CreateCompatibleDC(src);
  HBITMAP bmp = CreateCompatibleBitmap(src, w, h);
  HGDIOBJ old = SelectObject(mem, bmp);

  // SRCCOPY|CAPTUREBLT: без CAPTUREBLT поверхность слоёного окна снимается
  // пустой — это же поведение и давало белый прямоугольник через PrintWindow.
  const BOOL ok = BitBlt(mem, bx, by, w, h, src, x, y, SRCCOPY | CAPTUREBLT);

  BITMAPINFO bi = {};
  bi.bmiHeader.biSize        = sizeof(BITMAPINFOHEADER);
  bi.bmiHeader.biWidth       = w;
  bi.bmiHeader.biHeight      = -h;      // сверху вниз
  bi.bmiHeader.biPlanes      = 1;
  bi.bmiHeader.biBitCount    = 32;
  bi.bmiHeader.biCompression = BI_RGB;

  const int lines = GetDIBits(mem, bmp, 0, UINT(h), buf.data(), &bi, DIB_RGB_COLORS);
  SelectObject(mem, old);
  DeleteObject(bmp);
  DeleteDC(mem);
  return ok && lines > 0;
  }

// Пустой кадр узнаём по однородности: если 99% пикселей одного цвета, значит
// снимали не то окно (у Vulkan в DC окна лежит чёрный прямоугольник).
bool isUniform(const std::vector<uint8_t>& b) {
  if(b.size() < 4)
    return true;
  size_t same = 0;
  const size_t stride = std::max<size_t>(4, (b.size() / 4096 / 4) * 4);
  size_t n = 0;
  for(size_t i = 0; i + 4 <= b.size(); i += stride, ++n) {
    if(b[i] == b[0] && b[i + 1] == b[1] && b[i + 2] == b[2])
      ++same;
    }
  return n > 0 && same * 100 >= n * 99;
  }

// PNG пишем сами: тащить в этот файл зависимости движка (Device, Pixmap) ради
// одного кадра — лишняя связность, а формат простой. Сжатие — deflate
// «stored»: файл больше, зато код не нуждается в zlib и не может упасть на
// границах блоков.
uint32_t crc32(const uint8_t* data, size_t n) {
  static uint32_t table[256];
  static bool     init = false;
  if(!init) {
    for(uint32_t i = 0; i < 256; ++i) {
      uint32_t c = i;
      for(int k = 0; k < 8; ++k)
        c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
      table[i] = c;
      }
    init = true;
    }
  uint32_t c = 0xFFFFFFFFu;
  for(size_t i = 0; i < n; ++i)
    c = table[(c ^ data[i]) & 0xFF] ^ (c >> 8);
  return c ^ 0xFFFFFFFFu;
  }

void put32(std::vector<uint8_t>& v, uint32_t x) {
  v.push_back(uint8_t(x >> 24));
  v.push_back(uint8_t(x >> 16));
  v.push_back(uint8_t(x >> 8));
  v.push_back(uint8_t(x));
  }

void chunk(std::vector<uint8_t>& out, const char* type, const std::vector<uint8_t>& body) {
  put32(out, uint32_t(body.size()));
  const size_t start = out.size();
  out.insert(out.end(), type, type + 4);
  out.insert(out.end(), body.begin(), body.end());
  put32(out, crc32(out.data() + start, out.size() - start));
  }

// BGRA сверху вниз -> PNG RGBA.
bool writePng(const std::string& path, const uint8_t* bgra, int w, int h, int stride) {
  std::vector<uint8_t> raw;
  raw.reserve(size_t(h) * (size_t(w) * 4 + 1));
  for(int y = 0; y < h; ++y) {
    raw.push_back(0);                    // filter: none
    const uint8_t* row = bgra + size_t(y) * size_t(stride);
    for(int x = 0; x < w; ++x) {
      raw.push_back(row[x * 4 + 2]);
      raw.push_back(row[x * 4 + 1]);
      raw.push_back(row[x * 4 + 0]);
      raw.push_back(row[x * 4 + 3]);
      }
    }

  // zlib: заголовок + stored-блоки + adler32.
  std::vector<uint8_t> z;
  z.push_back(0x78);
  z.push_back(0x01);
  size_t pos = 0;
  while(pos < raw.size()) {
    const size_t n = std::min<size_t>(65535, raw.size() - pos);
    z.push_back(pos + n == raw.size() ? 1 : 0);
    z.push_back(uint8_t(n & 0xFF));
    z.push_back(uint8_t(n >> 8));
    z.push_back(uint8_t((~n) & 0xFF));
    z.push_back(uint8_t(((~n) >> 8) & 0xFF));
    z.insert(z.end(), raw.begin() + long(pos), raw.begin() + long(pos + n));
    pos += n;
    }
  uint32_t a = 1, b = 0;
  for(uint8_t ch : raw) {
    a = (a + ch) % 65521;
    b = (b + a) % 65521;
    }
  put32(z, (b << 16) | a);

  std::vector<uint8_t> out = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A};
  std::vector<uint8_t> ihdr;
  put32(ihdr, uint32_t(w));
  put32(ihdr, uint32_t(h));
  ihdr.push_back(8);   // bits per channel
  ihdr.push_back(6);   // RGBA
  ihdr.push_back(0);
  ihdr.push_back(0);
  ihdr.push_back(0);
  chunk(out, "IHDR", ihdr);
  chunk(out, "IDAT", z);
  chunk(out, "IEND", {});

  std::ofstream f(path.c_str(), std::ios::binary | std::ios::trunc);
  if(!f)
    return false;
  f.write(reinterpret_cast<const char*>(out.data()), std::streamsize(out.size()));
  return bool(f);
  }

#endif

} // namespace

bool grabWindowShot(std::string_view path) {
#ifdef _WIN32
  HWND hwnd = nullptr;
  // Ищем окно игры по классу процесса: у OpenGothic окно создаёт Tempest,
  // а имя класса стабильно, в отличие от заголовка (в нём имя мира).
  EnumWindows([](HWND h, LPARAM p) -> BOOL {
    DWORD pid = 0;
    GetWindowThreadProcessId(h, &pid);
    if(pid != GetCurrentProcessId() || !IsWindowVisible(h))
      return TRUE;
    RECT r = {};
    GetClientRect(h, &r);
    if(r.right - r.left < 320 || r.bottom - r.top < 240)
      return TRUE;
    *reinterpret_cast<HWND*>(p) = h;
    return FALSE;
    }, reinterpret_cast<LPARAM>(&hwnd));

  if(hwnd == nullptr) {
    Tempest::Log::e("[bridge] shot: окно не найдено");
    return false;
    }

  RECT rc = {};
  GetClientRect(hwnd, &rc);
  const int w = rc.right - rc.left;
  const int h = rc.bottom - rc.top;
  if(w <= 0 || h <= 0) {
    Tempest::Log::e("[bridge] shot: пустой клиент, w=", w, " h=", h);
    return false;
    }

  // Кадр снимаем дважды: сначала из DC окна, а если он вышел пустым (у
  // Vulkan-поверхности так и бывает) — с рабочего стола по экранным
  // координатам окна. Второй путь читает уже скомпонованный кадр, то есть то,
  // что видит человек.
  std::vector<uint8_t> buf(size_t(w) * size_t(h) * 4);
  HDC screen = GetDC(hwnd);
  const bool fromWindow = blitToBuffer(screen, 0, 0, w, h, 0, 0, buf);
  ReleaseDC(hwnd, screen);
  if(!fromWindow || isUniform(buf)) {
    RECT wr = {};
    GetWindowRect(hwnd, &wr);
    HDC desk = GetDC(nullptr);
    const bool fromDesk = blitToBuffer(desk, wr.left, wr.top, w, h, 0, 0, buf);
    ReleaseDC(nullptr, desk);
    Tempest::Log::i("[bridge] shot: окно пустое, снимаю с рабочего стола: ",
                    int(fromDesk));
    if(!fromDesk) {
      Tempest::Log::e("[bridge] shot: GDI вернул пустой кадр");
      return false;
      }
    }

  const bool saved = writePng(std::string(path), buf.data(), w, h, w * 4);
  Tempest::Log::i("[bridge] shot: ", path, " ", w, "x", h, " saved=", int(saved));
  return saved;
#else
  (void)path;
  return false;
#endif
  }

} // namespace GothicAi
