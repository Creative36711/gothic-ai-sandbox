#pragma once

#include <set>

namespace GothicAi {
// Remember consumed presses until their matching release, even if the input
// field or dialogue closes in between. Unrelated gameplay releases pass through.
class KeyCapture {
  public:
    void press(int key) { consumed.insert(key); }
    void forget(int key) { consumed.erase(key); }
    bool release(int key, bool captured) {
      const bool matched = consumed.erase(key) != 0;
      return matched || captured;
      }
  private:
    std::set<int> consumed;
  };
}
