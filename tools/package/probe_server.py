"""서버가 **지금 어떻게 보이는지** 점검한다 (인증서 교체와 접속 이름(SNI) 문을 단계마다 확인하려고). 서버 주소는 **출력하지 않는다.**

    python tools/package/probe_server.py 서버주소[:포트] 기대지문                      이 프로그램처럼 접속한다 (지문에서 만든 이름을 보낸다). 로그인 정보는 보내지 않는다
    python tools/package/probe_server.py mm1.토큰 기대지문                              주소를 가린 토큰(`encode_address.py` 가 만든 것)으로 줘도 된다
    python tools/package/probe_server.py 서버주소 기대지문 --no-sni --expect closed      인터넷 스캔 서비스처럼 이름 없이 접속한다: 인증서를 내미는가
    python tools/package/probe_server.py 서버주소 기대지문 --name-from 옛지문             다른 지문에서 만든 이름으로 접속한다 (옛 클라이언트가 보내는 이름)

**하는 일은 접속해서 인증서 지문을 보고, 서버의 첫 메시지(`hello`)를 읽는 것뿐이다**(비밀번호도 계정도 쓰지 않는다. 서버 로그에는 접속 한 건이 남는다).
사용자 허락 없이 실서버에 돌리지 않는다(이 도구는 사람이 돌린다).

`--expect` (기본 `works`): 결과가 기대와 다르면 종료 코드 1.
- `works`: 인증서가 오고 지문이 기대와 같고 `hello` 까지 받는다 = 새 exe 가 접속할 수 있다.
- `cert`: 인증서를 내민다 (이름 없는 스캔이 지문을 모을 수 있는 상태). 지문이 무엇이든 상관없다.
- `closed`: 인증서를 내밀지 않고 닫는다 (이름을 요구하는 문이 막은 상태). **서버가 꺼져 있거나 방화벽이 막은 것은 `closed` 가 아니다**(TCP 연결이 안 되면 `tcp_failed`).
종료 코드 2 는 사용법 오류다.

**이 도구가 확인하지 못하는 것**: 인터넷의 스캔 서비스가 실제로 무엇을 모았는지(그 서비스를 조회하지 않는다), 다른 곳에서의 접속(이 PC에서의 모습만 본다).
"""
import argparse
import hashlib
import os
import socket
import ssl
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from common import addrcode, sniname, wire  # noqa: E402
from client.net.settings import SettingsError, normalize_fingerprint, normalize_pins, parse_address  # noqa: E402

TIMEOUT = 8.0


def probe(host, port, fingerprint, name_from=None, send_name=True, timeout=TIMEOUT, tls12_only=False):
    """서버에 접속해서 본 것을 돌려준다 (예외를 올리지 않는다). 키:
    state: `tcp_failed`(TCP 연결 실패) | `closed`(연결은 됐지만 TLS 에서 인증서 없이 닫음) | `timeout`(TLS 응답 없음) | `cert`(인증서를 받음)
    name: 보낸 접속 이름(없으면 ""), presented: 서버가 내민 인증서 지문(`cert` 일 때), pin_ok, hello(`hello` 의 v, 없으면 None), detail(실패 이유, 주소는 가린다)."""
    out = {"state": "", "name": "", "presented": "", "pin_ok": False, "hello": None, "detail": ""}
    pins = tuple(p for p in str(fingerprint).split(",") if p)     # 지문 하나, 또는 `주,예비,...`: 접속한 서버의 지문이 하나라도 같으면 pin_ok
    server_name = None
    if send_name:
        try:
            server_name = sniname.sni_for(name_from or pins[0])  # 접속 이름은 주 지문(첫 번째)에서 만든다. 클라이언트와 같다
        except (ValueError, IndexError):
            server_name = None
    out["name"] = server_name or ""

    def reason(e):
        return addrcode.mask_text(str(getattr(e, "strerror", None) or e) or type(e).__name__, f"{host}:{port}")[:150]

    try:
        raw = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        out.update(state="tcp_failed", detail=reason(e))
        return out
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if tls12_only:
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2        # TLS 1.2 로만 접속해 본다: 서버가 1.3 만 받으면 인증서 없이 닫혀야 한다 (다운그레이드 점검)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        raw.settimeout(timeout)
        try:
            sock = ctx.wrap_socket(raw, server_hostname=server_name)
        except socket.timeout:
            out.update(state="timeout", detail="TLS 응답이 없다")
            return out
        except (ssl.SSLError, OSError) as e:
            out.update(state="closed", detail=reason(e))
            return out
        try:
            actual = hashlib.sha256(sock.getpeercert(binary_form=True) or b"").hexdigest()
            out.update(state="cert", presented=actual, pin_ok=actual in pins)
            if out["pin_ok"]:
                try:
                    header = _read(sock, wire.HEADER_SIZE)
                    msg = wire.decode_body(_read(sock, wire.parse_header(header)))
                    if msg.get("type") == "hello":
                        out["hello"] = {"v": msg.get("v")}
                    else:
                        out["detail"] = f"hello 대신 {msg.get('type')}" + (f" ({msg.get('code')})" if msg.get("code") else "")
                except (OSError, ValueError, wire.FrameError, EOFError) as e:
                    out["detail"] = "hello 를 받지 못했다: " + reason(e)
        finally:
            sock.close()
    finally:
        raw.close()
    return out


def _read(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("연결이 닫힘")
        buf += chunk
    return buf


def verdict(result, expect):
    """(기대와 맞는가, 한 줄 설명)."""
    s = result["state"]
    works = s == "cert" and result["pin_ok"] and result["hello"] is not None
    if expect == "works":
        if works:
            return True, "접속된다: 인증서 지문이 기대와 같고 서버가 hello 를 보냈다"
        if s == "cert" and not result["pin_ok"]:
            return False, "인증서는 오지만 지문이 기대와 다르다 (다른 인증서를 내민다: 지문이나 이름이 틀렸거나 서버 인증서가 다르다)"
        if s == "cert":
            return False, "인증서는 맞지만 hello 를 받지 못했다" + (f" ({result['detail']})" if result["detail"] else "")
        if s == "closed":
            return False, "서버가 인증서를 내밀지 않고 닫았다 (접속 이름을 요구하는 서버가 이 이름을 받아 주지 않는다)"
        return False, {"tcp_failed": "TCP 연결이 되지 않는다 (서버가 꺼졌거나 주소, 방화벽, 포트포워딩을 확인)", "timeout": "TLS 응답이 없다"}[s]
    if expect == "cert":
        return (s == "cert"), ("인증서를 내민다 (이름 없는 스캔이 이 지문을 모을 수 있다)" if s == "cert" else "인증서를 내밀지 않았다 (" + s + ")")
    if expect == "closed":
        if s in ("closed", "timeout"):
            return True, "인증서를 내밀지 않는다 (스캔 서비스가 지문을 모을 수 없다)"
        return False, ("인증서를 내민다" if s == "cert" else "TCP 연결이 되지 않는다: 닫힌 것이 아니라 서버나 길을 확인할 수 없다")
    raise ValueError(expect)


def main(argv=None, out=print):
    p = argparse.ArgumentParser(description="서버가 지금 어떻게 보이는지 점검한다. 주소는 출력하지 않는다.")
    p.add_argument("server", help="host, host:포트, 또는 가린 토큰(mm1.… / mm2.…)")
    p.add_argument("fingerprint", help="기대하는 서버 인증서 SHA-256 지문(64자, 콜론 허용). 예비 지문이 있으면 쉼표로 잇는다(첫 번째가 주 지문): 하나라도 같으면 맞다")
    p.add_argument("--no-sni", action="store_true", help="접속 이름을 보내지 않는다 (인터넷 스캔 서비스처럼)")
    p.add_argument("--tls12-only", action="store_true", help="TLS 1.2 로만 접속해 본다 (서버가 1.3 만 받으면 `--expect closed` 가 맞아야 한다)")
    p.add_argument("--name-from", help="이 지문에서 만든 이름으로 접속한다 (옛 클라이언트가 보내는 이름을 시험)")
    p.add_argument("--expect", choices=("works", "cert", "closed"), default="works")
    p.add_argument("--timeout", type=float, default=TIMEOUT)
    args = p.parse_args(argv)
    try:
        server = addrcode.decode(args.server) if addrcode.is_encoded(args.server) else args.server
        host, port = parse_address(server)
        fingerprint = normalize_pins(args.fingerprint)
        name_from = normalize_fingerprint(args.name_from) if args.name_from else None
    except (SettingsError, ValueError) as e:
        out(f"사용법 오류: {addrcode.mask_text(str(e), args.server)}")
        return 2
    if args.no_sni and name_from:
        out("사용법 오류: --no-sni 와 --name-from 은 함께 쓸 수 없다")
        return 2
    result = probe(host, port, fingerprint, name_from=name_from, send_name=not args.no_sni, timeout=args.timeout, tls12_only=args.tls12_only)
    out("접속 이름(SNI): " + ("보내지 않음" if not result["name"] else f"보냄 ({result['name'][:11]}…)"))
    out(f"TCP 연결: {'실패' if result['state'] == 'tcp_failed' else '성공'}" + (f" ({result['detail']})" if result["state"] == "tcp_failed" else ""))
    if result["state"] in ("closed", "timeout"):
        out(f"TLS: 인증서 없이 끝남 ({result['detail']})")
    if result["state"] == "cert":
        out(f"서버가 내민 인증서 지문: {result['presented'][:12]}… (기대한 지문과 {'같음' if result['pin_ok'] else '다름'})")
        if result["pin_ok"]:
            out("hello: " + (f"프로토콜 v{result['hello']['v']}" if result["hello"] else "받지 못함"))
    ok, text = verdict(result, args.expect)
    out(f"판정({args.expect}): {'맞음' if ok else '다름'} - {text}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
