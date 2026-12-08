from dataclasses import replace

import numpy as np
import pytest
import tifffile

from scientific_camera import CameraConfiguration, Frame, FrameMetadata
from scientific_camera.errors import ConfigurationError, UnsupportedFeatureError
from scientific_camera.pixels.demosaic import demosaic_rggb
from scientific_camera.pixels.export import export_frame
from scientific_camera.pixels.registry import lookup
from scientific_camera.pixels.standard import decode


def frame(payload, name, width, height=1, stride=None):
    return Frame(
        FrameMetadata("fixture", 0, 0, "complete", 123, width, height, stride, len(payload), name),
        payload,
    )


@pytest.mark.parametrize(
    "name,payload,values",
    [
        # Independent, manually specified PFNC LSB fixtures, not produced by test packer.
        ("BayerRG10p", bytes.fromhex("00 fc 0f 40 55"), [0, 1023, 0, 341]),
        ("BayerRG10p", bytes.fromhex("ff 03 a0 ea ff"), [1023, 0, 682, 1023]),
        ("BayerRG12p", bytes.fromhex("00 f0 ff"), [0, 4095]),
        ("BayerRG12p", bytes.fromhex("aa 5a 55"), [2730, 1365]),
    ],
)
def test_standard_independent_fixtures(name, payload, values):
    assert decode(frame(payload, name, len(values))).tolist() == [values]


@pytest.mark.parametrize("bits,name,group", [(10, "BayerRG10p", 4), (12, "BayerRG12p", 2)])
def test_packed_rows_padding_and_roundtrip(bits, name, group):
    rng = np.random.default_rng(42)
    values = rng.integers(0, 1 << bits, (4, group * 5), dtype=np.uint16)
    rows = []
    for row in values:
        packed = sum(int(value) << (i * bits) for i, value in enumerate(row))
        rows.append(packed.to_bytes(len(row) * bits // 8, "little") + b"pad")
    result = decode(frame(b"".join(rows), name, values.shape[1], 4, len(rows[0])))
    np.testing.assert_array_equal(result, values)


def test_unpack_mono16_padding_and_reject_ambiguous_layouts(tmp_path):
    source = frame(b"\x00\x00\xff\xffxx\x34\x12\x78\x56xx", "Mono16", 2, 2, 6)
    assert decode(source).tolist() == [[0, 65535], [0x1234, 0x5678]]
    files = export_frame(source, tmp_path / "samples.tiff", format="tiff")
    assert tifffile.imread(files[0]).tolist() == decode(source).tolist()
    with pytest.raises(ConfigurationError):
        decode(frame(b"short", "Mono16", 5))
    with pytest.raises(UnsupportedFeatureError):
        decode(frame(b"123", "BayerRG10p", 2))
    for name in ("UnknownVendor", "BayerRG10g40IDS", "BayerRG12g24IDS"):
        opaque = frame(b"arbitrary original bytes", name, 2)
        assert not lookup(name).decodable
        files = export_frame(opaque, tmp_path / name)
        assert open(files[0], "rb").read() == opaque.payload
        with pytest.raises(UnsupportedFeatureError):
            decode(opaque)
    with pytest.raises(UnsupportedFeatureError, match="name/code"):
        decode(Frame(replace(source.metadata, pixel_format_code=123), source.payload))


def test_demosaic_orientation_dynamic_range_and_export(tmp_path):
    mosaic = np.empty((6, 8), dtype=np.uint16)
    mosaic[0::2, 0::2], mosaic[0::2, 1::2] = 4095, 1700
    mosaic[1::2, 0::2], mosaic[1::2, 1::2] = 1700, 321
    rgb = demosaic_rggb(mosaic)
    for channel, value in enumerate((4095, 1700, 321)):
        assert np.all(rgb[:, :, channel] == value)
    sample = frame(bytes([240, 100, 240, 100, 100, 20, 100, 20]), "BayerRG8", 4, 2)
    files = export_frame(sample, tmp_path / "rgb.tiff", format="rgb-tiff")
    rgb = tifffile.imread(files[0])
    assert rgb.dtype == np.uint16 and rgb.shape == (2, 4, 3)
    assert np.all(rgb[:, :, 0] == 240)


def _reference_demosaic_rggb(mosaic):
    """Direct 3x3 floating-point form of the bilinear RGGB interpolation, kept as the spec."""
    height, width = mosaic.shape
    result = np.empty((height, width, 3), dtype=np.uint16)
    for channel, positions in enumerate((((0, 0),), ((0, 1), (1, 0)), ((1, 1),))):
        mask = np.zeros((height, width), dtype=np.float64)
        for y, x in positions:
            mask[y::2, x::2] = 1
        samples = np.pad(mosaic.astype(np.float64) * mask, 1, mode="symmetric")
        padded_mask = np.pad(mask, 1, mode="symmetric")
        total = np.zeros((height, width), dtype=np.float64)
        weight = np.zeros_like(total)
        for y, wy in enumerate((1, 2, 1)):
            for x, wx in enumerate((1, 2, 1)):
                total += wy * wx * samples[y : y + height, x : x + width]
                weight += wy * wx * padded_mask[y : y + height, x : x + width]
        values = np.rint(total / np.maximum(weight, 1))
        result[:, :, channel] = np.where(mask, mosaic, values).astype(np.uint16)
    return result


@pytest.mark.parametrize("height", [2, 3, 4, 5, 8, 11])
@pytest.mark.parametrize("width", [2, 3, 4, 7, 10])
@pytest.mark.parametrize(("bits", "dtype"), [(1, np.uint16), (8, np.uint8), (16, np.uint16)])
def test_demosaic_matches_reference_at_edges_and_ties(height, width, bits, dtype):
    # 1-bit samples make half-way ties common; 16-bit samples exercise the full range.
    rng = np.random.default_rng(height * 100 + width + bits)
    for _ in range(5):
        mosaic = rng.integers(0, 1 << bits, (height, width), dtype=dtype)
        np.testing.assert_array_equal(demosaic_rggb(mosaic), _reference_demosaic_rggb(mosaic))


def test_demosaic_accepts_wide_integers_and_views_but_rejects_out_of_range():
    rng = np.random.default_rng(7)
    wide = rng.integers(0, 4096, (37, 53), dtype=np.int64)
    np.testing.assert_array_equal(demosaic_rggb(wide), _reference_demosaic_rggb(wide))
    view = rng.integers(0, 4096, (40, 60), dtype=np.uint16)[3:, 5:]
    np.testing.assert_array_equal(demosaic_rggb(view), _reference_demosaic_rggb(view))
    for bad in (np.full((4, 4), -1, np.int32), np.full((4, 4), 65536, np.int32)):
        with pytest.raises(ConfigurationError, match="0 to 65535"):
            demosaic_rggb(bad)
    with pytest.raises(ConfigurationError, match="0 to 65535"):
        demosaic_rggb(np.zeros((4, 4), np.float32))
    with pytest.raises(ConfigurationError, match="2x2"):
        demosaic_rggb(np.zeros((1, 4), np.uint16))


def test_preview_is_independent(manager, tmp_path):
    import time

    with manager.open("simulated") as camera:
        camera.configure(CameraConfiguration(pixel_format="BayerRG8"))
        with camera.start_stream() as stream, stream.start_recording(tmp_path / "preview.scc"):
            with stream.start_preview(max_dimension=16) as preview:
                deadline = time.monotonic() + 3
                while (
                    preview.last_image is None
                    and preview.error is None
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.005)
                assert preview.error is None
                assert preview.last_image.ndim == 3
                assert max(preview.last_image.shape[:2]) <= 16
