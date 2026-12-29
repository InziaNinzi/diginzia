"""공유기(UPnP)에 slskd 수신 포트 하나를 연다.

포트가 막혀 있으면 직접 연결이 안 되는 사용자의 검색 결과가 통째로 빠진다.
SoulseekQt 는 스스로 여는데 slskd 에는 이 기능이 없다.
"""
from __future__ import annotations

import socket
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import requests

LEASE_SEC = 3600  # 갱신하지 않으면(비정상 종료) 공유기가 알아서 닫는다
SERVICES = ("WANIPConnection", "WANPPPConnection")


class UpnpError(RuntimeError):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(el: ET.Element, name: str) -> str:
    return next((c.text or "" for c in el if _local(c.tag) == name), "").strip()


def discover(timeout: float = 3) -> list[str]:
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
           "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n").encode()
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(msg, ("239.255.255.250", 1900))
        try:
            while True:
                data, addr = s.recvfrom(4096)
                for line in data.decode("latin-1").splitlines():
                    k, _, v = line.partition(":")
                    url = v.strip()
                    # 응답한 기기 자신의 주소만 믿는다
                    if k.lower() == "location" and urlparse(url).hostname == addr[0] and url not in found:
                        found.append(url)
        except socket.timeout:
            pass
    return found


def find_service(description: str, base: str) -> tuple[str, str] | None:
    """장치 설명 XML 에서 (제어 주소, 서비스 종류)."""
    for svc in ET.fromstring(description).iter():
        if _local(svc.tag) == "service":
            kind = _child(svc, "serviceType")
            if any(f":{n}:" in kind for n in SERVICES):
                return urljoin(base, _child(svc, "controlURL")), kind
    return None


class PortMapper:
    def __init__(self, port: int, name: str = "DigInzia slskd"):
        self.port, self.name = port, name
        self.control: tuple[str, str] | None = None
        self.local_ip = ""
        self.existed = False  # 열기 전부터 이 PC 로 열려 있었는지
        self.opened = False

    def _connect(self):
        if self.control:
            return
        for url in discover():
            try:
                self.control = find_service(requests.get(url, timeout=5).text, url)
            except (requests.RequestException, ET.ParseError):
                continue
            if self.control:
                u = urlparse(self.control[0])
                with socket.create_connection((u.hostname, u.port or 80), timeout=5) as s:
                    self.local_ip = s.getsockname()[0]
                return
        raise UpnpError("공유기에서 UPnP 를 찾지 못함")

    def _call(self, action: str, args: dict, timeout: float = 5) -> dict:
        url, kind = self.control
        body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
        xml = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
               's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
               f'<u:{action} xmlns:u="{kind}">{body}</u:{action}></s:Body></s:Envelope>')
        try:
            r = requests.post(url, data=xml.encode(), timeout=timeout,
                              headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{kind}#{action}"'})
            out = {_local(e.tag): (e.text or "").strip() for e in ET.fromstring(r.text).iter()}
        except (requests.RequestException, ET.ParseError) as e:
            raise UpnpError(f"공유기 응답 오류: {action}") from e
        if r.status_code != 200:
            code = out.get("errorCode")
            raise UpnpError(f"공유기가 거부함: {action} ({code})", code)
        return out

    def _key(self) -> dict:
        return {"NewRemoteHost": "", "NewExternalPort": self.port, "NewProtocol": "TCP"}

    def open(self):
        """포트를 열거나 임대를 갱신한다. 다른 기기가 쓰는 포트는 건드리지 않는다."""
        try:
            self._connect()
            try:
                owner = self._call("GetSpecificPortMappingEntry", self._key()).get("NewInternalClient")
            except UpnpError as e:
                if e.code is None:
                    raise
                owner = None  # 714: 매핑 없음
            if owner and owner != self.local_ip:
                raise UpnpError(f"{self.port} 포트를 다른 기기가 쓰고 있음")
            if not self.opened:
                self.existed = bool(owner)
            args = {**self._key(), "NewInternalPort": self.port, "NewInternalClient": self.local_ip, "NewEnabled": 1,
                    "NewPortMappingDescription": self.name, "NewLeaseDuration": LEASE_SEC}
            try:
                self._call("AddPortMapping", args)
            except UpnpError as e:
                if e.code != "725":  # 임대 시간을 지원하지 않는 공유기
                    raise
                self._call("AddPortMapping", {**args, "NewLeaseDuration": 0})
            self.opened = True
        except OSError as e:
            self.control = None
            raise UpnpError(f"공유기 연결 실패: {e}") from e
        except UpnpError as e:
            if e.code is None:
                self.control = None  # 다음에 다시 찾는다
            raise

    def close(self):
        if self.opened and self.control:
            self.opened = False
            try:
                self._call("DeletePortMapping", self._key(), timeout=3)
            except UpnpError:
                pass
