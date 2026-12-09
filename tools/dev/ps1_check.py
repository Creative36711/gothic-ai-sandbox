"""Грубая проверка структуры .ps1 без PowerShell: скобки вне строк и комментариев."""
import pathlib, sys

def check(path):
    src = pathlib.Path(path).read_text(encoding='utf-8')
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
    ok = depth == 0 and state == 'code' and not bad
    print(f"{path}: вложенность={depth} состояние={state} {'' if ok else bad[:5]} → {'ok' if ok else 'ПРОБЛЕМА'}")
    return 0 if ok else 1

if __name__ == '__main__':
    raise SystemExit(max(check(p) for p in sys.argv[1:]))
