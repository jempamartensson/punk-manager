// Punk-Manager render server: the shared-memory image (ARCHITECTURE.md 4.1).
//
// One file per server, written by punk-serve and read by the app
// (punk_manager/shm.py is the Python reader; keep the two in step).
//
//   0     header (PunkShmHeader, 128 bytes)
//   128   AOV table: PUNK_SHM_MAX_AOVS entries of PunkShmAov (64 bytes each)
//   4096  pixel blocks, one per AOV, at the offsets the table gives
//
// The file is sized for capWidth x capHeight; the image in it is
// width x height (a drag renders smaller into the same file). Rows are
// bottom-up, as Hydra's render buffers.
//
// Readers: read seq; if it is odd the writer is in the middle of an image,
// try again. Copy what is needed, read seq again; if it changed, copy again.
#ifndef PUNK_SERVE_SHM_H
#define PUNK_SERVE_SHM_H

#include <cstdint>

#define PUNK_SHM_MAGIC "PUNKSHM1"
#define PUNK_SHM_VERSION 1
#define PUNK_SHM_MAX_AOVS 32
#define PUNK_SHM_DATA_START 4096

enum PunkShmFormat : uint32_t { PUNK_SHM_FLOAT32 = 0, PUNK_SHM_INT32 = 1 };

struct PunkShmHeader {
    char magic[8];        // 0
    uint32_t version;     // 8
    uint32_t headerSize;  // 12: PUNK_SHM_DATA_START
    uint64_t seq;         // 16: odd while an image is being written
    uint32_t width;       // 24
    uint32_t height;      // 28
    uint32_t capWidth;    // 32
    uint32_t capHeight;   // 36
    uint32_t numAovs;     // 40
    uint32_t flags;       // 44: bit 0 = rows are bottom-up
    uint64_t editId;      // 48: the last edit this image includes
    uint32_t spp;         // 56: samples per pixel in this image
    uint32_t converged;   // 60
    double seconds;       // 64: since this render started
    uint64_t images;      // 72: images written so far
    char reserved[48];    // 80
};

struct PunkShmAov {
    char name[40];        // 0
    uint32_t format;      // 40: PunkShmFormat
    uint32_t components;  // 44
    uint64_t offset;      // 48: from the start of the file
    uint64_t reserved;    // 56
};

static_assert(sizeof(PunkShmHeader) == 128, "header layout");
static_assert(sizeof(PunkShmAov) == 64, "AOV entry layout");

#endif
