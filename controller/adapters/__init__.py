from .base import DeviceAdapter
from .eos import EOSAdapter
from .srlinux import SRLinuxAdapter


_ADAPTERS: dict[str, DeviceAdapter] = {
    "eos": EOSAdapter(),
    "srlinux": SRLinuxAdapter(),
}


def get_adapter(platform: str | None) -> DeviceAdapter:
    if platform is None:
        raise ValueError("Network platform is not configured")

    try:
        return _ADAPTERS[platform]
    except KeyError as error:
        raise ValueError(f"Unsupported network platform: {platform}") from error


__all__ = ["get_adapter"]
