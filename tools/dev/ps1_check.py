"""Грубая проверка структуры .ps1 без PowerShell: скобки вне строк и комментариев."""
import pathlib, sys

# PowerShell 5.1 (а на ПК именно он) читает .ps1 без BOM как cp1251. Русский
# текст тогда превращается в мусор, но беда не в мусоре: байты UTF-8 попадают
# на 0x91–0x94, а это в cp1251 — типографские кавычки, и PowerShell считает
# их началом строки. Скрипт падает с «Missing closing '}'» на строке, которая
# к делу не относится (`if (...) {`). Проверено на tools/dev/live_check.ps1.
NEEDS_BOM = b'\xef\xbb\xbf'


def has_bom(data: bytes) -> bool:
    return data.startswith(NEEDS_BOM)


def check(path):
    raw = pathlib.Path(path).read_bytes()
    src = raw.decode('utf-8')
    bom_ok = has_bom(raw) or all(b < 0x80 for b in raw)
    depth = 0; line = 1; state = 'code'; i = 0; bad = []
    while i < len(src):
        c = src[i]
        if c == '\n': line += 1
        if state == 'code':
            if c == '#':
                j = src.find('\n', i); i = len(src) if j < 0 else j; continue
            if c == '<' and src[i:i+2] == '<#':
                end = src.find('#>', i+2); line += src[i:end].count('\n'); i = end+2; continue
            if src[i:i+2] == '@"':
                end = src.find('"@', i+2); line += src[i:end].count('\n'); i = end+2; continue
            if c == '"': state = 'dq'
            elif c == "'": state = 'sq'
            elif c == '{': depth += 1
            elif c == '}':
                depth -= 1
                if depth < 0: bad.append(('лишняя }', line)); depth = 0
        elif state == 'dq':
            if c == '`': i += 2; continue
            if c == '"': state = 'code'
        elif state == 'sq':
            if src[i:i+2] == "''": i += 2; continue
            if c == "'": state = 'code'
        i += 1
    ok = depth == 0 and state == 'code' and not bad and bom_ok
    note = ''
    if not bom_ok:
        # Не «предупреждение»: такой файл на ПК гарантированно не запустится.
        note = ' нет BOM при не-ASCII тексте — PowerShell 5.1 прочтёт как cp1251'
    print(f"{path}: вложенность={depth} состояние={state} {'' if ok else bad[:5]} → "
          f"{'ok' if ok else 'ПРОБЛЕМА'}{note}")
    return 0 if ok else 1

if __name__ == '__main__':
    raise SystemExit(max(check(p) for p in sys.argv[1:]))
