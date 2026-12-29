import pytest

from diginzia.upnp import PortMapper, UpnpError, find_service

DESC = """<root xmlns="urn:schemas-upnp-org:device-1-0"><device><serviceList>
<service><serviceType>urn:schemas-upnp-org:service:Layer3Forwarding:1</serviceType><controlURL>/l3</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType><controlURL>/wan</controlURL></service>
</serviceList></device></root>"""


class Fake(PortMapper):
    def __init__(self, owner=None, no_lease=False):
        super().__init__(50300)
        self.control, self.local_ip = ("http://r/wan", "k"), "10.0.0.2"
        self.owner, self.no_lease, self.calls = owner, no_lease, []

    def _call(self, action, args, timeout=5):
        self.calls.append((action, args.get("NewLeaseDuration")))
        if action == "GetSpecificPortMappingEntry":
            if not self.owner:
                raise UpnpError("없음", "714")
            return {"NewInternalClient": self.owner}
        if action == "AddPortMapping" and self.no_lease and args["NewLeaseDuration"]:
            raise UpnpError("영구만 가능", "725")
        return {}


def test_find_service():
    assert find_service(DESC, "http://192.168.0.1:5000/desc.xml") == (
        "http://192.168.0.1:5000/wan", "urn:schemas-upnp-org:service:WANIPConnection:1")


def test_open_and_close():
    m = Fake()
    m.open()
    m.close()
    assert [c[0] for c in m.calls] == ["GetSpecificPortMappingEntry", "AddPortMapping", "DeletePortMapping"]
    assert m.calls[1][1] == 3600 and not m.existed


def test_never_takes_port_of_other_device():
    m = Fake(owner="10.0.0.9")
    with pytest.raises(UpnpError, match="다른 기기"):
        m.open()
    m.close()
    assert [c[0] for c in m.calls] == ["GetSpecificPortMappingEntry"]


def test_router_without_lease_support():
    m = Fake(no_lease=True)
    m.open()
    assert [c[1] for c in m.calls] == [None, 3600, 0]
