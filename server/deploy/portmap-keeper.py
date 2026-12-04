#!/usr/bin/env python3
"""공유기의 TCP 포트 매핑(UPnP)이 이 서버 PC 의 **현재 내부 주소**를 가리키는지 보고, 어긋났거나 없으면 다시 등록한다.

**왜**: 서버 PC 의 내부 주소는 공유기가 DHCP 로 준다. 서버 PC 를 다시 켜거나 공유기를 껐다 켜면 주소가 바뀔 수 있고, 매핑이 옛 주소를 가리키면
밖에서 오는 접속이 모두 시간초과가 된다(2026-11-18 실제로 약 1시간 50분: docs/collab S-38). 이 점검이 몇 분 안에 스스로 고친다.
**근본 대책은 공유기에서 이 PC 의 주소를 고정하는 것(DHCP 예약)이다.** 이 점검은 그 전의, 또는 그것이 풀렸을 때의 안전망이다.

systemd 서비스(`machinemusume-portmap`)를 타이머(`machinemusume-portmap.timer`, 2분마다)가 부른다. 한 번 보고 끝난다. 표준 라이브러리만 쓴다.

    python3 portmap-keeper.py                       # 공유기를 찾아서(UPnP) 매핑을 확인하고, 어긋났으면 고친다
    python3 portmap-keeper.py --check               # 확인만 한다(고치지 않는다). 어긋났으면 종료 코드 3
    python3 portmap-keeper.py --control-url URL --local-ip 192.168.0.5 --port 7979     # 시험과 손으로 지정할 때

- 공유기 찾기: 기본 게이트웨이로 UPnP 탐색(SSDP)을 보내 설명 문서에서 `WANIPConnection`/`WANPPPConnection` 의 제어 주소를 얻는다. `--control-url` 이나
  환경변수 `PORTMAP_CONTROL_URL` 로 직접 줄 수 있다. 공유기가 UPnP 를 꺼 두었으면 실패한다(종료 코드 1).
- 내 주소: 기본 게이트웨이로 가는 길의 출발지 주소(`--local-ip` 로 바꿀 수 있다). 포트는 7979(`--port`), 설명 `machinemusume`, 기간 무제한(0).
- 매핑이 **없거나, 내부 주소가 다르거나, 꺼져 있거나, 내부 포트가 다르면** 지우고 다시 등록한다. 맞으면 아무것도 하지 않는다(저널은 조용하다).
- **외부(공인) IP 는 묻지도 출력하지도 않는다.** 내부 주소(사설망)와 결과만 한 줄씩 남긴다.
- 종료 코드: 0 맞았거나 고쳤다, 1 공유기를 못 찾았거나 요청이 실패했다, 2 인자 오류, 3 `--check` 인데 어긋나 있다.
"""
import argparse
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

DEFAULT_PORT = 7979
DESCRIPTION = "machinemusume"
SERVICE_HINTS = ("WANIPConnection", "WANPPPConnection")
HTTP_TIMEOUT = 8.0
SSDP_ADDR = ("239.255.255.250", 1900)
SSDP_TARGET = "urn:schemas-upnp-org:device:InternetGatewayDevice:1"


class KeeperError(Exception):
    pass


def log(text):
    print(f"[PORTMAP] {text}", flush=True)


def default_gateway(route_text=None):
    """리눅스의 기본 게이트웨이 주소(`/proc/net/route` 의 기본 경로). 없으면 None."""
    if route_text is None:
        try:
            with open("/proc/net/route", "r", encoding="ascii") as f:
                route_text = f.read()
        except OSError:
            return None
    for line in route_text.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 4 and cols[1] == "00000000" and int(cols[3], 16) & 2:       # 목적지 0.0.0.0, 플래그 RTF_GATEWAY
            raw = bytes.fromhex(cols[2])[::-1]
            return ".".join(str(b) for b in raw)
    return None


def local_address_towards(gateway):
    """게이트웨이로 가는 길의 이 PC 의 출발지 주소(패킷은 보내지 않는다)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((gateway, 9))
        return s.getsockname()[0]
    finally:
        s.close()


def ssdp_location(gateway, timeout=3.0):
    """게이트웨이가 알려 주는 UPnP 설명 문서 주소(LOCATION). 없으면 None. 멀티캐스트로 찾고, 안 되면 게이트웨이에 직접 묻는다."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
           f"ST: {SSDP_TARGET}\r\n\r\n").encode("ascii")
    for dest in (SSDP_ADDR, (gateway, 1900)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(timeout)
            s.sendto(msg, dest)
            while True:
                try:
                    data, sender = s.recvfrom(4096)
                except socket.timeout:
                    break
                if sender[0] != gateway:
                    continue
                m = re.search(rb"(?im)^location:\s*(\S+)", data)
                if m:
                    return m.group(1).decode("ascii", "replace")
        except OSError:
            pass
        finally:
            s.close()
    return None


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_description(xml_text, location):
    """UPnP 설명 문서에서 WAN 연결 서비스의 (제어 주소, 서비스 종류). 없으면 KeeperError. 상대 주소는 문서 주소(또는 URLBase)를 기준으로 푼다."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise KeeperError(f"공유기의 설명 문서를 읽을 수 없습니다: {e}") from None
    base = location
    for el in root.iter():
        if _local(el.tag) == "URLBase" and (el.text or "").strip():
            base = el.text.strip()
    found = []
    for svc in root.iter():
        if _local(svc.tag) != "service":
            continue
        fields = {_local(c.tag): (c.text or "").strip() for c in svc}
        stype = fields.get("serviceType", "")
        if any(h in stype for h in SERVICE_HINTS) and fields.get("controlURL"):
            found.append((stype, urllib.parse.urljoin(base, fields["controlURL"])))
    if not found:
        raise KeeperError("공유기에 포트 매핑 서비스(WANIPConnection)가 없습니다")
    found.sort(key=lambda x: SERVICE_HINTS.index(next(h for h in SERVICE_HINTS if h in x[0])))     # WANIPConnection 을 먼저
    stype, url = found[0]
    return url, stype


def soap(control_url, service_type, action, args=None):
    """SOAP 요청 하나. 성공하면 응답 글, 서버가 거절하면 (오류 코드)를 담은 KeeperError. 네트워크 오류도 KeeperError."""
    body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u="{service_type}">' + "".join(f"<{k}>{v}</{k}>" for k, v in (args or {}).items()) + f"</u:{action}></s:Body></s:Envelope>")
    req = urllib.request.Request(control_url, data=body.encode("utf-8"), method="POST",
                                 headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{service_type}#{action}"'})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        m = re.search(r"<errorCode>\s*(\d+)\s*</errorCode>", text)
        err = KeeperError(f"공유기가 {action} 을 거절했습니다 (HTTP {e.code}{', 오류 ' + m.group(1) if m else ''})")
        err.upnp_code = int(m.group(1)) if m else None
        raise err from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise KeeperError(f"공유기에 요청하지 못했습니다 ({action}): {getattr(e, 'reason', e)}") from None


def _field(xml_text, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", xml_text, re.S)
    return m.group(1).strip() if m else None


def current_mapping(control_url, service_type, port):
    """TCP `port` 의 현재 매핑: {"client", "internal_port", "enabled"} 또는 없으면 None."""
    try:
        r = soap(control_url, service_type, "GetSpecificPortMappingEntry",
                 {"NewRemoteHost": "", "NewExternalPort": port, "NewProtocol": "TCP"})
    except KeeperError as e:
        if getattr(e, "upnp_code", None) == 714:            # NoSuchEntryInArray: 매핑이 없다
            return None
        raise
    return {"client": _field(r, "NewInternalClient"), "internal_port": _field(r, "NewInternalPort"), "enabled": _field(r, "NewEnabled")}


def ensure_mapping(control_url, service_type, port, local_ip, check_only=False):
    """매핑이 (이 PC 의 주소, 같은 포트, 켜짐)인지 보고 아니면 고친다. 돌려주는 값: ("ok"|"added"|"moved"|"mismatch", 설명)."""
    mapping = current_mapping(control_url, service_type, port)
    if mapping is None:
        reason, status = "매핑이 없다", "added"
    elif mapping["client"] != local_ip:
        reason, status = f"매핑이 다른 내부 주소({mapping['client']})를 가리킨다", "moved"
    elif mapping["internal_port"] != str(port):
        reason, status = f"내부 포트가 다르다({mapping['internal_port']})", "moved"
    elif mapping["enabled"] not in ("1", "true", "True", None):
        reason, status = "매핑이 꺼져 있다", "moved"
    else:
        return "ok", "맞다"
    if check_only:
        return "mismatch", reason
    if mapping is not None:
        try:
            soap(control_url, service_type, "DeletePortMapping", {"NewRemoteHost": "", "NewExternalPort": port, "NewProtocol": "TCP"})
        except KeeperError as e:
            if getattr(e, "upnp_code", None) != 714:
                raise
    soap(control_url, service_type, "AddPortMapping", {
        "NewRemoteHost": "", "NewExternalPort": port, "NewProtocol": "TCP", "NewInternalPort": port, "NewInternalClient": local_ip,
        "NewEnabled": 1, "NewPortMappingDescription": DESCRIPTION, "NewLeaseDuration": 0})
    after = current_mapping(control_url, service_type, port)
    if not after or after["client"] != local_ip:
        raise KeeperError("다시 등록했지만 공유기에서 확인되지 않습니다")
    return status, reason


def find_router(gateway):
    location = ssdp_location(gateway)
    if not location:
        raise KeeperError("공유기가 UPnP 탐색에 답하지 않습니다 (UPnP 가 꺼져 있을 수 있다)")
    host = urllib.parse.urlparse(location).hostname
    if host != gateway:                                     # 게이트웨이가 알려 준 주소만 믿는다(다른 기기가 가로채지 못하게)
        raise KeeperError("UPnP 설명 문서 주소가 게이트웨이의 것이 아닙니다")
    try:
        with urllib.request.urlopen(location, timeout=HTTP_TIMEOUT) as resp:
            xml_text = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise KeeperError(f"공유기의 설명 문서를 받지 못했습니다: {getattr(e, 'reason', e)}") from None
    return parse_description(xml_text, location)


def main(argv=None):
    p = argparse.ArgumentParser(description="공유기의 TCP 포트 매핑이 이 PC 의 현재 내부 주소를 가리키게 유지한다")
    p.add_argument("--check", action="store_true", help="확인만 한다(고치지 않는다)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--control-url", default=os.environ.get("PORTMAP_CONTROL_URL"), help="공유기의 UPnP 제어 주소(찾지 않고 직접 줄 때)")
    p.add_argument("--service-type", default="urn:schemas-upnp-org:service:WANIPConnection:1", help="--control-url 과 함께 쓰는 서비스 종류")
    p.add_argument("--local-ip", help="이 PC 의 내부 주소(기본: 게이트웨이로 가는 길의 출발지 주소)")
    args = p.parse_args(argv)
    if not (1 <= args.port <= 65535):
        print("[PORTMAP] 포트가 올바르지 않습니다", file=sys.stderr)
        return 2
    try:
        if args.control_url:
            control, stype = args.control_url, args.service_type
            local_ip = args.local_ip
            if not local_ip:
                host = urllib.parse.urlparse(control).hostname
                local_ip = local_address_towards(host)
        else:
            gateway = default_gateway()
            if not gateway:
                raise KeeperError("기본 게이트웨이를 찾지 못했습니다")
            control, stype = find_router(gateway)
            local_ip = args.local_ip or local_address_towards(gateway)
        status, reason = ensure_mapping(control, stype, args.port, local_ip, check_only=args.check)
    except KeeperError as e:
        log(f"실패: {e}")
        return 1
    except OSError as e:
        log(f"실패: {e}")
        return 1
    if status == "ok":
        return 0
    if status == "mismatch":
        log(f"TCP {args.port} 매핑이 어긋나 있다: {reason}")
        return 3
    log(f"TCP {args.port} 매핑을 다시 등록했다 ({reason}) -> 내부 주소 {local_ip}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
