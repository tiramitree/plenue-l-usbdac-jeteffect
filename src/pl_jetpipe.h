/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef PL_JETPIPE_H
#define PL_JETPIPE_H

#include <linux/ioctl.h>
#include <linux/types.h>

#define PL_JETPIPE_S16_LE 2
#define PL_JETPIPE_S24_LE 6

struct pl_jetpipe_info {
	__u32 gen;
	__u32 open;
	__u32 rate;
	__u32 format;
	__u32 channels;
	__u32 buffer_frames;
	__u32 avail_frames;
};

#define PL_JETPIPE_INFO _IOR('J', 1, struct pl_jetpipe_info)
#define PL_JETPIPE_WAIT _IO('J', 2)

#endif
