import time

from . import DataClasses
from . import Network


class DeviceList:
    device_list: [DataClasses.StageLinQDiscoveryData]

    def __init__(self):
        self.device_list = []

    def register_device(self, device: Network.StageLinQService) -> bool:
        if type(device) is not Network.StageLinQService:
            return False
        if any(d is device or self._same_device(d, device) for d in self.device_list):
            return False  # already registered
        self.device_list.append(device)
        return True

    @staticmethod
    def _same_device(a, b) -> bool:
        """Device identity is (name, IP). The ReqServicePort is NOT part of the
        identity: real Denon hardware announces the same device repeatedly with
        a different service port each time (one per service)."""
        return a.device_name == b.device_name and getattr(a, "Ip", None) == getattr(b, "Ip", None)

    def find_registered_device(
        self, discovery_frame: DataClasses.StageLinQDiscoveryData, ip: str | None = None
    ) -> bool:
        # Check if main link has been established for Offline analyzers
        if discovery_frame.SwName == "OfflineAnalyzer":
            if not self.find_main_interface(discovery_frame):
                return True

        # Check if device is registered (by name + sender IP)
        for device in self.device_list:
            if discovery_frame.DeviceName == device.device_name:
                if ip is None or getattr(device, "Ip", None) == ip:
                    return True
        return False

    def deregister_device(self, device: Network.StageLinQService) -> bool:
        """Remove a device (by identity, or matching name+IP) so it can be re-discovered."""
        for registered in list(self.device_list):
            if registered is device or self._same_device(registered, device):
                self.device_list.remove(registered)
                return True
        return False

    def find_main_interface(
        self, discovery_frame: DataClasses.StageLinQDiscoveryData
    ) -> bool:
        for device in self.device_list:
            if device.device_name == discovery_frame.DeviceName:
                if device.sw_name != "OfflineAnalyzer":
                    return True

        return False

    def touch_device(
        self, discovery_frame: DataClasses.StageLinQDiscoveryData, ip: str | None = None
    ) -> bool:
        """Refresh the last-seen timestamp of an already-registered device.

        StageLinQ devices re-announce themselves periodically over UDP; each
        announcement is proof the device is still on the network.
        """
        for device in self.device_list:
            if discovery_frame.DeviceName == device.device_name and (
                ip is None or getattr(device, "Ip", None) == ip
            ):
                device.last_seen = time.time()
                return True
        return False

    def stale_devices(self, timeout: float, now: float | None = None) -> list:
        """Registered devices whose last discovery announcement is older than
        ``timeout`` seconds (i.e. presumably gone from the network)."""
        now = time.time() if now is None else now
        return [
            device
            for device in self.device_list
            if now - getattr(device, "last_seen", now) > timeout
        ]
