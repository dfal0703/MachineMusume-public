"""머신무스메 서버 - TLS 준비: 자체 서명 인증서 만들기, 지문(fingerprint), 서버 컨텍스트.

공인 인증서(Let's Encrypt 등)를 쓰지 않고 서버가 자기 인증서를 만든다. 클라이언트는 이 인증서의
SHA-256 지문을 미리 알고 있다가, 접속할 때 서버가 내민 인증서의 지문과 같은지만 확인한다(지문 고정).
주소(IP/도메인)나 만료일을 보지 않으므로 서버 주소가 바뀌어도 지문이 같으면 계속 접속된다.
자세한 규칙은 docs/PROTOCOL.md 의 "암호화(TLS)".

**접속 이름(SNI)의 문**(SniGate): 클라이언트는 인증서 지문에서 만든 이름(common/sniname.py)을 보낸다. 서버는 그 이름을 보고 어느 인증서를 줄지 정하거나, 이름이 없는(인터넷 스캔 서비스 같은) 접속을
인증서를 보내기 전에 닫을 수 있다. 인증서를 새로 바꿀 때 옛 클라이언트를 끊지 않도록 **옛 인증서와 새 인증서를 함께 들고** 이름으로 골라 준다. 단계(--sni-phase)는 SNI_RULES 표가 정한다.
기본은 `off`(지금과 같다: 이름을 세기만 하고 모두에게 옛 인증서를 준다).

**예비 인증서와 단계 `R`(회전)**: 지문이 이미 박힌 exe 를 다시 나눠 주지 않고 인증서를 갈 수 있게, exe 에는 `주,예비` 두 지문을 넣는다. 갈아야 할 때 예비 인증서(`--tls-spare-dir`)를 올리고 단계 `R` 로 재시작하면
지금 인증서의 이름(exe 의 주 지문에서 만든 이름)과 예비 인증서의 이름, 둘 다에 예비 인증서를 낸다. **예비 인증서의 개인키는 서버가 만들지 않는다**: 사용자 PC 에서 만들어(`server/deploy/make-spare-cert.py`)
지문만 exe 에 넣고, 개인키는 갈아야 할 때에야 서버에 올린다.
**최소 TLS 버전**(`--min-tls`): 기본 1.2(지금과 같다). 1.3 으로 올리면 중간에서 1.2 로 내리는 공격이 막힌다. 클라이언트와 런처 코드는 이미 1.3 만 쓰므로 모두 옮겨 간 것을 확인한 뒤에 켠다.

인증서 생성에는 openssl 명령이 필요하다. (파이썬 표준 라이브러리에는 인증서를 만드는 기능이 없다)
"""
import hashlib
import os
import secrets
import shutil
import ssl
import subprocess

from common import sniname

CERT_NAME = "server.crt"
KEY_NAME = "server.key"
FINGERPRINT_NAME = "fingerprint.txt"
CERT_DAYS = 3650


def fingerprint_of_der(der):
    """인증서(DER 바이트) -> SHA-256 지문. 소문자 16진수 64자(콜론 없음)."""
    return hashlib.sha256(der).hexdigest()


def fingerprint_of_pem_file(path):
    with open(path, "r", encoding="ascii") as f:
        return fingerprint_of_der(ssl.PEM_cert_to_DER_cert(f.read()))


def _find_openssl():
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in (r"C:\Program Files\Git\usr\bin\openssl.exe", r"C:\Program Files (x86)\Git\usr\bin\openssl.exe"):   # Git for Windows 에 들어 있다
        if os.path.isfile(candidate):
            return candidate
    return None


def generate_cert(cert_path, key_path):
    """자체 서명 인증서(ECDSA P-256, 10년)와 개인키를 만든다. **주체 이름(CN)은 무작위**다: 프로젝트, 도메인, IP 를 넣지 않는다
    (인증서를 본 사람이 무슨 서버인지 알지 못하게. docs/collab C-38 §6, C-49)."""
    openssl = _find_openssl()
    if openssl is None:
        raise RuntimeError("openssl 명령이 없어 인증서를 만들 수 없습니다. (Ubuntu: sudo apt install openssl, Windows: Git for Windows 의 openssl)")
    tmp_cert, tmp_key = cert_path + ".tmp", key_path + ".tmp"
    old_umask = os.umask(0o077)  # 개인키 파일이 만들어지는 순간부터 소유자만 읽도록
    try:
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", tmp_key, "-out", tmp_cert, "-days", str(CERT_DAYS), "-subj", "/CN=" + secrets.token_hex(8)],
            check=True, capture_output=True, timeout=60,
        )
        os.chmod(tmp_key, 0o600)
        os.replace(tmp_key, key_path)    # 키를 먼저 두고
        os.replace(tmp_cert, cert_path)  # 인증서를 마지막에 둔다: 인증서가 있으면 키도 반드시 있다
    finally:
        os.umask(old_umask)
        for leftover in (tmp_cert, tmp_key):
            try:
                os.remove(leftover)
            except FileNotFoundError:
                pass


_generate = generate_cert    # 옛 이름


def ensure_cert(tls_dir):
    """tls_dir 에 인증서와 개인키가 없으면 만들고, (인증서 경로, 키 경로, 지문)을 돌려준다.

    이미 있으면 그대로 쓴다(지문이 바뀌면 모든 클라이언트가 접속하지 못하므로 함부로 다시 만들지 않는다).
    지문은 fingerprint.txt 에도 적어 둔다.
    """
    existed = os.path.isdir(tls_dir)
    os.makedirs(tls_dir, mode=0o700, exist_ok=True)
    if not existed:
        os.chmod(tls_dir, 0o700)  # 우리가 만든 폴더만 권한을 조인다
    cert_path = os.path.join(tls_dir, CERT_NAME)
    key_path = os.path.join(tls_dir, KEY_NAME)
    has_cert, has_key = os.path.exists(cert_path), os.path.exists(key_path)
    if has_cert != has_key:
        raise RuntimeError(f"{tls_dir} 에 {CERT_NAME} 와 {KEY_NAME} 중 하나만 있습니다. 둘 다 지우고 다시 시작하세요. "
                           "(새 인증서가 만들어지면 지문이 바뀌므로 클라이언트에 새 지문을 알려야 합니다)")
    if not has_cert:
        _generate(cert_path, key_path)
    fingerprint = fingerprint_of_pem_file(cert_path)
    with open(os.path.join(tls_dir, FINGERPRINT_NAME), "w", encoding="ascii") as f:
        f.write(fingerprint + "\n")
    return cert_path, key_path, fingerprint


MIN_TLS = {"1.2": ssl.TLSVersion.TLSv1_2, "1.3": ssl.TLSVersion.TLSv1_3}
DEFAULT_MIN_TLS = "1.3"


def make_server_context(cert_path, key_path, gate=None, min_tls=DEFAULT_MIN_TLS):
    """TLS 서버 컨텍스트. gate(SniGate)가 있으면 접속 이름으로 인증서를 고르거나 접속을 닫는다. min_tls 는 최소 TLS 버전("1.3" 기본, "1.2")."""
    if min_tls not in MIN_TLS:
        raise ValueError(f"최소 TLS 버전은 {', '.join(MIN_TLS)} 중 하나여야 합니다. (받은 값: {min_tls})")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = MIN_TLS[min_tls]
    ctx.load_cert_chain(cert_path, key_path)
    if gate is not None:
        ctx.sni_callback = gate.callback
    return ctx


# ---- 접속 이름(SNI)의 문 ----

SNI_PHASES = ("off", "A", "B", "C", "R")
# 단계 -> (이름 없음, 옛 이름, 새 이름, 예비 이름, 모르는 이름) 각각에 대해 "old"(옛 인증서를 준다) | "new"(새 인증서를 준다) | "spare"(예비 인증서를 준다) | None(인증서를 보내기 전에 닫는다).
# 옛 이름 = 이 서버의 (옛) 인증서 지문에서 만든 이름, 새 이름 = --tls-next-dir 의 인증서 지문에서 만든 이름, 예비 이름 = --tls-spare-dir 의 인증서 지문에서 만든 이름.
SNI_RULES = {
    "off": ("old", "old", "old", "old", "old"),       # 지금과 같다: 문 없음 (이름은 세기만 한다)
    "A": ("old", "old", "new", None, None),           # 이중: 옛 클라이언트도 새 클라이언트도 접속된다. 이름 없는 스캔은 아직 옛 인증서를 얻는다
    "B": (None, "old", "new", None, None),            # 스캔 차단: 이름 없는 접속은 닫는다. 이름을 보내는 옛 클라이언트는 접속된다
    "C": (None, None, "new", None, None),             # 옛것 폐기: 새 이름만 받는다
    "R": (None, None, "spare", "spare", None),        # 회전: 지금 인증서의 이름(exe 의 주 지문)과 예비 지문의 이름 둘 다에 예비 인증서를 낸다
}
_KINDS = ("none", "old", "new", "spare", "unknown")  # SNI_RULES 의 순서와 같다


class SniGate:
    """TLS 컨텍스트의 sni_callback. 핸드셰이크가 시작된 접속을 이름의 종류별로 세고, 단계에 따라 인증서를 고르거나 닫는다.
    이벤트 루프 스레드에서만 불린다(asyncio 의 TLS 는 루프 스레드에서 핸드셰이크한다). 요약 로그는 take_counts() 로 읽고 0 으로 되돌린다."""

    def __init__(self, old_fingerprint, phase="off", next_fingerprint=None, next_context=None, spare_fingerprint=None, spare_context=None):
        if phase not in SNI_PHASES:
            raise ValueError(f"접속 이름 단계는 {', '.join(SNI_PHASES)} 중 하나여야 합니다. (받은 값: {phase})")
        if phase != "off" and next_context is None:
            raise ValueError(f"접속 이름 단계 {phase} 는 새 인증서(--tls-next-dir)가 있어야 합니다.")
        if phase == "R" and spare_context is None:
            raise ValueError("접속 이름 단계 R 은 예비 인증서(--tls-spare-dir)가 있어야 합니다.")
        self.phase = phase
        self._names = {"old": sniname.sni_for(old_fingerprint), "new": sniname.sni_for(next_fingerprint) if next_fingerprint else None,
                       "spare": sniname.sni_for(spare_fingerprint) if spare_fingerprint else None}
        self._contexts = {"new": next_context, "spare": spare_context}
        self.has_spare = spare_context is not None
        self._rules = dict(zip(_KINDS, SNI_RULES[phase]))
        self.counts = dict.fromkeys(_KINDS, 0)

    def kind_of(self, server_name):
        """접속 이름의 종류: none(이름 없음), old, new, spare, unknown. 호스트 이름은 대소문자를 가리지 않는다."""
        if not server_name:
            return "none"
        name = server_name.lower()
        if name == self._names["old"]:
            return "old"
        if self._names["new"] is not None and name == self._names["new"]:
            return "new"
        if self._names["spare"] is not None and name == self._names["spare"]:
            return "spare"
        return "unknown"

    def callback(self, sslobj, server_name, ctx):
        kind = self.kind_of(server_name)
        self.counts[kind] += 1
        rule = self._rules[kind]
        if rule is None:
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME  # 핸드셰이크를 멈춘다: 인증서는 나가지 않는다
        if rule in ("new", "spare"):
            sslobj.context = self._contexts[rule]            # 이 접속에는 새(또는 예비) 인증서를 낸다
        return None

    def filter_unraisable(self, previous):
        """`sys.unraisablehook` 용. 접속 이름에 ASCII 가 아닌 바이트가 있으면 파이썬이 이름을 읽다가 **우리 콜백을 부르기 전에** 실패해서(그 접속은 단계와 상관없이 닫힌다)
        예외 글이 접속마다 새어 나온다. 이 한 가지만 '모르는 이름' 으로 세고 삼킨다. 다른 예외는 previous 에 넘긴다."""
        def hook(unraisable):
            if unraisable.exc_type is UnicodeDecodeError and "servername" in (unraisable.err_msg or ""):
                self.counts["unknown"] += 1
            else:
                previous(unraisable)
        return hook

    def take_counts(self):
        """지금까지 센 것(이름 없음, 옛 이름, 새 이름, 예비 이름, 모르는 이름)을 돌려주고 0 으로 되돌린다."""
        counts, self.counts = self.counts, dict.fromkeys(_KINDS, 0)
        return counts


def _load_existing(directory, what):
    """이미 있는 인증서와 키를 읽는다(없으면 만들지 않는다). (인증서 경로, 키 경로, 지문). 없으면 ValueError."""
    cert, key = os.path.join(directory, CERT_NAME), os.path.join(directory, KEY_NAME)
    if not (os.path.isfile(cert) and os.path.isfile(key)):
        raise ValueError(f"{what}({directory})에 {CERT_NAME} 와 {KEY_NAME} 가 없습니다. 이 서버는 만들지 않습니다: 사용자 PC 에서 만든 것을 올려야 합니다(server/deploy/README.md \"예비 인증서\").")
    return cert, key, fingerprint_of_pem_file(cert)


def build_server_tls(tls_dir, next_dir=None, phase="off", spare_dir=None, min_tls=DEFAULT_MIN_TLS):
    """서버가 쓸 TLS 를 준비한다. 돌려주는 값: (컨텍스트, 문(SniGate), 옛 지문, 새 지문 또는 None, 새 인증서를 이번에 만들었는가). 예비 인증서가 있으면 문의 `has_spare` 가 참이다.
    next_dir 이 있으면 거기의 인증서를 쓰고 없으면 만든다(옛것은 건드리지 않는다). spare_dir 의 예비 인증서는 **만들지 않고** 있는 것만 읽는다.
    min_tls 는 모든 컨텍스트의 최소 TLS 버전. 잘못된 조합은 ValueError."""
    if phase not in SNI_PHASES:
        raise ValueError(f"접속 이름 단계는 {', '.join(SNI_PHASES)} 중 하나여야 합니다. (받은 값: {phase})")
    if phase != "off" and not next_dir:
        raise ValueError(f"--sni-phase {phase} 는 새 인증서 폴더(--tls-next-dir)가 있어야 합니다.")
    if phase == "R" and not spare_dir:
        raise ValueError("--sni-phase R 은 예비 인증서 폴더(--tls-spare-dir)가 있어야 합니다.")
    if spare_dir and not next_dir:
        raise ValueError("--tls-spare-dir 은 --tls-next-dir 과 함께 써야 합니다(예비 인증서로 갈아 끼우는 것은 새 인증서의 이름을 이어받는 일이다).")
    if next_dir and os.path.realpath(next_dir) == os.path.realpath(tls_dir):
        raise ValueError("--tls-next-dir 은 지금 쓰는 인증서 폴더와 달라야 합니다.")
    if spare_dir and os.path.realpath(spare_dir) in (os.path.realpath(tls_dir), os.path.realpath(next_dir)):
        raise ValueError("--tls-spare-dir 은 지금 인증서 폴더, 새 인증서 폴더와 달라야 합니다.")
    cert, key, fingerprint = ensure_cert(tls_dir)
    next_fp = next_ctx = spare_fp = spare_ctx = None
    created = False
    if next_dir:
        created = not os.path.exists(os.path.join(next_dir, CERT_NAME))
        next_cert, next_key, next_fp = ensure_cert(next_dir)
        if next_fp == fingerprint:
            raise ValueError("--tls-next-dir 의 인증서가 지금 인증서와 같습니다. 새 인증서여야 합니다.")
        next_ctx = make_server_context(next_cert, next_key, min_tls=min_tls)
    if spare_dir:
        spare_cert, spare_key, spare_fp = _load_existing(spare_dir, "예비 인증서")
        if spare_fp in (fingerprint, next_fp):
            raise ValueError("--tls-spare-dir 의 인증서가 지금 인증서나 새 인증서와 같습니다. 예비 인증서여야 합니다.")
        spare_ctx = make_server_context(spare_cert, spare_key, min_tls=min_tls)
    gate = SniGate(fingerprint, phase, next_fp, next_ctx, spare_fp, spare_ctx)
    return make_server_context(cert, key, gate, min_tls=min_tls), gate, fingerprint, next_fp, created
