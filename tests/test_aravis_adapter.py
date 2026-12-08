import sys
import threading
from sys import float_info
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scientific_camera import CameraConfiguration, CameraInfo
from scientific_camera.backends.aravis import AravisDevice
from scientific_camera.errors import ConfigurationError, UnsupportedFeatureError
from scientific_camera.types import NumericRange


class IntegerNode:
    pass


class BooleanNode:
    pass


@pytest.mark.parametrize(
    "kind, increment",
    [
        ("integer", "present"),
        ("integer", "missing"),
        ("integer", "transport_error"),
        ("float", "present"),
        ("float", "missing"),
        ("float", "transport_error"),
        ("float", "sentinel"),
    ],
)
def test_aravis_feature_range_allows_missing_increment(monkeypatch, kind, increment):
    class FeatureError(Exception):
        pass

    monkeypatch.setitem(
        sys.modules, "gi.repository", SimpleNamespace(GLib=SimpleNamespace(Error=FeatureError))
    )
    device = object.__new__(AravisDevice)
    device.api = SimpleNamespace(
        GcInteger=type("IntegerFeature", (), {}),
        GcFloat=type("FloatFeature", (), {}),
        gc_error_quark=lambda: 23,
        GcError=SimpleNamespace(PROPERTY_NOT_DEFINED=0),
    )
    device.device = Mock()
    node_type = device.api.GcInteger if kind == "integer" else device.api.GcFloat
    node = node_type()
    node.get_unit = lambda: "dB"
    device.device.get_feature.return_value = node
    getattr(device.device, f"get_{kind}_feature_bounds").return_value = (0, 20)
    getter = getattr(device.device, f"get_{kind}_feature_increment")
    getter.return_value = float_info.min if increment == "sentinel" else 2
    error = FeatureError("increment lookup failed")
    error.matches = Mock(return_value=increment == "missing")
    if increment in ("missing", "transport_error"):
        getter.side_effect = error

    if increment == "transport_error":
        with pytest.raises(FeatureError, match="increment lookup failed"):
            device._range("Gain")
    else:
        step = 2 if increment == "present" else None
        assert device._range("Gain") == NumericRange(0, 20, step, "dB")

    if increment in ("missing", "transport_error"):
        error.matches.assert_called_once_with(23, 0)


@pytest.mark.parametrize("stop_fails", [False, True])
def test_aravis_releases_stream_after_stopping_acquisition(stop_fails):
    device = object.__new__(AravisDevice)
    device.camera = Mock()
    device._stream = stream = Mock()
    device.statistics = Mock()
    device._transport_lock = Mock()
    if stop_fails:
        device.camera.stop_acquisition.side_effect = RuntimeError("acquisition stop failed")
        with pytest.raises(RuntimeError, match="acquisition stop failed"):
            device.stop()
    else:
        device.stop()

    device.camera.stop_acquisition.assert_called_once_with()
    device.statistics.assert_called_once_with()
    stream.stop_thread.assert_not_called()
    assert device._stream is None
    device._transport_lock.assert_called_once_with(0)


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
