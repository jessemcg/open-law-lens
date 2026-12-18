"""Private spawn adapter. Parse a single Lens invocation; never evaluate shell input."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import sys
from urllib.parse import urlsplit

COMMANDS = {
    'law-question': {'extract', 'extract-case', 'extract-rule', 'extract-statute', 'case-search',
                     'lookup-citation', 'published-citing-cases'},
    'prior-briefs': {'search-briefs', 'extract-brief'},
}
FLAGS = {'--compact', '--semantic', '--refresh', '--text', '--baseline-only', '--progress',
         '--include-unpublished', '--recover-official', '--all-courts'}
VALUES = {'--find', '--court', '--match', '--sort', '--limit', '--cluster-id', '--next', '--output-dir'}


def destination(value: str, root: Path, pattern: str) -> Path:
    for prefix in ('$OPEN_LAW_LENS_AGENT_WORKSPACE/', '${OPEN_LAW_LENS_AGENT_WORKSPACE}/'):
        if value.startswith(prefix):
            value = str(root) + '/' + value[len(prefix):]
    path = Path(value)
    if (path.parent != root or str(path) != value or not re.fullmatch(pattern, path.name)
            or os.path.lexists(path) or root.resolve(strict=True) != root):
        raise ValueError
    return path


def parse(command: str, skill: str, cli: str, root: Path) -> tuple[list[str], Path | None]:
    command = command.replace('\\\n', ' ').strip()
    if (len(command.encode()) > 32768 or any(x in command for x in ('\n', '\r', '`', '$(', '\x00'))
            or not Path(cli).is_absolute()):
        raise ValueError
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ''
    words = list(lexer)
    if (len(words) < 2 or words[0] not in (cli, '$OPEN_LAW_LENS_CLI_BIN', '${OPEN_LAW_LENS_CLI_BIN}', 'open-law-lens')
            or words[1] not in COMMANDS.get(skill, ())):
        raise ValueError
    capture = None
    if skill == 'law-question' and words[-2] == '>':
        capture = destination(words.pop(), root, r'research-[\w.-]+\.json')
        words.pop()
    if any(re.fullmatch(r'[();&|<>]+', x) for x in words):
        raise ValueError
    args = [cli, words[1]]
    it = iter(words[2:])
    finds = 0
    for arg in it:
        if not arg.startswith('-') or arg in FLAGS:
            args.append(arg)
            continue
        if arg not in VALUES:
            raise ValueError
        value = next(it, '')
        if not value.strip() or value.startswith('-'):
            raise ValueError
        if arg == '--find':
            finds += 1
            if finds > 6 or len(value) > 2000:
                raise ValueError
        if arg == '--output-dir':
            prefix = 'brief' if skill == 'prior-briefs' else 'case'
            value = str(destination(value, root, prefix + r'-[\w.-]+'))
        if arg == '--limit' and not 1 <= int(value) <= 25:
            raise ValueError
        if arg == '--cluster-id' and not re.fullmatch('[0-9]+', value):
            raise ValueError
        if arg == '--next':
            url = urlsplit(value)
            if (url.scheme, url.netloc, url.path) != ('https', 'www.courtlistener.com', '/api/rest/v4/search/'):
                raise ValueError
        args.extend((arg, value))
    return args, capture


def main() -> int:
    try:
        env = os.environ
        root = Path(env['OPEN_LAW_LENS_AGENT_WORKSPACE'])
        args, capture = parse(env.pop('LENS_COMMAND'), env.pop('LENS_SOURCE'), env['OPEN_LAW_LENS_CLI_BIN'], root)
        if capture:
            fd = os.open(capture, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.dup2(fd, 1)
            os.close(fd)
            print(f'result={capture}', file=sys.stderr, flush=True)
        os.execv(args[0], args)
    except (KeyError, OSError, ValueError):
        print('Use one direct Lens command for this source, with a new private destination.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
