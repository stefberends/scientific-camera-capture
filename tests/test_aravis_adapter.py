import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scientific_camera import CameraConfiguration, CameraInfo
from scientific_camera.backends.aravis import AravisDevice
from scientific_camera.errors import ConfigurationError, UnsupportedFeatureError


class IntegerNode:
    pass


class BooleanNode:
    pass


def test_configure_optional_native_sampling_and_orientation():
    values = {"BinningHorizontal": 2, "DecimationVertical": 2, "ReverseX": True}
    native = Mock()
    native.is_feature_available.side_effect = lambda name: name in values
    native.get_feature_access_mode.return_value = "ReadWrite"
    native.get_feature.side_effect = lambda name: (
        BooleanNode() if type(values[name]) is bool else IntegerNode()
    )
    native.get_integer_feature_value.side_effect = values.__getitem__
    native.get_boolean_feature_value.side_effect = values.__getitem__
    native.set_integer_feature_value.side_effect = values.__setitem__
    native.set_boolean_feature_value.side_effect = values.__setitem__
    device = object.__new__(AravisDevice)
    device.api = SimpleNamespace(
        GcInteger=IntegerNode,
        GcBoolean=BooleanNode,
        GcEnumeration=type("EnumerationNode", (), {}),
        GcString=type("StringNode", (), {}),
        GcFloat=type("FloatNode", (), {}),
        GcAccessMode=SimpleNamespace(RW="ReadWrite", RO="ReadOnly", WO="WriteOnly"),
    )
    device.device, device._stream, device._closed = native, None, False
    device.configuration = device._readback()
    assert device.configuration == CameraConfiguration(
        binning_horizontal=2, decimation_vertical=2, reverse_x=True
    )
    assert "BinningHorizontal" in device.capabilities().writable_features
    assert "ReverseY" not in device.capabilities().writable_features
    actual = device.configure(
        CameraConfiguration(binning_horizontal=1, decimation_vertical=1, reverse_x=False)
    )
    assert actual == CameraConfiguration(
        binning_horizontal=1, decimation_vertical=1, reverse_x=False
    )
    with pytest.raises(UnsupportedFeatureError, match="ReverseY"):
        device.configure(CameraConfiguration(reverse_y=False))
    with pytest.raises(ConfigurationError, match="positive integer"):
        device.configure(CameraConfiguration(binning_horizontal=0))
    with pytest.raises(ConfigurationError, match="boolean"):
        device.configure(CameraConfiguration(reverse_x=0))
    device._stream = object()
    with pytest.raises(ConfigurationError, match="open idle"):
        device.configure(CameraConfiguration(reverse_x=True))


@pytest.mark.parametrize(
    "width,height,code,complete",
    [
        (4, 2, 0x40000011, True),
        (2, 2, 0x40000011, False),
        (4, 1, 0x40000011, False),
        (4, 2, 0x010C0059, False),
    ],
)
def test_aravis_checks_received_buffer_geometry_and_format(width, height, code, complete):
    device = object.__new__(AravisDevice)
    device._index = 0
    device._disconnected = threading.Event()
    device._pixel_format_code = 0x40000011
    device.info = CameraInfo("aravis:fixture", "aravis")
    device.configuration = CameraConfiguration(width=4, height=2, pixel_format="BayerRG12g24IDS")
    device.api = SimpleNamespace(BufferStatus=SimpleNamespace(SUCCESS=0))
    device._stream = Mock()
    buffer = device._stream.timeout_pop_buffer.return_value
    payload = bytearray.fromhex("00 12 31 ab ff fc" * 2)
    buffer.get_data.return_value = payload
    buffer.get_status.return_value = 0
    buffer.get_image_width.return_value = width
    buffer.get_image_height.return_value = height
    buffer.get_image_pixel_format.return_value = code
    buffer.get_image_padding.return_value = (0, 0)
    buffer.has_chunks.return_value = False

    frame = device.receive(1)
    assert frame is not None
    assert (frame.metadata.width, frame.metadata.height) == (width, height)
    assert frame.metadata.pixel_format_code == code
    assert (frame.metadata.status == "complete") == complete
    assert (frame.metadata.pixel_format == "BayerRG12g24IDS") == (code == 0x40000011)
    assert frame.payload == bytes(payload)
    payload.clear()
    assert len(frame.payload) == 12
    device._stream.push_buffer.assert_called_once_with(buffer)
