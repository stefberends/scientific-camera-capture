# Changelog

## 0.1.0 — unreleased

Initial standalone 0.1 software MVP: deterministic Mono/Bayer simulator, bounded acquisition,
loss-aware SCC v1 recording and repair, concurrent snapshots/events, single-trigger capture,
lazy Aravis 0.8 adapter and diagnostics, explicit PFNC conversion/TIFF export and best-effort
preview. Includes CLI, typed library API, examples, failure/crash tests, CI and saved simulator
performance evidence. Physical camera/GI verification, 30-minute acquisition, both Mac native
architectures and a second camera remain open.

Added lossless 12-bit `BayerRG12g24IDS` decoding with synthetic fixtures compared against
IDS peak IPL, optional GenICam sampling/orientation configuration, and validation of Aravis
buffer geometry and format against stream settings.

