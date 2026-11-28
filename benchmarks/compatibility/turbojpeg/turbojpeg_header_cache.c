#include "turbojpeg.h"

#if REUSE_HANDLE
static tjhandle cached;
#endif

tjhandle trial_decoder(int mode) {
#if REUSE_HANDLE
    if (!cached) cached = tj3Init(mode);
    return cached;
#else
    return tj3Init(mode);
#endif
}

void trial_destroy(tjhandle handle) {
#if REUSE_HANDLE
    (void)handle;
#else
    tj3Destroy(handle);
#endif
}
