# Copyright © 2026 BUCHO — BUCHO 무료 공개 라이선스 (https://github.com/bucho0110/BC-autocad)
"""입력 값 검사와 LISP 소스 다루기. COM을 쓰지 않으므로 AutoCAD 없이 시험할 수 있다."""

import json
import math

# ====== 문자열 이스케이프

_BS = chr(92)  # 역슬래시 — 소스 안에서 이스케이프 실수를 막으려고 글자 번호로 둔다
# 글자 코드 순. 각 글자를 역따옴표가 붙은 꼴로 바꾸는 표를 미리 만들어 둔다
_WCM_SPECIAL = "#*,-.?@[]`~"
_WCM_ESCAPE = {ord(ch): "`" + ch for ch in _WCM_SPECIAL}


def lisp_quote(s) -> str:
    """역슬래시와 큰따옴표를 이스케이프해 LISP 문자열 리터럴 속에 쓸 수 있게 한다."""
    text = str(s)
    return text.replace(_BS, _BS + _BS).replace('"', _BS + '"')


def wcm_literal(s) -> str:
    """wcmatch·ssget 필터가 글자 그대로 비교하도록 특수 글자 앞에 역따옴표를 붙인다."""
    return str(s).translate(_WCM_ESCAPE)


# ====== LISP 토막

def lisp_tokens(code):
    """LISP 소스를 (종류, 글자) 목록으로 나눈다. 세 검사기가 모두 이 결과 하나만 본다."""
    src = str(code)
    out = []
    n = len(src)
    i = 0
    plain_start = None

    def flush(upto):
        nonlocal plain_start
        if plain_start is not None and upto > plain_start:
            out.append(("atom", src[plain_start:upto]))
        plain_start = None

    while i < n:
        ch = src[i]
        if ch == "(" or ch == ")":
            flush(i)
            out.append((ch, ch))
            i += 1
        elif ch == '"':
            flush(i)
            j = i + 1
            closed = False
            while j < n:
                c = src[j]
                if c == _BS:
                    j += 2  # 역슬래시는 바로 뒤 글자와 한 몸이라 따옴표를 닫지 못한다
                    continue
                if c == '"':
                    closed = True
                    j += 1
                    break
                j += 1
            j = min(j, n)
            out.append(("string" if closed else "string_open", src[i:j]))
            i = j
        elif ch == ";":
            flush(i)
            if i + 1 < n and src[i + 1] == "|":
                end = src.find("|;", i + 2)
                if end < 0:
                    out.append(("comment_open", src[i:]))
                    i = n
                else:
                    out.append(("comment_block", src[i:end + 2]))
                    i = end + 2
            else:
                j = i
                while j < n and src[j] not in "\r\n":
                    j += 1
                out.append(("comment", src[i:j]))
                i = j
        else:
            if plain_start is None:
                plain_start = i
            i += 1
    flush(n)
    return out


def _string_one_line(tok):
    """문자열 토막 안의 실제 줄바꿈·탭을 이스케이프로 바꿔 한 줄에 담는다."""
    buf = []
    k = 0
    n = len(tok)
    while k < n:
        c = tok[k]
        if c == _BS and k + 1 < n:
            nxt = tok[k + 1]
            if nxt in "\r\n":
                # 줄 끝 역슬래시를 그대로 두면 다음 글자가 바뀌므로, 역슬래시 글자와 줄바꿈을 각각 이스케이프한다
                step = 3 if tok[k + 1:k + 3] == "\r\n" else 2
                buf.append(_BS + _BS)
                if nxt == "\n" or step == 3:
                    buf.append(_BS + "n")
                k += step
                continue
            if nxt == "\t":
                buf.append(_BS + _BS + _BS + "t")
                k += 2
                continue
            buf.append(tok[k:k + 2])
            k += 2
            continue
        if c == "\n":
            buf.append(_BS + "n")
        elif c == "\t":
            buf.append(_BS + "t")
        elif c == "\r":
            pass
        else:
            buf.append(c)
        k += 1
    return "".join(buf)


def flatten_lisp(code) -> str:
    """LISP 소스를 줄바꿈 없는 한 줄로 만든다(read-line 한 번으로 읽히도록)."""
    parts = []
    for kind, text in lisp_tokens(code):
        if kind == "comment":
            continue
        if kind in ("comment_block", "comment_open"):
            parts.append(" ")
        elif kind in ("string", "string_open"):
            parts.append(_string_one_line(text))
        elif kind == "atom":
            parts.append(text.replace("\r", " ").replace("\n", " ").replace("\t", " "))
        else:
            parts.append(text)
    line = "".join(parts)
    # 어떤 경로로든 줄바꿈이 남으면 파일 첫 줄만 읽혀 식이 잘리므로 마지막에 한 번 더 막는다
    return line.replace("\r", " ").replace("\n", " ")


def ensure_balanced(code):
    """짝이 어긋난 괄호, 끝나지 않은 문자열이나 블록 주석을 찾으면 ValueError. 이런 식을 넘기면 명령줄이 입력 대기에서 못 빠져나온다."""
    depth = 0
    pos = 0
    for kind, text in lisp_tokens(code):
        if kind == "string_open":
            raise ValueError("문자열 따옴표가 닫히지 않았습니다(%d번째 글자부터). 따옴표 짝을 맞춘 뒤 다시 보내세요." % (pos + 1))
        if kind == "comment_open":
            raise ValueError("블록 주석 ;| 가 |; 로 닫히지 않았습니다(%d번째 글자부터). 주석 끝을 넣고 다시 보내세요." % (pos + 1))
        if kind == "(":
            depth += 1
        elif kind == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("%d번째 글자의 ')'에 맞는 '('가 앞에 없습니다. 짝을 맞춘 뒤 다시 보내세요." % (pos + 1))
        pos += len(text)
    if depth > 0:
        raise ValueError("')'가 %d개 모자랍니다. 이 상태로는 명령줄이 다음 입력만 기다리게 되니 괄호를 채운 뒤 다시 보내세요." % depth)


# ====== 코드 부분만 보기

def _code_items(code):
    """문자열·주석을 떼고 ('(' | ')' | 'str' | 'q' | 'w', 글자) 목록을 만든다. q는 작은따옴표."""
    items = []
    for kind, text in lisp_tokens(code):
        if kind in ("(", ")"):
            items.append((kind, kind))
        elif kind in ("string", "string_open"):
            items.append(("str", text))
        elif kind == "atom":
            word = []
            for ch in text:
                if ch.isspace() or ch == "'":
                    if word:
                        items.append(("w", "".join(word)))
                        word = []
                    if ch == "'":
                        items.append(("q", ch))
                else:
                    word.append(ch)
            if word:
                items.append(("w", "".join(word)))
    return items


# 멈춤 방지용 검사다(보안 경계가 아니다). run_lisp는 도면을 바꿀 수 있는 도구로 분류해 둔다.
_LOADERS = frozenset(("appload", "arxload", "autoarxload", "autoload", "load", "vl-load-all", "vl-vbaload", "vl-vbarun",
                      "vla-loadarx", "vla-loaddvb", "vla-runmacro"))
# 화면 선택 · 대화창 · get 계열 입력 · 명령 실행 순으로 묶었다
_WAITERS = frozenset(("entsel", "grread", "nentsel", "nentselp",
                      "alert", "new_dialog", "start_dialog", "acad_colordlg", "acad_truecolordlg",
                      "getangle", "getcorner", "getdist", "getfiled", "getint", "getkword", "getorient",
                      "getpoint", "getreal", "getstring",
                      "command", "command-s", "vl-cmdf", "vla-sendcommand", "vla-postcommand"))


def ensure_no_loader(code):
    """파일을 불러오는 함수가 코드 부분에 있으면 ValueError. SECURELOAD 확인 창이 AutoCAD를 멈춰 세운다."""
    for kind, text in _code_items(code):
        if kind == "w" and text.lower() in _LOADERS:
            raise ValueError("'%s'는 쓸 수 없습니다. 파일을 불러오면 AutoCAD 보안 확인 창이 떠 멈춥니다. "
                             "필요한 함수 본문을 코드에 직접 넣어 보내세요." % text)


def _ssget_args(items, at):
    """items[at]가 ssget 이름일 때 그 인자들을 (모양, 내용) 목록으로 돌려준다."""
    args = []
    k = at + 1
    n = len(items)
    while k < n:
        kind, text = items[k]
        if kind == ")":
            break
        if kind == "(":
            end = _match_close(items, k)
            head = items[k + 1][1].lower() if k + 1 < n and items[k + 1][0] == "w" else ""
            second = items[k + 2] if k + 2 < n else ("", "")
            args.append(("expr", (head, second)))
            k = end + 1
        elif kind == "q":
            if k + 1 < n and items[k + 1][0] == "(":
                end = _match_close(items, k + 1)
                args.append(("qlist", None))
                k = end + 1
            else:
                args.append(("qsym", items[k + 1][1] if k + 1 < n else ""))
                k += 2
        else:
            args.append((kind, text))
            k += 1
    return args


def _match_close(items, open_at):
    depth = 0
    for k in range(open_at, len(items)):
        if items[k][0] == "(":
            depth += 1
        elif items[k][0] == ")":
            depth -= 1
            if depth == 0:
                return k
    return len(items) - 1


def ensure_no_wait(code):
    """사람의 입력을 기다리게 만드는 호출이면 ValueError(run_lisp·send_command 전용)."""
    items = _code_items(code)
    for idx, (kind, text) in enumerate(items):
        if kind != "w":
            continue
        name = text.lower()
        if name in _WAITERS:
            raise ValueError("'%s'는 사람의 입력이나 명령 진행을 기다리게 되어 쓸 수 없습니다. "
                             "entmake·vla 함수나 전용 도구(create_* 등)로 바꿔 보내세요." % text)
        if name != "ssget" or idx == 0 or items[idx - 1][0] != "(":
            continue
        args = _ssget_args(items, idx)
        hint = " 자동 선택 모드(\"_X\" 등)나 점을 함께 주세요."
        if not args:
            raise ValueError("인자 없는 (ssget)은 사람이 개체를 고를 때까지 기다립니다." + hint)
        shape, val = args[0]
        if shape == "str":
            mode = val[1:-1] if len(val) >= 2 else val
            # ':' 뒤는 보조 모드(:L 잠긴 레이어 빼기, :S 하나만 등)다. 주 모드는 ':' 앞에서 '_'·'+'·'.'을 뗀 것
            main = mode.split(":")[0].replace("_", "").replace("+", "").replace(".", "").upper()
            # 모드 뒤 인자 가운데 필터 목록('(...)·(list (cons ...)))은 점이 아니다
            npts = sum(1 for sh, v in args[1:] if not (sh == "qlist" or (
                sh == "expr" and v[0] == "list" and v[1][0] in ("(", "q"))))
            if main == "":
                if npts < 1:
                    raise ValueError("ssget 모드 %s 는 사람의 선택을 기다립니다." % val + hint)
            elif main not in ("X", "P", "L", "I", "A", "W", "C", "F", "CP", "WP"):
                raise ValueError("ssget 모드 %s 는 사람의 선택을 기다립니다." % val + hint)
            elif main in ("W", "C") and npts < 2:
                raise ValueError("ssget 모드 %s 에는 두 점이 필요합니다. 점이 없으면 사람의 선택을 기다립니다." % val)
            elif main in ("F", "CP", "WP") and npts < 1:
                raise ValueError("ssget 모드 %s 에는 점 목록이 필요합니다. 없으면 사람의 선택을 기다립니다." % val)
        elif shape == "qlist" and len(args) == 1:
            raise ValueError("필터 목록만 준 ssget은 사람의 선택을 기다립니다." + hint)
        elif shape == "expr" and len(args) == 1:
            head, second = val
            # (list (cons 0 ...)) 꼴은 점이 아니라 필터이므로 사람 선택을 기다린다
            if head == "list" and (second[0] == "(" or second[0] == "q"):
                raise ValueError("필터 목록만 준 ssget은 사람의 선택을 기다립니다." + hint)


# ====== 값 검사

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def as_float(v, label):
    """유한한 실수만 받는다."""
    if not _is_num(v):
        raise ValueError("%s는 숫자여야 합니다(받은 값: %r). 따옴표 없는 숫자로 주세요." % (label, v))
    f = float(v)
    if not math.isfinite(f):
        raise ValueError("%s에 유한한 숫자를 주세요(받은 값: %r)." % (label, v))
    return f


def as_positive(v, label):
    f = as_float(v, label)
    if f <= 0:
        raise ValueError("%s에는 양수만 쓸 수 있습니다(받은 값: %r)." % (label, v))
    return f


def as_aci(v, label):
    """ACI 색 번호 0~256. 0은 블록 따름, 256은 레이어 따름."""
    if not _is_num(v) or (isinstance(v, float) and (not math.isfinite(v) or v != int(v))):
        raise ValueError("%s에 정수 색 번호(0~256)를 주세요(받은 값: %r)." % (label, v))
    n = int(v)
    if n < 0 or n > 256:
        raise ValueError("%s는 0~256 사이여야 합니다(받은 값: %r). 0=블록 따름, 256=레이어 따름." % (label, v))
    return n


def as_rgb(v, label):
    """'R,G,B' 글자나 [R,G,B] 목록을 0~255 정수 셋으로."""
    parts = v
    if isinstance(v, str):
        parts = [p.strip() for p in v.split(",")]
        try:
            parts = [int(p) for p in parts]
        except ValueError:
            raise ValueError("%s는 \"R,G,B\" 꼴이어야 합니다(받은 값: %r). 예: \"255,128,0\"" % (label, v))
    if not isinstance(parts, (list, tuple)) or len(parts) != 3:
        raise ValueError("%s는 세 숫자(R,G,B)여야 합니다(받은 값: %r). 예: \"255,128,0\"" % (label, v))
    out = []
    for p in parts:
        if not _is_num(p) or p != int(p) or not 0 <= int(p) <= 255:
            raise ValueError("%s의 각 값은 0~255 정수여야 합니다(받은 값: %r)." % (label, v))
        out.append(int(p))
    return tuple(out)


def as_point(v, label):
    """좌표 목록을 세 값 튜플로 바꾼다. 2차원으로 받으면 z 자리에 0을 채운다."""
    if not isinstance(v, (list, tuple)) or len(v) not in (2, 3):
        raise ValueError("%s: 숫자 2개(x, y)나 3개(x, y, z)로 된 좌표 목록이 필요합니다(받은 값: %r)." % (label, v))
    xs = [as_float(c, "%s의 좌표" % label) for c in v]
    if len(xs) == 2:
        xs.append(0.0)
    return tuple(xs)


def _maybe_json(v, label):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            raise ValueError("%s를 JSON 배열로 읽지 못했습니다. 목록으로 주거나 올바른 JSON 글자로 주세요." % label)
    return v


def as_points(v, label, at_least=1):
    """여러 점을 파이썬 목록이나 JSON 글자로 받아 점마다 as_point를 적용한다."""
    arr = _maybe_json(v, label)
    if not isinstance(arr, (list, tuple)):
        raise ValueError("%s에는 [[x, y], ...]처럼 점 목록을 주세요." % label)
    pts = [as_point(p, "%s[%d]" % (label, k)) for k, p in enumerate(arr)]
    if len(pts) < at_least:
        raise ValueError("%s에 점이 %d개 이상 있어야 합니다(받은 수: %d)." % (label, at_least, len(pts)))
    return pts


_HEXDIGITS = frozenset("0123456789ABCDEF")


def as_handles(v):
    """핸들 여러 개를 정리한다. 목록이나 JSON 배열 글자만 받고, 앞뒤 공백을 뗀 대문자 16진수로 돌려준다.
    낱개 핸들 글자 하나는 거절한다."""
    sample = '예: ["1A0", "1A1"]'
    if isinstance(v, str):
        s = v.strip()
        if not s.startswith("["):
            # 그냥 두면 글자 하나하나가 핸들로 쪼개지므로 배열만 받는다
            raise ValueError("handles는 배열이어야 합니다(받은 값: %r). 핸들 하나라도 배열로 감싸세요. %s" % (v, sample))
        v = _maybe_json(s, "handles")
    if not isinstance(v, (list, tuple)):
        raise ValueError("handles는 배열이어야 합니다. %s" % sample)
    out = []
    for h in v:
        if not isinstance(h, str) or not h.strip():
            raise ValueError("핸들은 비어 있지 않은 글자여야 합니다(받은 값: %r). %s" % (h, sample))
        u = h.strip().upper()
        if any(c not in _HEXDIGITS for c in u):
            raise ValueError("핸들은 16진수 글자입니다(받은 값: %r). %s" % (h, sample))
        out.append(u)
    return out


def as_window(v, label):
    """[x1,y1,x2,y2] → (작은x, 작은y, 큰x, 큰y). None이면 None. 폭이나 높이가 0이어도 된다."""
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        raise ValueError("%s는 [x1, y1, x2, y2] 네 숫자여야 합니다(받은 값: %r)." % (label, v))
    x1, y1, x2, y2 = (as_float(c, label) for c in v)
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


# ====== 개체 종류 이름

_TYPE_ALIASES = {
    "LINE": ("ACDBLINE",),
    "TEXT": ("ACDBTEXT", "DTEXT", "SINGLELINETEXT"),
    "MTEXT": ("ACDBMTEXT", "MULTILINETEXT"),
    "LWPOLYLINE": ("ACDBPOLYLINE", "PLINE", "LIGHTWEIGHTPOLYLINE", "LWPLINE"),
    "POLYLINE": ("ACDB2DPOLYLINE", "ACDB3DPOLYLINE", "2DPOLYLINE", "3DPOLYLINE", "3DPOLY"),
    "CIRCLE": ("ACDBCIRCLE",),
    "ARC": ("ACDBARC",),
    "ELLIPSE": ("ACDBELLIPSE",),
    "SPLINE": ("ACDBSPLINE",),
    "INSERT": ("ACDBBLOCKREFERENCE", "BLOCKREFERENCE", "BLOCKREF", "BLOCK", "ACDBMINSERTBLOCK"),
    "POINT": ("ACDBPOINT",),
    "HATCH": ("ACDBHATCH",),
    "ATTDEF": ("ACDBATTRIBUTEDEFINITION", "ATTRIBUTEDEFINITION"),
    "SOLID": ("ACDBSOLID", "2DSOLID"),
    "DIMENSION": ("ACDBDIMENSION", "ACDBALIGNEDDIMENSION", "ACDBROTATEDDIMENSION", "ACDBRADIALDIMENSION",
                  "ACDBDIAMETRICDIMENSION", "ACDB2LINEANGULARDIMENSION", "ACDB3POINTANGULARDIMENSION",
                  "ACDBORDINATEDIMENSION", "ACDBARCDIMENSION", "ACDBRADIALDIMENSIONLARGE", "DIM",
                  "ALIGNEDDIMENSION", "ROTATEDDIMENSION"),
    "LEADER": ("ACDBLEADER",),
    "MULTILEADER": ("ACDBMLEADER", "MLEADER"),
}
_TYPE_MAP = {}
for _dxf, _names in _TYPE_ALIASES.items():
    _TYPE_MAP[_dxf] = _dxf
    for _nm in _names:
        _TYPE_MAP[_nm] = _dxf


def canon_type(names) -> str:
    """쉼표로 이은 종류 이름(DXF 이름·AcDb 이름·별칭)을 DXF 이름 쉼표 목록으로."""
    if names is None:
        return ""
    out = []
    for part in str(names).split(","):
        key = part.strip().upper().replace(" ", "")
        if not key:
            continue
        dxf = _TYPE_MAP.get(key, key)
        if dxf not in out:
            out.append(dxf)
    return ",".join(out)
