import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.read_game_log import decode_line, main


class ReadGameLogTests(unittest.TestCase):
    def test_mixed_lines(self):
        self.assertEqual(decode_line('Стражник\n'.encode('cp1251')), 'Стражник\n')
        self.assertEqual(decode_line('[bridge] подсказка\n'.encode('utf-8')), '[bridge] подсказка\n')
        self.assertEqual(decode_line(b'plain ascii\n'), 'plain ascii\n')

    def test_undefined_cp1251_does_not_crash(self):
        self.assertIn('\ufffd', decode_line(b'\x98\n'))

    def test_tail_and_redirected_utf8_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'log.txt'
            path.write_bytes(b'old\n' + 'Стражник\n'.encode('cp1251') + 'подсказка\n'.encode('utf-8'))
            raw = io.BytesIO()
            output = io.TextIOWrapper(raw, encoding='cp1251', write_through=True)
            with patch('sys.stdout', output):
                self.assertEqual(main([str(path), '-n', '2']), 0)
            self.assertEqual(raw.getvalue().decode('utf-8'), 'Стражник\nподсказка\n')
            output.close()

    def test_negative_count_rejected(self):
        with patch('sys.stderr', new_callable=io.StringIO), self.assertRaises(SystemExit):
            main(['unused', '-n', '-1'])


if __name__ == '__main__':
    unittest.main()
