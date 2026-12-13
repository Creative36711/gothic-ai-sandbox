"""Behavioral regression test for key-down/up pairing, independent of Tempest."""
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]

class KeyCaptureTest(unittest.TestCase):
    def test_capture_transitions(self):
        compiler = shutil.which('g++') or shutil.which('clang++')
        if not compiler:
            self.skipTest('C++ compiler not available')
        source = r'''
#include "key_capture.h"
#include <cassert>
int main() {
  GothicAi::KeyCapture keys;
  assert(!keys.release(27, false)); // ordinary Esc still opens the menu
  keys.press(27);
  assert(keys.release(27, false));   // dialogue closed between down and up
  assert(!keys.release(27, false));  // no stale capture
  keys.press('I'); keys.press('L');
  assert(keys.release('I', false));
  assert(!keys.release('J', false)); // unrelated key
  assert(keys.release('L', false));
  assert(keys.release('I', true));   // focused field consumed the down
  assert(!keys.release('I', false));
  keys.press('J'); keys.forget('J'); // a fresh gameplay press clears stale state
  assert(!keys.release('J', false));
}
'''
        with tempfile.TemporaryDirectory() as temp:
            src = pathlib.Path(temp) / 'test.cpp'
            exe = pathlib.Path(temp) / 'test'
            src.write_text(source)
            subprocess.run([compiler, '-std=c++17', '-I', str(ROOT / 'engine/integration'), str(src), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

class FocusRoutingTest(unittest.TestCase):
    def test_focused_field_records_its_own_presses(self):
        text = (ROOT / 'engine/integration/player_input.cpp').read_text()
        self.assertGreaterEqual(text.count('onInputKeyDown(static_cast<int>(e.key))'), 2)
