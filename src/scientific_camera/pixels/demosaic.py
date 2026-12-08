"""Explicit linear RGGB interpolation and a separate best-effort preview worker."""

from __future__ import annotations

import threading
from functools import reduce
from operator import iadd

from ..errors import CameraError, CaptureTimeoutError, ConfigurationError, UnsupportedFeatureError

_KERNEL = (1, 2, 1)


def demosaic_rggb(mosaic):
    """Bilinear RGB in original sample units; no gamma/WB/black-level/colour matrix.

    Each missing sample is the [1 2 1] x [1 2 1] weighted mean of same-colour neighbours,
    with edges mirrored (symmetric padding) and ties rounded half to even. Recorded
    samples are copied unchanged.

    The kernel and the per-colour CFA masks are separable, so the mean is computed as a
    horizontal then a vertical integer pass. Each pass runs only on the 2 x 2 subgrid of
    output sites that lack the colour, which avoids full-frame floating-point passes.
    """
    import numpy as np

    height, width = mosaic.shape
    if height < 2 or width < 2:
        raise ConfigurationError("RGGB demosaic requires at least 2x2 samples")
    if mosaic.dtype not in (np.uint8, np.uint16) and (
        mosaic.dtype.kind not in "ui" or mosaic.min() < 0 or mosaic.max() > 0xFFFF
    ):
        raise ConfigurationError("RGGB demosaic requires integer samples from 0 to 65535")

    # Sums reach 16 * 65535, exact in int32 and in float32 (below 2**24).
    padded = np.pad(mosaic.astype(np.int32, copy=False), 1, mode="symmetric")
    # Padded 0/1 masks of even and odd source indices along each axis.
    row_masks = [np.pad(np.arange(height) % 2 == p, 1, mode="symmetric") for p in (0, 1)]
    col_masks = [np.pad(np.arange(width) % 2 == p, 1, mode="symmetric") for p in (0, 1)]

    def taps(mask, site_parity, count):
        """Kernel taps for output indices of one parity: (padded offset, weights) pairs.

        Taps whose mask is zero everywhere are dropped; constant masks become scalars.
        """
        result = []
        for offset, k in enumerate(_KERNEL):
            weights = k * mask[site_parity + offset :: 2][:count].astype(np.int32)
            if weights.any():
                uniform = np.all(weights == weights[0])
                result.append((site_parity + offset, int(weights[0]) if uniform else weights))
        return result

    def tap_weight(mask, site_parity, count):
        total = np.zeros(count, dtype=np.float32)
        for _, weights in taps(mask, site_parity, count):
            total += weights
        return total

    def horizontal(source_parity, site_parity):
        """Column-masked [1 2 1] sums at columns of one parity, for every padded row."""
        count = (width - site_parity + 1) // 2
        terms = taps(col_masks[source_parity], site_parity, count)
        return reduce(iadd, (padded[:, start::2][:, :count] * weights for start, weights in terms))

    def vertical(rows, source_parity, site_parity):
        count = (height - site_parity + 1) // 2
        terms = taps(row_masks[source_parity], site_parity, count)
        return reduce(iadd, (rows[start::2][:count] * np.reshape(w, (-1, 1)) for start, w in terms))

    def weight(row_parity, col_parity, site_y, site_x):
        return np.outer(
            tap_weight(row_masks[row_parity], site_y, (height - site_y + 1) // 2),
            tap_weight(col_masks[col_parity], site_x, (width - site_x + 1) // 2),
        )

    result = np.empty((height, width, 3), dtype=np.uint16)
    rows = {(cols, x): horizontal(cols, x) for cols in (0, 1) for x in (0, 1)}
    # Colour c occupies rows/columns of these parities: one separable term, or two for green.
    layouts = (((0, 0),), ((0, 1), (1, 0)), ((1, 1),))
    for channel, layout in enumerate(layouts):
        for site_y in (0, 1):
            for site_x in (0, 1):
                site = result[site_y::2, site_x::2, channel]
                if (site_y, site_x) in layout:
                    site[...] = mosaic[site_y::2, site_x::2]
                    continue
                total = reduce(iadd, (vertical(rows[c, site_x], r, site_y) for r, c in layout))
                denominator = reduce(iadd, (weight(r, c, site_y, site_x) for r, c in layout))
                # Exact enough: a quotient that is not a tie lies at least 1/32 from a
                # half-integer, while float32 error below 65536 is under 1/256. Ties are
                # exact in float32, so rint rounds them to even like the exact quotient.
                quotient = total.astype(np.float32)
                quotient /= np.maximum(denominator, 1)
                site[...] = np.rint(quotient, out=quotient)
    return result


class PreviewWorker:
    """Own worker; last_image is best effort. Never runs conversions on acquisition thread."""

    def __init__(self, stream, max_dimension=256):
        if max_dimension < 2:
            raise ConfigurationError("preview dimension must be at least 2")
        self.stream, self.max_dimension = stream, max_dimension
        self.last_image = None
        self.error = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="scicam-preview", daemon=True)
        self._thread.start()

    def _run(self):
        from .registry import lookup
        from .standard import decode

        previous = -1
        try:
            while not self._stop.is_set() and not self.stream._stopping.is_set():
                try:
                    frame = self.stream.next_frame(after_index=previous, timeout=0.2)
                except CaptureTimeoutError:
                    continue
                with self.stream._condition:
                    self.stream._metrics.increment(
                        "preview_skips", max(0, frame.metadata.frame_id - previous - 1)
                    )
                previous = frame.metadata.frame_id
                mosaic = decode(frame)
                spec = lookup(frame.metadata.pixel_format)
                # Downsample in 2x2 CFA blocks to preserve Bayer orientation before interpolation.
                step = max(1, (max(mosaic.shape) + self.max_dimension - 1) // self.max_dimension)
                if spec.cfa:
                    import numpy as np

                    h, w = mosaic.shape
                    if h % 2 or w % 2:
                        raise UnsupportedFeatureError("preview requires even Bayer dimensions")
                    reduced = mosaic.reshape(h // 2, 2, w // 2, 2)[::step, :, ::step, :]
                    mosaic = np.ascontiguousarray(reduced).reshape(
                        reduced.shape[0] * 2, reduced.shape[2] * 2
                    )
                    self.last_image = demosaic_rggb(mosaic)
                else:
                    self.last_image = mosaic[::step, ::step].copy()
        except CameraError as exc:
            if not self._stop.is_set() and not self.stream._stopping.is_set():
                self.error = exc
        except Exception as exc:
            self.error = exc

    def stop(self):
        self._stop.set()
        self._thread.join(1)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stop()
