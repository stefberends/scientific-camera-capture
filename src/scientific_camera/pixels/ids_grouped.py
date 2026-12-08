"""Unpack the IDS BayerRG12g24IDS two-sample groups into right-aligned uint16."""


def decode_bayer_rg12g24(rows):
    import numpy as np

    height, row_bytes = rows.shape
    groups = rows.reshape(height, row_bytes // 3, 3)
    low = groups[:, :, 2]
    samples = np.empty((height, row_bytes // 3 * 2), dtype=np.uint16)
    samples[:, 0::2] = (groups[:, :, 0].astype(np.uint16) << 4) | (low & 0x0F)
    samples[:, 1::2] = (groups[:, :, 1].astype(np.uint16) << 4) | (low >> 4)
    return samples
